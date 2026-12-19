import argparse
from pathlib import Path

import pandas as pd

from tradingagents.vcp.report import write_report
from tradingagents.vcp.scan import scan
from tradingagents.vcp.screen import NY_TZ, cutoff
from tradingagents.vcp.universe import SYMBOL, nasdaq_tech


def main():
    parser = argparse.ArgumentParser(description="KY VCP 收盘日线自动选股")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--symbol", help="指定研究股票，如 AAPL 或 AAPL.US，默认 AAPL")
    group.add_argument("--nasdaq-tech", action="store_true", help="扫描当前NASDAQ科技行业股票池")
    group.add_argument("--spy", action="store_true", help="扫描道富最新公布的 SPY 全行业股票持仓")
    parser.add_argument("--as-of", type=pd.Timestamp, help="按美东日期截断，如 2026-11-27")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    now = pd.Timestamp.now(tz="UTC")
    today = now.tz_convert(NY_TZ).normalize().tz_localize(None)
    if args.as_of is not None and (
        args.as_of.tzinfo is not None or args.as_of != args.as_of.normalize()
    ):
        parser.error("--as-of 只接受日期")
    if (args.nasdaq_tech or args.spy) and args.as_of is not None and args.as_of != today:
        parser.error("股票池为当前名单，历史截断请使用 --symbol；历史全市场扫描需要当时的成员快照")
    end = cutoff(args.as_of, now)
    out = args.out or (Path("outputs/VCP自动选股/SPY") if args.spy else Path("outputs/VCP自动选股"))
    if args.spy:
        from tradingagents.vcp.spy import spy_holdings

        pool = spy_holdings(end)
    elif args.nasdaq_tech:
        pool = nasdaq_tech()
    else:
        symbol = (args.symbol or "AAPL").strip().upper().removesuffix(".US").replace(".", "-")
        if not SYMBOL.fullmatch(symbol) or symbol in {"QQQ", "TQQQ", "SQQQ"}:
            parser.error("请输入美股个股代码，例如 AAPL")
        pool = {
            "members": {symbol: symbol},
            "source": "用户指定标的",
            "excluded": [],
            "retrieved": now.isoformat(),
        }

    def progress(n, total):
        if n % 25 == 0 or n == total:
            print(f"{n}/{total}", flush=True)

    result = scan(pool, end, args.workers, progress)
    write_report(result, out)
    print((out / "筛选报告.html").resolve())
    return 0 if any(s["status"] == "ok" for s in result["results"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
