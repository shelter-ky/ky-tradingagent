"""Paired comparisons for user-supplied frames and synthetic tests."""
import math
from pathlib import Path
import numpy as np
import pandas as pd
import risk_session as src
from tradingagents.opening_rule import ORDER_FEE as FEE

OUT = Path(__file__).resolve().parents[1] / "outputs/TQQQ一分钟确认"
CAPITAL = 7000
POLICIES = ["持续持有", "立即减半", "再确认一分钟"]

def closing_order(proceeds, reference, closing, friction):
    # A limit-on-close proxy. Both share count and maximum price are known 15 min before the close.
    if not math.isfinite(reference) or reference <= 0:
        return 0, None, 0
    planned = math.floor((proceeds-FEE)/(reference*(1+friction)))
    if planned <= 0:
        return 0, None, 0
    limit = math.floor((proceeds-FEE)/planned*100)/100
    return planned, limit, planned if closing*(1+friction) <= limit else 0


def reference_shares(opening):
    return math.floor((CAPITAL-FEE)/opening)//2


def sale_mark(quantity, opening, closing, bps=0):
    """Dollar advantage over keeping these exact shares to the closing mark."""
    gross = quantity * (opening-closing)
    cost = (FEE if quantity else 0.) + quantity*opening*bps/10000
    return {"股数": quantity, "少亏": max(0.,gross), "少赚": max(0.,-gross),
            "成本": cost, "净差": gross-cost}


def matched_sale(date, day, prefix, bps, delay):
    row = {"日期":date, "每边摩擦bps":bps, "额外延迟分钟":delay,
           "可比股数":None, "立即减半":None, "再确认一分钟":None, "确认较立即净差":None}
    starts = np.flatnonzero(day.start.to_numpy())
    if len(starts) == 0:
        row["状态"] = "全天无信号" if prefix == len(day) else "数据缺口，首个信号未知"
        return row
    i = int(starts[0])
    row["首个风险美东"] = (day.index[i]+pd.Timedelta(minutes=1)).tz_convert(src.NY).isoformat()
    if i+1 >= len(day):
        row["状态"] = "已收盘，无后续成交分钟"
        return row
    if not day.eligible.iloc[i+1]:
        row["状态"] = "确认分钟缺数据"
        return row
    opening, closing = float(day.Open.iloc[0]), float(day.Close.iloc[-1])
    if not all(math.isfinite(p) and p>0 for p in (opening, closing)):
        row["状态"] = "开盘或收盘缺价"
        return row
    qty = reference_shares(opening)
    if qty == 0:
        row["状态"] = "参考仓不足以卖半"
        return row
    row["可比股数"] = qty
    weak = bool(day.risk.iloc[i+1])
    row["确认分钟"] = "仍双弱" if weak else "解除"
    # The two arms share the reference lot and mark. Cash from previous days is irrelevant.
    for name, index, sold in [(POLICIES[1], i+1+delay, qty),
                              (POLICIES[2], i+2+delay, qty if weak else 0)]:
        if sold:
            if index >= len(day):
                row["状态"] = "收盘前无成交分钟"
                return row
            price = float(day.Open.iloc[index])
            if not math.isfinite(price) or price <= 0:
                row["状态"] = "缺模拟卖价"
                return row
            row[name+"卖出美东"] = day.index[index].tz_convert(src.NY).isoformat()
        else:
            price = closing
        mark = sale_mark(sold, price, closing, bps)
        row.update({name+k:v for k,v in mark.items()})
        row[name] = mark["净差"]
    row["状态"] = "有效配对"
    row["确认较立即净差"] = row[POLICIES[2]] - row[POLICIES[1]]
    return row


def replay(days, policy, bps=0, delay=0):
    friction = bps/10000
    cash, shares = float(CAPITAL), 0
    ledger, marks, orders = [], [], []
    for date, day in days.items():
        opening, closing = float(day.Open.iloc[0]), float(day.Close.iloc[-1])
        if not (math.isfinite(opening) and math.isfinite(closing) and min(opening, closing)>0):
            raise ValueError(date+" 缺可用开收价格")
        if not marks:
            buy = opening*(1+friction)
            shares = math.floor((cash-FEE)/buy)
            cash -= shares*buy+FEE
            orders.append([date, "建仓", shares, buy])
        starts = np.flatnonzero(day.start.to_numpy())
        if policy != POLICIES[0] and len(starts):
            i = int(starts[0])
            first = day.index[i] + pd.Timedelta(minutes=1)
            wait = int(policy == POLICIES[2])
            index = i + wait + 1 + delay
            record = {"日期":date, "初次风险美东":first.tz_convert(src.NY).isoformat(), "策略":policy,
                      "卖出股数":0, "回购股数":0}
            if index >= len(day)-15:
                record["结果"] = "余下时间不足"
            elif wait and not day.eligible.iloc[i+1]:
                record["结果"] = "确认分钟缺数据"
            elif wait and not day.risk.iloc[i+1]:
                record["结果"] = "风险解除，继续持有"
            elif not np.isfinite(day.Open.iloc[index]):
                record["结果"] = "无模拟卖价"
            else:
                qty = shares//2
                if qty:
                    mark = float(day.Open.iloc[index])
                    sell, buy = mark*(1-friction), closing*(1+friction)
                    proceeds = qty*sell-FEE
                    planned, limit, rebuy = closing_order(proceeds, float(day.Close.iloc[-16]), closing, friction)
                    shares += rebuy-qty
                    cash += proceeds-rebuy*buy-(FEE if rebuy else 0)
                    orders.append([date,"减半",qty,sell])
                    if rebuy:
                        orders.append([date,"收盘回购",rebuy,buy])
                    gross = qty*(mark-closing)
                    cost = (1+bool(rebuy))*FEE+qty*(mark-sell)+rebuy*(buy-closing)
                    record.update(结果="模拟成交" if rebuy else "已卖，回购未成交", 回购计划股数=planned, 回购限价=limit, 卖出股数=qty, 回购股数=rebuy, 卖价=sell, 回购价=buy if rebuy else None,
                                  卖出美东=day.index[index].tz_convert(src.NY).isoformat(),
                                  少亏=max(gross,0), 少赚=max(-gross,0), 成本=cost, 净差=gross-cost)
            ledger.append(record)
        nav = cash+shares*closing
        marks.append({"日期":date,"收盘净值":nav,"股数":shares,"现金":cash})
    return ledger, marks, orders
