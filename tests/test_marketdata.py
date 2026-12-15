"""レート取得（データの読み取り・キャッシュ・切り替え）のテスト。ネットワークは使いません。"""

import datetime as dt
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import frankfurter_payload, twelvedata_payload  # noqa: E402

from fxnavi import marketdata as md  # noqa: E402
from fxnavi.marketdata import TIMEFRAMES, DataError, MarketData  # noqa: E402

JST = md.JST


class FrankfurterTest(unittest.TestCase):
    def test_daily(self):
        out = md.parse_frankfurter(frankfurter_payload(200), TIMEFRAMES["1d"])
        candles = out["candles"]
        self.assertEqual(len(candles), 200)
        self.assertEqual(out["source"], "ecb")
        self.assertFalse(out["ohlc"])
        self.assertFalse(out["forming_bar"])
        first = dt.datetime.fromtimestamp(candles[0]["t"], md.UTC)
        self.assertEqual((first.date().isoformat(), first.hour), (candles[0]["d"], 15))
        self.assertEqual([c["t"] for c in candles], sorted(c["t"] for c in candles))
        self.assertEqual(out["price"], candles[-1]["c"])
        self.assertEqual(out["price_date"], candles[-1]["d"])
        self.assertIsNone(out["points"])

    def test_weekly_resample(self):
        payload = frankfurter_payload(450, start=dt.date(2026, 1, 5))  # 月曜はじまり
        out = md.parse_frankfurter(payload, TIMEFRAMES["1wk"])
        weeks = out["candles"]
        self.assertEqual(len(weeks), 90)
        days = sorted(payload["rates"].items())
        first_week = [v["JPY"] for _, v in days[:5]]
        self.assertEqual(weeks[0]["c"], first_week[-1])
        self.assertEqual(weeks[0]["h"], max(first_week))
        self.assertEqual(weeks[0]["l"], min(first_week))
        self.assertEqual(weeks[0]["d"], days[0][0])
        self.assertEqual(len(out["points"]), 450)

    def test_weekly_price_is_last_published_day(self):
        # 最後の週が水曜まで → いまのレートと日付は水曜の値
        payload = frankfurter_payload(453, start=dt.date(2026, 1, 5))
        out = md.parse_frankfurter(payload, TIMEFRAMES["1wk"])
        last_day, last_rate = sorted(payload["rates"].items())[-1]
        self.assertEqual(dt.date.fromisoformat(last_day).weekday(), 2)
        self.assertEqual(out["price_date"], last_day)
        self.assertEqual(out["price"], last_rate["JPY"])
        self.assertEqual(out["candles"][-1]["c"], last_rate["JPY"])
        self.assertNotEqual(out["candles"][-1]["d"], last_day)  # 週足の日付はその週の初日

    def test_bad_payloads(self):
        for bad in (None, {}, {"rates": []}, {"rates": {"2026-01-05": {"JPY": "x"}}}):
            with self.assertRaises(DataError) as cm:
                md.parse_frankfurter(bad, TIMEFRAMES["1d"])
            self.assertEqual(cm.exception.code, "format")
        with self.assertRaises(DataError):
            md.parse_frankfurter(frankfurter_payload(30), TIMEFRAMES["1d"])  # 本数不足

    def test_intraday_needs_key(self):
        for tf in ("15m", "1h"):
            with self.assertRaises(DataError) as cm:
                md.fetch_frankfurter(TIMEFRAMES[tf])
            self.assertEqual(cm.exception.code, "needs_key")


class TwelveDataTest(unittest.TestCase):
    def test_parse_sorts_and_validates(self):
        payload = twelvedata_payload(120)
        payload["values"].insert(3, {"datetime": "broken", "close": "1"})
        payload["values"].insert(5, {"datetime": "2026-03-02 05:00:00", "close": "NaN"})
        out = md.parse_twelvedata(payload, TIMEFRAMES["1h"])
        candles = out["candles"]
        self.assertEqual(len(candles), 120)
        self.assertEqual([c["t"] for c in candles], sorted(c["t"] for c in candles))
        for c in candles:
            self.assertGreaterEqual(c["h"], max(c["o"], c["c"]))
            self.assertLessEqual(c["l"], min(c["o"], c["c"]))
        self.assertTrue(out["ohlc"])
        self.assertTrue(out["forming_bar"])
        self.assertEqual(candles[0]["d"], "2026-03-02 09:00")  # 日本時間で表示

    def test_daily_dates(self):
        payload = {"values": [{"datetime": (dt.date(2026, 1, 1) + dt.timedelta(days=i)).isoformat(),
                               "open": "150", "high": "151", "low": "149", "close": "150.5"} for i in range(100)],
                   "status": "ok"}
        out = md.parse_twelvedata(payload, TIMEFRAMES["1d"])
        self.assertEqual(out["candles"][0]["d"], "2026-01-01")

    def test_duplicates_keep_latest(self):
        payload = twelvedata_payload(100, newest_first=False)
        dup = dict(payload["values"][-1], close="160.00000")
        payload["values"].append(dup)
        out = md.parse_twelvedata(payload, TIMEFRAMES["1h"])
        self.assertEqual(len(out["candles"]), 100)
        self.assertEqual(out["candles"][-1]["c"], 160.0)

    def test_error_codes(self):
        cases = [
            ({"status": "error", "code": 401, "message": "**apikey** parameter is incorrect"}, "bad_key"),
            ({"status": "error", "code": 400, "message": "Invalid API key"}, "bad_key"),
            ({"status": "error", "code": 429, "message": "You have run out of API credits"}, "limit"),
            ({"status": "error", "code": 400, "message": "symbol not found"}, "format"),
            ("not a dict", "format"),
        ]
        for payload, code in cases:
            with self.assertRaises(DataError) as cm:
                md.parse_twelvedata(payload, TIMEFRAMES["1h"])
            self.assertEqual(cm.exception.code, code, payload)
        with self.assertRaises(DataError) as cm:
            md.parse_twelvedata(twelvedata_payload(20), TIMEFRAMES["1h"])
        self.assertEqual(cm.exception.code, "format")

    def test_rate_limiter(self):
        limiter = md.RateLimiter(per_minute=2)
        self.assertTrue(limiter.acquire())
        self.assertTrue(limiter.acquire())
        self.assertFalse(limiter.acquire())
        with mock.patch.object(md.time, "time", return_value=md.time.time() + 61):
            self.assertTrue(limiter.acquire())


