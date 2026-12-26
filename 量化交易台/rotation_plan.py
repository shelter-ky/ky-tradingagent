"""Budgeted single-strategy allocations. Plans never submit or cancel orders."""

import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from threading import RLock

from market_charts import ticker
from rotation_rank import NY, DataIssue
from usmart_account import ASSETS, TODAY, AccountError, account_snapshot, amount
from usmart_order_detail import STATES, TERMINAL

FEE = Decimal("1.00")
ZERO = Decimal(0)
MAX_PLAN_AGE = 15 * 60


def usd(x):
    return format(x.quantize(Decimal("0.01")), "f")


def number(value, *, zero=False):
    v = amount(value)
    if v is None or not (ZERO <= Decimal(v) < Decimal("1e14")) or (not zero and not Decimal(v)):
        raise AccountError("金额或股数无效。")
    return Decimal(v)


def budget_amount(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,11}(?:\.[0-9]{1,2})?", raw):
        raise AccountError("请输入正数美元预算，最多两位小数。")
    return number(raw)


def reference_prices(group):
    """Avoid a 1e-6 Yahoo float artifact costing an entire share in a trial."""
    prices = {}
    for pick in group["picks"]:
        raw = number(pick["close"])
        step = Decimal("0.0001" if raw < 1 else "0.01")
        value = raw.quantize(step, rounding=ROUND_HALF_UP)
        if value <= ZERO:
            raise AccountError("参考价格无法核实。")
        prices[pick["symbol"]] = (value, value, None)
    return prices


def number_of_shares(row):
    qty = number(row.get("quantity"), zero=True)
    if (
        qty != int(qty)
        or row.get("book") != "美股"
        or row.get("currency") not in ("USD", None)
        or qty > 999999999
    ):
        raise AccountError("仅支持普通美股整股持仓。")
    return int(qty)


def holdings(snap):
    if (
        not isinstance(snap, dict)
        or snap.get("status") != "ok"
        or snap.get("currency") != "USD"
        or snap.get("incomplete") is not False
        or snap.get("us_positions_verified") is not True
        or not snap.get("rotation_ref")
        or not isinstance(snap.get("positions"), list)
    ):
        raise AccountError("请开启持续读取，核对完整的美元账户和美股持仓。")
    positions = {}
    for p in snap["positions"]:
        try:
            symbol = ticker(p["symbol"])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise AccountError("持仓代码无法核对，请先检查账户。") from exc
        try:
            qty = number_of_shares(p)
        except AccountError:
            qty = None
        if qty == 0:
            continue
        if symbol in positions:
            qty = None  # A symbol held in multiple books must not be netted across them.
        positions[symbol] = {"qty": qty, "value": p.get("value")}
    return positions


def cash(snap):
    try:
        return number(snap["totals"]["totalCashBalance"], zero=True)
    except (AccountError, KeyError, TypeError) as exc:
        raise AccountError("美元现金缺失或为负，暂停调仓。") from exc


def fresh_account(live, now):
    snap = live.get("account")
    if live.get("status") != "running" or live.get("account_error") or not isinstance(snap, dict):
        raise AccountError("请开启盈立持续读取并等待首份完整账户。")
    try:
        dt = datetime.fromisoformat(snap["read_at"])
        if dt.tzinfo is None or not 0 <= (now - dt).total_seconds() < 90:
            raise ValueError()
    except (KeyError, TypeError, ValueError) as exc:
        raise AccountError("持仓快照已过期，请等待券商刷新。") from exc
    return snap


def regular_session(calendar, now):
    market = calendar.market_clock(now)
    if market["session"] != "REGULAR":
        return None
    for period in market["windows"]:
        if period["session"] == "REGULAR":
            start = datetime.fromisoformat(period["start"])
            end = datetime.fromisoformat(period["end"])
            if start <= now < end:
                return start, end
    return None


