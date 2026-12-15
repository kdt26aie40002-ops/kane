"""設定（settings.json）の読み書きのテスト。"""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fxnavi.config import PRESETS, Settings, is_valid_api_key, is_valid_model_name  # noqa: E402


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "settings.json"

    def test_defaults(self):
        s = Settings(self.path)
        self.assertEqual(s.selected_preset(), "small")
        self.assertEqual(s.preset_model("small"), {"model": "qwen3.5:4b", "think": False})
        self.assertEqual(s.preset_model("reasoning"), {"model": "qwen3.5:9b", "think": True})
        self.assertEqual(s.snapshot()["timeframe"], "1d")
        self.assertFalse(self.path.exists())  # 変更するまでファイルは作らない

    def test_round_trip_and_private_file(self):
        s = Settings(self.path)
        s.set_selected("reasoning")
        s.set_preset_model("small", "qwen3.5:2b", False)
        s.set_timeframe("1wk")
        s.set_api_key("  abcdEFGH1234  ")
        again = Settings(self.path)
        self.assertEqual(again.selected_preset(), "reasoning")
        self.assertEqual(again.preset_model("small")["model"], "qwen3.5:2b")
        self.assertEqual(again.snapshot()["timeframe"], "1wk")
        with mock.patch.dict(os.environ, {"FXNAVI_TWELVEDATA_KEY": ""}):
            self.assertEqual(again.api_key(), "abcdEFGH1234")
        mode = stat.S_IMODE(self.path.stat().st_mode)
        self.assertEqual(mode & 0o077, 0)  # APIキーを含むので、ほかのユーザーからは読めない
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["settings.json"])  # 一時ファイルが残らない

    def test_broken_or_tampered_file_is_ignored(self):
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(Settings(self.path).selected_preset(), "small")
        self.path.write_text(json.dumps({
            "selected_preset": "evil",
            "timeframe": "1y",
            "twelvedata_api_key": "<script>",
            "models": {"small": {"model": "bad name;", "think": "yes"}, "reasoning": "x"},
        }), encoding="utf-8")
        s = Settings(self.path)
        self.assertEqual(s.selected_preset(), "small")
        self.assertEqual(s.snapshot()["timeframe"], "1d")
        self.assertEqual(s.snapshot()["twelvedata_api_key"], "")
        self.assertEqual(s.preset_model("small"), {"model": "qwen3.5:4b", "think": False})

    def test_validation(self):
        s = Settings(self.path)
        with self.assertRaises(ValueError):
            s.set_selected("nope")
        with self.assertRaises(ValueError):
            s.set_preset_model("small", "a b", False)
        with self.assertRaises(ValueError):
            s.set_api_key("short")
        s.set_api_key("")  # 空にすると削除
        self.assertEqual(s.snapshot()["twelvedata_api_key"], "")

    def test_env_key_wins(self):
        s = Settings(self.path)
        s.set_api_key("fromfile1234")
        with mock.patch.dict(os.environ, {"FXNAVI_TWELVEDATA_KEY": "fromenv5678"}):
            self.assertEqual(s.api_key(), "fromenv5678")

    def test_reset_models(self):
        s = Settings(self.path)
        s.set_preset_model("reasoning", "qwen3.5:4b", False)
        s.reset_models()
        for pid, p in PRESETS.items():
            self.assertEqual(s.preset_model(pid), {"model": p["default_model"], "think": p["default_think"]})

    def test_name_and_key_patterns(self):
        for ok in ("qwen3.5:4b", "hf.co/user/model:Q4_K_M", "llama3"):
            self.assertTrue(is_valid_model_name(ok), ok)
        for bad in ("", " qwen", "-x", "a b", "x;rm", "../x", None, 3, "x" * 101):
            self.assertFalse(is_valid_model_name(bad), bad)
        self.assertTrue(is_valid_api_key("abcdEFGH1234"))
        for bad in ("short", "has space 1234", "x" * 129, None):
            self.assertFalse(is_valid_api_key(bad), bad)


if __name__ == "__main__":
    unittest.main()
