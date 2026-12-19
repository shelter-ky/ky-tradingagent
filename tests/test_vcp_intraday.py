"""Synthetic sessions exercise the live evaluation without contacting a market or broker."""

import pandas as pd
import pytest

from tradingagents.vcp.intraday import STEP, bounds, observe, scan_minutes
from tradingagents.vcp.live import Monitor, timing
from tradingagents.vcp.screen import expected_days


def sample():
    date = "2026-11-30"
    days = expected_days(pd.Timestamp("2026-11-27"))[-20:]
    daily = {d.strftime("%Y-%m-%d"): 10000.0 for d in days}
    frames = []
    for d in [*daily, date]:
        start, _ = bounds(d)
        frames.append(
            pd.DataFrame(
                {"close": [102.0] * 7, "volume": [300.0 if d == date else 100.0] * 7},
                index=pd.date_range(start, periods=7, freq=STEP),
            )
        )
    return {
        "symbol": "ABC",
        "pools": ["SPY"],
        "pivot": 100.0,
        "support": 80.0,
        "avg20": 10000.0,
        "daily": daily,
    }, pd.concat(frames)


def instant(t):
    return pd.Timestamp("2026-11-30 " + t, tz="America/New_York")


def test_completed_bars_only_and_projected_volume_is_not_actual():
    c, f = sample()
    f.loc[instant("10:00"), ["close", "volume"]] = [70, 100000]
    r = observe(c, f, set(), instant("10:00:20"))
    assert r["state"] == "已越轴 · 预计放量"
    assert r["price"] == 102 and r["volume"] == 1800 and r["actual"] == 0.18
    assert r["estimate"] == pytest.approx(3) and r["references"] == 19
    assert r["bar_end"] == instant("10:00").isoformat()


def test_warmup_actual_and_retraction():
    c, f = sample()
    assert observe(c, f, set(), instant("09:55:20"))["estimate"] is None
    f.loc[instant("09:30"), "volume"] = 15000
    assert observe(c, f, set(), instant("10:00:20"))["state"] == "盘中越轴且累计量达标"
    f.loc[instant("09:55"), "close"] = 99
    assert observe(c, f, set(), instant("10:00:20"))["state"] == "接近枢轴 · 放量观察"
    f.loc[instant("09:55"), "close"] = 79
    assert observe(c, f, set(), instant("10:00:20"))["state"] == "跌破支撑"


def test_gap_stale_quotes_actions_and_missing_reference():
    c, f = sample()
    for missing in ["09:35", "09:55"]:
        with pytest.raises(ValueError):
            observe(c, f.drop(instant(missing)), set(), instant("10:00:20"))
    with pytest.raises(ValueError, match="公司行动"):
        observe(c, f, {"2026-11-30"}, instant("10:00:20"))
    c["daily"] = {}
    r = observe(c, f, set(), instant("10:00:20"))
    assert r["references"] == 0 and r["estimate"] is None and r["actual"] == 0.18
    unavailable = scan_minutes(
        {"candidates": [c]}, instant("10:00:20"), lambda _: (f.iloc[:-3], set())
    )
    assert unavailable[0]["state"] == "行情待补" and "price" not in unavailable[0]


def test_scheduling_early_close_and_holiday():
    assert timing(instant("09:31"))[2] == instant("09:35:20")
    assert timing(instant("09:35:20"))[2] == instant("09:40:20")
    for t, expected in [
        ("2026-11-27 13:01", "等待收盘日线发布"),
        ("2026-11-27 13:31", "收盘核验"),
        ("2026-11-26 10:01", "等待常规盘"),
    ]:
        assert timing(pd.Timestamp(t, tz="America/New_York"))[1] == expected


