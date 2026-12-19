"""Synthetic tickets and mock receipts only. HTTP tests use a loopback server."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from serve import Handler
import usmart_account as hk
from usmart_orders import TradeDesk, ticket


class FakeHK:
    def __init__(self):
        self.scope = "example"
        self.connect = Mock()
        self.encrypt = Mock(return_value="encrypted-example")
        self.place = Mock(return_value={"entrustId":"888888888888888888","statusName":"待成交"})
        self.cancel = Mock(return_value={"entrustId":"888888888888888888","statusName":"等待撤单"})
        self.quantity = {"cashEnableIntAmount": 5, "saleEnableIntAmount": 3, "buyEnableAmount": 500}
        self.order = {"entrustId":"888888888888888888","stockCode":"AAPL","exchangeType":5,"entrustType":0,
                      "entrustPrice":"12.50","entrustAmount":"3.0","status":3,"statusName":"部分成交",
                      "businessAmount":1,"flag":"0","entrustProp":"0","sessionType":0}
        self.detail = dict(self.order)
        self.calls = []

    def profile(self):
        return self.scope, "测试账户", {}

    def request(self, url, payload, request_id=None):
        self.calls.append((url, payload, request_id))
        if url == hk.QUANTITY:
            return self.quantity
        if url == hk.TODAY:
            return {"list":[self.order],"total":1}
        if url == hk.DETAIL:
            return self.detail
        if url == hk.PLACE:
            return self.place(payload)
        if url == hk.MODIFY:
            return self.cancel(payload)
        raise AssertionError(url)


class OrdersTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "orders.sqlite3"
        self.hk = FakeHK()
        self.now = 1000
        self.desk = TradeDesk(self.path, self.hk, lambda: self.now)
        self.form = dict(action="place",symbol="aapl.us",side="buy",qty="3",price="12.50")

    def preview(self, **fields):
        return self.desk.handle("preview", {**self.form, **fields})

    def confirm(self, draft, **fields):
        return self.desk.handle("confirm", {"token":draft["token"],"password":"test-only",**fields})

    def test_place_uses_frozen_terms_and_same_request_id_and_checks_capacity_twice(self):
        draft = self.preview()
        self.assertEqual((draft["symbol"],draft["value"],draft["maximum"]), ("AAPL","37.50",5))
        self.hk.place.assert_not_called()
        receipt = self.confirm(draft, qty=200, symbol="OTHER")
        args = self.hk.place.call_args.args[0]
        self.assertEqual((args["stockCode"],args["entrustAmount"],args["entrustType"]), ("AAPL",3,0))
        self.assertEqual((args["serialNo"],args["password"],args["sessionType"]), (int(receipt["serial"]),"encrypted-example",0))
        self.assertEqual(self.hk.calls[-1][2],receipt["serial"])
        self.assertEqual([url for url,_,_ in self.hk.calls],[hk.QUANTITY,hk.QUANTITY,hk.PLACE])
        self.assertNotIn(b"test-only", self.path.read_bytes())
        self.assertNotIn(b"encrypted-example", self.path.read_bytes())

    def test_validation_and_capacity_fail_closed(self):
        for extra in (dict(qty=0),dict(qty=2.5),dict(price="NaN"),dict(price="-1"),dict(price="1e2"),
                      dict(symbol="A/B"),dict(side="short")):
            with self.subTest(extra=extra), self.assertRaises(hk.AccountError):
                ticket({**self.form, **extra})
        for extra in (dict(qty="6"), dict(qty="4",side="sell")):
            with self.assertRaises(hk.AccountError):
                self.preview(**extra)
        draft = self.preview(side="sell")
        self.hk.quantity.pop("saleEnableIntAmount")
        with self.assertRaises(hk.AccountError):
            self.confirm(draft)
        self.hk.place.assert_not_called()

    def test_expiration_and_account_switch(self):
        draft = self.preview()
        self.now += 60
        with self.assertRaises(hk.AccountError): self.confirm(draft)
        draft = self.preview()
        self.hk.scope = "other"
        with self.assertRaises(hk.AccountError): self.confirm(draft)
        self.hk.place.assert_not_called()

    def test_double_submit_only_one_call(self):
        draft = self.preview()
        def click(_):
            try: return self.confirm(draft)["state"]
            except hk.AccountError: return "used"
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(click, range(2))),["ack","used"])
        self.hk.place.assert_called_once()

    def test_timeout_persists_and_reconciles_by_serial_across_restart(self):
        self.hk.place.side_effect = hk.AccountError("network")
        result = self.confirm(self.preview())
        self.assertEqual(result["state"], "unknown")
        self.desk = TradeDesk(self.path, self.hk)
        with self.assertRaisesRegex(hk.AccountError, "核对"):
            self.confirm(self.preview())
        self.hk.scope = "unrelated"
        self.assertFalse(self.desk.handle("journal", {})["rows"])
        with self.assertRaises(hk.AccountError): self.desk.handle("reconcile", {"serial":result["serial"]})
        self.hk.scope = "example"
        looked_up = self.desk.handle("reconcile", {"serial":result["serial"]})
        self.assertEqual((looked_up["state"],looked_up["filled"],looked_up["broker_id"]),
                         ("partial",1,self.hk.order["entrustId"]))
        self.assertEqual(self.hk.calls[-1][1], {"serialNo":int(result["serial"])})
        self.hk.place.assert_called_once()
        self.hk.connect.reset_mock()
        self.assertEqual(self.desk.handle("journal", {})["rows"][0]["serial"],result["serial"])
        self.hk.connect.assert_not_called()

    def test_detail_recovers_rejection_and_leaves_old_orders_readable(self):
        import sqlite3
        with closing(sqlite3.connect(self.path)) as legacy, legacy:
            legacy.execute("""CREATE TABLE orders(serial TEXT PRIMARY KEY, scope TEXT,created REAL,action TEXT,
                symbol TEXT,side TEXT,qty INTEGER,price TEXT,broker_id TEXT,state TEXT,note TEXT)""")
            legacy.execute("INSERT INTO orders VALUES ('123','example',1000,'place','AAPL','buy',3,'12.5',NULL,'unknown','旧记录')")
        self.hk.detail.update(status=8,statusName="废单",businessAmount=0)
        result = self.desk.handle("reconcile", {"serial":"123"})
        self.assertEqual(result["state"],"rejected")
        self.assertEqual(result["broker_id"],self.hk.order["entrustId"])
        self.assertNotIn("已受理", result["message"])
        row, = TradeDesk(self.path,self.hk).handle("journal", {})["rows"]
        self.assertEqual((row["state"],row["filled"],row["plan"]),("rejected",0,None))

    def test_nested_cumulative_snapshots_out_of_order_and_terminal_regression(self):
        receipt = self.confirm(self.preview())
        def snapshot(stamp,filled,avg):
            return dict(createTime=stamp,entrustAmount=3,entrustPrice='12.50',businessAmount=filled,businessAveragePrice=avg)
        early=snapshot('2026-01-06 10:00:01',1,'12.40')
        late=snapshot('2026-01-06 10:00:15',3,'12.45')
        self.hk.detail.pop('businessAmount')
        self.hk.detail.update(status=0,statusName='全部成交',appEntrustRecordDetailInfoList=[late,early])
        op={'serial':receipt['serial']}
        result=self.desk.handle('reconcile',op)
        self.assertEqual((result['state'],result['filled'],result['avg']),('filled',3,'12.45'))
        self.hk.detail.update(status=3,statusName='部分成交',appEntrustRecordDetailInfoList=[early])
        with self.assertRaisesRegex(hk.AccountError,'保留原记录'):
            self.desk.handle('reconcile',op)
        row,=self.desk.handle('journal',{})['rows']
        self.assertEqual((row['state'],row['filled'],row['avg']),('filled',3,'12.45'))

    def test_unknown_code_and_mismatches_cannot_unlock_or_replace_order(self):
        self.hk.place.side_effect=hk.AccountError('timeout')
        op={'serial':self.confirm(self.preview())['serial']}
        self.hk.detail.update(status=999, statusName='未识别',businessAmount=0)
        self.assertEqual(self.desk.handle('reconcile',op)['state'],'unknown')
        for field,value in [('entrustId','222'),('serialNo','123'),('entrustAmount',4),('entrustPrice','13'),('businessAmount',4)]:
            with self.subTest(field=field), patch.dict(self.hk.detail,{field:value}), self.assertRaises(hk.AccountError):
                self.desk.handle('reconcile',op)
        with self.assertRaisesRegex(hk.AccountError,'先在委托记录中查回'):
            self.confirm(self.preview())
        self.hk.place.assert_called_once()

    def test_documented_order_states_keep_quantities_and_outcomes_distinct(self):
        statuses=[(1,'等待提交','ack',0),(2,'待成交','ack',0),(11,'等待提交','ack',0),
                  (4,'等待撤单','pending_cancel',1),(5,'等待改单','pending_modify',1),
                  (3,'部分成交','partial',1),(0,'全部成交','filled',3),
                  (6,'已撤单','canceled',0),(7,'部成撤单','partial_canceled',1),
                  (61,'收市撤单','partial_canceled',2),(-1,'失败','rejected',0)]
        for i,(code,label,state,quantity) in enumerate(statuses,1):
            with self.subTest(code=code):
                self.hk.place.return_value={'entrustId':str(i)}
                op={'serial':self.confirm(self.preview())['serial']}
                self.hk.detail.update(entrustId=str(i),status=code,statusName=label,businessAmount=quantity)
                result=self.desk.handle('reconcile',op)
                self.assertEqual((result['state'],result['filled'],result['avg']),(state,quantity,None))

    def test_slow_submit_reply_cannot_overwrite_detail_checked_by_other_desk(self):
        from threading import Event
        sent,reply_ready=Event(),Event()
        def delayed(_):
            sent.set()
            if not reply_ready.wait(3):
                raise AssertionError('reconciliation did not finish')
            return {'entrustId':self.hk.order['entrustId'],'status':2,'statusName':'待成交'}
        self.hk.place.side_effect=delayed
        second=TradeDesk(self.path,self.hk)
        with ThreadPoolExecutor(max_workers=1) as pool:
            task=pool.submit(self.confirm,self.preview())
            try:
                self.assertTrue(sent.wait(3))
                row,=second.handle('journal',{})['rows']
                second.handle('reconcile',{'serial':row['serial']})
            finally:
                reply_ready.set()
            self.assertEqual(task.result()['state'],'partial')
        row,=self.desk.handle('journal',{})['rows']
        self.assertEqual((row['state'],row['filled']),('partial',1))

    def test_cancel_pending_then_filled_never_reports_cancellation(self):
        data=dict(action='cancel',id=self.hk.order['entrustId'],page=1)
        self.hk.cancel.side_effect=hk.AccountError('timeout')
        op={'serial':self.confirm(self.desk.handle('preview',data))['serial']}
        self.assertEqual(self.desk.handle('reconcile',op)['state'],'unknown')
        with self.assertRaisesRegex(hk.AccountError,'查回'):
            self.confirm(self.desk.handle('preview',data))
        self.hk.detail.update(status=0,statusName='全部成交',businessAmount=3)
        result=self.desk.handle('reconcile',op)
        self.assertEqual(result['state'],'filled')
        self.assertIn('无可撤数量',result['message'])
        self.hk.cancel.assert_called_once()

    def test_malformed_receipt_and_wrong_symbol_cannot_unlock_unknown_order(self):
        self.hk.place.return_value = {"statusName":"成功"}
        r = self.confirm(self.preview())
        self.assertEqual(r["state"], "unknown")
        self.hk.detail["stockCode"] = "WRONG"
        with self.assertRaises(hk.AccountError): self.desk.handle("reconcile", {"serial":r["serial"]})
        with self.assertRaises(hk.AccountError): self.confirm(self.preview())
        self.hk.place.assert_called_once()

    def test_waste_order_is_reported_as_rejected(self):
        self.hk.place.return_value = {"entrustId":self.hk.order["entrustId"], "status":8, "statusName":"废单"}
        result = self.confirm(self.preview())
        self.assertEqual(result["state"], "rejected")
        self.assertNotIn("已受理", result["message"])

    def test_cancel_partial_order_and_terminal_race(self):
        data = dict(action="cancel", id=self.hk.order["entrustId"], page=1)
        draft = self.desk.handle("preview",data)
        self.hk.order.update(status=0,statusName="全部成交")
        with self.assertRaises(hk.AccountError): self.confirm(draft)
        self.hk.cancel.assert_not_called()
        self.hk.order.update(status=3,statusName="部分成交")
        result = self.confirm(self.desk.handle("preview", data))
        self.assertIn("申请已受理",result["message"])
        p = self.hk.cancel.call_args.args[0]
        self.assertEqual((p["actionType"],p["entrustAmount"],p["entrustPrice"],p["entrustId"]),
                         (0,0,0,int(self.hk.order["entrustId"])))
        self.hk.detail.update(status=7,statusName="部成撤单")
        self.assertIn("部成撤单",self.desk.handle("reconcile",{"serial":result["serial"]})["message"])

    def test_read_session_cannot_place_even_with_valid_login(self):
        with patch.object(hk,"rsa_key") as key:
            key.return_value.encrypt.return_value = key.return_value.sign.return_value = b"sample"
            session = Mock()
            session.post.return_value.status_code = 200
            session.post.return_value.json.return_value = {"code":0,"data":{"token":"sample"}}
            fn = hk.open_read_session(dict(channel="test",login="t@x",region="",password="example",private="",public=""),session)
            with self.assertRaises(hk.AccountError): fn(hk.PLACE,{})
            session.post.assert_called_once()

    def test_http_requires_same_origin_and_manual_json_and_get_never_writes(self):
        with ThreadingHTTPServer(("127.0.0.1",0), Handler) as server:
            server.trade_desk = self.desk
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                headers = {"Origin":url,"X-Trade-Action":"manual"}
                with requests.Session() as http:
                    http.trust_env = False
                    self.assertEqual(http.get(url+"/trade/confirm").status_code,404)
                    for altered in ({"Origin":"https://other.invalid"}, {"X-Trade-Action":"other"}, {"Host":"other.invalid"}):
                        self.assertEqual(http.post(url+"/trade/confirm",json={},headers={**headers,**altered}).status_code,403)
                    draft = http.post(url+"/trade/preview",json=self.form,headers=headers).json()
                    self.assertIn("token",draft)
                    res = http.post(url+"/trade/confirm",json={"token":draft["token"],"password":"test-only"},headers=headers)
                    self.assertEqual(res.json()["state"],"ack")
            finally:
                server.shutdown()
                thread.join()
