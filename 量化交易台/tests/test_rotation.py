"""Offline only. All holdings, orders, instrument codes and prices in this suite are invented."""

from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock, patch

import pytest
import requests

import serve
import usmart_account as hk
from rotation_market import MonthlyScanner, atomic_json, read_json
from rotation_plan import AccountError, RotationDesk, budget_amount, holdings
from rotation_rank import (
    NY,
    RULES,
    DataIssue,
    Factors,
    factors,
    members,
    rank,
    valid_rank,
    window,
)
from rotation_reference import MonthlyReference
from usmart_live import LiveMonitor
from usmart_orders import TradeDesk

CAL = serve.calendar_module()
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=NY)
NAMES = ["X" + chr(65 + i // 26) + chr(65 + i % 26) for i in range(100)]
PICKS = NAMES[:5]


class Quotes:
    def __init__(self):
        self.requested = []
        self.bad = set()

    def membership(self, day):
        return {s: s for s in NAMES}

    def prices(self, s, w):
        self.requested.append(s)
        if s in self.bad:
            raise DataIssue("来源无效。")
        i = NAMES.index(s)
        return Factors(s, 10000 - i, {r.key: (100 - i) / 100 for r in RULES}, 100, None)


def daily(w):
    stamps = [
        int(datetime.fromisoformat(d + "T09:30:00").replace(tzinfo=NY).timestamp()) for d in w.days
    ]
    cols = {
        k: [v] * 253
        for k, v in {"low": 99, "high": 101, "open": 100, "close": 100, "volume": 10}.items()
    }
    return {
        "chart": {
            "result": [
                {
                    "meta": {
                        "symbol": "ABC",
                        "currency": "USD",
                        "exchangeTimezoneName": "America/New_York",
                        "instrumentType": "EQUITY",
                        "firstTradeDate": -400000000,
                    },
                    "timestamp": stamps,
                    "indicators": {"quote": [cols], "adjclose": [{"adjclose": [100.0] * 253}]},
                }
            ]
        }
    }


def test_half_sessions_offsets_and_future_rows():
    w = window(CAL, "2026-12")
    assert w.first == "2026-12-01" and w.next_first == "2027-01-04"
    assert w.signal == "2026-11-30" and w.days[-22] == "2026-10-29"
    assert "2026-11-27" not in w.full and "2026-11-27" in w.days
    raw = daily(w)
    data = raw["chart"]["result"][0]
    adj = data["indicators"]["adjclose"][0]["adjclose"]
    adj[0] = 25
    adj[-127] = 50
    adj[-22] = 75
    # Nine large full days plus one half day cannot move the full-session median.
    quotes = data["indicators"]["quote"][0]
    for day in (*w.full[-9:], "2026-11-27"):
        quotes["volume"][w.days.index(day)] = 900
    data["timestamp"].append(int(NOW.timestamp()))
    for col in quotes.values():
        col.append(None)
    adj.append(900000)
    f = factors("ABC", raw, w)
    assert f.scores == {"all6x": 0.5, "hot12x": 2, "hot12": 3, "hot6": 1}
    assert f.value == 1000 and f.close == 100


@pytest.mark.parametrize(
    "kind", ["duplicate", "null", "nan", "impossible", "wrong", "volume", "missing"]
)
def test_reject_bad_bars(kind):
    w = window(CAL, "2026-12")
    raw = daily(w)
    data = raw["chart"]["result"][0]
    q = data["indicators"]["quote"][0]
    if kind == "duplicate":
        data["timestamp"][-1] = data["timestamp"][-2]
    elif kind == "null":
        q["close"][-127] = None
    elif kind == "wrong":
        data["meta"]["symbol"] = "XYZ"
    elif kind == "impossible":
        q["high"][-12] = 89
    elif kind == "volume":
        q["volume"][-5] = 0
    elif kind == "missing":
        q["open"].pop()
    elif kind == "nan":
        data["indicators"]["adjclose"][0]["adjclose"][-22] = float("nan")
    with pytest.raises(DataIssue):
        factors("ABC", raw, w)


def test_insufficient_history_only_excludes_short_listing():
    w = window(CAL, "2026-12")
    raw = daily(w)
    item = raw["chart"]["result"][0]
    item["timestamp"] = item["timestamp"][-135:]
    item["meta"]["firstTradeDate"] = item["timestamp"][0]
    for a in (
        *item["indicators"]["quote"][0].values(),
        item["indicators"]["adjclose"][0]["adjclose"],
    ):
        del a[:-135]
    assert set(factors("ABC", raw, w).scores) == {"all6x", "hot6"}
    item["meta"]["firstTradeDate"] = 100
    with pytest.raises(DataIssue):
        factors("ABC", raw, w)


def test_member_count_duplicate_and_rank_order():
    obj = {
        "aaData": [{"Symbol": s} for s in NAMES],
        "iTotalRecords": 100,
        "iTotalDisplayRecords": 100,
    }
    a = members(obj)
    with pytest.raises(DataIssue):
        members(dict(obj, iTotalRecords=101))
    obj["aaData"][-1] = obj["aaData"][0]
    with pytest.raises(DataIssue):
        members(obj)
    b = a.copy()
    del b[NAMES[-1]]
    b["XYZ"] = "XYZ"
    w = window(CAL, "2026-12")
    obs = {s: Factors(s, 99, {k.key: 1.0 for k in RULES}, 100, None) for s in set(a) & set(b)}
    obs[NAMES[0]].scores.clear()
    for k in RULES:
        obs[NAMES[20]].scores[k.key] = 5
    ranked = rank(w, a, b, obs)
    assert ranked["added"] == ["XYZ"] and ranked["removed"] == [NAMES[-1]]
    assert ranked["strategies"][0]["picks"][0]["symbol"] == NAMES[20]
    assert [p["symbol"] for p in ranked["strategies"][1]["picks"]] == NAMES[1:6]
    assert valid_rank(ranked, w)
    ranked["strategies"][0]["picks"][0]["symbol"] = "AAA"
    assert not valid_rank(ranked, w)


def test_month_swaps_once_after_holiday_and_recovers_partial(tmp_path):
    now = [NOW]
    data = Quotes()
    data.bad.add(NAMES[1])
    scanner = MonthlyScanner(CAL, tmp_path, data, lambda: now[0])
    scanner.tick()
    assert scanner.state()["status"] == "error" and not (tmp_path / "2026-12.json").exists()
    data.bad.clear()
    scanner.tick()
    scanner.tick()
    assert len(data.requested) == 101 and scanner.selection()["month"] == "2026-12"
    reboot = MonthlyScanner(CAL, tmp_path, data, lambda: now[0])
    reboot.tick()
    assert len(data.requested) == 101 and reboot.selection() == scanner.selection()
    now[0] = datetime(2027, 1, 1, 15, tzinfo=NY)
    with pytest.raises(DataIssue):
        scanner.selection()
    scanner.tick()
    assert scanner.state()["status"] == "waiting"
    now[0] = datetime(2027, 1, 4, 8, tzinfo=NY)
    scanner.tick()
    assert scanner.selection()["month"] == "2027-01" and len(data.requested) == 201
    (tmp_path / "2027-01.json").write_text('{"selection":null}', encoding="utf8")
    repair = MonthlyScanner(CAL, tmp_path, data, lambda: now[0])
    repair.tick()
    assert len(data.requested) == 301 and repair.selection() == scanner.selection()


def test_opt_in_reference_rebuilds_only_after_the_turn_of_month(tmp_path):
    now = [NOW]
    src = Quotes()
    scanner = MonthlyScanner(CAL, tmp_path, src, lambda: now[0])
    ref = MonthlyReference(tmp_path)
    scanner.on_ready = lambda result: ref.update(result, now[0])
    scanner.tick()
    initial = scanner.selection()
    assert scanner.state()["changes"] is None
    assert not ref.folder.exists()
    saved = ref.update(
        initial, NOW, {"budget": "7000", "selection": initial["id"], "rule": "all6x"}
    )
    assert saved["reference"]["live"] is False
    assert read_json(ref.config) == {"budget": "7000.00", "rule": "all6x"}
    now[0] = datetime(2027, 1, 4, 7, 59, tzinfo=NY)
    src.prices = lambda s, w: Factors(s, 500, {r.key: NAMES.index(s) + 1 for r in RULES}, 100, None)
    scanner.tick()
    destination = ref.folder / "2027-01.json"
    assert not destination.exists()
    now[0] += timedelta(minutes=1)
    scanner.tick()
    result = read_json(destination)["reference"]
    assert result["month"] == "2027-01" and result["selection"] != initial["id"]
    assert result["rows"][0]["symbol"] == NAMES[-1]
    assert result["mode"] == "research" and not any(r["allowed"] for r in result["rows"])
    assert not any(k in result for k in ("plan_id", "ref", "account"))
    comparison = scanner.state()["changes"]
    assert comparison["month"] == "2026-12"
    assert comparison["groups"]["all6x"] == {"kept": [], "entered": NAMES[:-6:-1], "left": PICKS}
    assert not ref.update(scanner.selection(), now[0], {"clear": True})["saved"]
    now[0] = datetime(2027, 2, 1, 8, tzinfo=NY)
    scanner.tick()
    assert not (ref.folder / "2027-02.json").exists()
    assert scanner.state()["changes"]["groups"]["all6x"]["kept"] == NAMES[:-6:-1]


def test_reference_refuses_old_month_extra_fields_and_corrupt_config(env):
    ref = MonthlyReference(env.scanner.root)
    selection = env.scanner.selection()
    args = {"budget": "7000", "selection": selection["id"], "rule": "all6x"}
    for data in (
        dict(args, include=["HIDDEN"]),
        dict(args, selection="stale"),
        dict(args, rule="bad"),
    ):
        with pytest.raises(AccountError):
            ref.update(selection, NOW, data)
    atomic_json(ref.config, {"rule": "bad", "budget": "0"})
    with pytest.raises(AccountError):
        ref.update(selection, NOW)
    assert ref.update(selection, NOW, args)["saved"]
    assert not env.hk.writes


def test_do_not_publish_historical_or_future_rank_as_current(tmp_path):
    now = [NOW]
    src = Quotes()
    series = MonthlyScanner(CAL, tmp_path, src, lambda: now[0])
    series.tick()
    now[0] -= timedelta(seconds=2)
    with pytest.raises(DataIssue):
        series.selection()
    cache = tmp_path / "2026-12.json"
    saved = read_json(cache)
    saved["historical"] = True
    atomic_json(cache, saved)
    now[0] = NOW
    reboot = MonthlyScanner(CAL, tmp_path, src, lambda: now[0])
    reboot.tick()
    assert len(src.requested) == 200 and "historical" not in read_json(cache)


class FakeHK:
    def __init__(self):
        self.raw = {
            "userId": "1234",
            "moneyType": 1,
            "totalCashBalance": "7000.00",
            "assetSingleInfoRespVOS": [
                {"multiAssetBusinessType": 21, "fundAccountStatus": 1, "holdInfos": []}
            ],
        }
        self.orders = []
        self.writes = []
        self.connect = Mock()
        self.encrypt = Mock(return_value="synthetic")
        self.profile = Mock(return_value=("local-test", "合成账户", {}))
        self.capacity = 100
        self.ambiguous = False
        self.detail = None

    def set_positions(self, **items):
        self.raw["assetSingleInfoRespVOS"][0]["holdInfos"] = [
            {
                "code": s,
                "exchangeType": 5,
                "moneyType": 1,
                "curHoldNum": q,
                "marketValue": str(float(q) * 100),
            }
            for s, q in items.items()
        ]

    def request(self, url, payload, request_id=None):
        if url == hk.ASSETS:
            return deepcopy(self.raw)
        if url == hk.QUANTITY:
            return {"cashEnableIntAmount": self.capacity, "saleEnableIntAmount": self.capacity}
        if url == hk.TODAY:
            return {"list": self.orders, "total": len(self.orders)}
        if url == hk.DETAIL:
            return self.detail
        if url == hk.PLACE:
            self.writes.append(payload)
            if self.ambiguous:
                raise AccountError("模拟网络断开")
            return {"entrustId": str(1233 + len(self.writes)), "status": 2, "statusName": "已受理"}
        raise AssertionError(url)


class Environment:
    def __init__(self, path):
        self.now = NOW
        self.scanner = MonthlyScanner(CAL, path / "monthly", Quotes(), lambda: self.now)
        self.scanner.tick()
        self.hk = FakeHK()
        self.monitor = LiveMonitor()
        self.monitor._scope = "local-test"
        self.db = path / "test.sqlite3"
        self.restart()
        self.refresh()

    def restart(self):
        self.trade = TradeDesk(self.db, self.hk, lambda: self.now.timestamp())
        self.desk = RotationDesk(
            self.scanner, self.monitor, CAL, lambda: self.now, self.trade.database
        )
        self.trade.rotation = self.desk

    def refresh(self):
        acc = hk.account_snapshot(self.hk.raw)
        acc["read_at"] = self.now.isoformat()
        names = set(PICKS) | {x["symbol"] for x in acc["positions"]}
        self.live = {
            "status": "running",
            "account": acc,
            "quotes": {
                s: {
                    "symbol": s,
                    "trading_status": 6,
                    "as_of": self.now.isoformat(),
                    "bid": "99.98",
                    "ask": "100",
                }
                for s in names
            },
        }
        self.monitor._state = self.live

    def inputs(self, included=(), **kw):
        amounts = holdings(self.live["account"])
        return dict(
            {
                "mode": "account",
                "selection": self.scanner.selection()["id"],
                "rule": "all6x",
                "budget": "7000",
                "ref": self.live["account"]["rotation_ref"],
                "book": {s: row["qty"] for s, row in amounts.items() if s in PICKS},
                "include": list(included),
                "quantities": {s: amounts[s]["qty"] for s in included},
            },
            **kw,
        )

    def preview_input(self, included=(), symbol=PICKS[0]):
        p = self.desk.plan(self.inputs(included))
        data = {"plan_id": p["plan_id"], "symbol": symbol}
        d = self.desk.draft(data)
        return {k: d[k] for k in ("qty", "price", "side", "symbol")} | {
            "action": "place",
            "rotation": data,
        }

    def preview(self, **kw):
        return self.trade.handle("preview", self.preview_input(**kw))

    def confirm(self, item):
        return self.trade.handle("confirm", {"token": item["token"], "password": "test-only"})

    def fill(self, item, count=None):
        receipt = self.confirm(item)
        qty, sym = item["qty"], item["symbol"]
        count = qty if count is None else count
        sell = item["side"] == "sell"
        self.hk.detail = {
            "exchangeType": 5,
            "stockCode": sym,
            "entrustType": int(sell),
            "status": 0 if count == qty else 7 if count else 6,
            "entrustAmount": qty,
            "businessAmount": count,
            "businessAveragePrice": item["price"] if count else "0",
            "entrustId": receipt["broker_id"],
            "statusName": "合成回报",
        }
        self.trade.handle("reconcile", {"serial": receipt["serial"]})
        owned = {s: d["qty"] for s, d in holdings(self.live["account"]).items()}
        change = -count if sell else count
        owned[sym] = owned.get(sym, 0) + change
        self.hk.set_positions(**{s: n for s, n in owned.items() if n > 0})
        cash = (
            Decimal(self.hk.raw["totalCashBalance"])
            - Decimal(item["price"]) * change
            - int(count > 0)
        )
        self.hk.raw["totalCashBalance"] = str(cash)
        self.now += timedelta(seconds=3)
        self.refresh()


@pytest.fixture
def env(tmp_path):
    return Environment(tmp_path)


@pytest.mark.parametrize(
    "bad", ["0", "-100", "1e6", "1.222", "1,000", "nan", "inf", True, None, "999999999999"]
)
def test_invalid_budget(bad):
    with pytest.raises(AccountError):
        budget_amount(bad)


def test_budget_trial_does_not_contact_account_or_issue_ticket(env):
    body = env.inputs(mode="research")
    env.monitor.state = Mock(side_effect=RuntimeError())
    trial = env.desk.plan(body)
    assert not trial["live"] and "plan_id" not in trial
    assert all(r["reason"] == "等权建仓" for r in trial["rows"])
    assert [r["target"] for r in trial["rows"]] == [14, 14, 14, 14, 13]
    assert trial["remaining"] == "95.00" and trial["fees"] == "5.00"
    assert not any(r["allowed"] for r in trial["rows"])
    assert env.hk.connect.call_count == 0
    with pytest.raises(AccountError):
        env.desk.draft({"symbol": "XAA"})
    with pytest.raises(AccountError):
        env.desk.plan(dict(body, include=["OLD"]))
    with pytest.raises(AccountError):
        env.desk.plan(dict(body, selection="expired"))


def test_rounded_reference_prices_are_consistent_with_shown_budget(env):
    from rotation_plan import reference_prices

    prices = reference_prices(
        {"picks": [{"symbol": "AAA", "close": 100.000001}, {"symbol": "BBB", "close": 0.35209}]}
    )
    assert prices["AAA"][0] == Decimal("100.00")
    assert prices["BBB"][0] == Decimal("0.3521")


def test_unselected_target_cannot_be_bought_after_it_disappears(env):
    env.hk.set_positions(XAA=4)
    env.refresh()
    before = env.inputs(book={"XAA": 4})
    plan = env.desk.plan(before)
    assert "XAA" in plan["protected"]
    env.hk.set_positions()
    env.refresh()
    with pytest.raises(AccountError, match="保留"):
        env.desk.draft({"plan_id": plan["plan_id"], "symbol": "XAB"})
    with pytest.raises(AccountError, match="目标股持仓"):
        env.desk.plan(before)
    assert not env.hk.writes


def test_protected_overlap_and_sells_first(env):
    env.hk.set_positions(OLD="4", QQQ="100", XAA="9", XAB="18", FRAC="0.5")
    env.refresh()
    p = env.desk.plan(env.inputs(["OLD", "XAB"]))
    assert p["protected"] == ["FRAC", "QQQ", "XAA"]
    orders = {r["symbol"]: r for r in p["rows"]}
    assert "QQQ" not in orders and "FRAC" not in orders
    assert orders["XAA"]["side"] == "protected" and not orders["XAA"]["allowed"]
    assert orders["XAB"]["side"] == "sell" and orders["XAB"]["qty"] == 4
    assert orders["OLD"]["target"] == 0 and orders["OLD"]["allowed"]
    assert all(r["side"] == "sell" for r in p["rows"] if r["allowed"])
    assert not env.hk.writes
    for s in ("QQQ", "XAA", "XAC"):
        with pytest.raises(AccountError):
            env.desk.draft({"plan_id": p["plan_id"], "symbol": s})
    with pytest.raises(AccountError):
        env.desk.plan(env.inputs(["FRAC"]))
    d = env.preview(included=["OLD", "XAB"], symbol="OLD")
    assert not env.hk.writes
    env.confirm(d)
    assert len(env.hk.writes) == 1 and env.hk.writes[0]["stockCode"] == "OLD"
    assert env.hk.writes[0]["entrustType"] == 1 and env.hk.writes[0]["entrustAmount"] == 4


def test_cash_not_inferred_and_update_includes_only_delta(env):
    env.hk.set_positions(XAA="10")
    env.hk.raw["totalCashBalance"] = "2500"
    env.refresh()
    p = env.desk.plan(env.inputs(["XAA"]))
    assert p["unfunded"] and not any(r["allowed"] for r in p["rows"])
    env.hk.raw["totalCashBalance"] = "7000"
    env.refresh()
    d = env.preview(included=["XAA"])
    assert d["qty"] == 4 and d["rotation"]["held"] == 10
    env.confirm(d)
    assert env.hk.writes[0]["entrustAmount"] == 4
    with pytest.raises(AccountError):
        env.confirm(d)
    env.restart()
    with pytest.raises(AccountError, match="尚未核实"):
        env.preview(included=["XAA"])
    assert len(env.hk.writes) == 1


@pytest.mark.parametrize(
    "bad", ["fraction", "old", "foreign", "incomplete", "changed", "empty", "duplicate"]
)
def test_account_fail_closed(env, bad):
    env.hk.set_positions(OLD=4)
    env.refresh()
    fields = env.inputs(["OLD"])
    snap = env.live["account"]
    if bad == "fraction":
        snap["positions"][0]["quantity"] = "4.25"
    elif bad == "old":
        snap["read_at"] = (NOW - timedelta(seconds=91)).isoformat()
    elif bad == "foreign":
        snap["currency"] = "HKD"
    elif bad == "changed":
        snap["positions"][0]["quantity"] = "5"
    elif bad == "empty":
        snap["rotation_ref"] = None
    elif bad == "duplicate":
        snap["positions"] *= 2
    else:
        snap["incomplete"] = True
    with pytest.raises(AccountError):
        env.desk.plan(fields)
    assert not env.hk.writes


def test_after_hours_and_missing_quotes_never_enable_placement(env):
    env.now = NOW.replace(hour=19)
    env.hk.set_positions(OLD=2)
    env.refresh()
    plan = env.desk.plan(env.inputs(["OLD"]))
    assert (
        plan["status"] == "ok" and not plan["live"] and not any(r["allowed"] for r in plan["rows"])
    )
    env.now = NOW
    env.refresh()
    for kind in ("bid", "ask", "trading_status", "as_of"):
        row = env.live["quotes"]["XAC"]
        saved = row.pop(kind)
        assert env.desk.plan(env.inputs())["status"] == "waiting"
        row[kind] = saved
    env.live["quotes"]["XAA"]["trading_status"] = 1
    assert env.desk.plan(env.inputs())["status"] == "waiting"
    assert not env.desk.plan(env.inputs(reference_only=True))["live"]
    env.live["quotes"]["XAA"].update(
        trading_status=6, as_of=(NOW - timedelta(seconds=60)).isoformat()
    )
    assert env.desk.plan(env.inputs())["status"] == "waiting"
    assert not env.hk.writes


@pytest.mark.parametrize("mutation", ["price", "symbol", "side", "qty", "id", "mix"])
def test_draft_tampering_is_rejected(env, mutation):
    value = env.preview_input()
    if mutation == "id":
        value["rotation"]["plan_id"] = "not-a-plan"
    elif mutation == "mix":
        value["vcp"] = {}
    else:
        value[mutation] = {"price": "99", "symbol": "XYZ", "side": "sell", "qty": 3}[mutation]
    with pytest.raises(AccountError):
        env.trade.handle("preview", value)
    assert not env.hk.writes


@pytest.mark.parametrize(
    "condition",
    [
        "switch",
        "changed",
        "stale",
        "new_plan",
        "capacity",
        "pending",
        "cash",
        "quote",
        "month",
        "error",
    ],
)
def test_recheck_at_confirm_and_consume_token(env, condition):
    draft = env.preview()
    assert not env.hk.writes
    if condition == "switch":
        env.hk.raw["userId"] = "7777"
    if condition == "changed":
        env.hk.set_positions(XAB="3")
    if condition == "stale":
        env.now += timedelta(seconds=60)
    if condition == "month":
        env.now = NOW.replace(year=2027, month=1, day=4)
    if condition == "new_plan":
        env.desk.plan(env.inputs(rule="hot12"))
    if condition == "capacity":
        env.hk.capacity = 0
    if condition == "pending":
        env.hk.orders = [{"exchangeType": 5, "stockCode": "XAA", "entrustType": 0, "status": 2}]
    if condition == "cash":
        env.hk.raw["totalCashBalance"] = "4500"
    if condition == "quote":
        env.live["quotes"]["XAA"]["ask"] = "120"
    if condition == "error":
        env.live["account_error"] = "unavailable"
    with pytest.raises(AccountError):
        env.confirm(draft)
    with pytest.raises(AccountError):
        env.confirm(draft)
    assert not env.hk.writes


def test_ambiguous_write_blocked_until_reconciliation_and_fresh_position(env):
    env.hk.ambiguous = True
    r = env.confirm(env.preview())
    assert r["state"] == "unknown" and len(env.hk.writes) == 1
    env.restart()
    with pytest.raises(AccountError):
        env.preview()
    env.hk.detail = {
        "exchangeType": 5,
        "stockCode": "XAA",
        "entrustType": 0,
        "status": 0,
        "entrustAmount": 14,
        "businessAmount": 14,
        "businessAveragePrice": "100",
        "entrustId": "1234",
        "statusName": "全部成交",
    }
    env.trade.handle("reconcile", {"serial": r["serial"]})
    with pytest.raises(AccountError):
        env.preview()
    env.hk.set_positions(XAA=14)
    env.refresh()
    d = env.preview(included=["XAA"], symbol="XAB")
    assert d["side"] == "buy" and d["qty"] == 14 and len(env.hk.writes) == 1
    assert env.trade.handle("journal", {})["rows"][0]["rotation_rule"] == "all6x"


def test_live_budget_is_shared():
    monitor = LiveMonitor()
    monitor.watch("XAA")
    with patch("usmart_live.monotonic", return_value=100) as m:
        monitor.watch_rotation(["XAA", "XAB", "XAC"])
        assert monitor._reserve_quote()[1] == ("TQQQ", "QQQ", "XAA", "XAB", "XAC")
        assert monitor._reserve_quote() is None
        m.return_value = 281
        assert monitor._reserve_quote()[1] == ("TQQQ", "QQQ", "XAA")


def test_varied_cash_prices_and_ownership_only_use_allowed_positions(env):
    from random import Random

    from rotation_plan import allocate

    rng = Random(1235)
    rule = env.scanner.selection()["strategies"][0]
    for _ in range(1000):
        names = PICKS + ["OLD", "QQQ"]
        owned = {name: {"qty": rng.randrange(1, 40)} for name in names if rng.randrange(2)}
        include = [s for s in owned if rng.randrange(2)]
        prices = {}
        for name in names:
            ask = Decimal(rng.randrange(150, 140000)) / 100
            prices[name] = (ask - Decimal("0.03"), ask, None)
        budget = Decimal(rng.randrange(10_000, 1_800_000)) / 100
        cash = Decimal(rng.randrange(10_000, 1_800_000)) / 100
        paid = Decimal(rng.randrange(0, 6))
        try:
            result = allocate(rule, budget, owned, include, prices, cash, paid)
        except AccountError as exc:
            assert "预算不足以支付" in str(exc)
            continue
        assert len({r["symbol"] for r in result["rows"]}) == len(result["rows"])
        projected = paid + Decimal(result["fees"])
        cash_after = cash - Decimal(result["fees"])
        for row in result["rows"]:
            s = row["symbol"]
            if s in owned and s not in include:
                assert row["side"] == "protected" and not row["allowed"] and row["qty"] == 0
                continue
            held = owned[s]["qty"] if s in include else 0
            assert row["held"] == held
            assert row["qty"] == abs(row["target"] - held)
            assert 0 <= row["target"] <= (int(budget / 5 / prices[s][1]) if s in PICKS else 0)
            projected += row["target"] * prices[s][1]
            if row["side"] == "sell":
                assert s in include and 0 < row["qty"] <= held
                cash_after += row["qty"] * prices[s][0]
            if row["side"] == "buy":
                assert s in PICKS
                cash_after -= row["qty"] * prices[s][1]
                assert not row["allowed"] or result["sell"] == "0.00"
        if result["orders"]:
            assert projected + budget * len((set(owned) - set(include)) & set(PICKS)) / 5 <= budget
        assert Decimal(result["cash_after"]) == cash_after
        if cash_after < 0:
            assert not any(row["allowed"] for row in result["rows"])


@pytest.mark.parametrize("reverse,check", [(False, True), (True, True), (False, False)])
def test_five_confirmations_keep_cash_scoped_and_never_double_charge(env, reverse, check):
    env.hk.set_positions(QQQ=16)
    env.refresh()
    sequence = list(reversed(PICKS)) if reverse else PICKS
    for i, symbol in enumerate(sequence):
        included = sequence[:i] if check else []
        plan = env.desk.plan(env.inputs(included))
        assert plan["previous_fees"] == f"{i}.00"
        assert plan["fees"] == f"{5 - i}.00"
        assert plan["reserved"] == f"{0 if check else 1400 * i}.00"
        assert plan["cash_after"] == "95.00"
        assert all(r["symbol"] != "QQQ" for r in plan["rows"])
        one = env.preview(included=included, symbol=symbol)
        assert one["qty"] == (13 if symbol == PICKS[-1] else 14)
        env.fill(one)
        env.restart()
    final = env.desk.plan(env.inputs(PICKS))
    assert final["orders"] == 0 and final["cash"] == "95.00" and final["remaining"] == "95.00"
    assert final["previous_fees"] == "5.00" and final["fees"] == "0.00"
    assert holdings(env.live["account"])["QQQ"]["qty"] == 16 and len(env.hk.writes) == 5


@pytest.mark.parametrize("done", [0, 6, 14])
def test_recheck_partial_cancellation_and_completed_fee(env, done):
    env.fill(env.preview(), done)
    env.restart()
    p = env.desk.plan(env.inputs(["XAA"] if done else []))
    assert p["previous_fees"] == ("1.00" if done else "0.00")
    assert next(r for r in p["rows"] if r["symbol"] == "XAA")["qty"] == 14 - done
    assert p["cash_after"] == ("94.00" if done == 6 else "95.00")
    assert len(env.hk.writes) == 1


def test_previously_unchecked_target_keeps_its_cash_slot(env):
    env.hk.set_positions(XAA=1)
    env.refresh()
    plan = env.desk.plan(env.inputs())
    assert plan["reserved"] == "1400.00" and plan["remaining"] == "96.00"
    assert plan["buy"] == "5500.00" and plan["fees"] == "4.00"
    assert not any(r["allowed"] for r in plan["rows"] if r["symbol"] == "XAA")


def test_other_target_and_account_scope_are_rechecked(env):
    approval = env.preview()
    env.live["quotes"]["XAD"]["ask"] = "200.00"
    with pytest.raises(AccountError, match="股数"):
        env.confirm(approval)
    env.refresh()
    env.monitor._scope = "other"
    assert "other" not in str(env.desk.account())
    with pytest.raises(AccountError, match="交易资料"):
        env.preview()
    assert not env.hk.writes


def test_first_sell_then_reconciled_buy_separates_prior_fees(env):
    env.hk.set_positions(OLD=20, QQQ=40)
    env.hk.raw["totalCashBalance"] = "5000"
    env.refresh()
    sold = env.preview(included=["OLD"], symbol="OLD")
    env.fill(sold)
    p = env.desk.plan(env.inputs())
    assert p["cash"] == "6998.60" and p["cash_after"] == "93.60"
    assert p["previous_fees"] == "1.00" and p["remaining"] == "94.00"
    assert "QQQ" in p["protected"] and len(env.hk.writes) == 1
    assert all(r["allowed"] for r in p["rows"])


def test_real_transport_routes_are_least_privilege():
    with patch.object(hk, "rsa_key") as key:
        key.return_value.encrypt.return_value = key.return_value.sign.return_value = b"sample"
        session = Mock()
        session.post.return_value.status_code = 200
        session.post.return_value.json.return_value = {"code": 0, "data": {"token": "example"}}
        req, _ = hk.open_trade_session(
            {
                "channel": "test",
                "login": "t@x",
                "region": "",
                "password": "example",
                "private": "",
                "public": "",
            },
            session,
        )
        req(hk.ASSETS, {"moneyType": 1})
        assert "X-Dt" not in session.post.call_args.kwargs["headers"]
        with pytest.raises(AccountError):
            req(hk.QUOTES, {})
        readonly = hk.open_read_session(
            {
                "channel": "test",
                "login": "t@x",
                "region": "",
                "password": "example",
                "private": "",
                "public": "",
            },
            session,
        )
        with pytest.raises(AccountError):
            readonly(hk.PLACE, {})


def test_http_rotation_is_same_origin_and_all_calls_are_read_only(env):
    with ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler) as http:
        http.trade_desk = env.trade
        http.account_monitor = env.monitor
        serve.attach_rotation(http, scanner=env.scanner, clock=lambda: env.now)
        worker = Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            base = f"http://127.0.0.1:{http.server_port}"
            headers = {"Origin": base, "X-Rotation-Action": "desk"}
            with requests.Session() as session:
                session.trust_env = False
                assert session.get(base + "/desk/version").json()["rotation"] == 1
                for path in ("/rotation/study", "/rotation/quality", "/rotation/study/report.html"):
                    assert session.get(base + path).status_code == 404
                assert session.post(base + "/rotation/quality-check", json={}, headers=headers).status_code == 404
                assert session.get(base + "/rotation/study/other.txt").status_code == 404
                assert (
                    session.get(base + "/rotation/state").json()["selection"]["month"] == "2026-12"
                )
                assert session.get(base + "/rotation/account").status_code == 404
                assert (
                    session.post(
                        base + "/rotation/plan", json=env.inputs(), headers={"Origin": base}
                    ).status_code
                    == 403
                )
                assert (
                    session.post(
                        base + "/rotation/plan",
                        json=env.inputs(),
                        headers={**headers, "Origin": "https://other.invalid"},
                    ).status_code
                    == 403
                )
                assert (
                    session.post(base + "/rotation/confirm", json={}, headers=headers).status_code
                    == 404
                )
                p = session.post(base + "/rotation/plan", json=env.inputs(), headers=headers).json()
                d = session.post(
                    base + "/rotation/draft",
                    json={"plan_id": p["plan_id"], "symbol": "XAA"},
                    headers=headers,
                ).json()
                assert d["qty"] == 14
                assert not env.hk.writes and env.hk.connect.call_count == 0
        finally:
            http.shutdown()
            worker.join()
