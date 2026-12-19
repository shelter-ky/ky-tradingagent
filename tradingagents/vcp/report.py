"""Portable offline report and a standalone, annotated candlestick figure."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.patches import Rectangle

from tradingagents.vcp.scan import write_json


def candlestick_png(stock, path):
    rows = stock["candles"]
    dates = [r[0] for r in rows]
    fig, (price, volume) = plt.subplots(
        2,
        1,
        sharex=True,
        figsize=(12, 7.3),
        gridspec_kw={"height_ratios": [3, 1]},
        layout="constrained",
    )
    colors = ["#087d68" if r[4] >= r[1] else "#bd5541" for r in rows]
    price.add_collection(
        LineCollection([[(i, r[3]), (i, r[2])] for i, r in enumerate(rows)], colors=colors)
    )
    for i, r in enumerate(rows):
        price.add_patch(
            Rectangle(
                (i - 0.32, min(r[1], r[4])), 0.64, max(abs(r[4] - r[1]), 0.015), color=colors[i]
            )
        )
    price.plot(
        range(len(rows)), [r[6] for r in rows], color="#7f75aa", lw=1.2, label="50-session SMA"
    )
    for i, leg in enumerate(stock["legs"], 1):
        a, b = dates.index(leg["peak"]), dates.index(leg["trough"])
        price.plot([a, b], [leg["high"], leg["low"]], "--o", color="#4e606d", ms=3, lw=1)
        price.annotate(
            f"C{i}  {leg['depth']:.1%}",
            (b, leg["low"]),
            xytext=(1, -14),
            textcoords="offset points",
            ha="center",
            fontsize=8,
        )
    for val, label, col in [
        (stock["pivot"], "Pivot", "#176389"),
        (stock["support"], "Support", "#af631b"),
    ]:
        if val is not None:
            price.axhline(val, ls="--", color=col, lw=1.15, label=f"{label}  {val:.2f}")
    volume.bar(range(len(rows)), [r[5] / 1e6 for r in rows], color=colors, width=0.68)
    volume.plot(
        range(len(rows)),
        [r[7] / 1e6 for r in rows],
        color="#253e59",
        lw=1.5,
        label="Prior 20-session average",
    )
    volume.set(ylabel="Million shares", xlabel="US trading session")
    price.set_ylabel("Adjusted USD")
    price.margins(y=0.13)
    for ax in (price, volume):
        ax.grid(axis="y", alpha=0.18)
        ax.spines[["top", "right"]].set_visible(False)
        ax.legend(loc="upper left", ncol=3, fontsize=8, frameon=False)
    ticks = sorted({*range(0, len(rows), 12), len(rows) - 1})
    volume.set_xticks(ticks, [dates[i][5:] for i in ticks])
    price.set_xlim(-1, len(rows))
    fig.suptitle(
        f"{stock['symbol']}   |   VCP {stock['score']}/100   |   {stock['as_of']}",
        x=0.07,
        ha="left",
        fontsize=18,
        fontweight="bold",
    )
    fig.savefig(path, dpi=155, bbox_inches="tight")
    plt.close(fig)


def write_report(report, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "扫描.json", report)
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    payload = json.dumps(
        report, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).replace("<", "\\u003c")
    page = template.replace("/*__SCAN__*/null", payload)
    from tradingagents.dataflows.files import replace_file

    replace_file(out / "筛选报告.html", lambda tmp: Path(tmp).write_text(page, encoding="utf-8"))
    first = next(
        (s for s in report["results"] if s["symbol"] == "AAPL" and s["status"] == "ok"), None
    )
    if first is None:
        first = next((s for s in report["results"] if s["status"] == "ok"), None)
    if first:
        candlestick_png(first, out / (first["symbol"] + "标注K线.png"))