def quote(live, symbol, session, now):
    try:
        if live.get("status") != "running" or live.get("quote_error") or not session:
            raise ValueError()
        row = live["quotes"][symbol]
        stamp = datetime.fromisoformat(row["as_of"])
        if (
            row.get("trading_status") != 6
            or row["symbol"] != symbol
            or stamp.tzinfo is None
            or not session[0] <= stamp < session[1]
            or not 0 <= (now - stamp).total_seconds() < 60
        ):
            raise ValueError()
        bid, ask = number(row["bid"]), number(row["ask"])
        if bid > ask or bid < Decimal("0.0001"):
            raise ValueError()
        # Submitted limits use a conservative whole-cent grid for shares above $1.
        bid = bid.quantize(Decimal("0.01" if bid >= 1 else "0.0001"), rounding=ROUND_FLOOR)
        ask = ask.quantize(Decimal("0.01" if ask >= 1 else "0.0001"), rounding=ROUND_CEILING)
        return bid, ask, stamp
    except (KeyError, TypeError, ValueError, AccountError, AttributeError) as exc:
        raise AccountError(f"{symbol} 尚无最近 60 秒的常规盘可交易买卖报价。") from exc


def choose(selection, key):
    for rule in selection["strategies"]:
        if rule["id"] == key:
            return rule
    raise AccountError("请从本月四套方案中选择一套。")


def allocate(rule, budget, positions, included, prices, cash_now=None, previous_fees=ZERO):
    """Separate protected positions from the strategy. No assumed sale proceeds."""
    selected = {p["symbol"]: p for p in rule["picks"]}
    if len(selected) != 5:
        raise AccountError("五只目标股不完整。")
    if not set(included) <= positions.keys() or any(positions[s]["qty"] is None for s in included):
        raise AccountError("纳入范围有缺失、碎股、重复或非普通持仓，请重新选择。")
    protected = set(positions) - set(included)
    # Unselected overlapping names keep their 20% slot as cash.
    reserved = min(budget * len(set(selected) & protected) / 5, max(ZERO, budget - previous_fees))
    old = {s: positions[s]["qty"] for s in included}
    universe = sorted(set(included) - set(selected)) + list(selected)
    targets, values = {}, {}
    for symbol in universe:
        if symbol in protected:
            continue
        bid, ask, _ = prices[symbol]
        target = int(budget / 5 / ask) if symbol in selected else 0
        if target > 999999999:
            raise AccountError("目标股数超出整股委托范围，请核对价格和预算。")
        targets[symbol] = target
        values[symbol] = ask

    # Follow ranking order when whole shares leave less cash than estimated fees.
    def cost():
        return (
            reserved
            + previous_fees
            + sum((values[s] * n for s, n in targets.items()), ZERO)
            + FEE * sum(old.get(s, 0) != n for s, n in targets.items())
        )

    for s in reversed(targets):
        shortfall = cost() - budget
        if shortfall <= 0:
            break
        # Never manufacture a sell to pay another line's fee.
        increment = targets[s] - old.get(s, 0)
        if increment > 0:
            reduce = int((shortfall / values[s]).to_integral_value(rounding=ROUND_CEILING))
            targets[s] -= min(reduce, increment)
    if cost() > budget and any(old.get(s, 0) != n for s, n in targets.items()):
        raise AccountError("预算不足以支付调仓费用，未增加额外卖单，请检查预算与纳入范围。")
    rows = []
    for symbol in universe:
        pick = selected.get(symbol)
        if symbol in protected:
            rows.append(
                {
                    "symbol": symbol,
                    "side": "protected",
                    "held": positions[symbol]["qty"],
                    "target": None,
                    "qty": 0,
                    "fee": 0,
                    "value": "0.00",
                    "reason": "未纳入，保留该仓位，不为它买卖",
                }
            )
            continue
        held, target = old.get(symbol, 0), targets[symbol]
        diff = target - held
        side = "buy" if diff > 0 else "sell" if diff < 0 else "hold"
        bid, ask, stamp = prices[symbol]
        price = bid if side == "sell" else ask
        reason = (
            "移出本月名单"
            if not pick
            else (
                "预算不足一股"
                if not target and not held
                else "按等权降低仓位"
                if diff < 0
                else "补至等权"
                if held and diff > 0
                else "等权建仓"
                if diff > 0
                else "已达目标"
            )
        )
        rows.append(
            {
                "symbol": symbol,
                "side": side,
                "held": held,
                "target": target,
                "qty": abs(diff),
                "price": format(price, "f"),
                "mark": format(ask, "f"),
                "value": usd(price * abs(diff)),
                "fee": int(FEE if diff else 0),
                "stamp": stamp.isoformat() if stamp else None,
                "reason": reason,
            }
        )
    rows.sort(key=lambda r: {"sell": 0, "buy": 1, "hold": 2, "protected": 3}[r["side"]])
    orders = [r for r in rows if r["qty"]]
    buys = sum((Decimal(r["price"]) * r["qty"] for r in orders if r["side"] == "buy"), ZERO)
    sells = sum((Decimal(r["price"]) * r["qty"] for r in orders if r["side"] == "sell"), ZERO)
    fees = FEE * len(orders)
    unfunded = cash_now is not None and cash_now + sells - buys - fees < 0
    for row in rows:
        row["allowed"] = False
        if row["qty"] and cash_now is not None:
            if unfunded:
                row["blocked"] = "现金及纳入持仓不足，调低预算"
            elif row["side"] == "buy" and sells:
                row["blocked"] = "先核实卖出成交，再重算"
            else:
                row["allowed"] = True
    return {
        "rows": rows,
        "protected": sorted(protected),
        "included": sorted(included),
        "budget": usd(budget),
        "slice": usd(budget / 5),
        "buy": usd(buys),
        "sell": usd(sells),
        "fees": usd(fees),
        "previous_fees": usd(previous_fees),
        "reserved": usd(reserved),
        "orders": len(orders),
        "remaining": usd(max(ZERO, budget - cost())),
        "cash": usd(cash_now) if cash_now is not None else None,
        "cash_after": usd(cash_now + sells - buys - fees) if cash_now is not None else None,
        "unfunded": unfunded,
    }


