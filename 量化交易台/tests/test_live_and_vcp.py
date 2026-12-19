"""Synthetic minute observations and a fake broker for polling and VCP checks."""
from pathlib import Path
from concurrent.futures import Future
from contextlib import nullcontext
import sys
import time
import unittest
from threading import Event, Thread
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from usmart_account import ASSETS, BrokerReplyError
from usmart_live import LiveMonitor, quote_snapshot
from vcp_watch import evaluate, stock_symbol


class LiveTests(unittest.TestCase):
    def test_poll_reuses_login_and_assets_survive_quote_denial(self):
        second=Event()
        denial=Event()
        calls=[]
        def request(url, payload):
            calls.append(url)
            if url==ASSETS:
                if calls.count(ASSETS)>1:
                    second.set()
                return {"totalCashBalance":"0"}
            denial.set()
            raise BrokerReplyError("缺少行情权限",806109)
        connect=Mock(return_value=request)
        monitor=LiveMonitor(lambda:dict.fromkeys(("channel","public","private","login","password"),"test"),
                            connect=connect,account_interval=.02,lease=nullcontext)
        monitor.start();monitor.start()
        try:
            self.assertTrue(second.wait(2))
            self.assertTrue(denial.wait(2))
            deadline=time.monotonic()+1
            while not monitor.state()["quote_error"] and time.monotonic()<deadline:
                time.sleep(.005)
            data=monitor.state()
            self.assertEqual(data["account"]["totals"]["totalCashBalance"],"0")
            self.assertIn("权限",data["quote_error"])
            self.assertEqual(len([u for u in calls if u!=ASSETS]),1)
            self.assertEqual(connect.call_count,1)
        finally:
            self.assertIsNone(monitor.stop()["account"])
            monitor._thread.join(2)
        self.assertEqual(monitor.state()["status"],"stopped")

    def test_quote_budget_uses_batches_and_does_not_catch_up_after_delay(self):
        monitor=LiveMonitor(lease=nullcontext)
        monitor.watch("AAPL")
        quote=Future()
        quote.set_result({"list":[{"market":"us","symbol":"AAPL.US","latestPrice":10}]})
        stop=monitor._stop=Event()
        with patch("usmart_live.monotonic") as clock:
            for i in range(600):
                clock.return_value=i/10
                reserved=monitor._reserve_quote()
                if reserved:
                    monitor._finish_quote(stop,quote,*reserved)
            self.assertEqual(monitor.state()["quote_requests_total"],120)
            self.assertEqual(monitor.state()["quote_ok_60s"],120)
            clock.return_value=80
            reserved=monitor._reserve_quote()
            self.assertEqual(reserved[1],("TQQQ","QQQ","AAPL"))
            monitor._finish_quote(stop,quote,*reserved)
            for _ in range(20):self.assertIsNone(monitor._reserve_quote())
            clock.return_value=80.5
            denied=Future()
            denied.set_exception(BrokerReplyError("限流",429,75))
            monitor._finish_quote(stop,denied,*monitor._reserve_quote())
            clock.return_value=155.49
            self.assertIsNone(monitor._reserve_quote())
            clock.return_value=155.5
            self.assertIsNotNone(monitor._reserve_quote())
            self.assertEqual(monitor.state()["quote_ok_total"],121)

    def test_slow_reply_does_not_block_next_batch_or_replace_newer_quote(self):
        monitor=LiveMonitor(lease=nullcontext)
        monitor.watch("AAPL")
        stop=monitor._stop=Event()
        release_first=Event()
        later_sent=Event()
        calls=[]
        def request(url,payload):
            if url==ASSETS:
                return {"totalCashBalance":"0"}
            calls.append(payload["secuIds"])
            first=len(calls)==1
            if first:
                release_first.wait(4)
            else:
                later_sent.set()
            return {"list":[{"market":"us","symbol":"AAPL","latestPrice":10 if first else 12}]}
        runner=Thread(target=monitor._poll,args=(stop,request))
        runner.start()
        try:
            self.assertTrue(later_sent.wait(2))
            deadline=time.monotonic()+2
            while not monitor.state()["quote_ok_total"] and time.monotonic()<deadline:
                time.sleep(.005)
            self.assertEqual(monitor.state()["quotes"]["AAPL"]["price"],"12")
            release_first.set()
            while monitor.state()["quote_ok_total"]<2 and time.monotonic()<deadline:
                time.sleep(.005)
            self.assertGreaterEqual(monitor.state()["quote_ok_total"],2)
            self.assertEqual(monitor.state()["quotes"]["AAPL"]["price"],"12")
            self.assertEqual(calls[:2],[["usTQQQ","usQQQ","usAAPL"]]*2)
        finally:
            release_first.set()
            stop.set()
            runner.join(2)

    def test_jitter_never_exceeds_rolling_quote_budget(self):
        monitor=LiveMonitor(lease=nullcontext)
        sent=[]
        with patch("usmart_live.monotonic") as clock:
            for i in range(720):
                clock.return_value=i*.25 + (i%11)*.001
                if monitor._reserve_quote() is not None:
                    sent.append(clock.return_value)
        self.assertGreater(len(sent),340)
        self.assertTrue(all(later-earlier>=60 for earlier,later in zip(sent,sent[120:])))

    def test_quote_time_is_source_time_not_receipt(self):
        feed={"list":[{"symbol":"AAPL","market":"us","latestTime":20261127130000000,"latestPrice":100,"bidPrice":0}]}
        q=quote_snapshot(feed,("AAPL",))["AAPL"]
        self.assertEqual(q["as_of"],"2026-11-27T13:00:00-05:00")
        self.assertIsNone(q["bid"])
        feed["list"][0]["latestTime"]=0
        self.assertIsNone(quote_snapshot(feed,("AAPL",))["AAPL"]["as_of"])


