"""Aligned regular-session inputs for the forward sell comparison."""
from types import SimpleNamespace
import numpy as np
import pandas as pd
from tradingagents.dataflows.vendors.yahoo.sessions import is_session, session_close
from tradingagents.dataflows.intraday import snapshot_from_bars
from tradingagents.intraday_analysis import technical_action

NY = "America/New_York"
SYMBOLS = ("TQQQ", "QQQ")
COLS = ["Open", "High", "Low", "Close", "Volume"]

def features(frame):
    """Exactly the installed factor math, reset at each NY session open."""
    out = frame.copy()
    typical = (frame.High + frame.Low + frame.Close) / 3
    out["vwap"] = (typical * frame.Volume).cumsum() / frame.Volume.cumsum()
    out["ema9"] = frame.Close.ewm(span=9, adjust=False).mean()
    out["ema20"] = frame.Close.ewm(span=20, adjust=False).mean()
    out["momentum5_pct"] = (frame.Close / frame.Close.shift(5) - 1) * 100
    out["price"] = frame.Close
    labels = {"WAIT": 0, "WATCH_LONG": 1, "WATCH_RISK": -1}
    out["own_signal"] = [labels[technical_action(SimpleNamespace(**r))]
                         for r in out[["price", "vwap", "ema9", "ema20", "momentum5_pct"]].to_dict("records")]
    out.iloc[:20, out.columns.get_loc("own_signal")] = 0
    return out

def session_index(day):
    start = (day.tz_localize(NY) + pd.Timedelta(hours=9, minutes=30)).tz_convert("UTC")
    return pd.date_range(start, session_close(day).tz_convert("UTC"), freq="min", inclusive="left")


def valid_rows(frame):
    prices = frame[COLS[:4]]
    return (np.isfinite(frame[COLS]).all(axis=1) & prices.gt(0).all(axis=1)
            & frame.Volume.ge(0) & frame.High.ge(prices.max(axis=1))
            & frame.Low.le(prices.min(axis=1)))


def compute_session(raw, index, audit=False):
    aligned = [f.reindex(index) for f in raw]
    valid = [valid_rows(f) for f in aligned]
    jointly_valid = (valid[0] & valid[1]).to_numpy()
    gaps = np.flatnonzero(~jointly_valid)
    prefix = int(gaps[0]) if len(gaps) else len(index)
    t = aligned[0].where(valid[0])
    t = t.assign(eligible=False, risk=False, start=False)
    feature_frames = [features(f.iloc[:prefix]) for f in aligned] if prefix else []
    if prefix > 20:
        a, b = feature_frames
        eligible = ((np.arange(prefix) >= 20) & a.Volume.cumsum().gt(0) & b.Volume.cumsum().gt(0))
        risk = eligible & a.own_signal.eq(-1) & b.own_signal.eq(-1)
        t.loc[a.index, "eligible"] = eligible
        t.loc[a.index, "risk"] = risk
        t["start"] = t.risk & ~t.risk.shift(fill_value=False)
        if audit:
            for j, f in enumerate(aligned):
                for i in sorted({20, min(119, prefix-1), min(prefix-1, len(index)-2)}):
                    snap = snapshot_from_bars(SYMBOLS[j], f.iloc[:i+1], index[i] + pd.Timedelta(minutes=1))
                    replay = feature_frames[j].iloc[i]
                    assert (technical_action(snap) == "WATCH_RISK") == (replay.own_signal == -1)
                    assert np.allclose([snap.vwap, snap.ema9, snap.ema20, snap.momentum5_pct],
                                       [replay.vwap, replay.ema9, replay.ema20, replay.momentum5_pct], atol=1e-9)
    return t, prefix, [int(x.sum()) for x in valid]
