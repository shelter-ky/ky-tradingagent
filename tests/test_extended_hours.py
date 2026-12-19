"""Extended-session boundaries using generated minute data."""
import pandas as pd
import pytest

from tradingagents.dataflows.extended_hours import extended_quotes
from tradingagents.dataflows.intraday import IntradayDataError
from tradingagents.dataflows.vendors.yahoo.sessions import NY_TZ, market_clock
from tradingagents.intraday import IntradayEngine, render_report


def eastern(value):
    return pd.Timestamp(value, tz=NY_TZ)


@pytest.mark.parametrize("stamp,session,day", [
    ("2026-11-29 19:59", "CLOSED", "2026-11-30"), ("2026-11-29 20:00", "OVERNIGHT", "2026-11-30"),
    ("2026-11-30 00:01", "OVERNIGHT", "2026-11-30"), ("2026-11-30 03:49", "OVERNIGHT", "2026-11-30"),
    ("2026-11-30 03:50", "BREAK", "2026-11-30"), ("2026-11-30 04:00", "PREMARKET", "2026-11-30"),
    ("2026-11-30 09:30", "REGULAR", "2026-11-30"), ("2026-11-30 16:00", "POSTMARKET", "2026-11-30"),
    ("2026-11-30 20:00", "OVERNIGHT", "2026-12-01"), ("2026-11-25 20:00", "CLOSED", "2026-11-27"),
    ("2026-11-26 12:00", "CLOSED", "2026-11-27"), ("2026-11-27 13:00", "POSTMARKET", "2026-11-27"),
    ("2026-11-27 17:00", "CLOSED", "2026-11-30"), ("2026-11-28 22:00", "CLOSED", "2026-11-30"),
])
def test_session(stamp, session, day):
    hours = market_clock(eastern(stamp))
    assert (hours["session"], hours["trade_date"]) == (session, day)


@pytest.mark.parametrize("day,bj", [("2026-03-08", "08:00"), ("2026-11-01", "09:00")])
def test_sunday_after_clock_change(day, bj):
    hours = market_clock(eastern(day + " 20:00"))
    assert pd.Timestamp(hours["windows"][0]["start"]).tz_convert("Asia/Shanghai").strftime("%H:%M") == bj


def frame(stamp, prices):
    return pd.DataFrame({"Close": prices}, index=pd.date_range(eastern(stamp), periods=len(prices), freq="min"))


def test_extended_observation_excludes_unfinished_bar_and_cannot_trigger_model():
    now = eastern("2026-11-30 04:07:20")
    prices = frame("2026-11-30 04:00", [10, 10, 10, 10, 10, 11, 12, 900])
    engine = IntradayEngine("TQQQ", {}, clock=lambda: now, review=lambda _: pytest.fail("model called"),
                            extended_fetch=lambda s, _: prices if s == "TQQQ" else prices.iloc[:6])
    result = engine.step()
    assert (result["status"], result["action"], result["model_status"]) == ("OBSERVATION", "WAIT", "NOT_CALLED")
    assert [q["price"] for q in result["snapshots"]] == [11, 11]
    assert all(q["momentum5_pct"] == pytest.approx(10) for q in result["snapshots"])
    assert "盘前行情观察" in render_report(result, now)
    assert "已过期" in render_report(result, eastern("2026-11-30 04:09"))
    assert not result.get("analysis") and result["sizing"]["validated_allocation"] is None


def test_sparse_bars_do_not_fake_momentum_or_extend_deadline():
    now = eastern("2026-11-30 19:59:20")
    period = market_clock(now)["windows"][-1]
    quotes, expiry = extended_quotes({"QQQ": frame("2026-11-30 19:58", [50])}, period, now)
    assert "momentum5_pct" not in quotes[0]
    assert pd.Timestamp(expiry) == eastern("2026-11-30 20:00")


def test_previous_session_data_and_stale_bars_never_become_overnight_prices():
    now = eastern("2026-12-01 00:02")
    period = market_clock(now)["windows"][0]
    for stamp in ("2026-11-30 19:59", "2026-11-30 23:50"):
        with pytest.raises(IntradayDataError):
            extended_quotes({"QQQ": frame(stamp, [50])}, period, now)
    result = IntradayEngine("TQQQ", {}, clock=lambda: now).step()
    assert (result["session"], result["status"], result["snapshots"]) == ("OVERNIGHT", "UNAVAILABLE", [])
    assert "夜盘" in result["reason"]


def test_fetch_crossing_session_boundary_discards_old_quotes():
    times = iter(map(eastern, ["2026-11-30 09:29:58", "2026-11-30 09:30", "2026-11-30 09:30"]))
    engine = IntradayEngine("QQQ", {}, clock=lambda: next(times),
                            extended_fetch=lambda *_: frame("2026-11-30 09:28", [10]))
    result = engine.step()
    assert (result["session"], result["snapshots"], result["valid_until"]) == ("REGULAR", [], None)
