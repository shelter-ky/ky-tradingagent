"""Signed uSMART HK transport. Account and quote callers use a read-only session."""
import base64
import hmac
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from decimal import Decimal, InvalidOperation
import json
import queue
import re
import secrets
import threading
import time


LOGIN = "https://open-jy.yxzq.com/user-server/open-api/login"
ASSETS = "https://open-jy.yxzq.com/asset-center-server/open-api/open-assetQuery/v1"
QUOTES = "https://open-hz.yxzq.com:8443/quotes-openservice/api/v1/realtime"
KLINE = QUOTES.rsplit("/",1)[0]+"/kline"
ORDER_BASE = "https://open-jy.yxzq.com/stock-order-server/open-api/"
PLACE, MODIFY, QUANTITY, TODAY, DETAIL = (ORDER_BASE + path for path in
    ("entrust-order", "modify-order", "trade-quantity", "today-entrust", "order-detail"))
READ_ROUTES = {ASSETS: "资产查询", QUOTES: "行情查询", KLINE:"历史K线"}
TRADE_ROUTES = {PLACE: "下单", MODIFY: "撤单", QUANTITY: "可用数量", TODAY: "今日委托", DETAIL: "委托明细"}
CURRENCIES = {"0": "CNY", "1": "USD", "2": "HKD"}
US_STOCK_BOOKS = {"21": "美股", "22": "美股日内融", "23": "美股沽空", "24": "美股碎股"}
_SESSION_SALT = secrets.token_bytes(32)


def rotation_ref(data):
    # Only compare the read session with a fresh asset response in this process.
    # Do not expose a stable login identifier or persist the broker's user ID.
    user = str(data.get("userId", ""))
    if re.fullmatch(r"[1-9][0-9]{0,19}", user):
        return hmac.digest(_SESSION_SALT, user.encode("ascii"), "sha256").hex()
    return None


class AccountError(Exception):
    """Only display messages constructed locally, never a raw broker response."""


