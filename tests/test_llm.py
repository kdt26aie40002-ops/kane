"""Ollama とのやりとりのテスト（このテストの中で動く偽の Ollama サーバーを使います）。"""

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fxnavi.llm import Ollama, OllamaError, friendly_error, normalize_model_name  # noqa: E402


class FakeOllamaHandler(BaseHTTPRequestHandler):
    calls: list = []

    def log_message(self, *args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _lines(self, objs):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        for o in objs:
            self.wfile.write((json.dumps(o) + "\n").encode())
            self.wfile.flush()

    def do_GET(self):
        if self.path == "/api/version":
            return self._json({"version": "9.9.9"})
        if self.path == "/api/tags":
            return self._json({"models": [{"name": "qwen3.5:4b", "size": 3_400_000_000},
                                          {"name": "plain:latest", "size": 1}]})
        if self.path == "/api/ps":
            return self._json({"models": [{"name": "qwen3.5:4b"}]})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, body))
        model = body.get("model")
        if self.path == "/api/chat":
            if model == "missing":
                return self._json({"error": 'model "missing" not found, try pulling it first'}, 404)
            if model == "nothink" and "think" in body:
                return self._json({"error": '"nothink" does not support thinking'}, 400)
            if model == "midfail":
                return self._lines([{"message": {"content": "途中"}, "done": False},
                                    {"error": "model requires more system memory (8.0 GiB) than is available (4.0 GiB)"}])
            events = []
            if body.get("think"):
                events.append({"message": {"thinking": "まず…"}, "done": False})
            events += [{"message": {"content": "こん"}, "done": False},
                       {"message": {"content": "にちは"}, "done": False},
                       {"message": {"content": ""}, "done": True, "done_reason": "stop", "eval_count": 3}]
            return self._lines(events)
        if self.path == "/api/pull":
            return self._lines([{"status": "pulling manifest"}, {"status": "success"}])
        if self.path == "/api/generate":
            return self._json({"done": True})
        self._json({"error": "not found"}, 404)


class OllamaClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllamaHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.client = Ollama("http://127.0.0.1:%d" % cls.httpd.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        FakeOllamaHandler.calls.clear()

    def test_status(self):
        self.assertEqual(self.client.version(), "9.9.9")
        self.assertTrue(self.client.is_running())
        self.assertEqual(self.client.find_model("qwen3.5:4b")["size"], 3_400_000_000)
        self.assertIsNotNone(self.client.find_model("plain"))  # ":latest" を補って探す
        self.assertIsNone(self.client.find_model("qwen3.5:9b"))
        self.assertEqual(self.client.running_models()[0]["name"], "qwen3.5:4b")

    def test_chat_stream_and_options(self):
        events = list(self.client.chat("qwen3.5:4b", [{"role": "user", "content": "hi"}], False, {"num_ctx": 8192}))
        text = "".join((e.get("message") or {}).get("content") or "" for e in events)
        self.assertEqual(text, "こんにちは")
        path, body = FakeOllamaHandler.calls[-1]
        self.assertEqual(path, "/api/chat")
        self.assertIs(body["think"], False)
        self.assertTrue(body["stream"])
        self.assertEqual(body["options"], {"num_ctx": 8192})

    def test_thinking_is_separate(self):
        events = list(self.client.chat("qwen3.5:4b", [], True, {}))
        self.assertEqual(events[0]["message"]["thinking"], "まず…")

    def test_retry_without_think(self):
        events = list(self.client.chat("nothink", [], True, {}))
        self.assertTrue(events[-1]["done"])
        bodies = [b for p, b in FakeOllamaHandler.calls if p == "/api/chat"]
        self.assertEqual(len(bodies), 2)
        self.assertIn("think", bodies[0])
        self.assertNotIn("think", bodies[1])

    def test_errors_are_translated(self):
        with self.assertRaises(OllamaError) as cm:
            list(self.client.chat("missing", [], False, {}))
        self.assertEqual(cm.exception.code, "not_found")
        with self.assertRaises(OllamaError) as cm:
            list(self.client.chat("midfail", [], False, {}))
        self.assertEqual(cm.exception.code, "memory")

    def test_pull_and_unload(self):
        statuses = [e["status"] for e in self.client.pull("qwen3.5:2b")]
        self.assertEqual(statuses, ["pulling manifest", "success"])
        self.client.unload("qwen3.5:4b")
        self.assertEqual(FakeOllamaHandler.calls[-1], ("/api/generate", {"model": "qwen3.5:4b", "keep_alive": 0}))

    def test_not_running(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]  # 閉じたあとは、だれも待ち受けていないポート
        client = Ollama("http://127.0.0.1:%d" % port)
        self.assertIsNone(client.version())
        with self.assertRaises(OllamaError) as cm:
            client.list_models()
        self.assertEqual(cm.exception.code, "not_running")
        client.unload("x")  # 止まっていてもエラーにしない
        self.assertFalse(client.started_by_app)


class StartTest(unittest.TestCase):
    """Ollama の起動（本物の Ollama の代わりに、すぐ終了する小さなスクリプトを使う）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client = Ollama("http://127.0.0.1:9")  # だれも待ち受けていないアドレス
        self.client.log_path = Path(self.tmp.name) / "logs" / "ollama.log"

    def test_starting_flag_and_failure(self):
        script = Path(self.tmp.name) / "fake-ollama"
        script.write_text("#!/bin/sh\necho starting \"$1\"\nsleep 1\nexit 1\n", encoding="utf-8")
        script.chmod(0o755)
        results = []
        with mock.patch.object(Ollama, "find_binary", return_value=str(script)):
            t = threading.Thread(target=lambda: results.append(self.client.start(wait=5)))
            t.start()
            deadline = time.time() + 3
            while not self.client.starting and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(self.client.starting)  # 起動の途中
            t.join(10)
        self.assertFalse(self.client.starting)
        self.assertEqual(results[0]["code"], "start_failed")
        self.assertFalse(self.client.started_by_app)
        self.assertIn("starting serve", self.client.log_path.read_text(encoding="utf-8"))

    def test_not_installed(self):
        with mock.patch.object(Ollama, "find_binary", return_value=None):
            result = self.client.start(wait=1)
        self.assertEqual((result["ok"], result["code"]), (False, "not_installed"))
        self.assertFalse(self.client.starting)


class HelpersTest(unittest.TestCase):
    def test_normalize_model_name(self):
        self.assertEqual(normalize_model_name("qwen3.5"), "qwen3.5:latest")
        self.assertEqual(normalize_model_name(" qwen3.5:4b "), "qwen3.5:4b")
        self.assertEqual(normalize_model_name("user/model"), "user/model:latest")
        self.assertEqual(normalize_model_name("registry.local:5000/model"), "registry.local:5000/model:latest")

    def test_friendly_error(self):
        cases = {
            "pull model manifest: file does not exist": "not_found",
            'model "x" not found, try pulling it first': "not_found",
            '"gemma3:1b" does not support thinking': "no_think",
            "model requires more system memory (9.1 GiB) than is available (5.2 GiB)": "memory",
            "write /models/blobs: no space left on device": "disk",
            "dial tcp: lookup registry.ollama.ai: no such host": "network",
            "something else": "error",
        }
        for raw, code in cases.items():
            self.assertEqual(friendly_error(raw).code, code, raw)


if __name__ == "__main__":
    unittest.main()
