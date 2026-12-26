"""Four frozen monthly Nasdaq-100 rules. No account or trading functions here."""

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from itertools import pairwise
from statistics import median
from zoneinfo import ZoneInfo

import pandas as pd

NY = ZoneInfo("America/New_York")
RULE_VERSION = "ndx-monthly-1"


class DataIssue(ValueError):
    """A public, non-sensitive reason for not publishing a monthly selection."""


@dataclass(frozen=True)
class Rule:
    key: str
    label: str
    lookback: int
    skip: int
    hot: bool


RULES = (
    Rule("all6x", "全成分 · 半年跳近月", 126, 21, False),
    Rule("hot12x", "热门20 · 一年跳近月", 252, 21, True),
    Rule("hot12", "热门20 · 近一年", 252, 0, True),
    Rule("hot6", "热门20 · 近半年", 126, 0, True),
)
DEFAULT = RULES[0].key


def digest(obj):
    data = json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return sha256(data.encode()).hexdigest()


def daystr(d):
    return str(d.date())


@dataclass(frozen=True)
class Window:
    month: str
    first: str
    signal: str
    next_first: str
    days: tuple
    full: tuple

    def public(self):
        return {
            "month": self.month,
            "first": self.first,
            "signal": self.signal,
            "next_first": self.next_first,
            "liquidity_first": self.full[0],
            "liquidity_last": self.full[-1],
        }


@lru_cache(maxsize=48)
def window(calendar, month):
    if calendar is None:
        raise DataIssue("缺少美股交易日历，无法核对月初。")
    start = pd.Timestamp(month + "-01")
    end = start + pd.offsets.MonthBegin(1)
    before = start - pd.Timedelta(days=430)
    sessions = pd.bdate_range(before, end + pd.Timedelta(days=10))
    sessions = sessions.difference(calendar.USEquityHolidays().holidays(before, sessions[-1]))
    sessions = sessions.difference(pd.DatetimeIndex(list(calendar.EXTRA_CLOSURES)))
    dates = sessions[sessions < start][-253:]
    full = [d for d in dates[-40:] if calendar.session_close(d).hour == 16][-20:]
    if len(dates) != 253 or len(full) != 20:
        raise DataIssue("交易日历无法覆盖所需的 253 个交易日。")
    return Window(
        month,
        daystr(sessions[sessions >= start][0]),
        daystr(dates[-1]),
        daystr(sessions[sessions >= end][0]),
        tuple(map(daystr, dates)),
        tuple(map(daystr, full)),
    )


def current_window(calendar, now):
    if now.tzinfo is None:
        raise DataIssue("缺少带时区的系统时间。")
    return window(calendar, now.astimezone(NY).strftime("%Y-%m"))


def members(payload):
    rows = payload.get("aaData") if isinstance(payload, dict) else None
    if (
        not isinstance(rows, list)
        or not rows
        or any(
            str(payload.get(k)) != str(len(rows)) for k in ("iTotalRecords", "iTotalDisplayRecords")
        )
    ):
        raise DataIssue("纳斯达克成分名单不完整。")
    result = {}
    for row in rows:
        code = row.get("Symbol") if isinstance(row, dict) else None
        if not isinstance(code, str):
            raise DataIssue("成分证券代码缺失。")
        if "$" in code:  # Non-tradable distribution placeholders in historical NDX files.
            continue
        symbol = code.replace(".", "-")
        if not re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", symbol) or symbol in result:
            raise DataIssue("成分证券代码异常或重复。")
        result[symbol] = code
    if not 95 <= len(result) <= 110:
        raise DataIssue("纳指 100 成分数量异常，请核对来源。")
    return result


def valid_number(x):
    return type(x) in (float, int) and math.isfinite(x) and x > 0


@lru_cache(maxsize=8192)
def market_day(stamp):
    if type(stamp) is not int:
        raise DataIssue("日线时间格式不正确。")
    # Windows fromtimestamp rejects pre-1970 listings such as AEP.
    return (
        (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=stamp))
        .astimezone(NY)
        .date()
        .isoformat()
    )


@dataclass(frozen=True)
class Factors:
    symbol: str
    value: float | None
    scores: dict
    close: float
    listed: str | None