def ensure_no_pending_broker(broker, symbols):
    """Check cash orders already visible at the broker, including app orders."""
    for page in range(1, 41):
        reply = broker.request(TODAY, {"exchangeType": 5, "pageNum": page, "pageSize": 25})
        rows = reply.get("list") if isinstance(reply, dict) else None
        if not isinstance(rows, list):
            raise AccountError("今日委托无法核对。")
        for row in rows:
            if not isinstance(row, dict) or str(row.get("exchangeType")) != "5":
                raise AccountError("今日委托明细不完整。")
            try:
                s = ticker(row["stockCode"])
            except (KeyError, ValueError, AttributeError) as exc:
                raise AccountError("今日委托代码无法核对。") from exc
            state = STATES.get(str(row.get("status")))
            if state not in TERMINAL and (s in symbols or str(row.get("entrustType")) != "1"):
                raise AccountError(f"{s} 有未完成或状态不明的委托，请先在今日委托核实。")
        total = str(reply.get("total"))
        if total.isdigit():
            if (page - 1) * 25 + len(rows) >= int(total):
                return
            if len(rows) != 25:
                raise AccountError("今日委托分页不完整。")
        elif len(rows) < 25:
            return
    raise AccountError("今日委托数量超出可核对范围。")


def setup_ledger(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rotation_orders(
            serial TEXT PRIMARY KEY, scope TEXT NOT NULL, month TEXT NOT NULL,
            rule TEXT NOT NULL, plan_id TEXT NOT NULL, symbol TEXT NOT NULL,
            held INTEGER NOT NULL, target INTEGER NOT NULL, budget TEXT NOT NULL,
            UNIQUE(scope, plan_id, symbol))""")


def check_ledger(db, scope, plan, current):
    linked = db.execute(
        """SELECT o.symbol, o.state, o.serial, o.side, o.qty, r.plan_id, r.held, r.target,
                                  d.filled, r.month
        FROM rotation_orders r JOIN orders o ON o.serial=r.serial AND o.scope=r.scope
        LEFT JOIN order_details d ON d.serial=o.serial WHERE r.scope=?
        AND (r.month=? OR o.state NOT IN ('filled','partial_canceled','canceled','rejected'))
        ORDER BY o.created DESC,o.rowid DESC""",
        (scope, plan["month"]),
    )
    seen = set()
    previous_fees = ZERO
    for row in linked:
        if row["state"] not in TERMINAL:
            raise AccountError(f"{row['symbol']} 的轮动委托尚未核实，请到本机委托记录查回。")
        if row["plan_id"] == plan.get("plan_id") and row["symbol"] == plan.get("symbol"):
            raise AccountError("本行已提交，请核实结果并重新生成清单。")
        sym = row["symbol"]
        if row["state"] not in ("filled", "partial_canceled"):
            continue
        if row["state"] == "partial_canceled" and (
            row["filled"] is None or not 0 < row["filled"] < row["qty"]
        ):
            raise AccountError("部分成交股数待核实。")
        previous_fees += FEE
        if sym not in seen and sym in current:
            seen.add(sym)
            done = row["qty"] if row["state"] == "filled" else row["filled"]
            expected = row["held"] + (done if row["side"] == "buy" else -done)
            if current[sym] != expected:
                raise AccountError(f"{sym} 持仓与最近成交不一致，请核实成交和账户持仓。")
    pending = db.execute(
        """SELECT symbol FROM orders WHERE scope=? AND action='place' AND state='unknown'""",
        (scope,),
    )
    for item in pending:
        if item["symbol"] in current:
            raise AccountError("该组合存在结果待核对的委托，请先查回。")
    if "previous_fees" in plan and usd(previous_fees) != plan["previous_fees"]:
        raise AccountError("当月轮动成交已变化，请重读持仓并重新生成清单。")
    return previous_fees


def reserve(db, scope, serial, context):
    db.execute(
        """INSERT INTO rotation_orders(serial,scope,month,rule,plan_id,symbol,held,target,budget)
               VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            serial,
            scope,
            context["month"],
            context["rule"],
            context["plan_id"],
            context["symbol"],
            context["held"],
            context["target"],
            context["budget"],
        ),
    )


