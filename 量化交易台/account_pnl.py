"""Private daily account observations and reconciled USD statement history."""
import csv
import hashlib
import io
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from usmart_profile import profile_path

EAST = ZoneInfo("America/New_York")


def cents(value):
    try:
        n = Decimal(str(value).strip())
        if n.is_finite() and abs(n) < Decimal("1e14"):
            return int((n * 100).to_integral_value(rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        pass
    raise ValueError("金额须为有效美元数值。无外部资金流请明确填 0。")


@contextmanager
def database(path=None):
    path = path or profile_path().with_name("account-history.sqlite3")
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS nav(scope TEXT, day TEXT, stamp TEXT, nav INTEGER,
                PRIMARY KEY(scope, day));
            CREATE TABLE IF NOT EXISTS flow(scope TEXT, start TEXT, end TEXT, amount INTEGER,
                PRIMARY KEY(scope, start, end));
            CREATE TABLE IF NOT EXISTS statement(scope TEXT, day TEXT, opening INTEGER,
                closing INTEGER, flow INTEGER, PRIMARY KEY(scope, day));
        """)
        with db:
            yield db


def record(raw, stamp, path=None):
    uid = raw.get("userId")
    if not re.fullmatch(r"[1-9][0-9]*", str(uid)) or str(raw.get("moneyType")) != "1":
        raise ValueError("缺少可核实的账户标识或美元口径。")
    scope = hashlib.sha256(("usmart-hk:" + str(uid)).encode()).hexdigest()
    dt = datetime.fromisoformat(stamp)
    if dt.tzinfo is None:
        raise ValueError("净值采样缺少时区。")
    with database(path) as db:
        db.execute("INSERT OR IGNORE INTO nav VALUES(?,?,?,?)",
                   (scope, dt.astimezone(EAST).date().isoformat(), stamp, cents(raw.get("totalAssetValue"))))
    return scope


def history(db, scope):
    nav = [dict(r) for r in db.execute("SELECT day,stamp,nav FROM nav WHERE scope=? ORDER BY day", (scope,))]
    flows = {(r["start"], r["end"]): r["amount"] for r in db.execute("SELECT * FROM flow WHERE scope=?", (scope,))}
    for prev, curr in zip(nav, nav[1:]):
        curr["start"] = prev["stamp"]
        curr["flow"] = flows.get((prev["stamp"], curr["stamp"]))
        if curr["flow"] is not None:
            curr["pnl"] = curr["nav"] - prev["nav"] - curr["flow"]
    statements = [dict(r) for r in db.execute(
        "SELECT day,opening,closing,flow,closing-opening-flow AS pnl FROM statement WHERE scope=? ORDER BY day", (scope,))]
    return {"observations": nav, "statements": statements}


def reconcile(db, scope, start, end, amount):
    row = db.execute("""SELECT a.stamp FROM nav a JOIN nav b ON a.scope=b.scope
        WHERE a.scope=? AND a.stamp=? AND b.stamp=? AND a.day<b.day AND NOT EXISTS
        (SELECT 1 FROM nav n WHERE n.scope=a.scope AND n.day>a.day AND n.day<b.day)""", (scope, start, end)).fetchone()
    if not row:
        raise ValueError("请选择本账户相邻的两次采样。")
    db.execute("INSERT OR REPLACE INTO flow VALUES(?,?,?,?)", (scope, start, end, cents(amount)))


def import_statement(db, scope, content):
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
    headers = {"日期":"date","币种":"currency","期初净值":"opening_nav","期末净值":"closing_nav","净入金":"net_external_flow"}
    keys = [headers.get(h.strip(), h.strip()) for h in reader.fieldnames or []]
    if len(keys)!=5 or set(keys)!=set(headers.values()):
        raise ValueError("表头须为 日期,币种,期初净值,期末净值,净入金")
    reader.fieldnames = keys
    rows = {}
    for i, row in enumerate(reader, 2):
        try:
            day = date.fromisoformat(row["date"].strip())
            if day > datetime.now(EAST).date() or row["currency"].strip().upper() != "USD" or None in row:
                raise ValueError()
            values = tuple(cents(row[k]) for k in ("opening_nav","closing_nav","net_external_flow"))
            if day in rows and rows[day] != values:
                raise ValueError()
            rows[day] = values
        except (KeyError, ValueError, AttributeError):
            raise ValueError(f"第 {i} 行日期、币种、金额或重复记录有误，整份未导入。") from None
    if not rows:
        raise ValueError("文件没有日结记录。")
    db.execute("BEGIN IMMEDIATE")
    for day, values in rows.items():
        old = db.execute("SELECT opening,closing,flow FROM statement WHERE scope=? AND day=?", (scope, day.isoformat())).fetchone()
        if old and tuple(old) != values:
            raise ValueError(f"{day} 与已保存的日结记录冲突，整份未导入。")
    db.executemany("INSERT OR IGNORE INTO statement VALUES(?,?,?,?,?)",
                   [(scope, day.isoformat(), *values) for day, values in rows.items()])
