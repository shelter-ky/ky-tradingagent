"""Loopback charting, monthly selections and manually confirmed US orders."""
import argparse
import importlib.util
import json
import mimetypes
import os
import re
import subprocess
import sys
from threading import Lock
import webbrowser
from datetime import datetime, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from market_charts import ticker
from vcp_ticket import ORDER_FEE_USD
from vcp_watch import stock_symbol

PANEL=Path(__file__).resolve().parent
FILES={"/":PANEL/"交易面板.html"}
FILES["/outputs/VCP自动选股/筛选报告.html"]=PANEL.parent/"outputs"/"VCP自动选股"/"筛选报告.html"
FILES["/outputs/VCP自动选股/SPY/筛选报告.html"]=PANEL.parent/"outputs"/"VCP自动选股"/"SPY"/"筛选报告.html"
for name in ("交易面板.html","terminal.css","terminal.js","orders.js","chartdesk.js","chartdesk.css",
             "rotation.js","rotation.css","回放数据.js"):
    for prefix in ("/","/量化交易台/"):
        FILES[prefix+name]=PANEL/name
LOGS=Path(os.environ.get("TRADINGAGENTS_RESULTS_DIR") or Path.home()/".tradingagents"/"logs")
REPORT_KEYS=("version","ticker","generated_at","session","action","status","reason","valid_until")
QUOTE_KEYS=("ticker","price","vwap","ema9","ema20","momentum5_pct","bar_end")
SELL_KEYS=("status","reason","sample_start","sample_end","sessions","anchor","unit_usd","sale_fee_usd","cost_bps")
OUTCOME_KEYS=("horizon","n","days","down_saved","rebound_missed","average_net","profitable")
ACCOUNT_DIALOG = Lock()


@lru_cache(maxsize=1)
def calendar_module():
    # Load only the adjacent calendar, without reading any Agent settings.
    path = PANEL.parent/"tradingagents"/"dataflows"/"vendors"/"yahoo"/"sessions.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("panel_market_calendar", path)
    calendar = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(calendar)
    except ImportError:
        return None
    return calendar if hasattr(calendar, "market_clock") else None


def calendar_reader():
    module = calendar_module()
    return module.market_clock if module else None


RUN_NAME = re.compile(r"[0-9]{8}_[0-9]{6}_[0-9a-f]{8}")


def signal_result(symbol, strategy="intraday"):
    if strategy not in ("intraday","opening0935"):
        raise ValueError("Invalid strategy")
    directory = LOGS / symbol / strategy
    try:
        with os.scandir(directory) as entries:
            runs = sorted((entry.name for entry in entries if entry.is_dir()), reverse=True)
    except FileNotFoundError:
        runs = []
    for run in runs:
        try:
            contents = (directory / run / "latest.json").read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            # The CLI creates the run before publishing its first report.
            if RUN_NAME.fullmatch(run):
                return {"report": None, "awaiting_first_report": True}
            continue
        return {"report": project_signal(json.loads(contents), symbol, strategy)}
    return {"report": None}


def latest_signal(symbol, strategy="intraday"):
    return signal_result(symbol, strategy)["report"]


