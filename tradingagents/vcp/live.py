"""Local regular-session VCP monitor. Run with python -m tradingagents.vcp.live."""

import argparse
import json
import sys
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import pandas as pd

from tradingagents.dataflows.errors import VendorError
from tradingagents.dataflows.vendors.yahoo.sessions import NY_TZ, PUBLICATION_BUFFER
from tradingagents.vcp.intraday import (
    LIVE_RULE,
    SETTLE,
    STEP,
    bounds,
    prepare,
    retry_missing_daily,
    scan_minutes,
    trading_day,
)
from tradingagents.vcp import outcomes
from tradingagents.vcp.alert_store import AlertStore
from tradingagents.vcp.scan import write_json
from tradingagents.vcp.screen import daystr, read_stock

PORT = 58962
ALERTS = {"盘中越轴且累计量达标", "已越轴 · 预计放量", "已越轴 · 量待确认", "接近枢轴 · 放量观察"}


def timing(now):
    local = pd.Timestamp(now).tz_convert(NY_TZ)
    day = trading_day(local.date(), 1, include=True)
    opening, closing = bounds(daystr(day))
    first = opening + STEP + SETTLE
    if local < first:
        return day, "开盘后等待首根5分钟线" if local >= opening else "等待常规盘", first
    if local < closing:
        slot = (local - first) // STEP
        return day, "盘中扫描", min(first + (slot + 1) * STEP, closing)
    if local < closing + PUBLICATION_BUFFER:
        return day, "等待收盘日线发布", closing + PUBLICATION_BUFFER
    next_day = trading_day(day, 1)
    return day, "收盘核验", bounds(daystr(next_day))[0] + STEP + SETTLE


