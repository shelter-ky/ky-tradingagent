"""Read-only forward observation after the freeze. Run under the stock Agent interpreter."""
import json
import math
import os
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

from tqqq_risk_confirmation import FEE, OUT, closing_order, reference_shares, sale_mark, src
from tradingagents.dataflows.intraday import fetch_regular_bars

FROZEN_DAY = "2026-12-11"


def observe(log, day, frames, observed):
    date = str(day.date())
    if date < FROZEN_DAY:
        return
    existing = log.get(date)
    if existing and existing["状态"] not in ("等待收盘对照", "等待下一完整分钟", "等待首个双弱"):
        return
    grid = src.session_index(day)
    close = grid[-1] + pd.Timedelta(minutes=1)
    if observed < grid[0]:
        return
    if (len(frames) == 2 and all(not f.empty and f.index.min() > close for f in frames)
            and observed > close):
        row = log.get(date)
        if row and row["状态"] in ("等待收盘对照", "等待下一完整分钟", "等待首个双弱"):
            row.update(状态="超出行情覆盖，排除配对")
        return
    t, prefix, _ = src.compute_session(frames, grid)
    row = log.setdefault(date, {"日期": date, "状态": "等待首个双弱", "首次覆盖": observed.isoformat()})
    row.setdefault("首次覆盖", observed.isoformat())
    cutoff = min(prefix, int((observed-grid[0]) // pd.Timedelta(minutes=1)), len(grid))
    triggers = t.start.iloc[:cutoff]
    if "风险K线" not in row and triggers.any():
        index = triggers[triggers].index[0]
        end = index + pd.Timedelta(minutes=1)
        row.update(风险K线=end.isoformat(), 首见时间=observed.isoformat())
        if observed >= end+pd.Timedelta(minutes=1):
            row["状态"] = "首次看到时已迟到，排除配对"
        else:
            row["状态"] = "等待下一完整分钟"
            row["立即最早卖出"] = (observed.floor("min")+pd.Timedelta(minutes=1)).isoformat()
    if row["状态"] == "等待下一完整分钟":
        end = pd.Timestamp(row["风险K线"])
        index = grid.searchsorted(end)
        confirm = end + pd.Timedelta(minutes=1)
        if observed >= confirm+pd.Timedelta(minutes=1):
            row["状态"] = "确认缺失或迟到，排除配对"
        elif index < cutoff and observed >= confirm:
            row["确认首见"] = observed.isoformat()
            row["仍双弱"] = bool(t.risk.iloc[index])
            if row["仍双弱"]:
                row["确认最早卖出"] = (observed.floor("min")+pd.Timedelta(minutes=1)).isoformat()
            row["状态"] = "等待收盘对照"
    if row["状态"] == "等待收盘对照" and observed >= close+pd.Timedelta(minutes=2):
        sells = {key:pd.Timestamp(row[key+"最早卖出"]) for key in ("立即", "确认") if key+"最早卖出" in row}
        if any(ts not in grid for ts in sells.values()):
            row["状态"] = "收盘前无成交分钟，排除配对"
            return
        prices = [t.Open.iloc[0], t.Close.iloc[-1], *(t.Open.loc[ts] for ts in sells.values())]
        if not all(math.isfinite(p) and p>0 for p in prices):
            row["估值说明"] = "缺收盘或模拟卖价，等候行情重试"
            return
        row.pop("估值说明", None)
        opening, closing = t.Open.iloc[0], float(t.Close.iloc[-1])
        qty = reference_shares(opening)
        if qty == 0:
            row["状态"] = "参考资金不足以减半"
            return
        for key in ("立即", "确认"):
            ts = sells.get(key)
            sold = qty if ts is not None else 0
            price = float(t.Open.loc[ts]) if sold else closing
            mark = sale_mark(sold, price, closing)
            row[key+"卖出股数"] = sold
            row[key+"卖价"] = price if sold else None
            row[key+"仅卖至收盘净差"] = round(mark["净差"], 4)
            if sold and ts >= grid[-15]:
                row[key+"回购状态"] = "已过收盘前15分钟计划截止"
                row[key+"模拟净差"] = None
                continue
            planned, limit, rebought = closing_order(sold*price-FEE, float(t.Close.iloc[-16]), closing, 0) if sold else (0,None,0)
            row[key+"回购计划"] = planned
            row[key+"回购限价"] = limit
            row[key+"回购股数"] = rebought
            row[key+"模拟净差"] = round(mark["净差"] - (FEE if rebought else 0), 4)
        row.update(状态="已完成模拟对照", 收盘价=closing,
                   确认较立即仅卖净差=round(row["确认仅卖至收盘净差"]-row["立即仅卖至收盘净差"],4))
    if observed >= close+pd.Timedelta(minutes=2) and row["状态"]=="等待首个双弱":
        row["状态"] = "全天无风险" if cutoff==len(grid) else "行情覆盖不全"


def write(path, data):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as temp:
        json.dump(data, temp, ensure_ascii=False, indent=2, allow_nan=False)
    os.replace(temp.name, path)


def run():
    import msvcrt
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT/"前向采集.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print("同一前向采集器已在运行。")
            return
        path = OUT/"冻结后前向.json"
        book = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"开始采集":pd.Timestamp.now(tz="UTC").isoformat(),"交易日":{}}
        write(path,book)
        while True:
            local = pd.Timestamp.now(tz=src.NY)
            day = local.tz_localize(None).normalize()
            if src.is_session(day):
                grid = src.session_index(day)
                in_window = grid[0] <= local < grid[-1]+pd.Timedelta(minutes=10)
            else:
                in_window = False
            todo = [pd.Timestamp(d) for d,r in book["交易日"].items() if d<str(day.date()) and r["状态"] in ("等待收盘对照","等待下一完整分钟","等待首个双弱")]
            if in_window:
                book["交易日"].setdefault(str(day.date()), {"日期":str(day.date()), "状态":"等待首个双弱",
                                                          "首次查询":local.isoformat()})
            if in_window or todo:
                try:
                    frames = [fetch_regular_bars(s,period="5d") for s in src.SYMBOLS]
                    seen = pd.Timestamp.now(tz="UTC")
                    for old in todo:
                        observe(book["交易日"], old, frames, seen)
                    if in_window:
                        observe(book["交易日"], day, frames, seen)
                    book.pop("读取错误",None)
                    book["最近读取"] = seen.isoformat()
                except (ValueError,OSError,KeyError,RuntimeError) as exc:
                    book["读取错误"] = type(exc).__name__
                write(path,book)
            time.sleep(20 if in_window else 60)


if __name__ == "__main__":
    run()