class RotationDesk:
    """The scanner has no reference to this object. Only the local UI can create a plan."""

    def __init__(self, scanner, monitor, calendar, clock, database):
        self.scanner, self.monitor, self.calendar, self.clock = scanner, monitor, calendar, clock
        self.database = database
        self.lock = RLock()
        self.active = None

    def selected(self):
        try:
            return self.scanner.selection()
        except DataIssue as exc:
            raise AccountError(str(exc)) from exc

    def account(self):
        live = self.monitor.state()
        snap = fresh_account(live, self.clock())
        owned = holdings(snap)
        return {
            "ref": snap["rotation_ref"],
            "read_at": snap["read_at"],
            "cash": usd(cash(snap)),
            "positions": [
                {"symbol": s, "qty": row["qty"], "value": row["value"]}
                for s, row in sorted(owned.items())
            ],
        }

    def plan(self, data):
        selection = self.selected()
        if data.get("selection") != selection["id"]:
            raise AccountError("月度榜单已变化，请刷新后重新选择。")
        group = choose(selection, data.get("rule"))
        budget = budget_amount(data.get("budget"))
        include = data.get("include", [])
        if (
            not isinstance(include, list)
            or not all(isinstance(s, str) for s in include)
            or len(include) != len(set(include))
        ):
            raise AccountError("请重新选择要纳入的持仓。")
        mode = data.get("mode")
        if mode not in ("research", "account"):
            raise AccountError("请选择预算试算或持仓调仓。")
        if mode == "research" and include:
            raise AccountError("预算试算不读取持仓。")
        now = self.clock()
        stocks = {row["symbol"]: row for row in group["picks"]}
        prices = reference_prices(group)
        positions, balance, snap, reason = {}, None, {}, ""
        live_prices = False
        previous_fees = ZERO
        if mode == "account":
            live = self.monitor.state()
            snap = fresh_account(live, now)
            positions = holdings(snap)
            balance = cash(snap)
            if snap["rotation_ref"] != data.get("ref"):
                raise AccountError("账户已变化，请重新读取持仓并选择范围。")
            selected = data.get("quantities")
            if (
                not isinstance(selected, dict)
                or set(selected) != set(include)
                or any(
                    s not in positions
                    or type(selected[s]) is not int
                    or selected[s] != positions[s]["qty"]
                    for s in include
                )
            ):
                raise AccountError("纳入股数已变化，请刷新持仓，再确认范围。")
            seen = data.get("book")
            expected = {s: row["qty"] for s, row in positions.items() if s in stocks}
            if (
                not isinstance(seen, dict)
                or seen != expected
                or any(v is not None and type(v) is not int for v in seen.values())
            ):
                raise AccountError("目标股持仓已变化，请刷新持仓再核对参与范围。")
            managed = (set(stocks) - set(positions)) | set(include)
            scope = self.monitor.rotation_scope(snap["rotation_ref"])
            with self.lock:
                self.active = None
            try:
                with closing(self.database()) as db:
                    current = {s: positions.get(s, {}).get("qty", 0) for s in managed}
                    previous_fees = check_ledger(db, scope, selection, current)
            except (OSError, sqlite3.Error) as exc:
                raise AccountError("本机委托记录无法核对，请稍后重试。") from exc
            session = regular_session(self.calendar, now)
            if session and not data.get("reference_only"):
                self.monitor.watch_rotation(managed)
                try:
                    fresh = {s: quote(live, s, session, now) for s in sorted(managed)}
                except AccountError as exc:
                    return {"status": "waiting", "reason": str(exc)}
                else:
                    prices.update(fresh)
                    live_prices = True
            else:
                reason = (
                    "仅参考价试算。" if session else "当前不在常规盘。"
                ) + "目标股按信号收盘价，移出股按账户参考市值试算，交易前请重新生成。"
            if not live_prices:
                for s in sorted(set(include) - set(stocks)):
                    price = number(positions[s]["value"]) / positions[s]["qty"]
                    prices[s] = (price, price, None)
        else:
            reason = "仅按信号日收盘价试算整股分配，未读取账户，不能转为委托。"

        result = allocate(group, budget, positions, include, prices, balance, previous_fees)
        if not live_prices:
            for row in result["rows"]:
                row["allowed"] = False
        if result["unfunded"]:
            reason = "当前现金和纳入持仓不足，先调低预算。" + reason
        if live_prices and not reason:
            reason = (
                "先核实卖单成交并刷新持仓，再生成买入清单。"
                if Decimal(result["sell"]) > 0
                else "按当前卖一价计算买单，仅成交后持仓才会变化。"
            )
        payload = {
            **result,
            "status": "ok",
            "mode": mode,
            "live": live_prices,
            "note": reason,
            "rule": group["id"],
            "label": group["label"],
            "month": selection["month"],
            "first": selection["first"],
            "signal": selection["signal"],
            "selection": selection["id"],
            "generated": now.isoformat(),
            "read_at": snap.get("read_at"),
            "late": now.astimezone(NY).date().isoformat() > selection["first"],
        }
        if mode == "account":
            with self.lock:
                self.active = None
                if live_prices:
                    payload["plan_id"] = secrets.token_urlsafe(24)
                    payload["expires"] = min(now.timestamp() + MAX_PLAN_AGE, session[1].timestamp())
                    self.active = {**payload, "ref": snap["rotation_ref"], "scope": scope}
        return payload

    def _row(self, data):
        plan = self.active
        now = self.clock()
        if (
            not plan
            or plan["plan_id"] != data.get("plan_id")
            or plan["expires"] <= now.timestamp()
            or plan["selection"] != self.selected()["id"]
        ):
            raise AccountError("调仓清单已过期、被替换或跨月，请重新生成。")
        row = next((r for r in plan["rows"] if r["symbol"] == data.get("symbol")), None)
        if not row or not row["allowed"] or not row["qty"]:
            raise AccountError("这行不允许转为委托，请先核实持仓和资金。")
        return plan, row

    @staticmethod
    def _match_account(snap, plan, row):
        owned = holdings(snap)
        if plan["ref"] != snap["rotation_ref"]:
            raise AccountError("交易账户与生成清单的账户不符，请重新读取。")
        quantities = {}
        for item in plan["rows"]:
            if item["side"] == "protected":
                if item["symbol"] not in owned or owned[item["symbol"]]["qty"] != item["held"]:
                    raise AccountError("原先保留的目标股持仓已变化，请重算。")
                continue
            symbol = item["symbol"]
            actual = owned.get(symbol, {}).get("qty", 0)
            if actual != item["held"]:
                raise AccountError(f"{symbol} 持仓已变化，需刷新持仓后重算清单。")
            quantities[symbol] = actual
        if row["side"] == "buy" and cash(snap) < Decimal(plan["buy"]) + Decimal(plan["fees"]):
            raise AccountError("最新现金不足以覆盖组合剩余买单与手续费，请重算清单。")
        return quantities

    def _verify(self, plan, row):
        now = self.clock()
        live = self.monitor.state()
        snap = fresh_account(live, now)
        self._match_account(snap, plan, row)
        if self.monitor.rotation_scope(plan["ref"]) != plan["scope"]:
            raise AccountError("账户已变化，请刷新持仓。")
        session = regular_session(self.calendar, now)
        symbol = row["symbol"]
        prices = {
            r["symbol"]: quote(live, r["symbol"], session, now)
            for r in plan["rows"]
            if r["side"] != "protected"
        }
        if now.timestamp() >= plan["expires"] or any(
            not 0 <= (now - datetime.fromisoformat(r["stamp"])).total_seconds() < 60
            for r in plan["rows"]
            if r["side"] != "protected"
        ):
            raise AccountError("清单报价已过期，请重新生成。")
        group = choose(self.selected(), plan["rule"])
        # Use current marks for sizing, but keep the exact limit the user reviewed.
        fresh = allocate(
            group,
            Decimal(plan["budget"]),
            holdings(snap),
            plan["included"],
            prices,
            cash(snap),
            Decimal(plan["previous_fees"]),
        )
        if fresh["unfunded"] or any(
            (a["symbol"], a["side"], a["target"]) != (b["symbol"], b["side"], b["target"])
            for a, b in zip(fresh["rows"], plan["rows"], strict=True)
        ):
            raise AccountError("最新行情或持仓已改变目标股数或资金需求，请重算清单。")
        return prices[symbol]

    def draft(self, data):
        with self.lock:
            plan, row = self._row(data)
            self._verify(plan, row)
            return {
                **{
                    k: row[k] for k in ("symbol", "side", "qty", "price", "held", "target", "stamp")
                },
                **{
                    k: plan[k]
                    for k in ("label", "plan_id", "month", "budget", "signal", "first", "late")
                },
            }

    def review(self, desk, scope, order, data):
        """Preview and confirmation both resolve the server-side allowlist anew."""
        with self.lock:
            plan, row = self._row(data)
            if plan["scope"] != scope:
                raise AccountError("交易资料与读取持仓的账户不一致。")
            if (
                row["symbol"] != order["symbol"]
                or row["side"] != order["side"]
                or row["qty"] != order["qty"]
                or Decimal(row["price"]) != Decimal(order["price"])
            ):
                raise AccountError("股票、方向、整股数量或限价与原调仓清单不一致。")
            self._verify(plan, row)
            actual = account_snapshot(desk.broker.request(ASSETS, {"moneyType": 1}))
            quantities = self._match_account(actual, plan, row)
            ensure_no_pending_broker(desk.broker, quantities)
            bid, ask, stamp = self._verify(plan, row)
            valid = min(
                plan["expires"],
                stamp.timestamp() + 60,
                min(
                    datetime.fromisoformat(r["stamp"]).timestamp() + 60
                    for r in plan["rows"]
                    if r.get("stamp")
                ),
            )
            context = {
                "plan_id": plan["plan_id"],
                "month": plan["month"],
                "label": plan["label"],
                "signal": plan["signal"],
                "first": plan["first"],
                "late": plan["late"],
                "rule": plan["rule"],
                "budget": plan["budget"],
                "previous_fees": plan["previous_fees"],
                "valid_until": valid,
                "symbol": row["symbol"],
                "held": row["held"],
                "target": row["target"],
                "bid": str(bid),
                "ask": str(ask),
                "fee": 1,
                "stamp": stamp.isoformat(),
            }
            with closing(desk.database()) as db:
                check_ledger(db, scope, context, quantities)
            return context

    def commit_guard(self, db, scope, serial, context):
        # Called inside BEGIN IMMEDIATE, before any broker write, including across restarts.
        with self.lock:
            plan, row = self._row(context)
            self._verify(plan, row)
            quantities = {r["symbol"]: r["held"] for r in plan["rows"] if r["side"] != "protected"}
            check_ledger(db, scope, context, quantities)
            reserve(db, scope, serial, context)
            self.active = None
