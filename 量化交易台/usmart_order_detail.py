"""Decode the HK stock-order detail endpoint (status dictionary 5.1)."""
from datetime import datetime
from decimal import Decimal
import re

from usmart_account import AccountError, amount


STATES = {"-1": "rejected", "8": "rejected", "0": "filled", "3": "partial",
          "1": "ack", "2": "ack", "11": "ack", "4": "pending_cancel", "5": "pending_modify",
          "6": "canceled", "7": "partial_canceled", "61": "canceled"}
TERMINAL = {"filled", "canceled", "partial_canceled", "rejected"}


def positive_id(value):
    digits = str(value)
    return digits if re.fullmatch(r"[1-9][0-9]{0,18}", digits) and int(digits) < 2**63 else None


def latest_snapshot(reply):
    history = reply.get("appEntrustRecordDetailInfoList")
    if history is None or history == []:
        return {}
    if not isinstance(history, list) or any(not isinstance(item, dict) for item in history):
        raise AccountError("券商成交明细格式异常。")
    if len(history) == 1:
        return history[0]
    try:
        dated = [(datetime.fromisoformat(item["createTime"]), item) for item in history]
        latest = max(stamp for stamp, _ in dated)
        rows = [item for stamp, item in dated if stamp == latest]
    except (KeyError, ValueError, TypeError) as exc:
        raise AccountError("无法核实券商明细先后顺序。") from exc
    return unique_snapshot(rows)


def unique_snapshot(rows):
    snapshot = {}
    for key in ("entrustAmount", "entrustPrice", "businessAmount", "businessAveragePrice"):
        for row in rows:
            if row.get(key) is None:
                continue
            raw = amount(row[key])
            if raw is None:
                raise AccountError("券商数量或价格无效。")
            value = Decimal(raw)
            if key in snapshot and snapshot[key] != value:
                raise AccountError("券商同一时点的数量或价格不一致，请稍后重新查回。")
            snapshot[key] = value
    return {key: str(value) for key, value in snapshot.items()}


def detail(row, reply):
    if (not isinstance(reply, dict) or reply.get("stockCode") != row["symbol"]
            or str(reply.get("exchangeType")) != "5"
            or str(reply.get("entrustType")) != ("0" if row["side"] == "buy" else "1")
            or str(reply.get("sessionType", 0)) != "0"):
        raise AccountError("券商明细的标的、市场、交易时段或方向与原委托不符。")
    broker_id = positive_id(reply.get("entrustId")) if reply.get("entrustId") is not None else row["broker_id"]
    if (not broker_id or row["broker_id"] and broker_id != row["broker_id"]
            or row["action"] == "place" and reply.get("serialNo") is not None
            and str(reply["serialNo"]) != row["serial"]):
        raise AccountError("券商订单号或流水号与原委托无法核对。")
    values = unique_snapshot([latest_snapshot(reply), reply])
    qty = row["qty"]
    if (("entrustAmount" in values and Decimal(values["entrustAmount"]) != qty)
            or ("entrustPrice" in values and Decimal(values["entrustPrice"]) != Decimal(row["price"]))):
        raise AccountError("券商明细的委托股数或限价与原委托不符。")
    filled = Decimal(values["businessAmount"]) if "businessAmount" in values else None
    avg = Decimal(values["businessAveragePrice"]) if "businessAveragePrice" in values else None
    status = str(reply.get("status"))
    state = STATES.get(status, "unknown")
    if filled is not None:
        if (filled != filled.to_integral_value() or not 0 <= filled <= qty
                or state == "filled" and filled != qty
                or state in ("partial", "partial_canceled") and not 0 < filled < qty
                or state in ("ack", "rejected") and filled != 0
                or state == "canceled" and filled == qty):
            raise AccountError("券商状态与累计成交股数不一致。")
        if state == "canceled" and filled > 0:
            state = "partial_canceled"
        filled = int(filled)
    if avg is not None and (avg < 0 or avg > 0 and filled == 0):
        raise AccountError("券商均价与累计成交股数不一致。")
    label = reply.get("statusName")
    if not isinstance(label, str) or not label.strip():
        raise AccountError("券商明细缺少状态名称。")
    if state == "unknown":
        note = "未识别的券商状态，待核对 · " + label
    elif row["action"] == "cancel":
        if state in ("canceled", "partial_canceled"):
            note = "原委托剩余数量已撤销 · " + label
        elif state in ("filled", "rejected"):
            note = "原委托已结束，无可撤数量 · " + label
        else:
            note = "尚未确认撤销 · " + label
    else:
        note = "券商委托状态 · " + label
    return broker_id, status, state, note, filled, str(avg) if avg and filled else None