def test_alert_log_only_significant_transitions_and_resume(tmp_path):
    m = Monitor(tmp_path)
    plan = {"day": "2026-11-30"}
    row = {"symbol": "ABC", "bar_end": instant("10:00").isoformat(), "state": "已越轴 · 预计放量"}
    m.store_events([row], plan)
    m.store_events([row], plan)
    m.store_events([{**row, "state": "行情待补"}], plan)
    assert len(m.journal["events"]) == 1
    m.store_events([{**row, "state": "观察中"}], plan)
    assert len(m.journal["events"]) == 2
    m.enable(False)
    assert not m.state()["enabled"] and m.state()["rows"] == []
    m.enable(True)
    assert m.state()["enabled"]

def test_paper_outcome_and_restart(tmp_path):
    from tradingagents.vcp import outcomes
    from tradingagents.vcp.scan import write_json
    plan = {"day": "2026-11-30"}
    row = {"symbol":"ABC", "bar_end":instant("10:00").isoformat(), "state":"已越轴 · 预计放量",
           "pivot": 99., "avg20": 2000}
    monitor = Monitor(tmp_path)
    monitor.store_events([row], plan, instant("10:00:25"))
    monitor.store_events([row], plan, instant("11:00:25"))
    event = Monitor(tmp_path).book["2026-11-30/ABC"]
    assert event["alert_at"] == instant("10:00:25").isoformat()
    close_seen = instant("16:35")
    report = {"as_of": plan["day"], "status":"ok", "entry_kind":"突破", "breakout_date":plan["day"],
              "state":"放量突破", "close":101, "volume_ratio":1.2, "pivot":99., "avg20":2000}
    read = lambda *a: (report, None)
    late = dict(event)
    outcomes.settle(event, close_seen, read, lambda: close_seen)
    assert event["status"] == "待模拟估值"
    after = close_seen + pd.Timedelta(days=1)
    outcomes.settle(late, after, read, lambda: after)
    assert late["status"] == "确认时已错过下一开盘"
    frame = pd.DataFrame({"Open":[98,100], "Close":[101,102]}, index=pd.to_datetime([plan["day"], "2026-12-01"]))
    outcomes.settle(event, after, lambda *a: ({"status":"ok","as_of":"2026-12-01"},frame), lambda:after)
    assert (event["shares"],event["net"],event["fees"]) == (9,16,2)
    outcomes.settle(event, after, lambda *a: pytest.fail(), lambda: after)

def test_atomic_alert_and_transition_retry(tmp_path, monkeypatch):
    from tradingagents.vcp.alert_store import AlertStore
    import sqlite3
    m = Monitor(tmp_path)
    plan = {"day":"2026-11-30"}
    row = {"symbol":"ABC","bar_end":instant("10:00").isoformat(),"state":"已越轴 · 预计放量",
           "pivot":99, "avg20":1000}
    with monkeypatch.context() as patch:
        def fail(*_):
            raise sqlite3.OperationalError("disk full")
        patch.setattr(AlertStore, "put_journal", fail)
        with pytest.raises(sqlite3.OperationalError):
            m.store_events([row],plan,instant("10:00:22"))
    assert not m.book and not Monitor(tmp_path).book and not m.store.journal(plan["day"])
    m.store_events([row],plan,instant("10:00:34"))
    restarted = Monitor(tmp_path)
    restarted.journal = restarted.store.journal(plan["day"])
    restarted.store_events([row],plan,instant("10:01"))
    assert len(restarted.journal["events"]) == len(restarted.book) == 1
    assert restarted.journal["events"][0]["observed_at"] == restarted.book["2026-11-30/ABC"]["alert_at"]