def factors(symbol, response, w):
    """Use exact trading-date offsets. Never fill a gap with a neighboring close."""
    try:
        chart = response["chart"]
        if chart.get("error") or len(chart["result"]) != 1:
            raise DataIssue("日线来源返回错误。")
        data = chart["result"][0]
        meta = data["meta"]
        if (
            meta["symbol"],
            meta["instrumentType"],
            meta["currency"],
            meta["exchangeTimezoneName"],
        ) != (symbol, "EQUITY", "USD", "America/New_York"):
            raise DataIssue("股票代码、币种、时区或资产类别不匹配。")
        stamps = data["timestamp"]
        quote = data["indicators"]["quote"][0]
        cols = [quote[k] for k in ("open", "high", "low", "close", "volume")]
        cols.append(data["indicators"]["adjclose"][0]["adjclose"])
        if not stamps or any(len(c) != len(stamps) for c in cols):
            raise DataIssue("日线字段长度不一致。")
        listed = market_day(meta["firstTradeDate"]) if meta.get("firstTradeDate") else None
        bars = {}
        first = w.days[0]
        for index, timestamp in enumerate(stamps):
            day = market_day(timestamp)
            if not first <= day <= w.signal:
                continue
            if day in bars:
                raise DataIssue("同一交易日存在多条日线。")
            bars[day] = tuple(c[index] for c in cols)
        if not bars or (listed and listed > min(bars)):
            raise DataIssue("上市日或历史范围不一致。")
        # Check the observations the frozen ranking actually uses. Other dates
        # never displace an endpoint or make a short window look complete.
        required = set(w.full) | {w.signal, w.days[-22], w.days[-127], w.days[0]}
        for day in sorted(required):
            if listed and day < listed:
                continue
            row = bars.get(day)
            if not row or not all(map(valid_number, row)):
                raise DataIssue(day + " 缺少有效日线。")
            o, high, low, close = row[:4]
            if low > min(o, close) or high < max(o, close):
                raise DataIssue(day + " 日线高低价不合法。")
        values = [bars[d][3] * bars[d][4] for d in w.full if d in bars]
        scores = {}
        for rule in RULES:
            base, end = w.days[-1 - rule.lookback], w.days[-1 - rule.skip]
            if base in bars and end in bars:
                score = bars[end][5] / bars[base][5] - 1
                if not math.isfinite(score):
                    raise DataIssue("动量收益无效。")
                scores[rule.key] = score
        return Factors(
            symbol, median(values) if len(values) == 20 else None, scores, bars[w.signal][3], listed
        )
    except (AttributeError, KeyError, IndexError, TypeError, OverflowError, OSError) as exc:
        raise DataIssue("缺少可验证的日线字段。") from exc


def rank(w, prior, opening, observations):
    pool = set(prior) & set(opening)
    if len(pool) < 85 or set(observations) != pool:
        raise DataIssue("月末与月初成分交集的行情尚未集齐。")
    eligible = [s for s in pool if observations[s].value is not None]
    liquid = sorted(eligible, key=lambda s: (-observations[s].value, prior[s]))
    if len(liquid) < 20:
        raise DataIssue("有效成交额排名不足 20 只。")
    places = {s: i for i, s in enumerate(liquid, 1)}
    sets = []
    for rule in RULES:
        # Select the top 20 before applying the momentum-history requirement.
        candidates = liquid[:20] if rule.hot else liquid
        have = [s for s in candidates if rule.key in observations[s].scores]
        order = sorted(have, key=lambda s: (-observations[s].scores[rule.key], prior[s]))
        if len(order) < 5:
            raise DataIssue("可计算动量的证券不足 5 只。")
        picks = [
            {
                "symbol": s,
                "rank": i,
                "momentum": observations[s].scores[rule.key],
                "turnover": observations[s].value,
                "liquidity_rank": places[s],
                "close": observations[s].close,
                "weight": 0.2,
            }
            for i, s in enumerate(order[:5], 1)
        ]
        sets.append(
            {
                "id": rule.key,
                "label": rule.label,
                "lookback": rule.lookback,
                "skip": rule.skip,
                "hot": rule.hot,
                "start": w.days[-1 - rule.lookback],
                "end": w.days[-1 - rule.skip],
                "candidates": len(candidates),
                "eligible": len(have),
                "short": sorted(set(candidates) - set(have)),
                "picks": picks,
            }
        )
    result = dict(
        **w.public(),
        version=RULE_VERSION,
        prior=len(prior),
        opening=len(opening),
        universe=len(pool),
        eligible=len(liquid),
        removed=sorted(set(prior) - pool),
        added=sorted(set(opening) - pool),
        short=sorted(pool - set(eligible)),
        strategies=sets,
    )
    result["id"] = digest(result)
    return result


def valid_rank(item, w):
    if not isinstance(item, dict) or item.get("version") != RULE_VERSION:
        return False
    if any(item.get(k) != v for k, v in w.public().items()):
        return False
    if item.get("id") != digest({k: v for k, v in item.items() if k != "id"}):
        return False
    sets = item.get("strategies")
    if not isinstance(sets, list) or len(sets) != len(RULES):
        return False
    for rule, group in zip(RULES, sets):
        if (
            group["id"] != rule.key
            or group["label"] != rule.label
            or group["lookback"] != rule.lookback
            or group["skip"] != rule.skip
            or group["hot"] is not rule.hot
            or group["start"] != w.days[-1 - rule.lookback]
            or group["end"] != w.days[-1 - rule.skip]
        ):
            return False
        picks = group["picks"]
        if len(picks) != 5 or len({p["symbol"] for p in picks}) != 5:
            return False
        if any(p["momentum"] < q["momentum"] for p, q in pairwise(picks)):
            return False
        if not all(
            p["rank"] == i
            and p["weight"] == 0.2
            and valid_number(p["close"])
            and valid_number(p["turnover"])
            and type(p["momentum"]) in (float, int)
            and math.isfinite(p["momentum"])
            and p["momentum"] > -1
            and type(p["liquidity_rank"]) is int
            and 1 <= p["liquidity_rank"] <= (20 if rule.hot else item["eligible"])
            and re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", p["symbol"])
            for i, p in enumerate(picks, 1)
        ):
            return False
    return True
