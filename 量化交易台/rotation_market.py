"""Monthly stock selection owned by the local server. Never reads account data."""

import json
import os
import time as timer
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, time
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Thread

import pandas as pd
import requests

from rotation_rank import (
    NY,
    RULE_VERSION,
    RULES,
    DataIssue,
    current_window,
    factors,
    members,
    rank,
    valid_rank,
    window,
)


def utcnow():
    return datetime.now(UTC)


def store_dir():
    local = os.environ.get("LOCALAPPDATA")
    return (
        Path(local) / "KYTradingAgent" if local else Path.home() / ".tradingagents"
    ) / RULE_VERSION


def read_json(path):
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
            temp = Path(f.name)
            json.dump(value, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class MarketSource:
    """Public data only. Preserve and validate the two membership snapshots separately."""

    def __init__(self, root=None):
        self.root = root or store_dir()

    @staticmethod
    def fetch(method, url, **kwargs):
        for attempt in range(2):
            try:
                reply = requests.request(
                    method, url, headers={"User-Agent": "Mozilla/5.0"}, timeout=(5, 16), **kwargs
                )
                if reply.status_code == 429:
                    raise DataIssue("行情源限流，请稍后再试。")
                reply.raise_for_status()
                return reply.json()
            except (requests.RequestException, ValueError) as exc:
                if isinstance(exc, DataIssue):
                    raise
                if attempt:
                    raise DataIssue("行情源连接或读取失败。") from exc
                timer.sleep(0.4)

    def membership(self, day):
        local = self.root / "members" / (day + ".json")
        try:
            stored = read_json(local)
            if stored["trade_date"] == day:
                return members(stored["raw"])
        except (OSError, KeyError, ValueError, TypeError):
            pass
        raw = self.fetch(
            "POST",
            "https://indexes.nasdaqomx.com/Index/WeightingData",
            data={"id": "NDX", "tradeDate": day, "timeOfDay": "SOD"},
        )
        result = members(raw)
        atomic_json(local, {"trade_date": day, "raw": raw})
        return result

    def prices(self, symbol, w):
        after = pd.Timestamp(w.signal) + pd.Timedelta(days=1)
        params = {
            "period1": int(pd.Timestamp(w.days[0], tz=NY).timestamp()),
            "period2": int(after.tz_localize(NY).timestamp()),
            "interval": "1d",
            "events": "div,splits",
            "includePrePost": "false",
        }
        raw = self.fetch(
            "GET", "https://query1.finance.yahoo.com/v8/finance/chart/" + symbol, params=params
        )
        return factors(symbol, raw, w)


def calculate(w, source, progress, stop, partial):
    before = source.membership(w.signal)
    after = source.membership(w.first)
    symbols = sorted(set(before) & set(after))
    if len(symbols) < 85:
        raise DataIssue("名单交集异常，请核对纳指成分。")
    done = {s: partial[s] for s in symbols if s in partial}
    progress(len(done), len(symbols))
    errors = {}

    def read(symbol):
        if not stop.is_set():
            return source.prices(symbol, w)

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="ndx-data") as pool:
        jobs = {pool.submit(read, s): s for s in symbols if s not in done}
        for job in as_completed(jobs):
            if stop.is_set():
                raise DataIssue("已停止本轮选股。")
            symbol = jobs[job]
            try:
                item = job.result()
                if item is None or item.symbol != symbol:
                    raise DataIssue("标的不匹配。")
                partial[symbol] = done[symbol] = item
            except DataIssue as exc:
                errors[symbol] = str(exc)
            progress(len(done) + len(errors), len(symbols))
    if errors:
        failed = sorted(errors)
        raise DataIssue(
            f"{len(failed)} 只缺少可靠行情，包括 {', '.join(failed[:6])}。"
            f"{failed[0]} {errors[failed[0]]} 本月暂不发布，稍后补查。"
        )
    return rank(w, before, after, done)


