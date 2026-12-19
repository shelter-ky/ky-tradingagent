"""Shared closed-session VCP rules. The caller supplies the verified exchange calendar."""
import pandas as pd

RULE_VERSION = "vcp-close-entry-v3"


def daystr(value):
    return pd.Timestamp(value).strftime("%Y-%m-%d")


def contraction_legs(prior):
    base = prior.tail(60)
    highs, lows = base.High.to_numpy(), base.Low.to_numpy()
    swings = []
    for i in range(2, len(base) - 2):
        hi, lo = highs[i - 2 : i + 3], lows[i - 2 : i + 3]
        peak = highs[i] == hi.max() and (hi == highs[i]).sum() == 1
        trough = lows[i] == lo.min() and (lo == lows[i]).sum() == 1
        if peak == trough:
            continue
        kind, price = ("H", highs[i]) if peak else ("L", lows[i])
        if swings and swings[-1][0] == kind:
            old = swings[-1][2]
            if (peak and price > old) or (trough and price < old):
                swings[-1] = kind, i, price
        else:
            swings.append((kind, i, price))
    legs = []
    for (a, i, high), (b, j, low) in zip(swings, swings[1:], strict=False):
        if a == "H" and b == "L" and low < high:
            legs.append(
                {
                    "peak": daystr(base.index[i]),
                    "trough": daystr(base.index[j]),
                    "high": float(high),
                    "low": float(low),
                    "depth": float(1 - low / high),
                }
            )
    legs = legs[-3:]
    if len(legs) == 3 and legs[0]["depth"] <= legs[1]["depth"]:
        legs = legs[1:]
    return legs


def frozen_setup(prior, full):
    """Shape, levels and volume baseline knowable before the next opening bell."""
    legs = contraction_legs(prior)
    ma50, ma200 = prior.Close.rolling(50).mean(), prior.Close.rolling(200).mean()
    trend = bool(
        prior.Close.iloc[-1] > ma50.iloc[-1] > ma200.iloc[-1]
        and ma50.iloc[-1] > ma50.iloc[-6]
        and ma200.iloc[-1] > ma200.iloc[-6]
    )
    pairs = list(zip(legs, legs[1:]))
    depth_passes = sum(a["depth"] > b["depth"] for a, b in pairs)
    contracts = bool(pairs) and depth_passes == len(pairs)
    full_vol = prior.Volume.loc[full.reindex(prior.index)]
    reference = full_vol.tail(20)
    if len(reference) != 20:
        raise ValueError("不足20个全天成交量记录")
    avg20 = float(reference.mean())
    dry = pivot = support = decline_avg = dry_ref = None
    dry_range = ref_range = None
    support_ok = support_held = False
    if legs:
        last = legs[-1]
        peak = prior.index.get_loc(pd.Timestamp(last["peak"]))
        trough = prior.index.get_loc(pd.Timestamp(last["trough"]))
        decline = full_vol.loc[prior.index[peak + 1] : prior.index[trough]]
        ref = full_vol.loc[:prior.index[peak]].tail(20)
        if len(decline) and len(ref) == 20:
            decline_avg, dry_ref = float(decline.mean()), float(ref.mean())
            dry_range = [daystr(decline.index[0]), daystr(decline.index[-1])]
            ref_range = [daystr(ref.index[0]), daystr(ref.index[-1])]
            dry = decline_avg / dry_ref
        pivot = float(prior.High.loc[last["peak"] :].max())
        support = last["low"]
        support_held = bool((prior.Close.iloc[trough + 1 :] >= support).all())
        support_ok = bool(
            len(legs) >= 2
            and support > legs[-2]["low"]
            and support_held
        )
    return {
        "trend": trend,
        "contracts": contracts,
        "depth_passes": depth_passes,
        "support_ok": support_ok,
        "ready": bool(
            trend and contracts and dry is not None and dry <= 0.75
            and support_held
        ),
        "setup_date": daystr(prior.index[-1]),
        "prior_close": float(prior.Close.iloc[-1]),
        "ma50": float(ma50.iloc[-1]),
        "ma200": float(ma200.iloc[-1]),
        "ma50_old": float(ma50.iloc[-6]),
        "ma200_old": float(ma200.iloc[-6]),
        "legs": legs,
        "support": support,
        "pivot": pivot,
        "dry_ratio": dry,
        "decline_avg": decline_avg,
        "dry_reference": dry_ref,
        "dry_range": dry_range,
        "ref_range": ref_range,
        "avg20": avg20,
        "avg20_range": [daystr(reference.index[0]), daystr(reference.index[-1])],
    }


def prior_resistance(bars, pivot, breakout):
    if pivot is None:
        return None
    prior = bars.loc[bars.index < pd.Timestamp(breakout)].tail(80)
    levels = []
    for i in range(2, len(prior) - 2):
        price = float(prior.High.iloc[i])
        if price <= pivot:
            continue
        window = prior.High.iloc[i-2:i+3]
        if price == window.max() and (window == price).sum() == 1 and (prior.Close.iloc[i+1:] <= price).all():
            levels.append((price, prior.index[i]))
    if not levels:
        return None
    price, date = min(reversed(levels), key=lambda item: item[0])
    return {"price": price, "date": daystr(date), "crossed": bool((bars.loc[breakout:, "Close"] >= price).any())}


def assess(bars, full):
    def at(i):
        prior = bars.iloc[:i]
        setup = frozen_setup(prior, full)
        day = bars.iloc[i]
        ratio = float(day.Volume / setup["avg20"])
        crossed = setup["pivot"] is not None and setup["prior_close"] <= setup["pivot"] < day.Close
        return setup, bool(full.iloc[i] and setup["ready"] and crossed and ratio > 1), ratio

    n = len(bars) - 1
    if n < 205 or not bars.index.equals(full.index) or full.isna().any():
        raise ValueError("缺少连续日线或完整交易日标记")
    setup, hit, ratio = at(n)
    today_setup = setup
    day = bars.iloc[n]
    date = daystr(bars.index[n])
    state = "形态就绪，等待放量突破" if setup["ready"] else "形态条件未齐"
    kind, low, breakout = None, None, None
    if not full.iloc[n]:
        state = "半日市 · 只观察"
    elif hit:
        state, kind, low, breakout = "放量突破已确认", "突破", setup["support"], date
    else:
        for i in range(n-1, max(204, n-11), -1):
            if not full.iloc[i] or bars.Close.iloc[i] <= bars.Close.iloc[i-1]:
                continue
            prev, confirmed, _ = at(i)
            if not confirmed:
                continue
            pivot = prev["pivot"]
            post = bars.iloc[i+1:]
            if (post.Close < pivot*.99).any() or (post.Low <= prev["support"]).any():
                break
            setup, breakout = prev, daystr(bars.index[i])
            state = "已突破，观察回踩支撑"
            near = abs(day.Low/pivot-1) <= .01 and day.Low <= pivot < day.Close and day.Close > day.Open
            dry = ratio < 1 and (post.Volume.loc[full.reindex(post.index)] < bars.Volume.iloc[i]).all()
            if near and dry:
                state, kind, low = "回踩支撑已确认", "回踩", float(post.Low.min())
            break
    return {**setup, "state": state, "entry_kind": kind, "entry_low": low, "breakout_date": breakout,
            "as_of": date, "close": float(day.Close), "breakout_volume_ratio": ratio,
            "evaluation_pivot": today_setup["pivot"], "avg20": today_setup["avg20"], "avg20_range": today_setup["avg20_range"],
            "strong_volume": bool(full.iloc[n] and ratio >= 1.5),
            "resistance": prior_resistance(bars, setup["pivot"], breakout or date)}