class BrokerReplyError(AccountError):
    def __init__(self, message, code, retry_after=None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


def retry_delay(value):
    if not isinstance(value,str):
        return None
    if value.isascii() and value.isdigit() and len(value)<=10:
        return int(value)
    try:
        return max(0,(parsedate_to_datetime(value)-datetime.now(timezone.utc)).total_seconds())
    except (TypeError,ValueError,OverflowError):
        return None


def amount(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite() or abs(number.adjusted()) > 40:
        return None
    return format(number, "f")


def account_snapshot(data):
    if not isinstance(data, dict):
        raise AccountError("盈立返回的资产格式无法识别。")
    total = {k: amount(data.get(k)) for k in ("totalAssetValue", "totalCashBalance", "totalMarketValue")}
    books = data.get("assetSingleInfoRespVOS")
    if not any(v is not None for v in total.values()) and not isinstance(books, list):
        raise AccountError("查询已返回，但缺少可核对的资产字段。")
    positions = []
    us_book_seen = False
    incomplete = not isinstance(books, list)
    for book in books if isinstance(books, list) else []:
        if not isinstance(book, dict):
            incomplete = True
            continue
        business = str(book.get("multiAssetBusinessType", ""))
        if business and business not in US_STOCK_BOOKS:
            continue
        if str(book.get("fundAccountStatus")) == "2":
            continue
        rows = book.get("holdInfos")
        if not isinstance(rows, list):
            incomplete = True
            continue
        if business in US_STOCK_BOOKS:
            us_book_seen = True
        for row in rows:
            if not isinstance(row, dict):
                incomplete = True
                continue
            market = str(row.get("exchangeType", ""))
            if market and market != "5":
                continue
            if not market and business not in US_STOCK_BOOKS:
                incomplete = True
                continue
            symbol = row.get("code")
            if not isinstance(symbol, str) or not symbol.strip():
                incomplete = True
                continue
            positions.append({
                "symbol": symbol, "book": US_STOCK_BOOKS.get(business, "美股市场"),
                "currency": CURRENCIES.get(str(row.get("moneyType"))),
                "quantity": amount(row.get("curHoldNum")), "cost": amount(row.get("costPrice")),
                "value": amount(row.get("marketValue")), "unrealized": amount(row.get("holdProfit")),
                "today": amount(row.get("todayProfitDB")),
            })
    return {"status": "ok", "read_at": datetime.now(timezone.utc).isoformat(),
            "rotation_ref": rotation_ref(data),
            "currency": CURRENCIES.get(str(data.get("moneyType"))), "totals": total,
            "positions": positions, "incomplete": incomplete, "us_positions_verified": us_book_seen and not incomplete}


def rsa_key(text, private):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.exceptions import UnsupportedAlgorithm
    try:
        # Accept the portal's base64 DER and PEM with or without pasted line breaks.
        content = re.sub(r"-----(?:BEGIN|END) (?:RSA )?(?:PRIVATE|PUBLIC) KEY-----", "", text)
        der = base64.b64decode("".join(content.split()), validate=True)
        key = (serialization.load_der_private_key(der, password=None) if private
               else serialization.load_der_public_key(der))
        if not isinstance(key, rsa.RSAPrivateKey if private else rsa.RSAPublicKey):
            raise ValueError()
        return key
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise AccountError(("私钥" if private else "公钥") + "格式不正确，请复制官网显示的完整内容。") from None


def open_read_session(fields, session):
    request, _ = _open_session(fields, session, READ_ROUTES)
    return request


def open_trade_session(fields, session):
    # Recheck holdings for a draft. Preserve the asset endpoint's own headers.
    return _open_session(fields, session, {**TRADE_ROUTES, ASSETS: READ_ROUTES[ASSETS]})


def _open_session(fields, session, routes):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    import requests
    channel = fields["channel"].strip()
    login = fields["login"].strip()
    region = fields["region"].strip().lstrip("+")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", channel) or not login or not fields["password"]:
        raise AccountError("请填写渠道号、注册手机或邮箱，以及登录密码。")
    if "@" not in login and (not login.isascii() or not login.isdigit() or not re.fullmatch(r"[0-9]{1,4}", region)):
        raise AccountError("手机登录请分别填写国际区号和手机号码；邮箱登录可留空区号。")
    pub = rsa_key(fields["public"], False)
    priv = rsa_key(fields["private"], True)

    def encrypt(value):
        try:
            return base64.urlsafe_b64encode(pub.encrypt(value.encode("utf-8"), padding.PKCS1v15())).decode()
        except ValueError:
            raise AccountError("登录字段长度与公钥不匹配，请核对输入。") from None

    def post(url, payload, token=None, request_id=None):
        if url not in routes and not (url == LOGIN and token is None):
            raise AccountError("该会话不能访问此接口。")
        body = json.dumps(payload).encode()
        # HK's official Python trade demo signs the exact JSON bytes with standard Base64.
        headers = {"Content-Type":"application/json; charset=utf-8", "X-Channel":channel, "X-Lang":"1",
                   "X-Time":str(int(time.time())), "X-Request-Id":str(request_id or (10**18+secrets.randbelow(8*10**18)))}
        if url in TRADE_ROUTES:
            headers["X-Dt"] = "t4"
        if token:
            headers["Authorization"] = token
        signed = body
        encode = base64.b64encode
        if url in (QUOTES,KLINE):
            signed = (token + channel + headers["X-Lang"] + headers["X-Request-Id"] + headers["X-Time"]).encode() + body
            encode = base64.urlsafe_b64encode
        headers["X-Sign"] = encode(priv.sign(signed, padding.PKCS1v15(), hashes.MD5())).decode()
        try:
            response = session.post(url, data=body, headers=headers, timeout=(8, 15), allow_redirects=False)
            if response.status_code != 200:
                delay=retry_delay(response.headers.get("Retry-After")) if response.status_code==429 else None
                raise BrokerReplyError(f"盈立请求未成功（HTTP {response.status_code}）。", response.status_code, delay)
            reply = response.json()
        except (requests.RequestException, ValueError):
            raise AccountError("未能取得盈立的有效响应，请检查网络后再试。") from None
        code = reply.get("code") if isinstance(reply, dict) else None
        if type(code) is not int or code != 0:
            hint = {300703:"登录密码未通过，请先在 App 核实，避免重复尝试。",
                    300702:"登录暂时锁定，请先在盈立 App 处理。",
                    300705:"此账户要求验证码登录，当前入口支持渠道密码登录。",
                    300809:"盈立要求额外的短信验证，请按官方提示处理。",
                    806109:"盈立返回 806109，本次请求没有相应行情权限。"}
            label = "登录" if url == LOGIN else routes[url]
            raise BrokerReplyError(hint.get(code, f"{label}未成功，盈立返回码 {code if type(code) is int else '未知'}。")
                                   if type(code) is int else f"{label}返回了未知状态。", code)
        return reply.get("data")

    payload = {"phoneNumber":encrypt(login), "password":encrypt(fields["password"])}
    if "@" not in login:
        payload["areaCode"] = region
    auth = post(LOGIN, payload)
    token = auth.get("token") if isinstance(auth, dict) else None
    if not isinstance(token, str) or not token:
        raise AccountError("登录响应缺少有效会话。")
    return (lambda url, payload, request_id=None: post(url, payload, token, request_id)), encrypt


def recorded_snapshot(raw):
    import sqlite3
    from account_pnl import record
    from usmart_profile import ProfileError
    snapshot = account_snapshot(raw)
    try:
        record(raw, snapshot["read_at"])
    except (ValueError, OSError, ProfileError, sqlite3.Error):
        pass  # Failure to archive must not interrupt live position/quote monitoring.
    return snapshot


def read_account(fields, session):
    request = open_read_session(fields, session)
    return recorded_snapshot(request(ASSETS, {"moneyType":1}))


def local_dialog():
    import tkinter as tk
    from tkinter import ttk
    import requests
    from usmart_profile import ProfileError, forget_profile, load_profile, save_profile

    root = tk.Tk()
    root.title("盈立香港 · 正式账户只读查询")
    box = ttk.Frame(root, padding=20)
    box.grid(sticky="nsew")
    ttk.Label(box, text="读取正式账户资产与美股持仓", font=("", 14, "bold")).grid(columnspan=2, sticky="w")
    ttk.Label(box, text="本机保存的资料会自动填入。点击登录后才连接盈立。").grid(columnspan=2, sticky="w", pady=(4,12))
    try:
        saved = load_profile()
        hint = "已从当前 Windows 用户的加密存储填入资料。" if saved else "手机号和区号分开填写，可将资料保存到本机。"
    except ProfileError as exc:
        saved, hint = {}, str(exc)
    fields = {}
    for i,(name,label) in enumerate((("channel","生产渠道号"),("public","生产公钥"),("private","生产私钥"),
                                     ("login","注册手机或邮箱"),("region","手机国际区号"),("password","盈立登录密码")),2):
        ttk.Label(box,text=label).grid(row=i,column=0,sticky="w",padx=(0,12),pady=4)
        entry = ttk.Entry(box,width=40,show="●" if name in ("public","private","password") else "")
        entry.grid(row=i,column=1,sticky="ew")
        if name in saved:
            entry.insert(0,saved[name])
        fields[name] = entry
    saved.clear()
    status = tk.StringVar(value=hint)
    ttk.Label(box,textvariable=status,wraplength=395).grid(row=8,columnspan=2,sticky="w",pady=8)
    replies = queue.Queue()
    result = {"status":"cancelled"}

    def fetch(values):
        try:
            with requests.Session() as session:
                session.trust_env = False
                replies.put(read_account(values, session))
        except AccountError as exc:
            replies.put({"status":"error","message":str(exc)})
        except Exception:
            replies.put({"status":"error","message":"未能完成只读查询，请核对本机依赖和接入资料。"})
        finally:
            values.clear()

    def poll():
        try:
            reply = replies.get_nowait()
        except queue.Empty:
            root.after(100,poll)
            return
        result.update(reply)
        root.destroy()

    def submit():
        values = {k:v.get() for k,v in fields.items()}
        if any(not values[k].strip() for k in ("channel","public","private","login","password")):
            status.set("请填齐渠道号、公钥、私钥、账号及登录密码。")
            return
        button.state(["disabled"])
        save_button.state(["disabled"])
        forget_button.state(["disabled"])
        for entry in fields.values():
            entry.delete(0,"end")
            entry.state(["disabled"])
        status.set("正在向盈立香港登录并查询资产……")
        threading.Thread(target=fetch,args=(values,),daemon=True).start()
        root.after(100,poll)

    def remember():
        values = {k:entry.get() for k,entry in fields.items()}
        try:
            for key in ("public","private"):
                if values[key]:
                    rsa_key(values[key], key == "private")
            save_profile(values)
        except (AccountError, ProfileError) as exc:
            status.set(str(exc))
        else:
            status.set("已为当前 Windows 用户加密保存，下次打开会自动填入。")
        finally:
            values.clear()

    def forget():
        try:
            forget_profile()
        except ProfileError as exc:
            status.set(str(exc))
            return
        for entry in fields.values():
            entry.delete(0,"end")
        status.set("已清除本机保存的资料。")

    save_button=ttk.Button(box,text="保存到本机",command=remember)
    save_button.grid(row=9,column=0,sticky="w",pady=(0,8))
    forget_button=ttk.Button(box,text="清除已保存资料",command=forget)
    forget_button.grid(row=9,column=1,sticky="e",pady=(0,8))
    button=ttk.Button(box,text="登录并读取一次",command=submit)
    button.grid(row=10,column=1,sticky="e")
    ttk.Button(box,text="取消",command=root.destroy).grid(row=10,column=0,sticky="w")
    root.lift()
    root.attributes("-topmost",True)
    root.after(500,lambda:root.attributes("-topmost",False))
    fields["channel"].focus_set()
    root.mainloop()
    return result


if __name__ == "__main__":
    try:
        snapshot = local_dialog()
    except Exception:
        snapshot = {"status":"error","message":"无法打开本机窗口，请检查 Python 的 Tk、requests 和 cryptography 组件。"}
    print(json.dumps(snapshot, ensure_ascii=True, allow_nan=False))
