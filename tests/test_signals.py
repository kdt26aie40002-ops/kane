"""売買シグナルの判定と、LLMに渡す文章のテスト。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import downtrend, market, mirror, ranging, rebound, uptrend  # noqa: E402

from fxnavi import indicators, prompt, signals  # noqa: E402
from fxnavi.marketdata import TIMEFRAMES  # noqa: E402

TF = TIMEFRAMES["1d"]


def ind_with(**series):
    """ルール単体のテスト用に、指標の値を直接指定する（最新の1本だけ）。"""
    return {k: [v] for k, v in series.items()}


class LevelTest(unittest.TestCase):
    def test_thresholds(self):
        expected = {6: "strong_buy", 4: "strong_buy", 3: "buy", 2: "buy", 1: "neutral", 0: "neutral",
                    -1: "neutral", -2: "sell", -3: "sell", -4: "strong_sell", -6: "strong_sell"}
        for score, level in expected.items():
            self.assertEqual(signals.level_for(score), level, score)


class RuleTest(unittest.TestCase):
    def test_rsi(self):
        self.assertEqual(signals.rule_rsi(0, ind_with(rsi=75.0))["score"], -1)
        self.assertEqual(signals.rule_rsi(0, ind_with(rsi=70.0))["score"], -1)
        self.assertEqual(signals.rule_rsi(0, ind_with(rsi=30.0))["score"], 1)
        self.assertEqual(signals.rule_rsi(0, ind_with(rsi=55.0))["score"], 0)
        r = signals.rule_rsi(0, ind_with(rsi=None))
        self.assertEqual((r["score"], r["state"]), (0, "判定できません"))
        self.assertEqual(r["style"], "contrarian")

    def test_bollinger(self):
        def rule(c, u=152.0, mid=150.0, lo=148.0):
            pb = (c - lo) / (u - lo) if u > lo else 0.5
            ind = ind_with(bb_upper=u, bb_mid=mid, bb_lower=lo, bb_pct_b=pb)
            return signals.rule_bollinger(0, [c], ind)

        self.assertEqual(rule(152.5)["score"], -1)
        self.assertEqual(rule(147.0)["score"], 1)
        self.assertEqual(rule(150.0)["score"], 0)
        self.assertIn("上限に近い", rule(151.8)["state"])
        flat = rule(150.0, u=150.0, mid=150.0, lo=150.0)
        self.assertEqual(flat["score"], 0)
        self.assertIn("ほぼゼロ", flat["state"])

    def test_macd(self):
        def rule(hist_prev, hist_now, m=0.5):
            ind = {"macd": [m, m], "macd_signal": [m - hist_prev, m - hist_now], "macd_hist": [hist_prev, hist_now]}
            return signals.rule_macd(1, ind, TF)

        self.assertEqual(rule(0.1, 0.2)["score"], 1)
        self.assertEqual(rule(-0.1, -0.2)["score"], -1)
        crossed = rule(-0.1, 0.05)
        self.assertEqual(crossed["score"], 1)
        self.assertIn("上抜け", crossed["state"])
        self.assertIn("下抜け", rule(0.1, -0.05)["state"])

    def test_cross_lookback(self):
        fast = [None, 1.0, 1.0, 3.0, 3.0, 3.0, 3.0, 3.0, 3.0, 3.0]
        slow = [None] + [2.0] * 9
        ind = {"sma5": fast, "sma25": slow}
        self.assertEqual(signals.rule_cross(5, ind, TF)["score"], 1)  # 2本前のゴールデンクロス
        old = signals.rule_cross(9, ind, TF)  # 6本前のクロスは「最近」ではない
        self.assertEqual(old["score"], 0)
        self.assertIn("最後のクロスは6営業日前", old["explanation"])

    def test_trend_directions(self):
        for xs, expected in ((uptrend(), 2), (downtrend(), -2), (ranging(), 0)):
            candles = [{"o": x, "h": x + 0.3, "l": x - 0.3, "c": x} for x in xs]
            ind = indicators.compute_all(candles)
            r = signals.rule_trend(len(xs) - 1, xs, ind, TF)
            self.assertEqual(r["score"], expected, r["state"])

    def test_trend_names_roles(self):
        # 小さなAIが短期・中期・長期を取り違えないように、説明に線の役割が入っている
        xs = uptrend()
        candles = [{"o": x, "h": x + 0.3, "l": x - 0.3, "c": x} for x in xs]
        r = signals.rule_trend(len(xs) - 1, xs, indicators.compute_all(candles), TF)
        self.assertIn("中期線（25日線）", r["explanation"])
        self.assertIn("長期線（75日線）", r["explanation"])


class AnalyzeTest(unittest.TestCase):
    def check_invariants(self, a):
        sig = a["signal"]
        self.assertEqual(sig["score"], sum(r["score"] for r in a["rules"]))
        self.assertTrue(-sig["max"] <= sig["score"] <= sig["max"])
        self.assertEqual(sig["level"], signals.level_for(sig["score"]))
        self.assertEqual(sum(sig["counts"].values()), len(a["rules"]))
        self.assertEqual(sig["conflict"], sig["counts"]["buy"] > 0 and sig["counts"]["sell"] > 0)
        n = len(a["chart"]["candles"])
        self.assertLessEqual(n, TIMEFRAMES[a["tf"]]["display"])
        for key, series in a["chart"]["series"].items():
            self.assertEqual(len(series), n, key)
        for x in a["chart"]["crosses"]:
            self.assertTrue(0 <= x["i"] < n)

    def test_invariants_on_various_shapes(self):
        for xs in (uptrend(), downtrend(), ranging(), rebound(), mirror(rebound())):
            for tf in ("15m", "1h", "1d", "1wk"):
                self.check_invariants(signals.analyze(market(xs, tf)))

    def test_rebound_is_strong_buy_and_mirror_is_strong_sell(self):
        up = signals.analyze(market(rebound()))
        down = signals.analyze(market(mirror(rebound())))
        self.assertEqual([r["score"] for r in up["rules"]], [2, 1, 1, 0, 0])
        self.assertEqual(up["signal"]["level"], "strong_buy")
        self.assertEqual(up["signal"]["kind"], "buy")
        self.assertEqual(down["signal"]["level"], "strong_sell")
        self.assertEqual(down["signal"]["kind"], "sell")

    def test_mirror_symmetry(self):
        # 値動きを上下反転すると、判定もちょうど反対になる
        for xs in (uptrend(), downtrend(), ranging(), rebound()):
            a = signals.analyze(market(xs))
            b = signals.analyze(market(mirror(xs)))
            self.assertEqual([r["score"] for r in b["rules"]], [-r["score"] for r in a["rules"]])

    def test_trend_vs_rsi_caution(self):
        a = signals.analyze(market(uptrend()))  # まっすぐな上昇 → RSI は買われすぎ
        self.assertEqual(a["rules"][0]["score"], 2)
        self.assertEqual(a["rules"][3]["score"], -1)
        self.assertTrue(any("買われすぎ" in c for c in a["cautions"]))
        self.assertTrue(a["signal"]["conflict"])

    def test_source_specific_cautions(self):
        td = signals.analyze(market(ranging()))
        self.assertTrue(any("確定していない" in c for c in td["cautions"]))
        ecb = signals.analyze(market(ranging(), source="ecb"))
        self.assertFalse(any("確定していない" in c for c in ecb["cautions"]))
        self.assertTrue(any("ECB" in c for c in ecb["cautions"]))

    def test_comparisons_for_point_data(self):
        xs = [150.0 + i * 0.01 for i in range(200)]
        m = market(xs, source="ecb")
        m["price_time"] = m["candles"][-1]["t"]
        a = signals.analyze(m)
        comps = {c["label"]: c["change"] for c in a["summary"]["comparisons"]}
        self.assertAlmostEqual(comps["1週間前比"], 0.07, places=4)  # 7日前の値と比べる
        self.assertAlmostEqual(comps["1ヶ月前比"], 0.30, places=4)

    def test_weekly_uses_daily_points_and_last_published_day(self):
        xs = [150.0 + i * 0.1 for i in range(120)]
        m = market(xs, "1wk", source="ecb")
        last = m["candles"][-1]
        # 週の途中（木曜）まで公表されている場合: 「◯◯前比」は日々の値から計算する
        m["price_time"] = last["t"] + 3 * 86400
        m["price_date"] = "2028-04-20"
        m["points"] = [{"t": m["price_time"] - k * 86400, "c": 100.0 + k} for k in range(400, -1, -1)]
        m["points"][-1]["c"] = last["c"]
        a = signals.analyze(m)
        self.assertEqual(a["price_time_text"], "2028/04/20 公表分")
        comps = {c["label"]: c["change"] for c in a["summary"]["comparisons"]}
        self.assertAlmostEqual(comps["1ヶ月前比"], round(last["c"] - 130.0, 4))  # ちょうど30日前の値
        self.assertAlmostEqual(comps["1年前比"], round(last["c"] - 465.0, 4))

    def test_headline_and_labels(self):
        a = signals.analyze(market(rebound(), "1h"))
        self.assertEqual(a["ma_names"], {"short": "5時間線", "mid": "25時間線", "long": "75時間線"})
        self.assertIn("ドル円は", a["summary"]["headline"])
        self.assertEqual(a["summary"]["change_label"], "1時間前比")


class PromptTest(unittest.TestCase):
    def test_facts_contain_program_results(self):
        a = signals.analyze(market(rebound()))
        facts = prompt.format_facts(a)
        self.assertIn("5日線＝短期線、25日線＝中期線、75日線＝長期線", facts)
        self.assertIn(f"合計 {a['signal']['score']:+d}点", facts)
        self.assertIn(f"「{a['signal']['label']}」", facts)
        self.assertIn(signals.yen(a["summary"]["price"]) + "円", facts)
        for r in a["rules"]:
            self.assertIn(r["state"], facts)
        self.assertIn("【指標の意味】", facts)

    def test_messages_roles(self):
        messages = prompt.build_messages(signals.analyze(market(ranging())))
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertIn("## いまの相場", messages[0]["content"])
        self.assertIn("計算し直したり", messages[0]["content"])


if __name__ == "__main__":
    unittest.main()
