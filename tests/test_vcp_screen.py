"""Synthetic prices and directory fixtures only. No calls to Yahoo or Nasdaq."""

import json
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from tradingagents.vcp.scan import write_json
from tradingagents.vcp.screen import (
    cutoff,
    daystr,
    expected_days,
    read_stock,
    score,
    valid_bars,
)
from tradingagents.vcp.universe import filter_companies

END = pd.Timestamp("2026-11-25")


def fixture():
    days = expected_days(END)
    pattern = np.interp(
        np.arange(61),
        [0, 8, 16, 24, 31, 40, 46, 57, 59, 60],
        [90, 100, 86, 99, 91, 98, 95, 99, 99.4, 102],
    )
    price = np.r_[np.linspace(22, 89, len(days) - 61), pattern]
    data = pd.DataFrame(
        {
            "Date": days,
            "Open": price,
            "High": price + 0.1,
            "Low": price - 0.1,
            "Close": price,
            "Volume": np.ones(len(days)) * 100,
        }
    )
    data.loc[data.index[-20:-14], "Volume"] = 40.0
    data.loc[data.index[-14:-1], "Volume"] = 50.0  # earlier approach to the pivot is unconfirmed
    data.loc[data.index[-1], "Volume"] = 210.0
    data.attrs["market_data"] = {"source": "synthetic", "fetched_at": "2026-11-27T19:00Z"}
    return data


def test_cutoff_early_close_holiday_and_normal_close():
    assert daystr(cutoff("2026-11-27", "2026-11-27T18:29:59Z")) == "2026-11-25"
    assert cutoff("2026-11-27", "2026-11-27T18:30Z") == pd.Timestamp("2026-11-27")
    assert daystr(cutoff("2026-11-26", "2026-12-01T10:00Z")) == "2026-11-25"
    assert daystr(cutoff("2026-11-30", "2026-11-30T20:59Z")) == "2026-11-27"
    with pytest.raises(ValueError, match="晚于"):
        cutoff("2026-12-01", "2026-11-30T20:59Z")


def test_breakout_and_score_are_explainable():
    raw = fixture()
    r = score(valid_bars(raw, END))
    assert r["state"] == "放量突破" and r["score"] == 100
    assert r["legs"][0]["depth"] > r["legs"][1]["depth"] > r["legs"][2]["depth"]
    assert r["support"] == pytest.approx(94.9)
    assert r["pivot"] == pytest.approx(99.5)
    assert r["volume_ratio"] == pytest.approx(210 / raw.Volume.iloc[-21:-1].mean())
    assert sum(c["points"] for c in r["checks"]) == r["score"]
    assert r["dry_reference"] == raw.set_index("Date").loc[slice(*r["ref_range"]), "Volume"].mean()


@pytest.mark.parametrize(
    "mutation",
    ["missing_day", "missing_cell", "duplicate", "zero_volume", "bad_high", "infinite", "stale"],
)
def test_invalid_input_never_yields_score(mutation):
    raw = fixture()
    if mutation == "missing_day":
        raw = raw.drop(index=raw.index[-14])
    if mutation == "missing_cell":
        raw.loc[raw.index[-12], "Open"] = np.nan
    if mutation == "duplicate":
        raw = pd.concat([raw, raw.iloc[[-1]]])
    if mutation == "zero_volume":
        raw.loc[2, "Volume"] = 0
    if mutation == "bad_high":
        raw.loc[5, "High"] = 1
    if mutation == "infinite":
        raw.loc[17, "Close"] = np.inf
    if mutation == "stale":
        raw = raw.iloc[:-1]
    with pytest.raises(ValueError):
        valid_bars(raw, END)


def test_partial_cache_and_provisional_target_blocked():
    raw = fixture()
    raw.attrs["market_data"]["fetched_at"] = "2026-11-25T21:29:59Z"
    with pytest.raises(ValueError, match="缓冲"):
        valid_bars(raw, END)
    raw.attrs["market_data"].update(
        fetched_at="2026-11-27T20:00Z", provisional=True, latest_row=daystr(END)
    )
    with pytest.raises(ValueError, match="暂定"):
        valid_bars(raw, END)


def test_historical_loader_call_and_future_invariance():
    raw = fixture()
    future = raw.iloc[[-1]].assign(Date=pd.Timestamp("2026-11-30"), High=100000, Volume=10**9)
    extended = pd.concat([raw, future], ignore_index=True)
    extended.attrs = raw.attrs.copy()
    loader = Mock(return_value=extended)
    study, _ = read_stock("AAPL", END, loader)
    loader.assert_called_once_with(
        "AAPL", "2026-11-25", fill_gaps=False, start_date=daystr(expected_days(END)[0])
    )
    assert study["score"] == 100 and study["pivot"] == score(valid_bars(raw, END))["pivot"]


