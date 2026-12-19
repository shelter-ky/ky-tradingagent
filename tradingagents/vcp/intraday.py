"""Five-minute regular-session VCP observations. Daily setup and volume share are backward-looking."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import lru_cache
from math import isfinite
from statistics import median

import pandas as pd
import requests

from tradingagents.dataflows.errors import VendorError
from tradingagents.dataflows.vendors.yahoo.sessions import NY_TZ, is_session, session_close
from tradingagents.vcp.screen import daystr, expected_days, frozen_setup, full_sessions, load_ohlcv, valid_bars
from tradingagents.vcp.spy import spy_holdings
from tradingagents.vcp.universe import nasdaq_tech

STEP = pd.Timedelta(minutes=5)
SETTLE = pd.Timedelta(seconds=20)
MIN_HISTORY = 10
MIN_PACE_BARS = 6
LIVE_RULE = "vcp-intraday-5m-v2"


@lru_cache(maxsize=96)
def bounds(date):
    day = pd.Timestamp(date)
    return (day.tz_localize(NY_TZ) + pd.Timedelta(hours=9, minutes=30), session_close(day))


def trading_day(date, direction, include=False):
    day = pd.Timestamp(date).normalize()
    if not include:
        day += timedelta(days=direction)
    while not is_session(day):
        day += timedelta(days=direction)
    return day


def read_candidate(symbol, pools, prior):
    try:
        raw = load_ohlcv(
            symbol, daystr(prior), fill_gaps=False, start_date=daystr(expected_days(prior)[0])
        )
        bars = valid_bars(raw, prior)
        setup = frozen_setup(bars)
        if not setup["ready"]:
            return symbol, None, None
        return (
            symbol,
            {
                "symbol": symbol,
                "pools": pools,
                "pivot": setup["pivot"],
                "support": setup["support"],
                "avg20": setup["avg20"],
                "prior_close": setup["prior_close"],
                "daily": {daystr(d): float(v) for d, v in bars.Volume.loc[full_sessions(bars.index)].tail(20).items()},
            },
            None,
        )
    except (VendorError, ValueError, OSError, KeyError) as exc:
        return symbol, None, str(exc)


def prepare(day, progress=lambda n, total: None):
    prior = trading_day(day, -1)
    members, pools, issues = {}, {}, {}
    for label, fetch in (("纳斯达克科技", nasdaq_tech), ("SPY", lambda: spy_holdings(day))):
        try:
            universe = fetch()
        except (
            ValueError,
            OSError,
            KeyError,
            IndexError,
            StopIteration,
            requests.RequestException,
        ) as exc:
            issues[label] = str(exc)
            continue
        pools[label] = {
            "members": len(universe["members"]),
            "as_of": universe.get("holdings_as_of") or universe["retrieved"],
        }
        for symbol in universe["members"]:
            members.setdefault(symbol, []).append(label)

    def one(symbol):
        return read_candidate(symbol, members[symbol], prior)

    candidates, missing = [], {}
    progress(0, len(members))
    with ThreadPoolExecutor(max_workers=5) as workers:
        for index, (symbol, candidate, error) in enumerate(workers.map(one, sorted(members)), 1):
            if candidate:
                candidates.append(candidate)
            if error:
                missing[symbol] = error
            if index % 25 == 0 or index == len(members):
                progress(index, len(members))
    return {
        "rule": LIVE_RULE,
        "day": daystr(day),
        "base": daystr(prior),
        "universe": pools,
        "count": len(members),
        "missing": missing,
        "missing_pools": {s: members[s] for s in missing},
        "pool_errors": issues,
        "candidates": candidates,
    }


def retry_missing_daily(plan):
    """One targeted recovery pass over the unresolved members of a frozen session pool."""
    memberships = plan["missing_pools"]
    prior = pd.Timestamp(plan["base"])
    missing = dict(plan["missing"])
    candidates = {c["symbol"]:c for c in plan["candidates"]}

    def one(symbol):
        return read_candidate(symbol, memberships[symbol], prior)

    with ThreadPoolExecutor(max_workers=5) as pool:
        for symbol, candidate, error in pool.map(one, sorted(missing)):
            if error:
                missing[symbol] = error
                continue
            del missing[symbol]
            if candidate:
                candidates[symbol] = candidate
    return {**plan, "missing":missing, "missing_pools":{s:memberships[s] for s in missing},
            "candidates":[candidates[s] for s in sorted(candidates)]}


def fetch_minutes(symbol):
    r = requests.get(
        "https://query1.finance.yahoo.com/v8/finance/chart/" + symbol,
        params={
            "interval": "5m",
            "range": "1mo",
            "includePrePost": "false",
            "events": "div,splits",
        },
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=(5, 10),
    )
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    meta = res["meta"]
    if (
        meta.get("symbol"),
        meta.get("currency"),
        meta.get("instrumentType"),
        meta.get("exchangeTimezoneName"),
        meta.get("dataGranularity"),
    ) != (symbol, "USD", "EQUITY", NY_TZ, "5m"):
        raise ValueError("行情标的、币种、市场或周期无法核验")
    dates = pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(NY_TZ)
    bars = pd.DataFrame(res["indicators"]["quote"][0], index=dates)[["close", "volume"]]
    events = {
        pd.Timestamp(item["date"], unit="s", tz="UTC").tz_convert(NY_TZ).date().isoformat()
        for group in res.get("events", {}).values()
        for item in group.values()
    }
    return bars, events


def prefix_volume(frame, start, n):
    index = pd.date_range(start, periods=n, freq=STEP)
    if not frame.index.is_unique:
        raise ValueError("分钟时间戳重复")
    volume = frame.volume.reindex(index).to_numpy(dtype=float)
    if not all(isfinite(x) and x >= 0 for x in volume):
        raise ValueError("开盘至评估时刻有缺失或异常的5分钟成交量")
    return float(sum(volume))


def observe(candidate, frame, events, now):
    local = pd.Timestamp(now).tz_convert(NY_TZ)
    date = daystr(local)
    start, end = bounds(date)
    if not is_session(pd.Timestamp(date)) or not start <= local < end:
        raise ValueError("常规盘以外")
    if date in events:
        raise ValueError("评估日有公司行动，待复核历史枢轴价格口径")
    # Ignore incomplete intervals, an optional closing-print row, and any extended data.
    n = int((local - SETTLE - start) // STEP)
    if n < 1:
        raise ValueError("等待第一根完整5分钟线")
    last = start + (n - 1) * STEP
    if last not in frame.index:
        raise ValueError("最新完整5分钟线尚未到达或行情已延迟")
    cumulative = prefix_volume(frame, start, n)
    price = float(frame.loc[last, "close"])
    if not isfinite(price) or price <= 0:
        raise ValueError("最新完整5分钟收盘价无效")
    shares = []
    if n >= MIN_PACE_BARS:
        for hist, daily in candidate["daily"].items():
            if hist >= date or daily <= 0:
                continue
            hs, he = bounds(hist)
            if he - hs != end - start:
                continue
            try:
                fraction = prefix_volume(frame, hs, n) / daily
            except ValueError:
                continue
            if 0 < fraction <= 1:
                shares.append(fraction)
    actual = cumulative / candidate["avg20"]
    expected = actual / median(shares) if len(shares) >= MIN_HISTORY else None
    gap = price / candidate["pivot"] - 1
    above = price > candidate["pivot"]
    nearing = price >= candidate["pivot"] * 0.95
    if end.hour != 16:
        status = "半日市 · 只观察"
    elif price < candidate["support"]:
        status = "跌破支撑"
    elif above and actual > 1:
        status = "盘中越轴且累计量达标"
    elif above and expected is not None and expected > 1:
        status = "已越轴 · 预计放量"
    elif above:
        status = "已越轴 · 量待确认"
    elif nearing and (actual > 1 or (expected is not None and expected > 1)):
        status = "接近枢轴 · 放量观察"
    elif nearing:
        status = "接近枢轴"
    else:
        status = "观察中"
    return {
        "symbol": candidate["symbol"],
        "pools": candidate["pools"],
        "state": status,
        "price": price,
        "pivot": candidate["pivot"],
        "gap": gap,
        "volume": cumulative,
        "avg20": candidate["avg20"],
        "actual": actual,
        "estimate": expected,
        "references": len(shares),
        "bar_end": (last + STEP).isoformat(),
    }


def scan_minutes(plan, at, fetch=fetch_minutes):
    def one(candidate):
        try:
            frame, events = fetch(candidate["symbol"])
            return observe(candidate, frame, events, at)
        except (ValueError, KeyError, IndexError, TypeError, OverflowError, OSError) as exc:
            return {
                "symbol": candidate["symbol"],
                "pools": candidate["pools"],
                "pivot": candidate["pivot"],
                "state": "行情待补",
                "reason": str(exc),
            }

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, plan["candidates"]))
