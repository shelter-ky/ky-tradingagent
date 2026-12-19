"""Verified one-minute OHLCV for the chart. Never manufacture missing trades."""
from datetime import datetime, timezone
from math import isfinite
import re
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo
import requests

NY = ZoneInfo('America/New_York')

def ticker(raw):
    value = raw.strip().upper().removesuffix('.US').replace('.', '-')
    if not re.fullmatch(r'[A-Z]{1,6}(?:-[A-Z])?', value):
        raise ValueError('请输入有效的美股代码。')
    return value

def minute_rows(result, symbol, now):
    meta = result['meta']
    if (meta['symbol'], meta['currency'], meta['exchangeTimezoneName']) != (symbol, 'USD', 'America/New_York') or meta['instrumentType'] not in ('EQUITY','ETF'):
        raise ValueError('行情标的、币种或市场不匹配。')
    times = result['timestamp']; data = result['indicators']['quote'][0]
    cols = [data[k] for k in ('open','high','low','close','volume')]
    if any(len(c)!=len(times) for c in cols): raise ValueError('分钟字段不对齐。')
    rows=[]; previous=0
    for t, o,h,l,c,v in zip(times,*cols):
        if type(t) is not int or t<=previous: raise ValueError('行情时间异常。')
        previous=t
        if t%60 or t+60>now: continue
        if not all(type(n) in (int,float) and isfinite(n) and n>0 for n in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h: continue
        if v is not None and (type(v) not in (int,float) or not isfinite(v) or v<0): continue
        rows.append([t,o,h,l,c,v])
    if not rows: raise ValueError('没有已结束的有效分钟行情。')
    return rows


def broker_minutes(data,symbol,now):
    if not isinstance(data,dict) or not isinstance(data.get("list"),list):
        raise ValueError("盈立未返回有效的 K 线列表。")
    if data.get("market","us")!="us" or str(data.get("symbol",symbol)).upper().removesuffix(".US")!=symbol:
        raise ValueError("盈立返回标的与请求不一致。")
    rows={}; cursor=None
    for r in data["list"]:
        if not isinstance(r,dict): continue
        raw=str(r.get("latestTime",""))
        if not re.fullmatch(r"[0-9]{17}",raw): continue
        try: dt=datetime.strptime(raw,"%Y%m%d%H%M%S%f").replace(tzinfo=NY)
        except ValueError: continue
        if dt.second or dt.microsecond: continue
        t=int(dt.timestamp())
        cursor=int(raw) if cursor is None else min(cursor,int(raw))
        if t+60>now: continue
        o,h,l,c=[r.get(k) for k in ("open","high","low","close")]
        if not all(type(n) in (int,float) and isfinite(n) and n>0 for n in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h: continue
        v=r.get("volume")
        if v is not None and (type(v) not in (int,float) or not isfinite(v) or v<0): continue
        if t in rows and rows[t]!=[t,o,h,l,c,v]: raise ValueError("同一时间有冲突的盈立 K 线。")
        rows[t]=[t,o,h,l,c,v]
    return {"symbol":symbol,"source":"uSMART","interval":"1m","status":"ok","candles":[rows[t] for t in sorted(rows)],"cursor":str(cursor) if cursor else None}

class MinuteCharts:
    def __init__(self):
        self.cache={}; self.lock=Lock()
    def read(self,symbol):
        symbol=ticker(symbol)
        with self.lock:
            cached=self.cache.get(symbol)
            if cached and cached[0]>monotonic(): return cached[1]
        try:
            r=requests.get('https://query1.finance.yahoo.com/v8/finance/chart/'+symbol,params={'interval':'1m','range':'5d','includePrePost':'true'},headers={'User-Agent':'Mozilla/5.0'},timeout=8)
            r.raise_for_status(); rows=minute_rows(r.json()['chart']['result'][0],symbol,datetime.now(timezone.utc).timestamp())
            result={'symbol':symbol,'status':'ok','interval':'1m','candles':rows}
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, OverflowError):
            result={'symbol':symbol,'status':'unavailable','reason':'暂未取得有效的 Yahoo 分钟K线，下轮自动重试。'}
        with self.lock:
            if len(self.cache)>=64 and symbol not in self.cache: self.cache.pop(next(iter(self.cache)))
            self.cache[symbol]=(monotonic()+25,result)
        return result
