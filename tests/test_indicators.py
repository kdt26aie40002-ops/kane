"""テクニカル指標の計算のテスト。"""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fxnavi import indicators as ind  # noqa: E402

# ワイルダーのRSIの説明でよく使われる例（StockCharts の ChartSchool などに載っているデータ）
WILDER = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28,
          46.28, 46.00, 46.03, 46.41, 46.22, 45.64, 46.21, 46.25, 45.71, 46.45, 45.78, 45.35, 44.03, 44.18,
          44.22, 44.57, 43.42, 42.66, 43.13]


def naive_rsi(closes, n):
    """定義どおりにそのまま計算した RSI（比較用）。"""
    out = [None] * len(closes)
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    avg_g = sum(max(c, 0) for c in changes[:n]) / n
    avg_l = sum(max(-c, 0) for c in changes[:n]) / n
    out[n] = 100 - 100 / (1 + avg_g / avg_l)
    for i in range(n + 1, len(closes)):
        c = changes[i - 1]
        avg_g = (avg_g * (n - 1) + max(c, 0)) / n
        avg_l = (avg_l * (n - 1) + max(-c, 0)) / n
        out[i] = 100 - 100 / (1 + avg_g / avg_l)
    return out


class SmaEmaTest(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(ind.sma([1, 2, 3, 4, 5], 3), [None, None, 2.0, 3.0, 4.0])
        self.assertEqual(ind.sma([1, 2], 3), [None, None])

    def test_sma_long_series_has_no_drift(self):
        values = [100 + math.sin(i / 7) for i in range(5000)]
        got = ind.sma(values, 25)
        self.assertAlmostEqual(got[-1], sum(values[-25:]) / 25, places=9)

    def test_ema_matches_definition(self):
        values = [float(v) for v in [10, 11, 12, 13, 12, 11, 15, 16, 17, 18]]
        got = ind.ema(values, 3)
        self.assertEqual(got[:2], [None, None])
        expected = sum(values[:3]) / 3
        self.assertAlmostEqual(got[2], expected)
        for i in range(3, len(values)):
            expected = values[i] * 0.5 + expected * 0.5  # k = 2/(3+1)
            self.assertAlmostEqual(got[i], expected)

    def test_ema_skips_leading_none(self):
        got = ind.ema([None, None, 1.0, 2.0, 3.0, 4.0], 2)
        self.assertEqual(got[:3], [None, None, None])
        self.assertAlmostEqual(got[3], 1.5)


class RsiTest(unittest.TestCase):
    def test_wilder_textbook_example(self):
        got = ind.rsi(WILDER, 14)
        self.assertIsNone(got[13])
        # 途中の平均を丸めない正確な値（よく引用される表の 70.53 は平均を小数2桁に丸めた値）
        self.assertAlmostEqual(got[14], 70.46, places=2)
        self.assertAlmostEqual(got[-1], 37.79, places=2)
        for a, b in zip(got, naive_rsi(WILDER, 14)):
            if b is None:
                self.assertIsNone(a)
            else:
                self.assertAlmostEqual(a, b, places=9)

    def test_extremes(self):
        up = [float(i) for i in range(30)]
        self.assertEqual(ind.rsi(up, 14)[-1], 100.0)
        self.assertEqual(ind.rsi(up[::-1], 14)[-1], 0.0)
        self.assertEqual(ind.rsi([5.0] * 30, 14)[-1], 50.0)

    def test_range(self):
        values = [100 + 3 * math.sin(i / 3) + (i % 7) * 0.1 for i in range(300)]
        for v in ind.rsi(values, 14):
            if v is not None:
                self.assertTrue(0 <= v <= 100)


class MacdTest(unittest.TestCase):
    def test_macd_is_difference_of_emas(self):
        values = [100 + math.sin(i / 5) * 2 + i * 0.01 for i in range(200)]
        m = ind.macd(values, 12, 26, 9)
        e12, e26 = ind.ema(values, 12), ind.ema(values, 26)
        self.assertIsNone(m["macd"][24])
        self.assertAlmostEqual(m["macd"][25], e12[25] - e26[25])
        self.assertAlmostEqual(m["macd"][-1], e12[-1] - e26[-1])
        # シグナル線は MACD 線（25本目から）の 9本 EMA
        sig = ind.ema(m["macd"], 9)
        self.assertIsNone(m["signal"][25 + 7])
        self.assertAlmostEqual(m["signal"][25 + 8], sig[25 + 8])
        self.assertAlmostEqual(m["hist"][-1], m["macd"][-1] - m["signal"][-1])


class BollingerAtrTest(unittest.TestCase):
    def test_bollinger_population_sd(self):
        values = [float(i) for i in range(1, 21)]
        bb = ind.bollinger(values, 20, 2.0)
        sd = math.sqrt((20 ** 2 - 1) / 12)  # 1..20 の母標準偏差
        self.assertAlmostEqual(bb["mid"][-1], 10.5)
        self.assertAlmostEqual(bb["upper"][-1], 10.5 + 2 * sd)
        self.assertAlmostEqual(bb["lower"][-1], 10.5 - 2 * sd)
        self.assertAlmostEqual(bb["pct_b"][-1], (20 - (10.5 - 2 * sd)) / (4 * sd))

    def test_bollinger_constant(self):
        bb = ind.bollinger([3.0] * 25, 20, 2.0)
        self.assertEqual(bb["upper"][-1], bb["lower"][-1])
        self.assertEqual(bb["pct_b"][-1], 0.5)

    def test_atr_constant_range(self):
        highs = [11.0] * 30
        lows = [9.0] * 30
        closes = [10.0] * 30
        got = ind.atr(highs, lows, closes, 14)
        self.assertIsNone(got[12])
        self.assertAlmostEqual(got[13], 2.0)
        self.assertAlmostEqual(got[-1], 2.0)

    def test_atr_uses_gaps(self):
        # 前の終値からの窓（ギャップ）も値動きに含める
        got = ind.atr([10.0, 21.0], [9.0, 20.0], [10.0, 20.5], 1)
        self.assertAlmostEqual(got[1], 11.0)


class CrossTest(unittest.TestCase):
    def test_golden_and_dead(self):
        fast = [None, 1.0, 2.0, 3.0, 2.0, 1.0]
        slow = [None, 2.0, 2.0, 2.0, 2.0, 2.0]
        self.assertEqual(ind.crosses(fast, slow), [{"i": 3, "type": "golden"}, {"i": 5, "type": "dead"}])

    def test_touch_is_not_double_counted(self):
        fast = [1.0, 2.0, 3.0, 2.0, 3.0]
        slow = [2.0, 2.0, 2.0, 2.0, 2.0]
        # 2.0 にタッチして戻るだけなら、クロスは1回だけ
        self.assertEqual(ind.crosses(fast, slow), [{"i": 2, "type": "golden"}])

    def test_compute_all_lengths(self):
        candles = [{"o": 100 + i * 0.1, "h": 101 + i * 0.1, "l": 99 + i * 0.1, "c": 100.5 + i * 0.1} for i in range(120)]
        out = ind.compute_all(candles)
        for key, series in out.items():
            self.assertEqual(len(series), 120, key)
        self.assertIsNotNone(out["sma75"][-1])
        self.assertIsNone(out["sma75"][73])


if __name__ == "__main__":
    unittest.main()
