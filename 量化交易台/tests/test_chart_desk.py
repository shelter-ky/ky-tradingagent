"""Invented candles, balances and tickets for the local desk."""
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from market_charts import minute_rows,broker_minutes
from usmart_account import AccountError, ASSETS
from usmart_orders import TradeDesk
from vcp_ticket import review
from test_usmart_orders import FakeHK

class ChartDeskTests(unittest.TestCase):
    def test_one_minute_excludes_unfinished_invalid_bars_and_preserves_gaps(self):
        feed={'meta':{'symbol':'ABC','currency':'USD','exchangeTimezoneName':'America/New_York','instrumentType':'EQUITY'},'timestamp':[120,180,240,300], 'indicators':{'quote':[{k:([1,None,1,1] if k=='open' else [1]*4) for k in ('open','high','low','close','volume')}]}}
        self.assertEqual([b[0] for b in minute_rows(feed,'ABC',350)],[120,240]); self.assertRaises(ValueError,minute_rows,feed,'XYZ',350)

    def test_history_preserves_previous_days_and_does_not_truncate_to_180(self):
        stamps=[60*i for i in range(1,201)]+[86460]
        feed={'meta':{'symbol':'ABC','currency':'USD','exchangeTimezoneName':'America/New_York','instrumentType':'EQUITY'},'timestamp':stamps,'indicators':{'quote':[{k:[2]*len(stamps) for k in ('open','high','low','close','volume')}]}}
        self.assertEqual(len(minute_rows(feed,'ABC',86550)),201)

    def test_broker_history_orders_bars_and_preserves_precise_cursor(self):
        r=dict(open=2,high=3,low=1,close=2,volume=None); data={'symbol':'AZTA','market':'us','list':[{**r,'latestTime':t} for t in (20261130094000000,20261127094000000,20261127094000000,20261130094100000)]}
        d=broker_minutes(data,'AZTA',datetime(2026,11,30,14,41,tzinfo=timezone.utc).timestamp())
        self.assertEqual(len(d['candles']),2);self.assertEqual(d['cursor'],'20261127094000000');self.assertIsNone(d['candles'][0][-1])
        self.assertRaises(ValueError,broker_minutes,data,'MSFT',10)

    def setUp(self):
        self.now=datetime(2026,11,30,15,30,tzinfo=timezone.utc);self.scope=TemporaryDirectory();self.addCleanup(self.scope.cleanup)
        self.hk=FakeHK(); self.account={'moneyType':1,'totalAssetValue':7000,'totalCashBalance':6000,'assetSingleInfoRespVOS':[{'multiAssetBusinessType':21,'holdInfos':[]}]}
        orig=self.hk.request; self.hk.request=lambda url,p,*a:self.account if url==ASSETS else orig(url,p,*a)
        self.desk=TradeDesk(Path(self.scope.name)/'desk.db',self.hk,lambda:self.now.timestamp());self.cal=Mock()
        self.cal.market_clock.return_value={'session':'REGULAR','trade_date':'2026-11-30','windows':[{'session':'REGULAR','start':'2026-11-30T14:30:00Z','end':'2026-11-30T21:00:00Z'}]};self.cal.session_close.return_value=pd.Timestamp('2026-11-30 16:00',tz='America/New_York')
        self.signal={'status':'ok','next_full':True,'rule':'vcp-close-entry-v3','entry_kind':'突破','entry_low':95,'pivot':99,'symbol':'AAPL','as_of':'2026-11-25','confirmed_at':'2026-11-25T21:30:00Z','expires_at':'2026-11-30T21:00:00Z'}
        self.live={'status':'running','quotes':{'AAPL':{'ask':'100','as_of':self.now.isoformat()}}}
        self.desk.check_vcp=Mock(side_effect=lambda o,c,**kw:review(self.desk,o,c,self.signal,self.live,self.cal))
        self.form={'action':'place','symbol':'AAPL','side':'buy','qty':'3','price':'100','vcp':{'signal_id':'AAPL:2026-11-25','risk_pct':'0.3','buffer':'0.1'}}
    def test_pending_draft_never_places_until_confirm_and_deduplicates_through_restart(self):
        preview=self.desk.handle('preview',self.form);self.hk.place.assert_not_called()
        self.desk.handle('confirm',{'token':preview['token'],'password':'fixture'});self.hk.place.assert_called_once()
        restarted=TradeDesk(self.desk.db,self.hk,self.desk.clock);restarted.check_vcp=self.desk.check_vcp
        with self.assertRaisesRegex(AccountError,'已提交过'): restarted.handle('preview',self.form)
    def test_recheck_blocks_when_quote_or_budget_or_holdings_changed(self):
        self.assertRaises(AccountError,self.desk.handle,'preview',{**self.form,'qty':'5'})
        preview=self.desk.handle('preview',self.form);self.live['quotes']['AAPL']['as_of']='2026-11-30T14:31:00Z'
        self.assertRaises(AccountError,self.desk.handle,'confirm',{'token':preview['token'],'password':'fixture'})
        self.live['quotes']['AAPL']['as_of']=self.now.isoformat();self.account['assetSingleInfoRespVOS']=None
        self.assertRaises(AccountError,self.desk.handle,'preview',self.form);self.hk.place.assert_not_called()
    def test_fee_in_stop_budget_and_buying_cash(self):
        risk = self.desk.handle('preview', self.form)['vcp']
        self.assertEqual(Decimal(risk['estimated_loss']), Decimal('17.30'))
        with self.assertRaisesRegex(AccountError, '风险预算'):
            self.desk.handle('preview', {**self.form, 'qty':'4'})
        self.account['totalCashBalance'] = 301
        self.desk.handle('preview', self.form)
        self.account['totalCashBalance'] = 300.99
        with self.assertRaisesRegex(AccountError, '可用现金'):
            self.desk.handle('preview', self.form)
        self.hk.place.assert_not_called()

    def test_resistance_rechecked_at_preview_and_confirmation(self):
        self.signal["resistance"] = {"price": 103, "date": "2026-11-10", "crossed": False}
        preview = self.desk.handle("preview", self.form)
        self.assertAlmostEqual(float(preview["vcp"]["rr_limit"]), 3/5.1)
        self.live["quotes"]["AAPL"]["ask"] = 103
        with self.assertRaisesRegex(AccountError, "等回踩"):
            self.desk.handle("confirm", {"token": preview["token"], "password": "fixture"})
        self.hk.place.assert_not_called()
        data = {**self.form, "vcp": {**self.form["vcp"], "exit_plan": "trend"}}
        self.assertEqual(self.desk.handle("preview", data)["vcp"]["exit_plan"], "trend")

    def test_absent_us_book_is_not_flat(self):
        for books in ([], [{'multiAssetBusinessType':1,'holdInfos':[]}]):
            self.account['assetSingleInfoRespVOS']=books
            self.assertRaises(AccountError,self.desk.handle,'preview',self.form)
        self.hk.place.assert_not_called()

    def test_changed_support_consumes_token_and_requires_new_review(self):
        first = self.desk.handle('preview', self.form)
        self.signal['entry_low'] = 96
        confirmation = {'token':first['token'], 'password':'fixture'}
        with self.assertRaisesRegex(AccountError, '初始止损 94.9 → 95.9'):
            self.desk.handle('confirm', confirmation)
        with self.assertRaisesRegex(AccountError, '已使用'):
            self.desk.handle('confirm', confirmation)
        self.hk.place.assert_not_called()
        self.assertEqual(self.desk.handle('journal', {})['rows'], [])
        second = self.desk.handle('preview', self.form)
        self.assertEqual(second['vcp']['stop'], '95.9')
        self.desk.handle('confirm', {**confirmation, 'token':second['token']})
        self.hk.place.assert_called_once()

    def test_changed_resistance_or_source_date_requires_new_review(self):
        self.signal['resistance'] = {'price':108, 'date':'2026-11-04', 'crossed':False}
        for change in ({'price':110}, {'date':'2026-11-10'}):
            preview = self.desk.handle('preview', self.form)
            self.signal['resistance'].update(change)
            with self.assertRaisesRegex(AccountError, '事前阻力.*重新预览'):
                self.desk.handle('confirm', {'token':preview['token'], 'password':'fixture'})
        self.hk.place.assert_not_called()

    def test_quote_expiry_during_capacity_check_requires_new_preview(self):
        from datetime import timedelta
        preview=self.desk.handle('preview',self.form)
        self.live['quotes']['AAPL']['as_of']=(self.now-timedelta(seconds=59)).isoformat()
        original=self.desk.capacity
        def slow_capacity(order):
            self.now += timedelta(seconds=2)
            return original(order)
        self.desk.capacity=slow_capacity
        with self.assertRaisesRegex(AccountError,'报价或交易时段已过期'):
            self.desk.handle('confirm',{'token':preview['token'],'password':'fixture'})
        self.hk.place.assert_not_called()

    def test_refreshed_quote_allowed_and_confirmed_plan_survives_timeout_and_restart(self):
        preview = self.desk.handle('preview', self.form)
        self.live['quotes']['AAPL']['ask'] = '99.90'
        self.hk.place.side_effect = AccountError('test timeout')
        receipt = self.desk.handle('confirm', {'token':preview['token'], 'password':'fixture'})
        self.assertTrue(self.desk.check_vcp.call_args.kwargs['refresh'])
        self.assertEqual(receipt['state'], 'unknown')
        self.assertEqual(receipt['vcp']['ask'], '99.90')
        restarted = TradeDesk(self.desk.db, self.hk, self.desk.clock)
        self.hk.detail.update(entrustPrice=100, businessAveragePrice='99.85')
        result = restarted.handle('reconcile', {'serial':receipt['serial']})
        row, = restarted.handle('journal', {'broker_id':result['broker_id']})['rows']
        self.assertEqual((row['state'],row['filled'],row['avg']), ('partial',1,'99.85'))
        self.assertEqual(row['plan'], receipt['vcp'])
        self.assertEqual(row['signal'], preview['vcp']['signal_id'])
        self.hk.place.assert_called_once()

    def test_preview_blocked_on_halfday_or_pre_session(self):
        self.cal.session_close.return_value=pd.Timestamp('2026-11-30 13:00',tz='America/New_York')
        self.assertRaises(AccountError,self.desk.handle,'preview',self.form);self.hk.place.assert_not_called()
