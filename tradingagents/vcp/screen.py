"""A deterministic end-of-day screen. Every setup is frozen before the signal bar."""

from functools import lru_cache

import numpy as np
import pandas as pd

from tradingagents.dataflows.vendors.yahoo.ohlcv import load_ohlcv
from tradingagents.dataflows.vendors.yahoo.sessions import (
    EXTRA_CLOSURES,
    NY_TZ,
    PUBLICATION_BUFFER,
    USEquityHolidays,
    latest_completed_session,
    session_close,
)

from tradingagents.vcp import rules

FIELDS = ["Open", "High", "Low", "Close", "Volume"]

HISTORY = 240
RULE_VERSION = rules.RULE_VERSION


def daystr(value):
    return pd.Timestamp(value).strftime("%Y-%m-%d")


@lru_cache(maxsize=32)
def expected_days(end):
    start = end - pd.Timedelta(days=400)
    holidays = USEquityHolidays().holidays(start, end).union(pd.DatetimeIndex(list(EXTRA_CLOSURES)))
    return pd.bdate_range(start, end).difference(holidays)[-HISTORY:]


def cutoff(requested=None, now=None):
    clock = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    if clock.tzinfo is None:
        raise ValueError("核验时刻必须带时区")
    today = clock.tz_convert(NY_TZ).tz_localize(None).normalize()
    requested = pd.Timestamp(requested) if requested is not None else today
    if requested > today:
        raise ValueError("研究日期晚于纽约当前日期")
    return latest_completed_session(requested, clock)


def valid_bars(raw, end):
    meta = raw.attrs.get("market_data", {})
    stamp = pd.to_datetime(meta.get("fetched_at"), utc=True, errors="coerce")
    if pd.isna(stamp) or stamp < session_close(end) + PUBLICATION_BUFFER:
        raise ValueError("缺少收盘发布缓冲期之后的采集证据")
    if meta.get("provisional") and meta.get("latest_row") == daystr(end):
        raise ValueError("行情源标记评估日日线为暂定")
    if not {"Date", *FIELDS}.issubset(raw.columns):
        raise ValueError("缺少日期或 OHLCV 字段")
    bars = raw.loc[:, ["Date", *FIELDS]].copy()
    # load_ohlcv emits local, timezone-naive session dates.
    dates = pd.to_datetime(bars.pop("Date"), errors="raise")
    bars.index = pd.DatetimeIndex(dates).normalize()
    days = expected_days(end)
    bars = bars.loc[(bars.index >= days[0]) & (bars.index <= end)]
    if bars.index.has_duplicates or len(bars.index.difference(days)):
        raise ValueError("评估窗口内有重复日期或非交易日")
    missing = days.difference(bars.index)
    if len(missing):
        raise ValueError(f"缺 {len(missing)} 个完整交易日，首个 {daystr(missing[0])}")
    bars = bars.reindex(days).apply(pd.to_numeric, errors="coerce")
    invalid = ~np.isfinite(bars) | (bars <= 0)
    if invalid.any().any():
        row, col = np.argwhere(invalid.to_numpy())[0]
        raise ValueError(f"{daystr(bars.index[row])} 的 {FIELDS[col]} 缺失、非有限或不大于零")
    inconsistent = (bars.High < bars[["Open", "Close", "Low"]].max(axis=1)) | (
        bars.Low > bars[["Open", "Close"]].min(axis=1)
    )
    if inconsistent.any():
        raise ValueError(f"{daystr(bars.index[inconsistent][0])} 开收盘价与最高、最低价矛盾")
    return bars


@lru_cache(maxsize=1200)
def is_full(date):
    return session_close(date).hour == 16


def full_sessions(index):
    return pd.Series([is_full(day) for day in index], index=index)


def frozen_setup(prior):
    return rules.frozen_setup(prior, full_sessions(prior.index))


def score(bars):
    signal = bars.iloc[-1]
    setup = rules.assess(bars, full_sessions(bars.index))
    close = float(signal.Close)
    pivot, support, dry = setup["pivot"], setup["support"], setup["dry_ratio"]
    trend = setup["trend"]
    support_ok = bool(setup["support_ok"] and close >= support)
    volume_ratio = float(signal.Volume / setup["avg20"])
    pct_to_pivot = close / pivot - 1 if pivot is not None else None
    crossed = bool(pivot is not None and setup["prior_close"] <= pivot < close)
    in_zone = bool(pivot is not None and 0.95 * pivot <= close <= pivot)
    checks = [
        ("均线趋势", 25, 25 if trend else 0, "前收 > MA50 > MA200，且两条均线均高于五个交易日前"),
        (
            "波动收缩",
            30,
            30 if setup["contracts"] else 0,
            "最近60日至少两段已确认回调，深度逐轮变浅",
        ),
        (
            "成交量萎缩",
            15,
            15 if dry is not None and dry <= 0.75 else 0,
            "末段回调均量 ≤ 该段开始前20个完整交易日均量的75%",
        ),
        (
            "支撑位",
            10,
            10 if support_ok else 0,
            "末段低点高于上一段低点，之后至评估日的收盘均守住该位",
        ),
        (
            "突破枢轴",
            10,
            10 if in_zone or crossed else 0,
            "收盘在枢轴下方5%以内或当日由下向上收盘突破",
        ),
        (
            "突破量能",
            10,
            10 if is_full(bars.index[-1]) and volume_ratio > 1 else 0,
            "全天成交量严格高于此前20个全天均量，达到1.5倍另标强放量",
        ),
    ]
    if setup["entry_kind"] == "突破":
        state = "放量突破"
    elif setup["entry_kind"] or setup["state"] in ("半日市 · 只观察", "已突破，观察回踩支撑"):
        state = setup["state"]
    elif setup["ready"] and crossed:
        state = "突破量不足"
    else:
        state = "接近枢轴" if setup["ready"] and in_zone else "条件未齐"
    return {
        "status": "ok",
        "decision": setup["state"],
        "score": sum(c[2] for c in checks),
        "checks": [{"name": n, "maximum": m, "points": p, "rule": r} for n, m, p, r in checks],
        "as_of": daystr(bars.index[-1]),
        **{
            k: v
            for k, v in setup.items()
            if k not in ("trend", "depth_passes", "support_ok", "ready")
        },
        "state": state,
        "close": close,
        "gap": pct_to_pivot,
        "volume": float(signal.Volume),
        "volume_ratio": volume_ratio,
        "crossed": crossed,
    }


def read_stock(symbol, end, loader=load_ohlcv):
    raw = loader(symbol, daystr(end), fill_gaps=False, start_date=daystr(expected_days(end)[0]))
    bars = valid_bars(raw, end)
    result = score(bars)
    result.update(
        symbol=symbol,
        source=raw.attrs["market_data"],
        first_bar=daystr(bars.index[0]),
        sessions=len(bars),
    )
    return result, bars