def project_signal(item, symbol, strategy):
    if not isinstance(item,dict) or item.get("version")!="intraday-v1" or item.get("ticker")!=symbol:
        raise ValueError("Invalid signal")
    snapshots=item.get("snapshots")
    if not isinstance(snapshots,list) or not all(isinstance(s,dict) and isinstance(s.get("ticker"),str) for s in snapshots):
        raise ValueError("Invalid snapshots")
    report={key:item.get(key) for key in REPORT_KEYS}
    report["strategy_id"]=item.get("strategy_id","minute-trend-v1")
    if (report["strategy_id"]=="opening0935-v1") != (strategy=="opening0935"):
        raise ValueError("Mismatched strategy")
    if isinstance(item.get("opening"),dict):
        report["opening"]={key:item["opening"].get(key) for key in ("previous","target","vxn","median","vxn_date","pre")}
    if isinstance(item.get("forward_events"),list):
        records=[]
        for event in item["forward_events"][:20]:
            if not isinstance(event,dict):
                continue
            entry={k:event.get(k) for k in ("signal","bar_end","earliest","fill","qty","gap","buy_signal","buy_price","short_horizon")}
            for key in ("after15_result","closing_result"):
                if isinstance(event.get(key),dict):
                    entry[key]={k:event[key].get(k) for k in ("avoided","missed","fees","net")}
            records.append(entry)
        report["forward_events"]=records
    report["forward_note"]=item.get("forward_note")
    report["snapshots"]=[{key:s.get(key) for key in QUOTE_KEYS} for s in snapshots]
    sizing=item.get("sizing")
    if isinstance(sizing,dict):
        report["sizing"]={key:sizing.get(key) for key in ("status","missing","reason","held","available")}
        if isinstance(sizing.get("validated_allocation"),dict):
            report["sizing"]["validated_allocation"]={k:sizing["validated_allocation"].get(k) for k in ("target_quantity","delta_quantity")}
    analysis=item.get("analysis")
    impact=analysis.get("sell_impact") if isinstance(analysis,dict) else None
    if isinstance(impact,dict):
        summary={key:impact.get(key) for key in SELL_KEYS}
        rows = impact.get("rows")
        summary["rows"] = [
            {key: row.get(key) for key in OUTCOME_KEYS}
            for row in rows if isinstance(row, dict)
        ] if isinstance(rows, list) else []
        report["analysis"]={"sell_impact":summary}
    context=item.get("premarket_context")
    pre=context.get("premarket") if isinstance(context,dict) else None
    if isinstance(pre,dict):
        report["premarket_context"]={"premarket":{k:pre.get(k) for k in ("status","direction","reason")}}
    return report


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host or self.headers.get("Origin") != "http://"+host:
            self.send_error(403)
            return
        path=urlsplit(self.path).path
        if path.startswith("/trade/"):
            self.trade_request(path)
            return
        if path.startswith("/rotation/"):
            self.rotation_request(path)
            return
        if self.headers.get("X-Account-Action") != "local-dialog":
            self.send_error(403)
            return
        if path not in ("/account/read","/account/live/start","/account/live/state","/account/live/stop","/account/live/watch","/account/live/history"):
            self.send_error(404)
            return
        if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length","0") != "0":
            self.send_error(400)
            return
        if path.startswith("/account/live/"):
            action = path.rsplit("/",1)[-1]
            monitor = self.server.account_monitor
            if action=="history":
                from usmart_account import AccountError
                args=parse_qs(urlsplit(self.path).query)
                try:
                    symbol=ticker(args.get("symbol",[""])[0]); cursor=args.get("start",["0"])[0]
                    if not (cursor=="0" or (len(cursor)==17 and cursor.isascii() and cursor.isdigit())): raise ValueError("无效的历史起点。")
                    result=monitor.history(symbol,int(cursor))
                except (AccountError,ValueError) as exc:
                    return self.send_account_json({"status":"unavailable","reason":str(exc)},409)
                return self.send_account_json(result)
            if action=="watch":
                raw=parse_qs(urlsplit(self.path).query).get("symbol",[""])[0]
                try:
                    monitor.watch(stock_symbol(raw) if raw else None)
                except ValueError:
                    self.send_error(400)
                    return
                self.send_account_json({"status":"ok"})
                return
            self.send_account_json({"start":monitor.start,"stop":monitor.stop,"state":monitor.state}[action]())
            return
        if not ACCOUNT_DIALOG.acquire(blocking=False):
            self.send_error(409)
            return
        try:
            child = subprocess.run([sys.executable,"-X","utf8",str(PANEL/"usmart_account.py")],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   timeout=600,check=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            result = json.loads(child.stdout)
        except (ValueError, OSError, subprocess.SubprocessError):
            result = {"status":"error","message":"本机窗口已超时或未能启动，请重试。"}
        finally:
            ACCOUNT_DIALOG.release()
        self.send_account_json(result)

    def rotation_request(self, path):
        from usmart_account import AccountError
        desk = self.server.rotation
        if (self.headers.get("X-Rotation-Action") != "desk"
                or self.headers.get_content_type() != "application/json"):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length","0"))
            if self.headers.get("Transfer-Encoding") or not 0 < length <= 32768:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            if not isinstance(data,dict):
                raise ValueError()
        except (ValueError,RecursionError):
            return self.send_account_json({"message":"月度请求格式有误。"},400)
        try:
            if path == "/rotation/retry":
                desk.scanner.retry()
                result = desk.scanner.state()
            elif path == "/rotation/account":
                result = desk.account()
            elif path == "/rotation/reference":
                result = self.server.rotation_reference.update(desk.selected(),desk.clock(),data or None)
            elif path == "/rotation/plan":
                result = desk.plan(data)
            elif path == "/rotation/draft":
                result = desk.draft(data)
            else:
                return self.send_error(404)
        except AccountError as exc:
            return self.send_account_json({"message":str(exc)},409)
        except (ValueError,KeyError,TypeError,ArithmeticError):
            return self.send_account_json({"message":"报价或输入无法核实，未生成委托。"},409)
        return self.send_account_json(result)

    def trade_request(self, path):
        from usmart_account import AccountError
        from usmart_profile import ProfileError
        if self.headers.get("X-Trade-Action") != "manual" or self.headers.get_content_type() != "application/json":
            self.send_error(403)
            return
        action = path.removeprefix("/trade/")
        if action not in ("preview","confirm","today","journal","reconcile"):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length","0"))
            if self.headers.get("Transfer-Encoding") or not 0 < length <= 4096:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, RecursionError):
            self.send_error(400)
            return
        try:
            result = self.server.trade_desk.handle(action, data)
        except (AccountError, ProfileError) as exc:
            self.send_account_json({"message": str(exc)}, 409)
            return
        except Exception:
            self.send_account_json({"message": "交易服务未能完成。若已确认提交，请先核对今日委托和本机记录。"}, 503)
            return
        self.send_account_json(result)

    def finish_response(self, payload):
        # Switching views may abort an obsolete chart or signal request.
        # Never retry a broker operation just because the browser disconnected.
        try:
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            self.close_connection = True

    def send_account_json(self,result,status=200):
        payload=json.dumps(result,allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Length",str(len(payload)))
        self.finish_response(payload)

    def do_GET(self):
        if self.headers.get("Host")!=f"127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        path=unquote(urlsplit(self.path).path)
        if path=="/desk/version":
            return self.send_account_json({"service":"ky-chart-desk-v1","minute_history":True,"vcp_rules":"v3","order_review":2,"rotation":1})
        if path=="/rotation/state":
            return self.send_account_json(self.server.rotation.scanner.state())
        if path.startswith('/chart/') and path.count('/')==2:
            try: result=self.server.charts.read(path.rsplit('/',1)[1])
            except ValueError: return self.send_account_json({'status':'unavailable','reason':'无效的股票代码。'},400)
            if result.get('candles') and calendar_reader():
                last=datetime.fromtimestamp(result['candles'][-1][0],timezone.utc)
                result={**result,'session':calendar_reader()(last).get('session')}
            return self.send_account_json(result)
        if path.startswith("/signal/") and path.count("/")==2:
            try:
                strategy=parse_qs(urlsplit(self.path).query).get("strategy",["intraday"])[0]
                reader = calendar_reader()
                hours = reader(datetime.now(timezone.utc)) if reader else None
                symbol=path.rsplit("/",1)[1]
                if strategy=="chart":
                    if ticker(symbol)!=symbol:
                        return self.send_error(404)
                    result={"report":None}
                elif strategy=="vcp":
                    result={"vcp":{**self.server.vcp.read(stock_symbol(symbol),calendar_module()),"fee_per_order":ORDER_FEE_USD},"report":None}
                else:
                    if strategy not in ("intraday","opening0935") or ticker(symbol)!=symbol or (strategy=="opening0935" and symbol not in ("TQQQ","QQQ")):
                        self.send_error(404)
                        return
                    result=signal_result(symbol,strategy)
                payload=json.dumps({**result,"market_hours":hours},allow_nan=False).encode()
            except (OSError,ValueError,KeyError,TypeError):
                self.send_error(503)
                return
            kind="application/json"
        elif path in FILES and FILES[path].is_file():
            source=FILES[path]
            payload=source.read_bytes()
            kind={".js":"text/javascript",".html":"text/html",".css":"text/css",".csv":"text/csv"}.get(
                source.suffix,mimetypes.guess_type(source.name)[0] or "application/octet-stream")
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type",kind+"; charset=utf-8")
        self.send_header("Content-Length",str(len(payload)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.finish_response(payload)


def attach_rotation(server, *, scanner=None, clock=None):
    from rotation_market import MonthlyScanner, utcnow
    from rotation_plan import RotationDesk
    from rotation_reference import MonthlyReference
    from usmart_account import AccountError
    calendar = calendar_module()
    clock = clock or utcnow
    scanner = scanner or MonthlyScanner(calendar,clock=clock)
    reference = server.rotation_reference = MonthlyReference(scanner.root)
    def monthly_reference(selection):
        try:
            reference.update(selection,clock())
        except AccountError:
            # A corrupt preference cannot suppress otherwise complete rankings.
            # The protected reference endpoint reports the error and allows replacement.
            pass
    scanner.on_ready = monthly_reference
    server.rotation = RotationDesk(scanner,server.account_monitor,calendar,clock,server.trade_desk.database)
    server.trade_desk.rotation = server.rotation
    return scanner


if __name__=="__main__":
    from market_charts import MinuteCharts
    from usmart_live import LiveMonitor
    from usmart_orders import TradeDesk
    from vcp_watch import VcpWatch
    parser=argparse.ArgumentParser()
    parser.add_argument("--no-browser",action="store_true")
    parser.add_argument("--check",action="store_true",help="Validate the installed desk offline and exit.")
    parser.add_argument("--port",type=int,default=58964)
    args=parser.parse_args()
    if args.check:
        from rotation_market import current_window, utcnow
        from rotation_rank import RULES
        w = current_window(calendar_module(),utcnow())
        for file in ("/", "/rotation.js","/rotation.css","/terminal.js","/orders.js","/chartdesk.js"):
            if not FILES[file].is_file():
                sys.exit("缺少文件 " + file)
        print(f"月度轮动就绪 · {len(RULES)} 套方案 · {w.month} 信号日 {w.signal} · 首个交易日 {w.first}")
        sys.exit(0)
    # A legacy desktop may still own the fixed port. Leave it open and reuse the
    # upgraded desk on the maintenance port until the legacy process is closed.
    from urllib.request import urlopen
    ports = [58964,58965] if args.port==58964 else [args.port]
    free=[]
    for port in ports:
        url=f"http://127.0.0.1:{port}/"
        try:
            with urlopen(url+"desk/version",timeout=1) as r: version=json.load(r)
        except (OSError,ValueError): free.append(port);continue
        if (isinstance(version,dict) and version.get("service")=="ky-chart-desk-v1"
                and version.get("vcp_rules")=="v3" and version.get("order_review")==2 and version.get("rotation")==1):
            if not args.no_browser: webbrowser.open(url+"#rotation")
            sys.exit(0)
    for port in free:
        try: instance=ThreadingHTTPServer(("127.0.0.1",port),Handler);break
        except OSError: continue
    else: sys.exit("本机交易台端口被占用，请关闭旧版后重试。")
    with instance as server:
        subprocess.Popen([sys.executable, "-X", "utf8", str(PANEL/"account_history_service.py")],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        server.account_monitor = LiveMonitor()
        server.trade_desk = TradeDesk()
        server.vcp = VcpWatch()
        server.charts=MinuteCharts()
        from vcp_ticket import review
        def check_vcp(order, context, *, refresh=False):
            calendar = calendar_module()
            signal = server.vcp.read(stock_symbol(order['symbol']), calendar, refresh=refresh)
            return review(server.trade_desk, order, context, signal, server.account_monitor.state(), calendar)
        server.trade_desk.check_vcp = check_vcp
        scanner = attach_rotation(server)
        scanner.start()
        url=f"http://127.0.0.1:{server.server_port}/#rotation"
        print(url,flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            scanner.close()
            server.account_monitor.stop()