class VcpTests(unittest.TestCase):
    def test_own_equities_only(self):
        self.assertEqual(stock_symbol(" brk.b "),"BRK-B")
        for raw,expected in [("AAPL.US","AAPL"),(" aapl.us ","AAPL"),("Brk.B.Us","BRK-B"),("BRK-B.US","BRK-B")]:
            self.assertEqual(stock_symbol(raw),expected)
        for bad in ("","QQQ","TQQQ","qqq.US","TQQQ.US","AAPL.HK","AAPL.US.US","^VIX","A/../B"):
            with self.assertRaises(ValueError):stock_symbol(bad)

    def test_chart_shape_breakout_and_weak_volume(self):
        pattern=np.interp(np.arange(61),[0,8,16,24,31,40,46,57,59,60],
                          [91,100,86,99,91,98,95,99,99.4,102])
        prices=np.r_[np.linspace(20,90,190),pattern]
        frame=pd.DataFrame({"open":prices,"close":prices,"high":prices+.1,"low":prices-.1,"volume":100.},
                           index=pd.bdate_range("2024-01-02",periods=len(prices)))
        frame.iloc[231:237,frame.columns.get_loc("volume")]=40.
        frame.iloc[-1,frame.columns.get_loc("volume")]=200.
        hit=evaluate(frame)
        self.assertEqual(hit["state"],"放量突破已确认")
        self.assertTrue(hit["depths"][0]>hit["depths"][1]>hit["depths"][2])
        flat=frame.copy();flat.iloc[-1,flat.columns.get_loc("volume")]=float(frame.volume.iloc[-21:-1].mean())
        same=evaluate(flat,pd.Series(True,index=flat.index))
        self.assertEqual(same['breakout_volume_ratio'],1)
        self.assertIsNone(same['entry_kind'])
        early=pd.Series(True,index=frame.index); early.iloc[-1]=False
        observed=evaluate(frame,early)
        self.assertIsNone(observed['entry_kind']);self.assertIn('半日市',observed['state'])
        for high,low,close in [(102.5,101,102),(101.5,hit["pivot"]-.05,101)]:
            frame.loc[frame.index[-1]+pd.offsets.BDay()]=[close-.1,close,high,low,45.]
        self.assertEqual(evaluate(frame,pd.Series(True,index=frame.index))["state"],"回踩支撑已确认")
