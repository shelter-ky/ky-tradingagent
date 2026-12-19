"""In-memory synthetic workbook, independent of any published holdings."""
from io import BytesIO

import pandas as pd
import pytest
from openpyxl import Workbook

from tradingagents.vcp.spy import parse_holdings


def workbook(fund="SPY", extra=()):
    book = Workbook()
    sheet = book.active
    sheet.title = "holdings"
    sheet.append(["Ticker Symbol:", fund])
    sheet.append(["Holdings:", "As of 25-Nov-2026"])
    sheet.append(["Name", "Ticker", "Identifier", "Shares Held", "Weight"])
    for name, ticker in [
        ("BERKSHIRE CLASS B", "BRK.B"),
        ("ALPHABET CLASS A", "GOOGL"),
        ("ALPHABET CLASS C", "GOOG"),
        ("US DOLLAR", "-"),
        ("CONTRA FUTURE PAYMENT", "1234567D"),
        *extra,
    ]:
        sheet.append([name, ticker, "Identifier", 100, 0.2])
    sheet.append(["Footnote with no security fields"])
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def test_spy_published_snapshot_preserves_share_classes_and_exclusions():
    u = parse_holdings(workbook(), pd.Timestamp("2026-11-27"))
    assert u["holdings_as_of"] == "2026-11-25"
    assert set(u["members"]) == {"BRK-B", "GOOGL", "GOOG"}
    assert [r["reason"] for r in u["excluded"]] == ["现金", "公司行动或非股票头寸"]
    assert u["raw_count"] == 5


def test_reject_future_or_wrong_fund_or_duplicate():
    with pytest.raises(ValueError, match="未来"):
        parse_holdings(workbook(), pd.Timestamp("2026-11-24"))
    with pytest.raises(ValueError, match="不符"):
        parse_holdings(workbook("SPYG"), pd.Timestamp("2026-11-27"))
    with pytest.raises(ValueError, match="重复"):
        parse_holdings(workbook(extra=[("Duplicate", "BRK-B")]), pd.Timestamp("2026-11-27"))
