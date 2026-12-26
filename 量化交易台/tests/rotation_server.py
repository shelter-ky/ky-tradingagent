"""Local browser fixture using the production HTTP handlers. No external accounts."""

import os
import sys
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        where = args[1][0] if event == "socket.connect" else args[0]
        if where not in ("localhost", "127.0.0.1", "::1"):
            raise RuntimeError("Offline test fixture")


def main():
    sys.addaudithook(offline)
    from test_rotation import CAL, NOW, NY, Environment, MonthlyScanner, Quotes, serve

    with TemporaryDirectory() as temp:
        os.environ["LOCALAPPDATA"] = temp
        e = Environment(Path(temp))
        past = MonthlyScanner(
            CAL, e.scanner.root, Quotes(), lambda: datetime(2026, 11, 2, 10, tzinfo=NY)
        )
        past.tick()
        e.scanner = MonthlyScanner(CAL, e.scanner.root, Quotes(), lambda: e.now)
        e.scanner.tick()
        e.hk.set_positions(OLD="4", QQQ="50", XAB="3")
        e.refresh()
        e.monitor.start = e.monitor.stop = lambda: e.monitor.state()
        with ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler) as server:
            server.trade_desk = e.trade
            server.account_monitor = e.monitor
            server.charts = SimpleNamespace(
                read=lambda s: {
                    "status": "ok",
                    "symbol": s,
                    "candles": [
                        [int(NOW.timestamp()) - 120, 100, 101, 98, 99, 10],
                        [int(NOW.timestamp()) - 60, 99, 102, 99, 101, 80],
                    ],
                }
            )
            server.vcp = SimpleNamespace(
                read=lambda *a: {"status": "unavailable", "reason": "Synthetic only"}
            )
            serve.attach_rotation(server, scanner=e.scanner, clock=lambda: e.now)
            th = Thread(target=server.serve_forever, daemon=True)
            th.start()
            print(f"http://127.0.0.1:{server.server_port}", flush=True)
            try:
                for command in sys.stdin:
                    if command.strip() == "done":
                        break
                    if command.strip() == "count":
                        print(len(e.hk.writes), flush=True)
            finally:
                server.shutdown()
                th.join()


if __name__ == "__main__":
    main()
