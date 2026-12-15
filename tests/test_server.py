"""ローカルWebサーバーのテスト（偽の取得元・偽の Ollama を使い、外部には接続しません）。"""

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import FakeOllama, frankfurter_payload, twelvedata_payload  # noqa: E402

from fxnavi import marketdata as md  # noqa: E402
from fxnavi import server  # noqa: E402
from fxnavi.config import Settings  # noqa: E402

POST_HEADERS = {"Content-Type": "application/json", "X-FXNavi": "1"}


def providers():
    def td(cfg, key):
        return md.parse_twelvedata(twelvedata_payload(200, cfg["seconds"]), cfg)

    def ecb(cfg):
        if cfg["intraday"]:
            raise md.DataError("15分足・1時間足を表示するには、APIキーの設定が必要です。", "needs_key")
        return md.parse_frankfurter(frankfurter_payload(2000 if cfg["id"] == "1wk" else 400), cfg)

    return {"twelvedata": td, "ecb": ecb}


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.mem = mock.patch("fxnavi.system.memory_gb", return_value=8)
        cls.mem.start()

    @classmethod
    def tearDownClass(cls):
        cls.mem.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.settings_path = Path(self.tmp.name) / ("settings-%s.json" % self._testMethodName)
        self.settings = Settings(self.settings_path)
        self.ollama = FakeOllama()
        self.state = server.AppState(
            settings=self.settings,
            market=md.MarketData(api_key_getter=self.settings.api_key, providers=providers()),
            ollama=self.ollama,
        )
        self.shutdown_called = threading.Event()
        self.state.on_shutdown = self.shutdown_called.set
        self.httpd = server.make_server(self.state, 0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.port = self.state.port

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)

    # -- 小さな道具 -----------------------------------------------------------
    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode("utf-8")
        conn.request(method, path, body=data, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, resp, raw

    def get_json(self, path, **kw):
        status, _, raw = self.request("GET", path, **kw)
        return status, json.loads(raw.decode("utf-8"))

    def post_json(self, path, body=None, headers=None):
        status, _, raw = self.request("POST", path, body if body is not None else {}, dict(POST_HEADERS, **(headers or {})))
        return status, json.loads(raw.decode("utf-8"))

    def post_stream(self, path, body):
        status, resp, raw = self.request("POST", path, body, POST_HEADERS)
        self.assertEqual(status, 200)
        self.assertTrue(resp.getheader("Content-Type").startswith("application/x-ndjson"))
        return [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]

    # -- 画面・静的ファイル -----------------------------------------------------
    def test_index_and_security_headers(self):
        status, resp, raw = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("ドル円シグナルナビ", raw.decode("utf-8"))
        self.assertIn("script-src 'self'", resp.getheader("Content-Security-Policy"))
        self.assertEqual(resp.getheader("X-Frame-Options"), "DENY")
        for path in ("/static/app.js", "/static/chart.js", "/static/style.css", "/favicon.ico"):
            self.assertEqual(self.request("GET", path)[0], 200, path)

    def test_path_traversal_is_blocked(self):
        for path in ("/static/../fxnavi/config.py", "/static/%2e%2e/fxnavi/config.py", "/static/..%2f..%2fapp.py",
                     "/static/%2fetc%2fpasswd"):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_foreign_host_is_rejected(self):
        status, _ = self.get_json("/api/ping", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        status, _ = self.get_json("/api/ping", headers={"Host": "localhost:%d" % self.port})
        self.assertEqual(status, 200)

    # -- レートと分析 -----------------------------------------------------------
    def test_market_daily_and_weekly(self):
        status, a = self.get_json("/api/market?tf=1d")
        self.assertEqual(status, 200)
        self.assertEqual(a["tf"], "1d")
        self.assertEqual(a["source"], "ecb")
        self.assertIn(a["signal"]["level"], ("strong_buy", "buy", "neutral", "sell", "strong_sell"))
        self.assertEqual(len(a["rules"]), 5)
        status, w = self.get_json("/api/market?tf=1wk")
        self.assertEqual((status, w["tf"]), (200, "1wk"))
        self.assertTrue(w["price_time_text"].endswith("公表分"))
        # 最後に見た時間足は、次に起動したときのために保存される
        self.assertEqual(json.loads(self.settings_path.read_text(encoding="utf-8"))["timeframe"], "1wk")

    def test_market_errors(self):
        status, err = self.get_json("/api/market?tf=15m")
        self.assertEqual((status, err["code"]), (400, "needs_key"))
        status, err = self.get_json("/api/market?tf=bogus")
        self.assertEqual(status, 400)

    def test_api_key_flow(self):
        status, err = self.post_json("/api/data/key", {"key": "bad key!"})
        self.assertEqual(status, 400)
        status, s = self.post_json("/api/data/key", {"key": "abcdEFGH1234"})
        self.assertEqual(status, 200)
        self.assertTrue(s["has_api_key"])
        self.assertEqual(s["api_key_hint"], "…1234")
        self.assertNotIn("abcdEFGH1234", json.dumps(self.get_json("/api/settings")[1]))  # キーそのものは返さない
        status, a = self.get_json("/api/market?tf=15m")
        self.assertEqual((status, a["source"]), (200, "twelvedata"))
        status, s = self.post_json("/api/data/key", {"key": ""})
        self.assertFalse(s["has_api_key"])

    # -- POST の安全確認 --------------------------------------------------------
    def test_post_requires_header_origin_and_json(self):
        body = json.dumps({"preset": "reasoning"}).encode()
        status, _, _ = self.request("POST", "/api/llm/select", body, {"Content-Type": "application/json"})
        self.assertEqual(status, 403)  # 専用ヘッダーなし
        status, _, _ = self.request("POST", "/api/llm/select", body,
                                    dict(POST_HEADERS, Origin="http://evil.example"))
        self.assertEqual(status, 403)  # ほかのサイトから
        status, _, _ = self.request("POST", "/api/llm/select", body, {"Content-Type": "text/plain", "X-FXNavi": "1"})
        self.assertEqual(status, 415)
        status, _, _ = self.request("POST", "/api/llm/select", b"{not json", POST_HEADERS)
        self.assertEqual(status, 400)
        status, _, _ = self.request("POST", "/api/llm/select", b"x" * (server.MAX_BODY + 1), POST_HEADERS)
        self.assertEqual(status, 400)
        self.assertEqual(self.settings.selected_preset(), "small")  # どれも反映されていない
        status, _ = self.post_json("/api/llm/select", {"preset": "reasoning"},
                                   headers={"Origin": "http://127.0.0.1:%d" % self.port})
        self.assertEqual(status, 200)
        self.assertEqual(self.settings.selected_preset(), "reasoning")

    # -- AIモデル ---------------------------------------------------------------
    def test_status_and_presets(self):
        status, s = self.get_json("/api/llm/status")
        self.assertEqual(status, 200)
        self.assertTrue(s["ollama"]["running"])
        self.assertFalse(s["ollama"]["starting"])
        self.assertEqual(s["selected"], "small")
        presets = {p["id"]: p for p in s["presets"]}
        self.assertTrue(presets["small"]["installed"])
        self.assertTrue(presets["small"]["is_default"])
        self.assertFalse(presets["reasoning"]["installed"])
        self.assertEqual(presets["small"]["warning"], "")
        self.assertIn("メモリ16GB", presets["reasoning"]["warning"])  # 8GB の Mac では注意を出す

    def test_select_and_model_validation(self):
        self.assertEqual(self.post_json("/api/llm/select", {"preset": "nope"})[0], 400)
        self.assertEqual(self.post_json("/api/llm/model", {"preset": "small", "model": "bad name; rm -rf"})[0], 400)
        self.assertEqual(self.post_json("/api/llm/model", {"preset": "small", "model": "../x"})[0], 400)
        status, s = self.post_json("/api/llm/model", {"preset": "reasoning", "model": " qwen3.5:2b ", "think": True})
        self.assertEqual(status, 200)
        self.assertEqual(self.settings.preset_model("reasoning"), {"model": "qwen3.5:2b", "think": True})
        self.post_json("/api/llm/reset")
        self.assertEqual(self.settings.preset_model("reasoning"), {"model": "qwen3.5:9b", "think": True})

    def test_explain_stream(self):
        events = self.post_stream("/api/llm/explain", {"tf": "1d"})
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[0], "start")
        self.assertEqual(kinds[-1], "done")
        self.assertIn("content", kinds)
        self.assertNotIn("thinking", kinds)
        self.assertEqual(events[0]["model"], "qwen3.5:4b")
        text = "".join(e["text"] for e in events if e["type"] == "content")
        self.assertIn("## いまの相場", text)
        call = self.ollama.chat_calls[-1]
        self.assertFalse(call["think"])
        self.assertEqual(call["options"]["temperature"], 0.6)  # 思考モードOFFの設定
        self.assertIn("【総合判定（プログラムによる）】", call["messages"][1]["content"])
        self.assertTrue(self.ollama.streams[-1].closed)

    def test_explain_with_thinking_preset(self):
        self.post_json("/api/llm/model", {"preset": "reasoning", "model": "qwen3.5:4b", "think": True})
        self.post_json("/api/llm/select", {"preset": "reasoning"})
        events = self.post_stream("/api/llm/explain", {"tf": "1d"})
        self.assertIn("thinking", [e["type"] for e in events])
        call = self.ollama.chat_calls[-1]
        self.assertTrue(call["think"])
        self.assertNotIn("temperature", call["options"])
        self.assertEqual(call["options"]["num_ctx"], 16384)

    def test_explain_errors(self):
        self.post_json("/api/llm/select", {"preset": "reasoning"})  # qwen3.5:9b は未導入
        events = self.post_stream("/api/llm/explain", {"tf": "1d"})
        self.assertEqual((events[-1]["type"], events[-1]["code"]), ("error", "model_missing"))
        self.ollama.running = False
        events = self.post_stream("/api/llm/explain", {"tf": "1d"})
        self.assertEqual((events[-1]["type"], events[-1]["code"]), ("error", "not_installed"))
        events = self.post_stream("/api/llm/explain", {"tf": "15m"})  # キーなしの15分足
        self.assertEqual((events[-1]["type"], events[-1]["code"]), ("error", "needs_key"))

    def test_explain_unloads_other_preset_model(self):
        self.ollama.models.append({"name": "qwen3.5:9b", "size": 6_600_000_000})
        self.ollama.loaded = ["qwen3.5:9b"]
        self.post_stream("/api/llm/explain", {"tf": "1d"})
        self.assertIn("qwen3.5:9b", self.ollama.unloaded)

    def test_pull_stream(self):
        events = self.post_stream("/api/llm/pull", {"preset": "reasoning"})
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[0], "start")
        self.assertEqual(kinds[-1], "done")
        progress = [e for e in events if e["type"] == "progress"]
        self.assertEqual(progress[-1]["completed"], 100)
        self.assertEqual(progress[-1]["total"], 100)
        self.assertEqual(progress[0]["status"], "モデルの情報を取得しています")
        presets = {p["id"]: p for p in events[-1]["status"]["presets"]}
        self.assertTrue(presets["reasoning"]["installed"])
        self.assertIsNone(self.state.pulling)

    def test_shutdown(self):
        status, body = self.post_json("/api/shutdown")
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertTrue(self.shutdown_called.wait(5))


if __name__ == "__main__":
    unittest.main()
