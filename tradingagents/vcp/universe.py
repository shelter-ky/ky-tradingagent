"""Membership observed at collection time, never historical index membership."""

import csv
import re

import pandas as pd
import requests

SCREENER = "https://api.nasdaq.com/api/screener/stocks"
DIRECTORY = "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"
SYMBOL = re.compile(r"[A-Z]{1,6}(?:-[A-Z])?")
EXCLUDED = re.compile(
    r"\b(warrants?|rights?|units?|preferred|preference|notes?|bonds?|debentures?|ETF|ETN|acquisition corp(?:oration)?)\b",
    re.I,
)
EQUITY = re.compile(
    r"\b(common|ordinary|capital stock|depositary (shares?|receipts?)|ADR|ADS|shares? of beneficial interest)\b",
    re.I,
)


def filter_companies(rows, directory):
    if not rows or not directory:
        raise ValueError("Nasdaq 股票名单为空")
    accepted, rejected = {}, []
    for item in rows:
        ticker = item["symbol"].strip().upper()
        name = item["name"]
        entry = directory.get(ticker)
        reason = ""
        if item.get("sector") != "Technology":
            reason = "行业不符"
        elif not entry:
            reason = "上市目录无对应代码"
        elif entry["ETF"] != "N" or entry["Test Issue"] != "N" or entry["NextShares"] != "N":
            reason = "ETF、测试证券或交易型基金"
        elif not SYMBOL.fullmatch(ticker) or EXCLUDED.search(name + " " + entry["Security Name"]):
            reason = "权证、优先股、单位或其他排除品种"
        elif not EQUITY.search(name + " " + entry["Security Name"]):
            reason = "证券类型无法确认为普通股或存托股"
        if reason:
            rejected.append({"symbol": ticker, "name": name, "reason": reason})
        elif ticker in accepted:
            raise ValueError(f"股票池重复代码 {ticker}")
        else:
            accepted[ticker] = name
    if not accepted:
        raise ValueError("Nasdaq 交叉核对后没有合资格股票")
    return accepted, rejected


def nasdaq_tech():
    with requests.Session() as session:
        session.headers.update(
            {
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://www.nasdaq.com/",
            }
        )
        r = session.get(
            SCREENER,
            params={
                "exchange": "nasdaq",
                "sector": "technology",
                "download": "true",
                "limit": 10000,
            },
            timeout=20,
        )
        r.raise_for_status()
        data = r.json()["data"]
        rows = data["rows"]
        if len(rows) >= 10000:
            raise ValueError("科技行业清单达到请求上限，不能确认覆盖完整")
        listing = session.get(DIRECTORY, timeout=20)
        listing.raise_for_status()
        entries = list(csv.DictReader(listing.text.splitlines(), delimiter="|"))
        directory = {row["Symbol"]: row for row in entries}
        accepted, rejected = filter_companies(rows, directory)
        return {
            "source": r.url,
            "directory": DIRECTORY,
            "retrieved": pd.Timestamp.now(tz="UTC").isoformat(),
            "screener_as_of": data.get("asOf"),
            "directory_stamp": entries[-1]["Symbol"],
            "raw_count": len(rows),
            "members": accepted,
            "excluded": rejected,
        }
