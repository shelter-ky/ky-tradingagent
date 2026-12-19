"""Risk checks exclusively for user-reviewed VCP tickets; ordinary manual tickets stay independent."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from usmart_account import ASSETS, AccountError, account_snapshot
from market_charts import ticker


ORDER_FEE_USD = 1


def verify_preview(approved, current):
    fields = (('signal_id', '信号'), ('entry_kind', '买点'), ('breakout_date', '突破日期'),
              ('stop', '初始止损'), ('entry_low', '止损依据低点'), ('buffer', '止损缓冲'),
              ('pivot', '突破位'), ('risk_pct', '风险预算比例'), ('fee_per_order', '单笔手续费'),
              ('resistance', '事前阻力'), ('exit_plan', '退出计划'))

    def display(key, value):
        if value is None:
            return '无'
        if key == 'resistance':
            return f"{value['price']} 美元（{value['date']}，{'已触及' if value['crossed'] else '未触及'}）"
        if key == 'exit_plan':
            return {'resistance': '急涨到阻力时评估减半', 'trend': '持有观察突破'}[value]
        return str(value)

    changes = [f"{label} {display(key, approved[key])} → {display(key, current[key])}"
               for key, label in fields if approved[key] != current[key]]
    if changes:
        raise AccountError('计划已变化。' + '；'.join(changes) + '。请重新预览并确认。')


def positive(value):
    try:
        d=Decimal(str(value))
        if d.is_finite() and 0<d<Decimal('1e15'): return d
    except (ValueError,InvalidOperation): pass
    raise AccountError('缺少有效的正数价格、风险参数或美元账户金额。')


def flat(snap,symbol):
    if snap.get('us_positions_verified') is not True or snap.get('incomplete') is not False or not isinstance(snap.get('positions'),list): return False
    for p in snap['positions']:
        if ticker(p['symbol'])==symbol:
            try:
                if Decimal(str(p.get('quantity'))) != 0: return False
            except InvalidOperation: return False
    return True


def review(desk, order, data, signal, live, calendar):
    from datetime import timezone
    import pandas as pd
    now=datetime.fromtimestamp(desk.clock(),timezone.utc); symbol=order['symbol']; key=data.get('signal_id')
    if (order['side']!='buy' or not signal or signal.get('status')!='ok' or signal.get('next_full') is not True or signal.get('symbol')!=symbol or signal.get('rule')!='vcp-close-entry-v3' or
        signal.get('entry_kind') not in ('突破','回踩') or key!=symbol+':'+signal['as_of'] or
        not datetime.fromisoformat(signal['confirmed_at'])<=now<datetime.fromisoformat(signal['expires_at'])):
        raise AccountError('VCP 收盘信号已失效或标的不符，请返回看图。')
    clock=calendar.market_clock(now); regular=next((w for w in clock['windows'] if w['session']=='REGULAR'),None)
    if not regular or clock['session']!='REGULAR' or calendar.session_close(pd.Timestamp(clock['trade_date'])).hour!=16:
        raise AccountError('草稿已保留；仅在正常全天交易日的常规盘按当前卖一价复核。')
    quote=live.get('quotes',{}).get(symbol) or {}; stamp=quote.get('as_of')
    if (live.get('status')!='running' or live.get('quote_error') or not stamp or
        not datetime.fromisoformat(regular['start'])<=datetime.fromisoformat(stamp)<datetime.fromisoformat(regular['end']) or
        not 0<=(now-datetime.fromisoformat(stamp)).total_seconds()<60):
        raise AccountError('缺少当前常规盘的盈立卖一报价；请开启持续读取后再预览。')
    valid_until = min(datetime.fromisoformat(stamp).timestamp() + 60,
                      datetime.fromisoformat(regular['end']).timestamp(),
                      datetime.fromisoformat(signal['expires_at']).timestamp())
    ask=positive(quote.get('ask')); limit=positive(order['price']); pivot=positive(signal['pivot'])
    if min(ask,limit)<=pivot: raise AccountError('当前卖一或限价已不高于突破位，请重新评估。')
    stop=positive(signal['entry_low'])-positive(data.get('buffer')); per=limit-stop; budget=positive(data.get('risk_pct'))
    if stop<=0 or per<=0 or budget>100: raise AccountError('止损、限价或风险比例无效。')
    plan = data.get("exit_plan", "resistance")
    if plan not in ("resistance", "trend"):
        raise AccountError("未知的退出计划。")
    level = signal.get("resistance")
    target = positive(level["price"]) if level else None
    if ask <= stop:
        raise AccountError("当前卖一低于计划止损。")
    if plan == "resistance" and target and (level["crossed"] or max(ask, limit) >= target):
        raise AccountError("原阻力已被到达，首段空间不足，等回踩或重新评估持有突破计划。")
    rr_ask = (target - ask) / (ask - stop) if target else None
    rr_limit = (target - limit) / per if target else None
    snap=account_snapshot(desk.broker.request(ASSETS,{'moneyType':1}))
    if not flat(snap,symbol) or snap['currency']!='USD': raise AccountError('不能核实美元账户空仓，暂停本次 VCP 买单。')
    nav=positive(snap['totals']['totalAssetValue']); cash=positive(snap['totals']['totalCashBalance']); qty=order['qty']
    estimated_loss = qty * per + 2 * ORDER_FEE_USD
    if estimated_loss > nav * budget / 100:
        raise AccountError('预计止损损失（含买卖两单手续费）超过风险预算。')
    if qty * limit + ORDER_FEE_USD > cash:
        raise AccountError('可用现金不足以支付限价买入金额和手续费。')
    return {'exit_plan': plan, 'resistance': dict(level) if level else None, 'entry_kind': signal['entry_kind'],
            'breakout_date': signal.get('breakout_date'), 'entry_low': format(positive(signal['entry_low']).normalize(), 'f'),
            'pivot': format(pivot.normalize(), 'f'), 'rr_ask': str(rr_ask) if target else None,
            'rr_limit': str(rr_limit) if target else None, 'signal_id': key, 'buffer': str(data['buffer']),
            'risk_pct': str(budget), 'stop': format(stop.normalize(), 'f'), 'per_share': str(per),
            'ask': str(ask), 'quote_as_of': stamp, 'valid_until': valid_until,
            'estimated_loss': str(estimated_loss), 'fee_per_order': ORDER_FEE_USD}
