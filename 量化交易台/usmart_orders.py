"""Manual regular-session US limit orders on uSMART HK."""
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from copy import deepcopy
from decimal import Decimal

import requests

from usmart_account import (DETAIL, MODIFY, PLACE, QUANTITY, TODAY, AccountError,
                            BrokerReplyError, amount, open_trade_session)
from usmart_profile import ledger_scope, load_profile, profile_path
from usmart_order_detail import STATES, TERMINAL, detail, positive_id
from vcp_ticket import verify_preview
from rotation_plan import setup_ledger


def ticket(fields):
    symbol = str(fields.get("symbol", "")).strip().upper().removesuffix(".US")
    side = fields.get("side")
    qty = str(fields.get("qty", ""))
    price = str(fields.get("price", ""))
    if not re.fullmatch(r"[A-Z]{1,6}([.-][A-Z])?", symbol) or side not in ("buy", "sell"):
        raise AccountError("请填写美股代码并选择买入或卖出。")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", qty):
        raise AccountError("请输入正整数股数。")
    if not re.fullmatch(r"(0|[1-9][0-9]{0,7})(\.[0-9]{1,4})?", price) or Decimal(price) <= 0:
        raise AccountError("请输入有效美元限价，最多四位小数。")
    return {"symbol": symbol, "side": side, "qty": int(qty), "price": price}


class BrokerConnection:
    def __init__(self):
        self.key = self.http = self.request = self.encrypt = None

    def profile(self):
        fields = load_profile()
        if not fields:
            raise AccountError("请先到 uSMART 账户页保存本机登录资料。")
        scope = ledger_scope(fields)
        return scope, "登录账号尾号 " + fields["login"][-4:], fields

    def connect(self, fields):
        key = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).digest()
        if key != self.key:
            self.close()
            self.http = requests.Session()
            self.http.trust_env = False
            try:
                self.request, self.encrypt = open_trade_session(fields, self.http)
            except Exception:
                self.close()
                raise
            self.key = key

    def close(self):
        if self.http:
            self.http.close()
        self.key = self.http = self.request = self.encrypt = None