def test_legacy_files_import_once_and_reconcile_retries_after_restart(tmp_path, monkeypatch):
    from tradingagents.vcp import live, outcomes
    from tradingagents.vcp.scan import write_json
    folder = tmp_path / live.LIVE_RULE
    e = {"day":"2026-11-30","symbol":"ABC","status":"待收盘核验","confirmed":None,
         "alert_at":instant("10:00:20").isoformat()}
    key = "2026-11-30/ABC"
    file = folder/"前向观察.json"
    write_json(file, {key:e})
    old_journal = {"last":{"ABC":"观察中"}, "events":[{"symbol":"ABC","bar_end":e["alert_at"]}]}
    write_json(folder/"2026-11-30提醒.json",old_journal)
    original = file.read_bytes()
    m = Monitor(tmp_path)
    assert m.store.journal(e["day"]) == old_journal
    def fail(*_):
        raise OSError("temporary network failure")
    monkeypatch.setattr(outcomes,"settle",fail)
    m.reconcile(instant("16:35"))
    assert m.state()["outcomes"]["retrying"] == 1
    restart = Monitor(tmp_path)
    assert restart.book[key]["status"] == "待收盘核验"
    def good(row,now):
        row.update(confirmed=False, status="未确认")
    monkeypatch.setattr(outcomes,"settle",good)
    restart.reconcile(instant("16:41"))
    assert not restart.state()["outcomes"]["retrying"]
    assert Monitor(tmp_path).book[key]["status"] == "未确认"
    assert file.read_bytes() == original


def test_retry_only_missing_symbol_in_same_five_minute_slot(tmp_path, monkeypatch):
    from tradingagents.vcp import live
    m = Monitor(tmp_path)
    m.plan = {"day":"2026-11-30","base":"2026-11-27","universe":{}, "count":2, "missing":{},
              "pool_errors":{}, "candidates":[{"symbol":s,"pools":[],"pivot":99.,"avg20":1000.} for s in ("A","B")]}
    at = instant("10:00:22")
    calls = []
    def scan(plan,now):
        calls.append([c["symbol"] for c in plan["candidates"]])
        return [{**c, "state":"行情待补" if len(calls)==1 and c["symbol"]=="B" else "已越轴 · 预计放量",
                 "bar_end":instant("10:00").isoformat()} for c in plan["candidates"]]
    monkeypatch.setattr(live,"scan_minutes",scan)
    class Clock(pd.Timestamp):
        @classmethod
        def now(cls,tz=None):
            return at.tz_convert(tz)
    monkeypatch.setattr(live.pd,"Timestamp",Clock)
    m.tick(at)
    at += pd.Timedelta(seconds=15)
    m.tick(at)
    at += pd.Timedelta(seconds=16)
    m.tick(at)
    at += pd.Timedelta(seconds=35)
    m.tick(at)
    assert calls == [["A","B"], ["B"]] and len(m.state()["rows"]) == 2
    assert len(Monitor(tmp_path).book) == 2

def test_recover_missing_preopen_daily_bars_without_refetching_valid_symbols(tmp_path,monkeypatch):
    from tradingagents.vcp import intraday, live
    m = Monitor(tmp_path)
    plan = {"day":"2026-11-30","rule":live.LIVE_RULE,"base":"2026-11-27","universe":{},"count":4,
            "pool_errors":{},"missing":{"B":"offline","C":"offline","D":"offline"},
            "missing_pools":{"B":["SPY"],"C":["SPY"],"D":["SPY"]},
            "candidates":[{"symbol":"A","pools":["SPY"],"pivot":99.,"avg20":1000.}]}
    calls = []
    def read(sym,pools,prior):
        calls.append(sym)
        assert prior == pd.Timestamp("2026-11-27")
        candidate = {"symbol":sym,"pools":pools,"pivot":101.,"avg20":2000.}
        return sym, candidate if sym=="B" else None, "offline" if sym=="D" else None
    monkeypatch.setattr(intraday,"read_candidate",read)
    m.plan = plan
    m.tick(instant("08:00"))
    assert sorted(calls) == ["B","C","D"]
    assert [c["symbol"] for c in m.plan["candidates"]] == ["A","B"]
    assert m.plan["missing"] == {"D":"offline"}
    m.tick(instant("08:01"))
    assert sorted(calls) == ["B","C","D"]
    m.tick(instant("08:16"))
    assert sorted(calls) == ["B","C","D","D"]
    assert live.read_file(m.folder/"盘前底表.json",{}) == m.plan
