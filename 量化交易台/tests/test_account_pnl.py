"""Invented cash flows, statements and account snapshots in a temporary database."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from account_pnl import database, history, import_statement, reconcile, record


class AccountPnlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"test.sqlite3"

    def snap(self, stamp, nav, uid=123):
        return record({"userId":uid,"moneyType":1,"totalAssetValue":nav}, stamp, self.path)

    def test_real_intervals_require_verified_flow_and_isolate_accounts(self):
        start, end = "2025-01-02T23:00:00+00:00", "2025-01-03T23:00:00+00:00"
        scope = self.snap(start, 7000)
        self.snap("2025-01-03T00:30:00+00:00", 7100)  # still the first US date
        self.snap(end, 7850)
        other = self.snap(start, 5, uid=999)
        with database(self.path) as db:
            rows = history(db,scope)["observations"]
            self.assertEqual(len(rows),2)
            self.assertNotIn("pnl",rows[-1])
            self.assertEqual(rows[0]["nav"],700000)
            with self.assertRaises(ValueError):
                reconcile(db,other,start,end,0)
            reconcile(db,scope,start,end,"800")
            self.assertEqual(history(db,scope)["observations"][-1]["pnl"],5000)

    def test_import_fees_deposits_and_withdrawals(self):
        header = "日期,币种,期初净值,期末净值,净入金\n"
        lines = "2025-01-02,USD,7000,7790,800\n2025-01-03,USD,7790,7310,-500"
        for _ in range(2):
            with database(self.path) as db:
                import_statement(db,"a",header+lines)
        with database(self.path) as db:
            self.assertEqual([r["pnl"] for r in history(db,"a")["statements"]],[-1000,2000])
            self.assertFalse(history(db,"b")["statements"])
            self.assertFalse(history(db,"a")["observations"])
        for bad in ("2025-01-02,USD,7000,7791,800","2025-01-06,HKD,1,1,0","2025-01-06,USD,1,1,"):
            with self.assertRaises(ValueError), database(self.path) as db:
                import_statement(db,"a",header+"2025-01-07,USD,5,5,0\n"+bad)
        with database(self.path) as db:
            self.assertEqual(len(history(db,"a")["statements"]),2)