class TradeDesk:
    def __init__(self, db=None, broker=None, clock=time.time):
        self.db = db
        self.broker = broker or BrokerConnection()
        self.clock = clock
        self.lock = threading.Lock()
        self.previews = {}
        self.check_vcp = None
        self.rotation = None

    def database(self):
        path = self.db or profile_path().with_name("manual-orders.sqlite3")
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS orders
            (serial TEXT PRIMARY KEY, scope TEXT NOT NULL, created REAL NOT NULL, action TEXT NOT NULL,
             symbol TEXT NOT NULL, side TEXT NOT NULL, qty INTEGER NOT NULL, price TEXT NOT NULL,
             broker_id TEXT, state TEXT NOT NULL, note TEXT NOT NULL)""")
        db.execute("CREATE TABLE IF NOT EXISTS vcp_entries(scope TEXT, signal TEXT, serial TEXT, PRIMARY KEY(scope,signal))")
        db.execute("""CREATE TABLE IF NOT EXISTS order_details
            (serial TEXT PRIMARY KEY, broker_status TEXT, filled INTEGER, avg TEXT, plan TEXT, checked REAL)""")
        setup_ledger(db)
        return db

    def handle(self, action, data):
        with self.lock:
            scope, account, fields = self.broker.profile()
            if action == "journal":
                broker_id = data.get("broker_id")
                lookup = ""
                params = [scope]
                if broker_id is not None:
                    if not positive_id(broker_id):
                        raise AccountError("券商委托编号无效。")
                    lookup = " AND o.broker_id=? AND o.action='place'"
                    params.append(broker_id)
                with closing(self.database()) as db:
                    rows = db.execute("""SELECT o.serial,o.action,o.symbol,o.side,o.qty,o.price,o.broker_id,o.state,o.note,o.created,
                        d.filled,d.avg,d.plan,d.checked,v.signal,r.month AS rotation_month,r.rule AS rotation_rule
                        FROM orders o LEFT JOIN order_details d USING(serial)
                        LEFT JOIN vcp_entries v ON v.serial=o.serial AND v.scope=o.scope
                        LEFT JOIN rotation_orders r ON r.serial=o.serial AND r.scope=o.scope
                        WHERE o.scope=?""" + lookup + " ORDER BY created DESC LIMIT 100", params)
                    return {"rows": [{**dict(r), "plan": json.loads(r["plan"]) if r["plan"] else None}
                                     for r in rows]}
            self.broker.connect(fields)
            try:
                if action == "preview":
                    return self.preview(scope, account, data)
                if action == "confirm":
                    return self.confirm(scope, data)
                if action == "today":
                    return self.today(data.get("page", 1))
                if action == "reconcile":
                    return self.reconcile(scope, data.get("serial"))
                raise AccountError("未知交易操作。")
            except BrokerReplyError as exc:
                if exc.code == 300101:
                    self.broker.close()
                raise

    def capacity(self, order):
        reply = self.broker.request(QUANTITY, {"exchangeType": 5, "stockCode": order["symbol"],
                                    "entrustProp": "0", "entrustPrice": float(order["price"])})
        key = "cashEnableIntAmount" if order["side"] == "buy" else "saleEnableIntAmount"
        value = amount(reply.get(key)) if isinstance(reply, dict) else None
        if value is None or Decimal(value) < 0 or Decimal(value) != int(Decimal(value)):
            raise AccountError("券商未返回可核对的现金可买或持仓可卖整股数。")
        maximum = int(Decimal(value))
        if order["qty"] > maximum:
            raise AccountError(f"委托数量超过券商当前可用的 {maximum} 股。")
        return maximum

    def today(self, page):
        if type(page) is not int or not 1 <= page <= 10000:
            raise AccountError("订单页码无效。")
        reply = self.broker.request(TODAY, {"exchangeType": 5, "pageNum": page, "pageSize": 25})
        if not isinstance(reply, dict) or not isinstance(reply.get("list"), list):
            raise AccountError("今日委托列表格式异常。")
        rows = []
        for r in reply["list"]:
            if not isinstance(r, dict) or str(r.get("exchangeType")) != "5":
                raise AccountError("今日委托返回了无法核对的市场。")
            side = {"0": "buy", "1": "sell"}.get(str(r.get("entrustType")))
            broker_id = positive_id(r.get("entrustId"))
            rows.append({"id": broker_id, "symbol": r.get("stockCode"), "side": side,
                         "qty": amount(r.get("entrustAmount")), "price": amount(r.get("entrustPrice")),
                         "filled": amount(r.get("businessAmount")), "avg": amount(r.get("businessAveragePrice")),
                         "time": r.get("createTime"), "status": r.get("statusName"),
                         "cancelable": bool(broker_id and side and str(r.get("status")) in ("1","2","3","11")
                            and str(r.get("flag")) == "0" and str(r.get("entrustProp")) == "0"
                            and str(r.get("sessionType")) == "0")})
        total = reply.get("total")
        more = page * 25 < int(total) if str(total).isdigit() else len(rows) == 25
        return {"rows": rows, "page": page, "more": more}

    def cancel_ticket(self, broker_id, page):
        if not positive_id(broker_id):
            raise AccountError("委托编号无效。")
        row = next((r for r in self.today(page)["rows"] if r["id"] == broker_id), None)
        if not row or not row["cancelable"]:
            raise AccountError("该笔委托状态已变化，请刷新今日委托。")
        raw_qty = row["qty"]
        if raw_qty is None or Decimal(raw_qty) != int(Decimal(raw_qty)):
            raise AccountError("无法核对委托股数。")
        return {**ticket({**row, "qty": int(Decimal(raw_qty)), "price":
                          format(Decimal(row["price"]).normalize(), "f") if row["price"] else ""}),
                "broker_id": broker_id, "page": page}

    def preview(self, scope, account, data):
        action = data.get("action")
        if "rotation" in data and (not self.rotation or action!="place" or "vcp" in data
                or not isinstance(data["rotation"],dict) or set(data["rotation"])!={"plan_id","symbol"}):
            raise AccountError("无法核实月度调仓草稿。")
        if action == "place":
            order = ticket(data)
            maximum = self.capacity(order)
        elif action == "cancel":
            order = self.cancel_ticket(data.get("id"), data.get("page", 1))
            maximum = None
        else:
            raise AccountError("请选择委托操作。")
        rotation = self.rotation.review(self,scope,order,data["rotation"]) if "rotation" in data else None
        strategy=None
        if 'vcp' in data:
            if not isinstance(data['vcp'],dict) or action!='place' or not self.check_vcp: raise AccountError('无法核实 VCP 草稿。')
            strategy=self.check_vcp(order,data['vcp'])
            with closing(self.database()) as db:
                if db.execute('SELECT 1 FROM vcp_entries WHERE scope=? AND signal=?',(scope,strategy['signal_id'])).fetchone():
                    raise AccountError('本账户已提交过这根日线的 VCP 买单，请核对委托记录。')
        now = self.clock()
        self.previews = {k: v for k, v in self.previews.items() if v[0] > now}
        token = secrets.token_urlsafe(32)
        expires = min(now+60,rotation["valid_until"]) if rotation else now+60
        self.previews[token] = (expires, scope, action, order, deepcopy(strategy), deepcopy(rotation))
        return {"vcp": strategy, "rotation":rotation, "token": token, "account": account, "action": action, **order, "maximum": maximum,
                "value": format(Decimal(order["price"]) * order["qty"], "f")}

    def confirm(self, scope, data):
        item = self.previews.pop(str(data.get("token")), None)
        if not item or item[0] <= self.clock() or item[1] != scope:
            raise AccountError("预览已使用、过期或账户已变化，请重新预览。")
        _, _, action, order, strategy, rotation = item
        if rotation:
            rotation = self.rotation.review(self,scope,order,rotation)
        if strategy:
            try:
                current = self.check_vcp(order, strategy, refresh=True)
            except AccountError as exc:
                raise AccountError(f"{exc} 请重新预览。") from exc
            verify_preview(strategy, current)
            strategy = current
        password = data.get("password")
        if not isinstance(password, str) or not 0 < len(password) <= 128:
            raise AccountError("请在交易台输入盈立交易密码。")
        encrypted = self.broker.encrypt(password)
        broker_id = order.get("broker_id")
        serial = str(10**18 + secrets.randbelow(8*10**18))
        if action == "place":
            self.capacity(order)
            url = PLACE
            payload = {"serialNo": int(serial), "exchangeType": 5, "stockCode": order["symbol"],
                       "entrustType": int(order["side"] == "sell"), "entrustProp": "0",
                       "entrustPrice": float(order["price"]), "entrustAmount": order["qty"], "sessionType": 0}
        else:
            if self.cancel_ticket(broker_id, order["page"]) != order:
                raise AccountError("原委托已变更，请刷新后重新预览。")
            url = MODIFY
            payload = {"entrustId": int(broker_id), "actionType": 0, "entrustAmount": 0, "entrustPrice": 0}
        with closing(self.database()) as db:
            # Commit the intent before transmission, including across multiple dashboard processes.
            with db:
                db.execute("BEGIN IMMEDIATE")
                if self.clock() >= item[0]:
                    raise AccountError("复核期间预览已过期，请重新预览。")
                if strategy and self.clock() >= strategy["valid_until"]:
                    raise AccountError("复核期间报价或交易时段已过期，请重新预览。")
                if rotation and self.clock() >= rotation["valid_until"]:
                    raise AccountError("轮动报价已过期，请重新生成清单。")
                pending = db.execute("""SELECT serial FROM orders WHERE scope=? AND action=?
                    AND symbol=? AND side=? AND
                    ((action='place' AND state='unknown') OR
                     (action='cancel' AND broker_id=? AND state IN ('unknown','ack')))""",
                    (scope, action, order["symbol"], order["side"], broker_id or "")).fetchone()
                if pending:
                    raise AccountError("上一笔相同方向的请求尚待核对，请先在委托记录中查回。")
                if strategy:
                    try: db.execute('INSERT INTO vcp_entries VALUES (?,?,?)',(scope,strategy['signal_id'],serial))
                    except sqlite3.IntegrityError: raise AccountError('这根日线的买单已经提交，请核对委托记录。')
                if rotation:
                    self.rotation.commit_guard(db,scope,serial,rotation)
                db.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (serial, scope, self.clock(), action, order["symbol"], order["side"], order["qty"],
                            order["price"], broker_id, "unknown", "结果待核对，请按流水查回。"))
                if strategy:
                    db.execute("INSERT INTO order_details(serial,plan) VALUES (?,?)",
                               (serial, json.dumps(strategy, ensure_ascii=False, allow_nan=False)))
            note = "券商回报未确认，请按流水查回。"
            state = "unknown"
            try:
                reply = self.broker.request(url, {**payload, "password": encrypted}, serial)
                if (isinstance(reply, dict) and positive_id(reply.get("entrustId"))
                        and (not broker_id or positive_id(reply["entrustId"]) == broker_id)):
                    broker_id = positive_id(reply["entrustId"])
                    state = "ack"
                    label = "撤单申请已受理" if action == "cancel" else "委托已受理"
                    if action == "place" and reply.get("status") is not None:
                        state = STATES.get(str(reply["status"]), "unknown")
                        label = "券商委托回报" if state != "unknown" else "委托状态待核对"
                    if str(reply.get("status")) in ("-1", "8"):
                        state, label = "rejected", "券商未执行此请求"
                    note = label + " · " + str(reply.get("statusName") or "待核对状态")
            except BrokerReplyError as exc:
                note = str(exc)
                # Reserve ambiguous/duplicate replies for reconciliation. These are documented rejections.
                if exc.code in (300101, 406472, 410200):
                    state = "rejected"
                else:
                    note += " 请核对券商记录。"
                if exc.code == 300101:
                    self.broker.close()
            except AccountError:
                pass
            with db:
                db.execute("""UPDATE orders SET broker_id=?, state=?, note=? WHERE serial=? AND state='unknown'
                    AND NOT EXISTS (SELECT 1 FROM order_details d WHERE d.serial=orders.serial AND broker_status IS NOT NULL)""",
                           (broker_id,state,note,serial))
                receipt = db.execute("SELECT serial,state,note AS message,broker_id FROM orders WHERE serial=?",
                                     (serial,)).fetchone()
        return {**dict(receipt), "vcp": strategy, "rotation":rotation}

    def reconcile(self, scope, serial):
        with closing(self.database()) as db:
            row = db.execute("SELECT * FROM orders WHERE scope=? AND serial=?", (scope, serial)).fetchone()
            if not row:
                raise AccountError("未找到该账户的本机委托记录。")
            params = {"entrustId": int(row["broker_id"])} if row["broker_id"] else {"serialNo": int(row["serial"])}
            reply = self.broker.request(DETAIL, params)
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""SELECT o.*,d.filled,d.avg,d.broker_status FROM orders o
                    LEFT JOIN order_details d USING(serial) WHERE scope=? AND o.serial=?""", (scope, serial)).fetchone()
                broker_id, status, broker_state, note, filled, avg = detail(row, reply)
                if row["action"] == "place" and db.execute("""SELECT 1 FROM orders WHERE scope=? AND action='place'
                        AND broker_id=? AND serial<>?""", (scope, broker_id, serial)).fetchone():
                    raise AccountError("该券商编号已关联其他本机委托，请核对券商记录。")
                previous = STATES.get(row["broker_status"])
                if previous == "canceled" and row["filled"]:
                    previous = "partial_canceled"
                if row["action"] == "place" and previous is None:
                    previous = row["state"]
                # A cancellation can be reported first without its executed quantity.
                enriched_cancel = previous == "canceled" and broker_state == "partial_canceled"
                if (previous in TERMINAL and previous != broker_state and not enriched_cancel
                        or previous == "partial" and broker_state in ("ack", "unknown", "rejected")
                        or row["filled"] is not None and filled is not None and filled < row["filled"]):
                    raise AccountError("券商明细与已核实状态冲突，保留原记录，请重新查回。")
                if filled is None:
                    if row["filled"] is not None:
                        if (broker_state in ("ack", "rejected") and row["filled"] > 0
                                or broker_state == "filled" and row["filled"] != row["qty"]
                                or broker_state in ("partial", "partial_canceled") and not 0 < row["filled"] < row["qty"]):
                            raise AccountError("缺少与最新状态相符的累计成交数量，请重新查回。")
                    filled = row["filled"]
                if filled == row["filled"] and avg is None:
                    avg = row["avg"]
                state = broker_state
                if row["action"] == "cancel" and broker_state not in TERMINAL:
                    if row["state"] == "rejected":
                        state, note = "rejected", "撤单请求此前被拒。原委托仍需核对 · " + reply["statusName"]
                    else:
                        state = "unknown"
                db.execute("UPDATE orders SET broker_id=?,state=?,note=? WHERE serial=?", (broker_id,state,note,serial))
                db.execute("""INSERT INTO order_details(serial,broker_status,filled,avg,checked) VALUES (?,?,?,?,?)
                    ON CONFLICT(serial) DO UPDATE SET broker_status=excluded.broker_status,
                    filled=excluded.filled,avg=excluded.avg,checked=excluded.checked""",
                    (serial,status,filled,avg,self.clock()))
        return {"message": note, "state": state, "broker_id": broker_id, "filled": filled, "avg": avg}
