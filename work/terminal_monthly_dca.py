"""Calendar-only monthly purchases with whole shares, dividend entitlements and unitized NAV."""
import math
import numpy as np
import pandas as pd

from tradingagents.opening_rule import ORDER_FEE


def replay(days, symbol, actions, *, fee=ORDER_FEE, delay=0, slippage_bps=0):
    cash=qty=basis=units=contributed=0
    due={}
    account={"daily":[],"orders":[],"flows":[],"units":[],"principal":[]}
    prior_month=None
    for i,(date,day) in enumerate(days.items()):
        grid,opens,close=day["prices" if symbol=="TQQQ" else "qqq_prices"]
        split=day["split"] if symbol=="TQQQ" else 1
        qty=int(qty*split)
        for pay in list(due):
            if pay<date:
                cash+=due.pop(pay)
        if date in actions[symbol]:
            pay,amount=actions[symbol][date]
            dividend=qty*float(amount)*(day["scale"] if symbol=="TQQQ" else 1)
            due[pay]=due.get(pay,0)+dividend
            basis-=dividend
        first=date[:7]!=prior_month
        flow=800 if first else 0
        owed=sum(due.values())
        if first:
            if not math.isfinite(opens[0]) or opens[0]<=0:
                raise ValueError(f"{symbol} {date} missing contribution-time open")
            opening=cash+qty*opens[0]+owed
            units+=flow/(opening/units if units else 1)
            contributed+=flow
            cash+=flow
            price=float(opens[delay])*(1+slippage_bps/10000)
            shares=max(0,math.floor((cash-fee)/price)) if math.isfinite(price) and price>0 else 0
            if shares:
                qty+=shares
                cash-=shares*price+fee
                basis+=shares*price+fee
                account["orders"].append([i,grid[delay].tz_convert("America/New_York").strftime("%H:%M"),shares,price,fee,None])
        prior_month=date[:7]
        cash+=due.pop(date,0)
        owed=sum(due.values())
        equity=cash+qty*close+owed
        assert cash>=-1e-7 and units>0 and math.isfinite(equity)
        account["daily"].append([float(equity),float(cash),qty,float(close),float(owed),float(qty*close-basis)])
        account["flows"].append(flow)
        account["principal"].append(contributed)
        account["units"].append(float(equity/units))
    return account


def summarize(account,dates):
    nav=np.array(account["units"])
    levels=np.r_[1,nav]
    peaks=np.maximum.accumulate(levels)
    dd=levels/peaks-1
    trough=int(dd.argmin())
    peak=int(np.flatnonzero(levels[:trough+1]==peaks[trough])[-1])
    recovered=np.flatnonzero(levels[trough+1:]>=peaks[trough])
    recovery=trough+1+int(recovered[0]) if len(recovered) else None
    returns=levels[1:]/levels[:-1]-1
    dates=pd.DatetimeIndex(dates)
    day=lambda index:dates[max(0,index-1)].date().isoformat()
    years={str(y):float(np.prod(1+returns[dates.year==y])-1) for y in sorted(set(dates.year))}
    positive=np.sort(returns[returns>0])
    fills=account["orders"]
    turnover=sum(row[2]*row[3] for row in fills)/np.mean([row[0] for row in account["daily"]])
    return {"win":None,"orders":len(fills),"deposits":sum(f>0 for f in account["flows"]),"fee":sum(row[4] for row in fills),
            "worst":float(returns.min()),"worst_day":str(dates[returns.argmin()].date()),
            "maxdd":float(-dd[trough]),"peak":day(peak),"trough":day(trough),"recovery":day(recovery) if recovery else None,
            "duration":(pd.Timestamp(day(recovery or len(nav)))-pd.Timestamp(day(peak))).days,
            "sharpe":float(returns.mean()/returns.std(ddof=1)*np.sqrt(252)) if returns.std(ddof=1)>0 else None,
            "years":years,"top5":float(positive[-5:].sum()/positive.sum()) if len(positive) else None,
            "turnover":float(turnover),"twr":float(nav[-1]-1)}


def build_account(days,symbol,actions,*,fee=ORDER_FEE):
    account=replay(days,symbol,actions,fee=fee)
    stats=summarize(account,list(days))
    stress=replay(days,symbol,actions,fee=fee,delay=1,slippage_bps=5)
    stats["stress_net_difference"]=stress["daily"][-1][0]-account["daily"][-1][0]
    stats["stress_orders"]=len(stress["orders"])
    account["stats"]=stats
    return account