class MarketStatusTest(unittest.TestCase):
    def status(self, *args):
        return md.fx_market_status(dt.datetime(*args, tzinfo=JST))["open"]

    def test_weekend(self):
        self.assertTrue(self.status(2026, 12, 18, 23, 0))   # 金曜の夜
        self.assertTrue(self.status(2026, 12, 19, 6, 59))   # 土曜の早朝（NYの金曜午後）
        self.assertFalse(self.status(2026, 12, 19, 7, 0))   # 土曜の朝
        self.assertFalse(self.status(2026, 12, 20, 12, 0))  # 日曜
        self.assertFalse(self.status(2026, 12, 21, 6, 59))  # 月曜の早朝
        self.assertTrue(self.status(2026, 12, 21, 7, 0))    # 月曜の朝


def fake_market(source, price=150.0):
    return {"source": source, "source_label": source, "ohlc": True, "forming_bar": False,
            "candles": [{"t": 0, "o": price, "h": price, "l": price, "c": price, "d": "x"}],
            "price": price, "price_time": 0}


class MarketDataTest(unittest.TestCase):
    def setUp(self):
        self.key = ""
        self.calls = []
        self.fail = set()

        def td(cfg, key):
            self.calls.append(("twelvedata", cfg["id"]))
            if "twelvedata" in self.fail:
                raise DataError("td failed", "limit")
            return fake_market("twelvedata")

        def ecb(cfg):
            self.calls.append(("ecb", cfg["id"]))
            if "ecb" in self.fail:
                raise DataError("ecb failed", "network")
            if cfg["intraday"]:
                raise DataError("needs key", "needs_key")
            return fake_market("ecb")

        self.md = MarketData(api_key_getter=lambda: self.key, providers={"twelvedata": td, "ecb": ecb})
        self.now = 1_800_000_000.0
        patcher = mock.patch.object(md.time, "time", side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cache_and_ttl(self):
        a = self.md.get("1d")
        self.assertEqual(a["source"], "ecb")
        self.md.get("1d")
        self.assertEqual(len(self.calls), 1)  # キャッシュを使う
        self.now += TIMEFRAMES["1d"]["ttl"]["ecb"] + 1
        self.md.get("1d")
        self.assertEqual(len(self.calls), 2)  # 期限切れで取り直す

    def test_force_refresh_is_throttled(self):
        self.md.get("1d")
        self.now += 5
        self.md.get("1d", force=True)
        self.assertEqual(len(self.calls), 1)  # 15秒以内の「最新に更新」は取りに行かない
        self.now += 20
        self.md.get("1d", force=True)
        self.assertEqual(len(self.calls), 2)

    def test_key_prefers_twelvedata_and_falls_back(self):
        self.key = "testkey123"
        self.assertEqual(self.md.get("1h")["source"], "twelvedata")
        self.fail.add("twelvedata")
        out = self.md.get("1d")
        self.assertEqual(out["source"], "ecb")
        self.assertIn("Twelve Data から取得できなかった", out["warning"])

    def test_intraday_without_key(self):
        with self.assertRaises(DataError) as cm:
            self.md.get("15m")
        self.assertEqual(cm.exception.code, "needs_key")

    def test_intraday_key_error_is_reported(self):
        self.key = "testkey123"
        self.fail.add("twelvedata")
        with self.assertRaises(DataError) as cm:
            self.md.get("15m")
        self.assertEqual(cm.exception.code, "limit")  # ECB の needs_key ではなく、Twelve Data の理由を伝える

    def test_stale_data_on_failure(self):
        self.md.get("1d")
        self.now += 10_000
        self.fail.add("ecb")
        out = self.md.get("1d")
        self.assertTrue(out["stale"])
        self.assertIn("前回取得したデータ", out["warning"])

    def test_network_error_message(self):
        self.fail.add("ecb")
        with self.assertRaises(DataError) as cm:
            self.md.get("1d")
        self.assertEqual(cm.exception.code, "network")
        self.assertIn("インターネット接続", str(cm.exception))

    def test_key_change_invalidates_cache(self):
        self.md.get("1d")
        self.key = "testkey123"
        self.assertEqual(self.md.get("1d")["source"], "twelvedata")

    def test_unknown_timeframe(self):
        with self.assertRaises(DataError):
            self.md.get("5m")


if __name__ == "__main__":
    unittest.main()
