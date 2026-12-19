"""Forward-only, one observation per symbol and NY session. No broker calls."""
import math

import pandas as pd

from tradingagents.vcp.intraday import bounds, trading_day
from tradingagents.vcp.screen import PUBLICATION_BUFFER, daystr, read_stock

PAPER_CAPITAL = 1000
ORDER_FEE = 1


def collect(book, rows, plan, observed, states):
    for row in rows:
        if row["state"] not in states:
            continue
        key = plan["day"] + "/" + row["symbol"]
        if key in book:
            continue
        book[key] = {"day": plan["day"], "symbol": row["symbol"], "alert_at": observed.isoformat(),
                     "bar_end": row["bar_end"], "first_state": row["state"], "pivot": row.get("pivot"),
                     "avg20": row.get("avg20"), "status": "待收盘核验", "confirmed": None}


def settle(event, now, read=read_stock, clock=lambda: pd.Timestamp.now(tz="UTC")):
    day, symbol = event["day"], event["symbol"]
    if event["status"] not in ("待收盘核验", "待模拟估值"):
        return
    if now < bounds(day)[1] + PUBLICATION_BUFFER:
        return
    next_day = daystr(trading_day(day, 1))
    opening, close = bounds(next_day)
    if event["status"] == "待收盘核验":
        decision, _ = read(symbol, pd.Timestamp(day))
        if decision["as_of"] != day or decision["status"] != "ok":
            raise ValueError("日线日期或状态不符")
        # A vendor revision must not silently move the levels observed at alert time.
        reference = {"avg20": decision["avg20"], "pivot": decision.get("evaluation_pivot", decision["pivot"])}
        if not all(event.get(k) is not None and reference.get(k) is not None and
                   math.isclose(event[k], reference[k], rel_tol=1e-6) for k in ("pivot", "avg20")):
            event.update(status="基准修订，待复核", result_seen=clock().isoformat())
            return
        seen = clock()
        hit = decision["entry_kind"] == "突破" and decision["breakout_date"] == day
        event.update(confirmed=hit, result_seen=seen.isoformat(), decision=decision["state"],
                     close=decision["close"], volume_ratio=decision["volume_ratio"])
        if not hit:
            event["status"] = "未确认"
        elif close.hour != 16:
            event["status"] = "下个交易日为半日市，观察"
        elif seen >= opening:
            event["status"] = "确认时已错过下一开盘"
        else:
            shares = math.floor((PAPER_CAPITAL - ORDER_FEE) / decision["close"])
            if shares < 1:
                event["status"] = "参考资金不足一股"
                return
            limit = math.floor((PAPER_CAPITAL - ORDER_FEE) / shares * 100) / 100
            event.update(status="待模拟估值", planned_open=opening.isoformat(), planned_shares=shares, limit=limit)
    if event["status"] != "待模拟估值" or now < close + PUBLICATION_BUFFER:
        return
    result, bars = read(symbol, pd.Timestamp(next_day))
    if (result.get("status") != "ok" or result.get("as_of") != next_day or bars is None or bars.empty
            or daystr(bars.index[-1]) != next_day or pd.Timestamp(day) not in bars.index):
        raise ValueError("缺少约定成交日行情")
    # Check that corporate actions/revisions did not change the price scale.
    if not math.isclose(float(bars.loc[day, "Close"]), event["close"], rel_tol=1e-6):
        event["status"] = "成交日价格口径变更，待复核"
        return
    row = bars.iloc[-1]
    price, exit_price = float(row.Open), float(row.Close)
    if not (math.isfinite(price) and math.isfinite(exit_price) and min(price, exit_price) > 0):
        raise ValueError("缺少有效开收盘价格")
    shares = event["planned_shares"]
    if price > event["limit"]:
        event.update(status="开盘超资金限价，模拟未成交", open_price=price)
        return
    event.update(status="已模拟", entry_at=opening.isoformat(), exit_at=close.isoformat(),
                 entry=price, exit=exit_price, shares=shares, fees=2*ORDER_FEE,
                 net=round(shares * (exit_price - price) - 2*ORDER_FEE, 4), valued_at=clock().isoformat())


def summary(book):
    rows = sorted(book.values(), key=lambda row: row["alert_at"], reverse=True)
    graded = [r for r in rows if r["confirmed"] is not None]
    fills = [r for r in rows if r["status"] == "已模拟"]
    pending = sum(r["status"] in ("待收盘核验", "待模拟估值") for r in rows)
    return {"pending": pending, "retrying": sum(bool(r.get("error")) for r in rows),
            "missed_open": sum(r["status"] == "确认时已错过下一开盘" for r in rows), "total": len(rows), "graded": len(graded), "hits": sum(r["confirmed"] for r in graded),
            "simulated": len(fills), "net": round(sum(r["net"] for r in fills), 2), "rows": rows[:100]}
