"""Daily technical VCP observations for a selected US stock, using completed sessions."""
from datetime import datetime, timezone
from math import isfinite
from threading import Lock
from time import monotonic

import pandas as pd
import requests
import re


def stock_symbol(value):
    value=value.strip().upper().removesuffix(".US").replace(".","-")
    if not re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?",value):
        raise ValueError("请输入美股个股代码，例如 AAPL 或 AAPL.US。")
    if value in ("TQQQ","QQQ"):
        raise ValueError("VCP 仅观察个股，QQQ 和 TQQQ 属于 ETF。")
    return value


def yahoo_daily(symbol):
    symbol=stock_symbol(symbol)
    response = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/"+symbol,
                            params={"range":"2y","interval":"1d"}, headers={"User-Agent":"Mozilla/5.0"}, timeout=9)
    response.raise_for_status()
    result = response.json()["chart"]["result"][0]
    meta = result["meta"]
    if (meta.get("symbol"),meta.get("currency"),meta.get("exchangeTimezoneName"),meta.get("instrumentType")) != (symbol,"USD","America/New_York","EQUITY"):
        raise ValueError("无法确认是所选的美元美股个股。")
    dates = pd.to_datetime(result["timestamp"], unit="s", utc=True).tz_convert("America/New_York").normalize().tz_localize(None)
    bars = pd.DataFrame(result["indicators"]["quote"][0], index=dates)
    adjusted = pd.Series(result["indicators"]["adjclose"][0]["adjclose"], index=dates, dtype=float)
    factor = adjusted / bars.close
    bars[["open", "high", "low", "close"]] = bars[["open", "high", "low", "close"]].mul(factor, axis=0)
    return bars


# The standalone desk and the research CLI use the same rule file.
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_root = Path(__file__).resolve().parent.parent
_spec = spec_from_file_location("ky_vcp_rules", _root / "tradingagents/vcp/rules.py")
_rules = module_from_spec(_spec)
_spec.loader.exec_module(_rules)


def evaluate(bars, full=None):
    if full is None:
        from serve import calendar_module
        cal = calendar_module()
        full = pd.Series([cal.session_close(d).hour == 16 for d in bars.index], index=bars.index)
    result = _rules.assess(bars.rename(columns=str.title), full)
    legs = result["legs"]
    return {**result, "volume_ratio": result["dry_ratio"], "depths": [leg["depth"] for leg in legs],
            "legs": [[leg["peak"], leg["trough"], leg["high"], leg["low"]] for leg in legs]}


class VcpWatch:
    def __init__(self):
        self.cache={}
        self.lock=Lock()

    def read(self,symbol,calendar,now=None,*,refresh=False):
        now=pd.Timestamp(now or datetime.now(timezone.utc))
        if calendar is None:
            return {"status":"unavailable","reason":"缺少美股日历，无法确认最近已收盘交易日。"}
        expected=calendar.latest_completed_session(now.tz_convert("America/New_York").tz_localize(None).normalize(),now)
        with self.lock:
            old=self.cache.get(symbol)
            if not refresh and old and old[0]==expected and monotonic()<old[1]:
                return old[2]
            series=[]
            try:
                frame=yahoo_daily(symbol)
                end=expected
                start=end-pd.Timedelta(days=410)
                holidays=calendar.USEquityHolidays().holidays(start,end)
                days=pd.bdate_range(start,end).difference(holidays).difference(pd.DatetimeIndex(list(calendar.EXTRA_CLOSURES)))[-240:]
                verified=frame.loc[frame.index.isin(days)].sort_index(); series=[]
                if not verified.index.has_duplicates:
                    for d,r in verified.tail(80).iterrows():
                        vals=[r[k] for k in ('open','high','low','close','volume')]
                        if all(isfinite(v) and v>0 for v in vals) and vals[2]<=min(vals[0],vals[3])<=max(vals[0],vals[3])<=vals[1]:
                            series.append([str(d.date()),*map(float,vals)])
                bars=frame.reindex(days)[["open","high","low","close","volume"]].apply(pd.to_numeric,errors="coerce")
                prices=bars[["open","high","low","close"]]
                if (len(bars)<240 or not all(isfinite(v) for v in bars.to_numpy().flat) or (bars<=0).any().any()
                        or (bars.high<prices.max(axis=1)).any() or (bars.low>prices.min(axis=1)).any()):
                    raise ValueError("最近 240 个已完成交易日有缺失或异常")
                full=pd.Series([calendar.session_close(d).hour==16 for d in days],index=days)
                result={"status":"ok","symbol":symbol,"candles":series,"rule":_rules.RULE_VERSION,**evaluate(bars,full)}
                nxt=end+pd.Timedelta(days=1)
                while not calendar.is_session(nxt): nxt+=pd.Timedelta(days=1)
                result['expires_at']=calendar.session_close(nxt).isoformat()
                result['next_full']=calendar.session_close(nxt).hour==16
                result['confirmed_at']=(calendar.session_close(end)+calendar.PUBLICATION_BUFFER).isoformat()
                ttl=900
            except (ValueError,TypeError,IndexError,KeyError,requests.RequestException):
                result={"status":"unavailable","symbol":symbol,"candles":series,"reason":f"{symbol} 暂无截至 {expected.date()} 的连续有效美股个股日线。请核对代码、资产类型和上市时长。"}
                ttl=60
            if symbol not in self.cache and len(self.cache)>=32:
                self.cache.pop(next(iter(self.cache)))
            self.cache[symbol]=(expected,monotonic()+ttl,result)
            return result
