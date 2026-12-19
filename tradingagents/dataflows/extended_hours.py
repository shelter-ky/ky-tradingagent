"""uSMART HK scheduled equity windows. All minute labels denote bar starts."""
from math import isfinite

import pandas as pd

from tradingagents.dataflows.intraday import MAX_BAR_AGE_SECONDS, IntradayDataError, aware_utc, fetch_market_bars
from tradingagents.dataflows.vendors.yahoo.sessions import NY_TZ

MINUTE = pd.Timedelta(minutes=1)
LABELS = {"OVERNIGHT": "夜盘", "BREAK": "夜盘后休息", "PREMARKET": "盘前",
          "REGULAR": "常规盘", "POSTMARKET": "盘后", "CLOSED": "休市"}
EXTENDED = {"OVERNIGHT", "PREMARKET", "POSTMARKET"}


def yahoo_extended_bars(ticker, session):
    if session == "OVERNIGHT":
        raise IntradayDataError("当前 Yahoo 分钟源仅覆盖盘前和盘后，尚无已核验的夜盘分钟行情")
    return fetch_market_bars(ticker, period="5d", prepost=True)


def extended_quotes(frames, period, now):
    """Use the latest common completed bar, without filling sparse extended hours."""
    now = aware_utc(now)
    start, end = aware_utc(period["start"]), aware_utc(period["end"])
    if not start <= now < end:
        raise IntradayDataError("行情读取期间已切换交易时段")
    values = {}
    common = None
    for symbol, frame in frames.items():
        if (not isinstance(frame, pd.DataFrame) or frame.empty or "Close" not in frame
                or not isinstance(frame.index, pd.DatetimeIndex) or frame.index.tz is None):
            raise IntradayDataError(f"{symbol} 缺少带时区的本时段分钟行情")
        close = frame["Close"].loc[(frame.index >= start) & (frame.index + MINUTE <= now)].sort_index()
        if close.empty:
            raise IntradayDataError(f"{symbol} 本时段尚无已完成的分钟线")
        if close.index.has_duplicates or (close.index != close.index.floor("min")).any():
            raise IntradayDataError(f"{symbol} 分钟时间重复或边界不明确")
        close = pd.to_numeric(close, errors="coerce")
        values[symbol] = close
        common = close.index if common is None else common.intersection(close.index)
    if common is None or common.empty:
        raise IntradayDataError("标的没有共同完成的分钟线")
    last = common.max()
    bar_end = last + MINUTE
    expiry = min(bar_end + pd.Timedelta(seconds=MAX_BAR_AGE_SECONDS), end)
    if now >= expiry:
        label = bar_end.tz_convert(NY_TZ).strftime("%H:%M")
        raise IntradayDataError(f"本时段最新共同分钟结束于美东 {label}，行情已过期")
    quotes = []
    for symbol, close in values.items():
        price = float(close.loc[last])
        if not isfinite(price) or price <= 0:
            raise IntradayDataError(f"{symbol} 的分钟收盘价无效")
        quote = {"ticker": symbol, "price": price, "bar_end": bar_end.isoformat()}
        recent = close.reindex(pd.date_range(last - 5 * MINUTE, last, freq="min"))
        if recent.map(lambda n: isfinite(n) and n > 0).all():
            movement = (price / recent.iloc[0] - 1) * 100
            if isfinite(movement):
                quote["momentum5_pct"] = float(movement)
        quotes.append(quote)
    return quotes, expiry.isoformat()
