"""SPY's published portfolio snapshot, including explicit non-stock exclusions."""

import hashlib
import re
from datetime import datetime
from io import BytesIO

import pandas as pd
import requests
from openpyxl import load_workbook

from tradingagents.vcp.universe import SYMBOL

HOLDINGS = (
    "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx"
)


def parse_holdings(content, end):
    book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        rows = list(book["holdings"].values)
    finally:
        book.close()
    header = next(i for i, row in enumerate(rows) if row[:2] == ("Name", "Ticker"))
    metadata = {row[0]: row[1] for row in rows[:header]}
    if metadata.get("Ticker Symbol:") != "SPY":
        raise ValueError("持仓文件的基金代码与 SPY 不符")
    date = datetime.strptime(metadata["Holdings:"], "As of %d-%b-%Y").date()
    if date > end.date():
        raise ValueError("持仓日期晚于评估日，不能用未来名单筛选")
    columns = list(rows[header])
    required = ("Ticker", "Name", "Weight", "Shares Held", "Identifier")
    if not set(required).issubset(columns):
        raise ValueError("缺少 SPY 持仓表头字段")
    members, excluded = {}, []
    for row in rows[header + 1 :]:
        data = dict(zip(columns, row, strict=True))
        if all(data[k] is None for k in ("Ticker", "Weight", "Shares Held", "Identifier")):
            continue
        name = str(data["Name"] or "").strip()
        raw = str(data["Ticker"] or "").strip()
        ticker = raw.upper().replace(".", "-")
        if not name or not isinstance(data["Weight"], (int, float)):
            raise ValueError("持仓行缺少名称或权重")
        reason = None
        if name.upper() in {"US DOLLAR", "CASH", "USD CASH"}:
            reason = "现金"
        elif re.search(r"\b(?:CONTRA|WARRANTS?|RIGHTS?|FUTURES?|OPTIONS?)\b", name, re.I):
            reason = "公司行动或非股票头寸"
        elif not SYMBOL.fullmatch(ticker):
            reason = "无可核验的股票交易代码"
        elif not isinstance(data["Shares Held"], (int, float)) or data["Shares Held"] <= 0:
            reason = "无正股持仓数量"
        if reason:
            excluded.append({"symbol": raw, "name": name, "reason": reason})
        elif ticker in members:
            raise ValueError(f"SPY 持仓代码重复：{ticker}")
        else:
            members[ticker] = name
    if not members:
        raise ValueError("SPY 持仓没有可核验的股票")
    return {
        "kind": "spy",
        "source": HOLDINGS,
        "holdings_as_of": date.isoformat(),
        "sha256": hashlib.sha256(content).hexdigest(),
        "raw_count": len(members) + len(excluded),
        "members": members,
        "excluded": excluded,
    }


def spy_holdings(end):
    response = requests.get(HOLDINGS, headers={"User-Agent": "Mozilla/5.0"}, timeout=25)
    response.raise_for_status()
    pool = parse_holdings(response.content, end)
    pool["retrieved"] = pd.Timestamp.now(tz="UTC").isoformat()
    return pool