def test_prior_volume_boundary_and_reference_dates():
    raw = fixture()
    bars = valid_bars(raw, END)
    r = score(bars)
    assert r["avg20_range"] == [daystr(bars.index[-21]), daystr(bars.index[-2])]
    bars.iloc[-1, bars.columns.get_loc("Volume")] = 1.2 * r["avg20"]
    assert score(bars)["state"] == "放量突破"
    assert not score(bars)["strong_volume"]
    bars.iloc[-1, bars.columns.get_loc("Volume")] = r["avg20"]
    s = score(bars)
    assert s["state"] == "突破量不足" and s["score"] == 90 and s["avg20"] == r["avg20"]


def test_a_high_without_a_closing_cross_does_not_break_out():
    bars = valid_bars(fixture(), END)
    bars.loc[bars.index[-1], "Close"] = 99.5
    assert score(bars)["state"] == "接近枢轴"
    assert not score(bars)["crossed"]


def test_non_contracting_or_flat_pattern_cannot_qualify():
    bars = valid_bars(fixture(), END)
    bars.loc[bars.index[-15], "Low"] = 81
    assert score(bars)["state"] == "条件未齐"
    for col in ["Open", "High", "Low", "Close"]:
        bars[col] = 100.0
    r = score(bars)
    assert r["legs"] == [] and r["pivot"] is None and r["support"] is None
    assert r["state"] == "条件未齐"


def test_directory_cross_check_excludes_non_equity_and_wrong_exchange():
    names = {
        "AAPL": "Apple Common Stock",
        "AAA": "Ordinary Shares",
        "QQQ": "Example ETF",
        "DEMO": "test Common Stock",
        "WARR": "Corporate Warrants",
        "OTC": "Common Stock",
        "PREF": "Depositary Shares representing Preferred Stock",
    }
    rows = [{"symbol": t, "name": n, "sector": "Technology"} for t, n in names.items()]
    directory = {
        t: {
            "ETF": "Y" if t == "QQQ" else "N",
            "Test Issue": "Y" if t == "DEMO" else "N",
            "NextShares": "N",
            "Security Name": n,
        }
        for t, n in names.items()
        if t != "OTC"
    }
    accepted, excluded = filter_companies(rows, directory)
    assert set(accepted) == {"AAPL", "AAA"} and len(excluded) == 5


def test_results_are_strict_json(tmp_path):
    r = score(valid_bars(fixture(), END))
    path = tmp_path / "test.json"
    write_json(path, r)
    assert json.loads(path.read_text(encoding="utf-8"))["score"] == 100

def test_shared_decision_for_desk_scanner_and_premarket(monkeypatch):
    from pathlib import Path
    from tradingagents.vcp.screen import full_sessions, frozen_setup
    desk_dir = Path(__file__).resolve().parents[1] / "量化交易台"
    monkeypatch.syspath_prepend(str(desk_dir))
    import vcp_watch
    assert Path(vcp_watch.__file__).resolve().parent == desk_dir
    bars = valid_bars(fixture(), END)
    pre = frozen_setup(bars.iloc[:-1])
    bars.loc[END, "Volume"] = pre["avg20"] * 1.2
    desk = vcp_watch.evaluate(bars.rename(columns=str.lower), full_sessions(bars.index))
    batch = score(bars)
    assert desk["entry_kind"] == batch["entry_kind"] == "突破"
    assert desk["pivot"] == batch["pivot"] == pre["pivot"] == pytest.approx(99.5)
    assert batch["resistance"] == desk["resistance"]
    # Move fixture to a half day, then check that day never enters the subsequent baseline.
    half = pd.Timestamp("2026-11-27")
    bars.loc[half] = [102, 106, 101, 105, 1e9]
    assert score(bars)["state"] == "半日市 · 只观察"
    assert frozen_setup(bars)["avg20"] == pytest.approx(bars.iloc[:-1].Volume.tail(20).mean())

def test_only_two_contracting_legs_and_frozen_resistance():
    bars = valid_bars(fixture(), END)
    # Replace the first swing by a monotone path; preserve the later two complete legs.
    prices = np.linspace(86, 85.9, 17)
    for i, price in enumerate(prices):
        bars.loc[bars.index[-61+i], ["Open","High","Low","Close"]] = [price,price+.1,price-.1,price]
    r = score(bars)
    assert r["entry_kind"] == "突破" and len(r["legs"]) == 2

    from tradingagents.vcp.rules import prior_resistance
    highs = [98,99,110,99,100,97,99,106,97,99,150,180]
    dates = pd.bdate_range("2024-12-02",periods=len(highs))
    candles = pd.DataFrame({"High": highs, "Close":95},index=dates)
    target = prior_resistance(candles.iloc[:-1], 100, daystr(dates[-2]))
    assert target == {"price":106,"date":daystr(dates[7]),"crossed":False}
    candles.loc[dates[-2],"Close"] = 108
    assert prior_resistance(candles.iloc[:-1],100,daystr(dates[-2]))["crossed"]