def read_file(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return default


def closing_rows(plan):
    def one(c):
        try:
            r, _ = read_stock(c["symbol"], pd.Timestamp(plan["day"]))
            return {
                "symbol": c["symbol"],
                "state": r["state"],
                "close": r["close"],
                "ratio": r["volume_ratio"],
                "as_of": r["as_of"],
            }
        except (ValueError, OSError, VendorError, KeyError) as exc:
            return {"symbol": c["symbol"], "state": "日线待补", "reason": str(exc)}

    with ThreadPoolExecutor(max_workers=4) as workers:
        return list(workers.map(one, plan["candidates"]))


class Monitor:
    def __init__(self, folder):
        self.folder = Path(folder) / LIVE_RULE
        self.store = AlertStore(self.folder)
        self.book = self.store.book()
        self.book_due = None
        self.guard = threading.Lock()
        self.wake = threading.Event()
        self.quit = threading.Event()
        self.on = True
        self.generation = 0
        self.plan = None
        self.journal = {}
        self.last_slot = None
        self.minute_retry = None
        self.prepare_retry = None
        self.daily_retry = None
        self.close_retry = None
        self.view = {"outcomes": outcomes.summary(self.book), "status": "准备中", "rows": [], "events": [], "closing": []}
        self.thread = threading.Thread(target=self.run, name="VCP scanner", daemon=True)

    def update(self, **values):
        with self.guard:
            self.view.update(values)

    def state(self):
        with self.guard:
            return {
                **self.view,
                "service": LIVE_RULE,
                "enabled": self.on,
                "server_now": pd.Timestamp.now(tz="UTC").isoformat(),
            }

    def enable(self, value):
        with self.guard:
            if self.on != value:
                self.on = value
                self.generation += 1
                self.view.update(rows=[], status="准备中" if value else "已暂停", next=None)
                self.wake.set()

    def progress(self, n, total):
        self.update(progress=f"日线核验 {n}/{total}")

    def store_events(self, rows, plan, observed=None):
        observed = pd.Timestamp.now(tz="UTC") if observed is None else observed
        new_events = {}
        outcomes.collect(new_events, [r for r in rows if plan["day"] + "/" + r["symbol"] not in self.book],
                         plan, observed, ALERTS)
        last = dict(self.journal.get("last", {}))
        events = list(self.journal.get("events", []))
        for row in rows:
            sym, state = row["symbol"], row["state"]
            if state == "行情待补":
                continue
            previous = last.get(sym)
            if previous != state and (state in ALERTS or previous in ALERTS):
                fields = ("symbol", "bar_end", "state", "price", "pivot", "actual", "estimate")
                event = {key:row.get(key) for key in fields}
                event["observed_at"] = observed.isoformat()
                events.append(event)
            last[sym] = state
        journal = {"last": last, "events": events}
        if journal != self.journal or new_events:
            with self.store.transaction() as db:
                for key, event in new_events.items():
                    self.store.put_event(db, key, event)
                self.store.put_journal(db, plan["day"], journal)
            self.book.update(new_events)
            self.journal = journal
            self.view["outcomes"] = outcomes.summary(self.book)

    def reconcile(self, now):
        if self.book_due is not None and now < self.book_due:
            return
        self.book_due = now + pd.Timedelta(minutes=5)
        for key, saved in self.book.items():
            event = dict(saved)
            if event["status"] not in ("待收盘核验", "待模拟估值"):
                continue
            try:
                outcomes.settle(event, now)
                event.pop("error", None)
            except (OSError, ValueError, VendorError, KeyError) as exc:
                event["error"] = str(exc)
            if saved != event:
                with self.store.transaction() as db:
                    self.store.put_event(db, key, event)
                self.book[key] = event
        self.update(outcomes=outcomes.summary(self.book))

    def tick(self, now):
        day, phase, due = timing(now)
        date = daystr(day)
        with self.guard:
            generation = self.generation
            if not self.on:
                return 15
        self.reconcile(now)
        if not self.plan or self.plan["day"] != date:
            self.last_slot = self.minute_retry = self.close_retry = self.prepare_retry = self.daily_retry = None
            self.journal = self.store.journal(date)
            self.update(
                day=date,
                plan=None,
                closing=[],
                rows=[],
                last=None,
                next=None,
                error="",
                events=self.journal.get("events", [])[-250:],
            )
            candidate = read_file(self.folder / "盘前底表.json", {})
            self.plan = (
                candidate
                if candidate.get("day") == date and candidate.get("rule") == LIVE_RULE
                else None
            )
        retry_pool = self.plan and self.plan["pool_errors"] and (
            self.prepare_retry is None or now >= self.prepare_retry)
        if not self.plan or retry_pool:
            self.update(status="正在核验日线")
            plan = prepare(day, self.progress)
            write_json(self.folder / "盘前底表.json", plan)
            self.plan = plan
            self.prepare_retry = self.daily_retry = now + pd.Timedelta(minutes=15)
            self.update(progress=None)
            return 0
        if (self.plan["missing"] and (self.daily_retry is None or now >= self.daily_retry)
                and phase not in ("盘中扫描", "收盘核验", "等待收盘日线发布")):
            self.update(status="重试缺失的日线")
            # A pre-upgrade plan lacks the membership map needed for targeted recovery.
            plan = (retry_missing_daily(self.plan) if "missing_pools" in self.plan
                    else prepare(day, self.progress))
            write_json(self.folder / "盘前底表.json", plan)
            self.plan = plan
            self.daily_retry = now + pd.Timedelta(minutes=15)
            self.update(progress=None)
            return 0
        plan = self.plan
        summary = {k: plan[k] for k in ("day", "base", "universe", "count", "pool_errors")}
        summary.update(
            missing=len(plan["missing"]),
            candidates=[
                {k: c[k] for k in ("symbol", "pools", "pivot", "avg20")} for c in plan["candidates"]
            ],
        )
        self.update(status=phase, plan=summary, next=due.isoformat(), error="")
        if phase == "盘中扫描":
            slot = (date, int((now - SETTLE).timestamp()) // 300, generation)
            new_slot = self.last_slot != slot
            if new_slot or (self.minute_retry is not None and now >= self.minute_retry):
                previous = {} if new_slot else {r["symbol"]:r for r in self.view["rows"]}
                candidates = [c for c in plan["candidates"] if c["symbol"] not in previous
                              or previous[c["symbol"]]["state"] == "行情待补"]
                rows = scan_minutes({**plan, "candidates":candidates}, now)
                finished = pd.Timestamp.now(tz="UTC")
                if finished >= bounds(date)[1] or (finished - SETTLE).timestamp() // 300 != slot[1]:
                    self.update(rows=[])
                    return 0
                with self.guard:
                    if not self.on or self.generation != generation:
                        return 0
                    self.store_events(rows, plan, finished)
                    previous.update({r["symbol"]:r for r in rows})
                    self.view.update(rows=list(previous.values()), events=self.journal["events"][-250:],
                                     last=finished.isoformat())
                self.last_slot = slot
                self.minute_retry = (finished + pd.Timedelta(seconds=30)
                                     if new_slot and any(r["state"] == "行情待补" for r in rows) else None)
                if self.minute_retry is not None:
                    due = min(due, self.minute_retry)
                    self.update(next=due.isoformat())
            elif self.minute_retry is not None:
                due = min(due, self.minute_retry)
                self.update(next=due.isoformat())
        else:
            self.update(rows=[])
            if phase == "收盘核验" and (self.close_retry is None or now >= self.close_retry):
                closing = closing_rows(plan)
                retry = any(r["state"] == "日线待补" for r in closing)
                self.close_retry = min(due, now + pd.Timedelta(minutes=15)) if retry else due
                self.update(closing=closing, next=self.close_retry.isoformat())
                write_json(self.folder / (date + "收盘核验.json"), {"date": date, "rows": closing})
            elif phase == "收盘核验":
                self.update(next=self.close_retry.isoformat())
        # Recheck the NY date periodically as tomorrow's baseline may be built before opening.
        return max(0.2, min(20, (due - pd.Timestamp.now(tz="UTC")).total_seconds()))

    def run(self):
        while not self.quit.is_set():
            try:
                delay = self.tick(pd.Timestamp.now(tz="UTC"))
            except Exception as exc:
                self.update(
                    status="读取失败，稍后重试",
                    error=str(exc),
                    rows=[],
                    next=(pd.Timestamp.now(tz="UTC") + pd.Timedelta(minutes=1)).isoformat(),
                )
                delay = 60
            self.wake.wait(delay)
            self.wake.clear()


class Page(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, kind, content):
        self.send_response(200)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def local(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if not self.local():
            return self.send_error(403)
        if self.path == "/":
            return self.send("text/html", Path(__file__).with_name("live.html").read_bytes())
        if self.path == "/state":
            return self.send(
                "application/json",
                json.dumps(self.server.monitor.state(), allow_nan=False).encode(),
            )
        self.send_error(404)

    def do_POST(self):
        if not self.local() or self.headers.get("Origin") != "http://" + self.headers.get(
            "Host", ""
        ):
            return self.send_error(403)
        if self.path not in ("/start", "/pause") or self.headers.get("Content-Length", "0") != "0":
            return self.send_error(400)
        self.server.monitor.enable(self.path == "/start")
        self.send("application/json", b"{}")


def main():
    parser = argparse.ArgumentParser(description="VCP 盘中扫描器")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("outputs/VCP自动选股/盘中"))
    args = parser.parse_args()
    url = f"http://127.0.0.1:{PORT}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Page)
    except OSError:
        with urlopen(url + "state", timeout=3) as response:
            if json.load(response).get("service") != LIVE_RULE:
                sys.exit("扫描器端口已被其他服务占用")
        if not args.no_browser:
            webbrowser.open(url)
        return
    with server:
        monitor = Monitor(args.out)
        server.monitor = monitor
        monitor.thread.start()
        print(url, flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            monitor.quit.set()
            monitor.wake.set()


if __name__ == "__main__":
    main()