class MonthlyScanner:
    """Generate once per US month, on first use as well as across a month change."""

    def __init__(self, calendar, root=None, source=None, clock=utcnow):
        self.calendar, self.root, self.clock = calendar, root or store_dir(), clock
        self.source = source or MarketSource(self.root)
        self.lock = Lock()
        self.stopped = Event()
        self.wakeup = Event()
        self.worker = None
        self.loading = Lock()
        self.active = None
        self.info = {"status": "waiting", "note": "正在核对本月交易日。"}
        self.partial = {}
        self.on_ready = None
        self.attempt = float("-inf")

    def start(self):
        with self.lock:
            if not self.worker or not self.worker.is_alive():
                self.worker = Thread(target=self.run, name="ndx-month", daemon=True)
                self.worker.start()

    def close(self):
        self.stopped.set()
        self.wakeup.set()

    def retry(self):
        with self.lock:
            if (
                self.info["status"] in ("error", "waiting")
                and timer.monotonic() - self.attempt > 10
            ):
                self.wakeup.set()

    def changes(self, selection):
        """Compare only with the adjacent month. No implied positions or broker calls."""
        month = selection["signal"][:7]
        try:
            w = window(self.calendar, month)
            prior = read_json(self.root / (month + ".json"))
            generated = datetime.fromisoformat(prior["created"])
            first = datetime.combine(datetime.fromisoformat(w.first).date(), time(8), NY)
            if (
                not first <= generated <= self.clock()
                or w.next_first != selection["first"]
                or not valid_rank(prior["selection"], w)
            ):
                return None
            changes = {}
            for previous, group in zip(
                prior["selection"]["strategies"], selection["strategies"], strict=True
            ):
                before = [p["symbol"] for p in previous["picks"]]
                after = [p["symbol"] for p in group["picks"]]
                changes[group["id"]] = {
                    "entered": [s for s in after if s not in before],
                    "kept": [s for s in after if s in before],
                    "left": [s for s in before if s not in after],
                }
            return {"month": month, "historical": bool(prior.get("historical")), "groups": changes}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            return None

    def publish(self, status, note, **fields):
        if status == "ready":
            fields["changes"] = self.changes(fields["selection"])
        with self.lock:
            self.info = dict(status=status, note=note, **fields)
        if status == "ready" and self.on_ready is not None:
            self.on_ready(fields["selection"])

    def state(self):
        now = self.clock()
        try:
            w = current_window(self.calendar, now)
        except (ValueError, TypeError):
            return {"status": "error", "note": "无法核对交易日历。"}
        with self.lock:
            swapped = self.active != w.month
            result = (
                self.info.copy() if not swapped else {"status": "waiting", "note": "正在切换月份。"}
            )
        if swapped:
            self.wakeup.set()
        if result["status"] == "ready" and now < datetime.fromisoformat(result["created"]):
            result = {"status": "waiting", "note": "系统时间早于名单生成时间，暂不可用。"}
        regular = self.calendar.market_clock(now)
        return {
            **result,
            **w.public(),
            "now": now.isoformat(),
            "session": regular["session"],
            "late": now.astimezone(NY).date().isoformat() > w.first,
            "rules": [{"id": rule.key, "label": rule.label} for rule in RULES],
        }

    def selection(self):
        s = self.state()
        if s["status"] != "ready":
            raise DataIssue("本月名单尚未通过验证，请等待选股完成。")
        return s["selection"]

    def tick(self):
        if not self.loading.acquire(False):
            return
        try:
            moment = self.clock()
            w = current_window(self.calendar, moment)
            with self.lock:
                if w.month != self.active:
                    self.active, self.partial = w.month, {}
                    self.info = {"status": "waiting", "note": "等待月首交易日的成分名单。"}
                if self.info["status"] == "ready":
                    return
            first = datetime.combine(datetime.fromisoformat(w.first).date(), time(8), NY)
            if moment < first:
                self.publish("waiting", f"美东 {w.first} 08:00 起核对月初成分，尚未生成本月清单。")
                return
            path = self.root / (w.month + ".json")
            try:
                saved = read_json(path)
                if (
                    not saved.get("historical")
                    and valid_rank(saved["selection"], w)
                    and moment >= datetime.fromisoformat(saved["created"]) >= first
                ):
                    self.publish(
                        "ready",
                        "已从本机载入本月固定名单。",
                        selection=saved["selection"],
                        created=saved["created"],
                    )
                    return
            except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
                pass
            self.attempt = timer.monotonic()
            self.publish("loading", "核对月末和月首成分交集。")

            def progress(n, total):
                self.publish(
                    "loading", f"正在核对 {n} / {total} 只股票的日线。", count=n, total=total
                )

            result = calculate(w, self.source, progress, self.stopped, self.partial)
            now = self.clock()
            if current_window(self.calendar, now) != w or now < first or self.stopped.is_set():
                return
            if not valid_rank(result, w):
                raise DataIssue("本月排名校验失败。")
            saved = {"selection": result, "created": now.isoformat()}
            atomic_json(path, saved)
            self.partial.clear()
            self.publish("ready", "已完成四套月度选股。", **saved)
        except DataIssue as exc:
            self.publish("error", str(exc))
        except OSError:
            self.publish("error", "本机选股缓存无法读写，请检查存储目录。")
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            ArithmeticError,
            RuntimeError,
        ):
            self.publish("error", "成分、日历或行情格式异常，未生成本月名单。")
        finally:
            self.loading.release()

    def run(self):
        while not self.stopped.is_set():
            self.wakeup.clear()
            self.tick()
            if self.stopped.is_set():
                return
            # Frequent clock check, no data request once a month is verified.
            with self.lock:
                delay = 300 if self.info["status"] == "error" else 45
            self.wakeup.wait(delay)
