"""Loopback-only history view. Uses the account reader's asset permission."""
import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

from account_pnl import EAST, database, history, import_statement, reconcile, record
from usmart_account import ASSETS, AccountError, open_read_session
from usmart_profile import ProfileError, load_profile, profile_path

PORT = 58967
ORIGIN = f"http://127.0.0.1:{PORT}"


class AccountHistory:
    def __init__(self):
        self.lock = threading.Lock()
        self.profile_digest = self.scope = None
        self.checked_day = None

    def current(self):
        try:
            digest = hashlib.sha256(profile_path().read_bytes()).digest()
        except OSError:
            self.profile_digest = self.scope = None
            raise ValueError("请先在交易台保存并读取盈立账户。") from None
        today = datetime.now(EAST).date()
        if digest == self.profile_digest and today == self.checked_day:
            return self.scope
        self.scope = self.profile_digest = None
        fields = load_profile()
        try:
            with requests.Session() as session:
                session.trust_env = False
                raw = open_read_session(fields, session)(ASSETS, {"moneyType":1})
            if hashlib.sha256(profile_path().read_bytes()).digest() != digest:
                raise ValueError("账户资料已切换，请刷新历史记录。")
            scope = record(raw, datetime.now(timezone.utc).isoformat())
        finally:
            fields.clear()
        self.scope, self.profile_digest, self.checked_day = scope, digest, today
        return scope

    def handle(self, action, payload):
        with self.lock:
            scope = self.current()
            if action != "state" and payload.get("context") != scope:
                raise ValueError("当前账户已变化，请刷新后重新核对。")
            with database() as db:
                if action == "import":
                    import_statement(db, scope, payload["csv"])
                elif action == "flow":
                    reconcile(db, scope, payload["start"], payload["end"], payload["amount"])
                return {**history(db, scope), "context":scope}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, mime, body):
        self.send_response(code)
        self.send_header("Content-Type", mime+"; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'self' http://127.0.0.1:58964 http://127.0.0.1:58965")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != ORIGIN[7:]:
            return self.send_error(403)
        files = {"/":("账户盈亏.html","text/html"), "/history.js":("account_history.js","text/javascript"),
                 "/terminal.css":("terminal.css","text/css")}
        if self.path not in files:
            return self.send_error(404)
        name, mime = files[self.path]
        self.reply(200, mime, Path(__file__).with_name(name).read_bytes())

    def do_POST(self):
        if (self.headers.get("Host") != ORIGIN[7:] or self.headers.get("Origin") != ORIGIN
                or self.headers.get("X-History-Action")!="local" or self.headers.get_content_type()!="application/json"):
            return self.send_error(403)
        if self.path not in ("/state","/flow","/import"):
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length","0"))
            if self.headers.get("Transfer-Encoding") or not 0 < size <= 1024*1024:
                return self.send_error(413)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("请求格式有误。")
            result = self.server.reader.handle(self.path[1:], data)
            status = 200
        except (AccountError, ProfileError, ValueError) as exc:
            result, status = {"error":str(exc)}, 409
        except (OSError, sqlite3.Error, KeyError, TypeError, AttributeError, requests.RequestException):
            result, status = {"error":"历史账户读取未完成，请核对资料后重试。"}, 503
        self.reply(status,"application/json",json.dumps(result, ensure_ascii=False).encode())


def run():
    try:
        server = ThreadingHTTPServer(("127.0.0.1",PORT), Handler)
    except OSError:
        return
    with server:
        server.reader = AccountHistory()
        server.serve_forever()


if __name__ == "__main__":
    run()
