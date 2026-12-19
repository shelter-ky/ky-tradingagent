import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

from tradingagents.dataflows.errors import VendorError
from tradingagents.vcp.screen import RULE_VERSION, daystr, full_sessions, read_stock


def chart_rows(bars):
    plot = bars.copy()
    plot["MA50"] = plot.Close.rolling(50).mean()
    plot["Avg20"] = plot.Volume.loc[full_sessions(plot.index)].rolling(20).mean().reindex(plot.index, method="ffill").shift(1)
    return [[daystr(date), *map(float, row)] for date, row in plot.tail(80).iterrows()]


def inspect_stock(item, end):
    symbol, name = item
    try:
        result, bars = read_stock(symbol, end)
    except (VendorError, ValueError, KeyError, OSError) as exc:
        return {
            "symbol": symbol,
            "name": name,
            "status": "unavailable",
            "reason": str(exc),
            "as_of": daystr(end),
        }
    result.update(name=name, candles=chart_rows(bars))
    return result


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    tmp.replace(path)


def scan(universe, end, workers=4, on_progress=None):
    members = sorted(universe["members"].items())
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(lambda item: inspect_stock(item, end), members):
            results.append(result)
            if on_progress:
                on_progress(len(results), len(members))
    return {
        "rule": RULE_VERSION,
        "completed": daystr(end),
        "created": pd.Timestamp.now(tz="UTC").isoformat(),
        "universe": universe,
        "results": results,
    }
