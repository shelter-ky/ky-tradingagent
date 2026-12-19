"""Generated key pairs, fabricated account fields and a local mock transport."""
import base64
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

spec = importlib.util.spec_from_file_location("hk_account", Path(__file__).resolve().parents[1]/"usmart_account.py")
account = importlib.util.module_from_spec(spec)
spec.loader.exec_module(account)


class HKAccountTests(unittest.TestCase):
    def test_signed_one_shot_projection(self):
        encrypt_key = rsa.generate_private_key(public_exponent=65537,key_size=2048)
        sign_key = rsa.generate_private_key(public_exponent=65537,key_size=2048)
        public = encrypt_key.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
        private = sign_key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
        fields = dict(public=base64.b64encode(public).decode(),private=private.decode(),channel="example-channel",
                      login="test@example.invalid",region="",password="invented-password")
        calls = []
        def post(url, *, data, headers, timeout, allow_redirects):
            calls.append(url)
            self.assertFalse(allow_redirects)
            self.assertNotIn(fields["password"].encode(),data)
            sign_key.public_key().verify(base64.b64decode(headers["X-Sign"]),data,padding.PKCS1v15(),hashes.MD5())
            params = json.loads(data)
            if url == account.LOGIN:
                self.assertNotIn("Authorization",headers)
                self.assertNotIn("areaCode",params)
                for key,field in [("password","password"),("phoneNumber","login")]:
                    self.assertEqual(encrypt_key.decrypt(base64.urlsafe_b64decode(params[key]),padding.PKCS1v15()).decode(),fields[field])
                result = {"token":"sample-token","userId":"sample-id"}
            else:
                self.assertEqual(url,account.ASSETS)
                self.assertEqual(params,{"moneyType":1})
                self.assertEqual(headers["Authorization"],"sample-token")
                result = {"moneyType":1,"totalAssetValue":"123.45","totalCashBalance":0,"userId":"sample-id",
                          "assetSingleInfoRespVOS":[{"multiAssetBusinessType":21,"fundAccount":"sample-id",
                          "holdInfos":[{"exchangeType":5,"code":"QQQ","curHoldNum":".25","holdProfit":"-3.50",
                                        "todayProfitDB":"0","moneyType":1}]}]}
            return Mock(status_code=200,json=lambda:{"code":0,"data":result})
        snap = account.read_account(fields,Mock(post=post))
        self.assertEqual(calls,[account.LOGIN,account.ASSETS])
        self.assertEqual(snap["totals"]["totalCashBalance"],"0")
        self.assertIsNone(snap["totals"]["totalMarketValue"])
        self.assertFalse(snap["incomplete"])
        self.assertEqual(snap["positions"][0]["unrealized"],"-3.50")
        self.assertEqual(snap["positions"][0]["today"],"0")
        for private_value in ("sample-token","sample-id",fields["login"],fields["password"]):
            self.assertNotIn(private_value,json.dumps(snap))
        error=Mock(status_code=200,json=lambda:{"code":300809,"msg":"sample-token"})
        session=Mock(post=Mock(return_value=error))
        with self.assertRaisesRegex(account.AccountError,"短信"):
            account.read_account(fields,session)
        self.assertEqual(session.post.call_count,1)

    def test_missing_details_are_distinct_from_empty_and_markets_are_separate(self):
        self.assertTrue(account.account_snapshot({"totalCashBalance":0})["incomplete"])
        snap=account.account_snapshot({"assetSingleInfoRespVOS":[{"multiAssetBusinessType":21,"holdInfos":[]}]})
        self.assertFalse(snap["incomplete"])
        self.assertIsNone(snap["currency"])
        snap=account.account_snapshot({"moneyType":2,"totalCashBalance":"NaN","assetSingleInfoRespVOS":[
            {"multiAssetBusinessType":11,"holdInfos":[{"code":"HK"}]},
            {"multiAssetBusinessType":21,"holdInfos":[{"code":"SPY","holdProfit":0},None]}]})
        self.assertEqual(snap["currency"],"HKD")
        self.assertIsNone(snap["totals"]["totalCashBalance"])
        self.assertEqual([x["symbol"] for x in snap["positions"]],["SPY"])
        self.assertIsNone(snap["positions"][0]["currency"])
        self.assertTrue(snap["incomplete"])
        with self.assertRaises(account.AccountError):
            account.account_snapshot({"userId":"unused"})

    def test_invalid_keys_do_not_contact_broker(self):
        session=Mock()
        with self.assertRaisesRegex(account.AccountError,"公钥"):
            account.read_account(dict(channel="test",login="12345",region="86",password="sample",
                                      public="invalid",private="invalid"),session)
        session.post.assert_not_called()
