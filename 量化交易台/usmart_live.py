"""One shared, in-memory polling session for a running local trading panel."""
from collections import deque
from concurrent.futures import Future, FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from queue import LifoQueue
from threading import Event, Lock, Thread
from time import monotonic
from zoneinfo import ZoneInfo

import requests

from usmart_account import ASSETS, QUOTES, KLINE, AccountError, BrokerReplyError, recorded_snapshot, amount, open_read_session
from usmart_profile import ProfileError, ledger_scope, load_profile, profile_path

SYMBOLS = ("TQQQ", "QQQ")
QUOTE_LIMIT = 120
QUOTE_SECONDS = 60 / QUOTE_LIMIT
QUOTE_WORKERS = 4
ACCOUNT_SECONDS = 30


class ReaderInUse(AccountError):
    pass


@contextmanager
def live_lease():
    """Panels opened on different ports share the current user's quote allowance."""
    import msvcrt
    path = profile_path().with_name("live-poll.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ReaderInUse("另一个本机交易台已在持续读取，请使用正在运行的交易台。") from None
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


class ReadTransport:
    def __init__(self, assets, quote_sessions):
        self.assets = assets
        self.quotes = LifoQueue()
        for session in quote_sessions:
            self.quotes.put(session)

    def post(self, url, **kwargs):
        if url not in (QUOTES,KLINE):
            return self.assets.post(url, **kwargs)
        session = self.quotes.get()
        try:
            return session.post(url, **kwargs)
        finally:
            self.quotes.put(session)


def quote_snapshot(data, symbols=SYMBOLS):
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise AccountError("盈立没有返回可识别的美股报价。")
    quotes = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("market") != "us":
            continue
        symbol = str(row.get("symbol","")).upper().removesuffix(".US").replace(".","-")
        if symbol not in symbols:
            continue
        if symbol in quotes:
            raise AccountError("盈立重复返回同一标的的报价。")
        stamp = str(row.get("latestTime", ""))
        as_of = None
        if len(stamp) == 17 and stamp.isascii() and stamp.isdigit():
            try:
                as_of = datetime.strptime(stamp, "%Y%m%d%H%M%S%f").replace(tzinfo=ZoneInfo("America/New_York")).isoformat()
            except ValueError:
                pass
        def price(name):
            value = amount(row.get(name))
            return value if value is not None and float(value) > 0 else None
        quotes[symbol] = {"symbol":symbol, "as_of":as_of, "price":price("latestPrice"),
                          "bid":price("bidPrice"), "ask":price("askPrice"), "trading_status":row.get("trdStatus")
                          if type(row.get("trdStatus")) is int else None}
    if not quotes:
        raise AccountError("盈立未返回 TQQQ 或 QQQ 的美股报价。")
    return quotes


def empty_state(status):
    return {"status":status, "message":"", "account":None, "quotes":{}, "quote_error":"", "account_error":"",
            "quote_read_at":None}


class LiveMonitor:
    def __init__(self, profile=load_profile, connect=open_read_session, session=requests.Session,
                 quote_interval=QUOTE_SECONDS, account_interval=ACCOUNT_SECONDS, lease=live_lease):
        self._profile, self._connect, self._session = profile, connect, session
        self._quote_interval, self._account_interval = max(QUOTE_SECONDS,quote_interval), account_interval
        self._lease = lease
        self._attempts = deque(maxlen=QUOTE_LIMIT)
        self._sent = self._received = 0
        self._quote_retry = self._next_slot = self._last_result = float("-inf")
        self._lock = Lock()
        self._state = empty_state("stopped")
        self._scope = None
        self._stop = None
        self._thread = None
        self._extra = None
        self._rotation = ()
        self._rotation_until = 0.0
        self._history_pending = None
        self._history_busy = Lock()

    def history(self, symbol, start):
        # On-demand only. Dispatch through the running monitor's signed session and quota.
        from market_charts import broker_minutes
        if not self._history_busy.acquire(False):
            raise AccountError("另一笔历史查询正在进行，请稍后重试。")
        reply=Future()
        try:
            with self._lock:
                if self._state["status"]!="running" or self._stop is None or self._stop.is_set():
                    raise AccountError("请在账户页开启盈立持续读取后再查历史，或选择 Yahoo。")
                if self._quote_retry>monotonic():
                    raise AccountError("行情查询正在退避或权限受限，请稍后重试或选择 Yahoo。")
                self._history_pending=(self._stop,symbol,start,reply)
            try: data=reply.result(timeout=20)
            except TimeoutError: raise AccountError("盈立历史查询超时，请稍后重试。") from None
            return broker_minutes(data,symbol,datetime.now(timezone.utc).timestamp())
        finally:
            with self._lock:
                if self._history_pending and self._history_pending[-1] is reply: self._history_pending=None
            self._history_busy.release()

    def _read_history(self,request,job,attempt):
        stop,symbol,start,reply=job
        try:
            if stop.is_set(): raise AccountError("本次只读连接已停止。")
            data=request(KLINE,{"secuId":"us"+symbol,"type":1,"right":0,"start":start,"count":1000})
            with self._lock:
                attempt[1]=True; self._received+=1
            reply.set_result(data)
        except BrokerReplyError as exc:
            if exc.code==429:
                with self._lock: self._quote_retry=max(self._quote_retry,monotonic()+max(60,exc.retry_after or 0))
            reply.set_exception(exc)
        except Exception as exc:
            reply.set_exception(exc if isinstance(exc,AccountError) else AccountError("盈立历史查询未完成。"))

    def watch(self, symbol):
        with self._lock:
            self._extra = symbol

    def watch_rotation(self, names):
        """Use the next normal quote batch, with no extra login or request quota."""
        with self._lock:
            self._rotation = tuple(sorted(set(names)))
            self._rotation_until = monotonic() + 180

    def rotation_scope(self, ref):
        # Internal only. Never return a stable account identifier in state().
        with self._lock:
            account = self._state.get("account") or {}
            if (not self._scope or not ref or account.get("rotation_ref") != ref
                    or self._state.get("status") != "running"):
                raise AccountError("当前持仓与委托记录无法匹配，请刷新持仓。")
            return self._scope

    def state(self):
        with self._lock:
            cutoff = monotonic()-60
            recent = [ok for stamp,ok in self._attempts if stamp>cutoff]
            return {**self._state, "quote_requests_60s":len(recent), "quote_ok_60s":sum(recent),
                    "quote_requests_total":self._sent, "quote_ok_total":self._received}

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return dict(self._state)
            if self._quote_retry == float("inf"):
                self._quote_retry = float("-inf")
            self._stop = Event()
            self._state = empty_state("connecting")
            self._thread = Thread(target=self._run, args=(self._stop,), daemon=True)
            self._thread.start()
            return dict(self._state)

    def stop(self):
        with self._lock:
            if self._stop:
                self._stop.set()
            self._rotation = ()
            self._scope = None
            self._state = empty_state("stopped")
            return dict(self._state)

    def _publish(self, stop, **changes):
        with self._lock:
            if self._stop is stop and not stop.is_set():
                self._state.update(changes)

    def _login(self, http):
        fields = self._profile()
        if not all(fields.get(k) for k in ("channel","public","private","login","password")):
            raise AccountError("请先在本机账户窗口填好资料并点击「保存到本机」。")
        try:
            scope = ledger_scope(fields)
            return self._connect(fields, http), scope
        finally:
            fields.clear()

    def _next_quote_time(self):
        due = max(self._quote_retry, self._next_slot)
        if len(self._attempts) == QUOTE_LIMIT:
            due = max(due, self._attempts[0][0] + 60)
        return due

    def _reserve_quote(self):
        with self._lock:
            now = monotonic()
            if now < self._next_quote_time():
                return None
            # Keep the intended cadence despite small timer delays, and skip
            # missed slots after a longer pause. The rolling cap is independent.
            interval = self._quote_interval
            self._next_slot = max(self._next_slot + interval, now + interval - .01)
            if not self._attempts:
                self._next_slot = now + interval
            symbols = SYMBOLS+(self._extra,) if self._extra else SYMBOLS
            if now < self._rotation_until and self._rotation:
                symbols = tuple(dict.fromkeys((*symbols, *self._rotation)))
            attempt = [now,False]
            self._attempts.append(attempt)
            self._sent += 1
            return attempt, symbols

    def _finish_quote(self, stop, future, attempt, symbols):
        try:
            quotes = quote_snapshot(future.result(), symbols)
        except AccountError as exc:
            code = exc.code if isinstance(exc,BrokerReplyError) else None
            if code==401:
                raise
            if code in (403,806109):
                self._quote_retry = float("inf")
            elif code == 429:
                self._quote_retry = max(self._quote_retry, monotonic() + max(60, exc.retry_after or 0))
            elif attempt[0] >= self._last_result:
                self._quote_retry = max(self._quote_retry, monotonic() + 30)
            if self._quote_retry > monotonic():
                self._publish(stop, quote_error=str(exc), quotes={})
            return
        with self._lock:
            attempt[1] = True
            self._received += 1
            if (self._stop is not stop or stop.is_set() or attempt[0] < self._last_result
                    or monotonic() < self._quote_retry):
                return
            self._last_result = attempt[0]
            for symbol, current in quotes.items():
                previous = self._state["quotes"].get(symbol)
                if previous and previous["as_of"] and (current["as_of"] or "") < previous["as_of"]:
                    quotes[symbol] = previous
            self._state.update(quotes=quotes, quote_error="", quote_read_at=datetime.now(timezone.utc).isoformat())

    def _poll(self, stop, request):
        # In-flight quotes share one budget, independent of the account request.
        account_due = 0
        account = None
        quotes = {}
        with ThreadPoolExecutor(max_workers=QUOTE_WORKERS+1) as workers:
            while not stop.is_set():
                for future in list(quotes):
                    if future.done():
                        self._finish_quote(stop, future, *quotes.pop(future))
                if account is not None and account.done():
                    try:
                        self._publish(stop, account=recorded_snapshot(account.result()), account_error="")
                    except AccountError as exc:
                        if isinstance(exc,BrokerReplyError) and exc.code==401:
                            raise
                        self._publish(stop, account_error=str(exc))
                    account = None
                    account_due = monotonic()+self._account_interval
                if account is None and monotonic() >= account_due:
                    account = workers.submit(request, ASSETS, {"moneyType":1})
                if len(quotes) < QUOTE_WORKERS and not stop.is_set():
                    reserved = self._reserve_quote()
                    if reserved is not None:
                        attempt, symbols = reserved
                        with self._lock:
                            job=self._history_pending
                            if job and job[0] is stop: self._history_pending=None
                            else: job=None
                        if job:
                            workers.submit(self._read_history,request,job,attempt)
                        else:
                            future = workers.submit(request, QUOTES, {"secuIds":["us"+s for s in symbols]})
                            quotes[future] = attempt, symbols
                deadlines = [monotonic()+.25]
                if account is None:
                    deadlines.append(account_due)
                if len(quotes) < QUOTE_WORKERS:
                    deadlines.append(self._next_quote_time())
                timeout = max(0, min(deadlines)-monotonic())
                outstanding = list(quotes)
                if account is not None:
                    outstanding.append(account)
                if outstanding:
                    wait(outstanding, timeout=timeout, return_when=FIRST_COMPLETED)
                else:
                    stop.wait(timeout)

    def _run(self, stop):
        try:
            with self._lease(), ExitStack() as connections:
                assets = connections.enter_context(self._session())
                quotes = [connections.enter_context(self._session()) for _ in range(QUOTE_WORKERS)]
                for session in [assets, *quotes]:
                    session.trust_env = False
                http = ReadTransport(assets,quotes)
                renewed = float("-inf")
                while not stop.is_set():
                    request, scope = self._login(http)
                    with self._lock:
                        if self._stop is not stop or stop.is_set():
                            return
                        self._scope = scope
                        self._state = empty_state("running")
                    try:
                        self._poll(stop,request)
                    except BrokerReplyError as exc:
                        if exc.code!=401 or monotonic()-renewed<300:
                            raise
                        renewed=monotonic()
        except ReaderInUse as exc:
            self._publish(stop, **{**empty_state("error"), "message":str(exc), "error_code":"reader_in_use"})
        except (ProfileError, AccountError) as exc:
            self._publish(stop, **{**empty_state("error"), "message":str(exc)})
        except Exception:
            self._publish(stop, **{**empty_state("error"), "message":"持续连接中断，请检查本机网络或接入配置。"})
