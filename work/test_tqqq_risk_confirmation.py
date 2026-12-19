"""Deterministic fixtures only. No market or broker connection."""
from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tqqq_risk_confirmation import POLICIES, closing_order, replay, src
from tqqq_risk_forward import observe


def test_pair_uses_next_open_and_precommitted_closing_limit():
    index = src.session_index(pd.Timestamp("2026-12-11"))
    day = pd.DataFrame({"Open":100., "Close":100., "eligible":True, "risk":False, "start":False},index=index)
    day.loc[index[21:23],"risk"] = True
    day.loc[index[21],"start"] = True
    day.loc[index[23],"Open"] = 99
    day.loc[index[-1],"Close"] = 140  # both already committed to a share count before the gap
    a, _, _ = replay({"2026-12-11":day},POLICIES[1])
    b, marks, orders = replay({"2026-12-11":day},POLICIES[2])
    assert a[0]["卖价"] == 100 and b[0]["卖价"] == 99
    assert a[0]["卖出股数"] == b[0]["卖出股数"] == 34
    assert len(orders) == 2 and marks[-1]["股数"] == 35
    assert b[0]["回购股数"] == 0 and b[0]["成本"] == 1
    assert closing_order(3400,100,98,0)[:2] == closing_order(3400,100,140,0)[:2]
    day.loc[index[22],"risk"] = False
    assert replay({"2026-12-11":day},POLICIES[2])[0][0]["卖出股数"] == 0


def test_forward_clock_and_missing_next_bar(monkeypatch):
    date = pd.Timestamp("2026-12-11")
    grid = src.session_index(date)
    frame = pd.DataFrame({"Open":100., "Close":98., "risk":False,"start":False},index=grid)
    frame.loc[grid[21],"start"] = True
    frame.loc[grid[21:23],"risk"] = True
    monkeypatch.setattr(src, "compute_session",lambda *_:(frame,len(frame),[]))
    first = grid[22]+pd.Timedelta(seconds=10)
    book = {}
    observe(book,date,[],first)
    assert book[str(date.date())]["状态"] == "等待下一完整分钟"
    observe(book,date,[],first+pd.Timedelta(minutes=1))
    observe(book,date,[],grid[-1]+pd.Timedelta(minutes=4))
    r = book[str(date.date())]
    assert r["状态"] == "已完成模拟对照" and r["仍双弱"] and r["立即卖出股数"] == r["确认卖出股数"]
    assert pd.Timestamp(r["确认最早卖出"]) == grid[24]
    missing = {}
    observe(missing,date,[],first)
    observe(missing,date,[],first+pd.Timedelta(minutes=3))
    assert "排除" in missing[str(date.date())]["状态"]
    late = {}
    observe(late,date,[],first+pd.Timedelta(minutes=2))
    assert "迟到" in late[str(date.date())]["状态"]

def test_sell_only_includes_final_minutes_and_counts_zero_for_cleared_signal():
    from tqqq_risk_confirmation import matched_sale
    date = "2026-12-11"
    grid = src.session_index(pd.Timestamp(date))
    day = pd.DataFrame({"Open":100., "Close":99., "eligible":True, "risk":False, "start":False}, index=grid)
    day.loc[grid[-3],"start"] = True
    day.loc[grid[-3:-1],"risk"] = True
    day.loc[grid[-1],"Open"] = 98
    first = matched_sale(date, day, len(day), 0, 0)
    assert first["状态"] == "有效配对"
    assert first["立即减半"] == 33 and first["再确认一分钟"] == -35 and first["可比股数"] == 34
    assert replay({date:day},POLICIES[1])[0][0]["结果"] == "余下时间不足"
    assert matched_sale(date, day, len(day), 0, 1)["状态"] == "收盘前无成交分钟"
    day.loc[grid[-2],"risk"] = False
    press = matched_sale(date, day, len(day), 5, 0)
    assert press["再确认一分钟"] == 0 and np.isclose(press["立即减半"], 31.3)
    day.loc[grid[-2],"eligible"] = False
    assert matched_sale(date, day, len(day)-2, 0, 0)["状态"] == "确认分钟缺数据"
    day["start"] = False
    assert matched_sale(date, day, len(day)-2, 0, 0)["状态"].startswith("数据缺口")
    assert matched_sale(date, day, len(day), 0, 0)["状态"] == "全天无信号"


def test_forward_retries_missing_close_and_keeps_late_sale_without_repurchase(monkeypatch):
    date = pd.Timestamp("2026-12-11")
    grid = src.session_index(date)
    event = {"日期":str(date.date()), "状态":"等待收盘对照", "风险K线":grid[-8].isoformat(),
             "立即最早卖出":grid[-7].isoformat(), "确认最早卖出":grid[-6].isoformat()}
    days = {str(date.date()):event}
    day = pd.DataFrame({"Open":100., "Close":99., "risk":False,"start":False}, index=grid)
    day.loc[grid[-1],"Close"] = np.nan
    monkeypatch.setattr(src, "compute_session", lambda *_: (day,len(day),[]))
    t = grid[-1]+pd.Timedelta(minutes=4)
    observe(days,date,[],t)
    assert event["状态"] == "等待收盘对照" and "估值说明" in event
    day.loc[grid[-1],"Close"] = 99.
    observe(days,date,[],t+pd.Timedelta(minutes=1))
    assert event["状态"] == "已完成模拟对照" and "估值说明" not in event
    assert event["立即仅卖至收盘净差"] == 33. and event["立即模拟净差"] is None
    assert event["确认较立即仅卖净差"] == 0
