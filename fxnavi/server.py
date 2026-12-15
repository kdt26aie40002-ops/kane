"""画面（ブラウザ）とやりとりするローカルWebサーバー。

127.0.0.1（このパソコンの中）だけで待ち受け、ほかのWebサイトから操作されないように
Host / Origin と専用ヘッダーを確認します。売買の発注を行う機能はありません。
"""

from __future__ import annotations

import json
import mimetypes
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from . import APP_ID, APP_NAME, APP_VERSION, prompt, signals, system
from .config import MODEL_SUGGESTIONS, PRESETS, STATIC_DIR, Settings, is_valid_model_name
from .llm import Ollama, OllamaError, normalize_model_name
from .marketdata import TIMEFRAMES, DataError, MarketData

CSRF_HEADER = "X-FXNavi"
MAX_BODY = 64 * 1024

PULL_STATUS_JA = {
    "pulling manifest": "モデルの情報を取得しています",
    "verifying sha256 digest": "ダウンロードしたファイルを確認しています",
    "writing manifest": "仕上げをしています",
    "removing any unused layers": "仕上げをしています",
    "success": "導入が完了しました",
}


class AppState:
    def __init__(self, settings: Optional[Settings] = None, market: Optional[MarketData] = None,
                 ollama: Optional[Ollama] = None):
        self.settings = settings or Settings()
        self.market = market or MarketData(api_key_getter=self.settings.api_key)
        self.ollama = ollama or Ollama()
        self.analyses: Dict[str, Dict[str, Any]] = {}
        self.analyses_lock = threading.Lock()
        self.explain_lock = threading.Lock()
        self.pull_lock = threading.Lock()
        self.pulling: Optional[str] = None
        self.port = 0
        self.httpd: Optional[ThreadingHTTPServer] = None
        self.on_shutdown: Optional[Callable[[], None]] = None

    # -- 分析 ---------------------------------------------------------------
    def analysis_for(self, tf: str, force: bool = False) -> Dict[str, Any]:
        market = self.market.get(tf, force=force)
        analysis = signals.analyze(market)
        with self.analyses_lock:
            self.analyses[tf] = analysis
        return analysis

    def last_analysis(self, tf: str) -> Dict[str, Any]:
        with self.analyses_lock:
            cached = self.analyses.get(tf)
        return cached or self.analysis_for(tf)

    # -- LLM の状態 ---------------------------------------------------------
    def llm_status(self) -> Dict[str, Any]:
        version = self.ollama.version()
        running = version is not None
        models, loaded = [], []
        if running:
            try:
                models = self.ollama.list_models()
                loaded = [normalize_model_name(str(m.get("name") or "")) for m in self.ollama.running_models()]
            except OllamaError:
                pass
        mem = system.memory_gb()
        presets = []
        for pid, p in PRESETS.items():
            m = self.settings.preset_model(pid)
            found = self.ollama.find_model(m["model"], models) if running else None
            is_default = normalize_model_name(m["model"]) == normalize_model_name(p["default_model"])
            size_gb = round(found["size"] / 1e9, 1) if found and found.get("size") else (p["approx_size_gb"] if is_default else None)
            need_gb = p["recommended_ram_gb"] if is_default else (round(size_gb * 1.3 + 3) if size_gb else None)
            warning = ""
            if mem and need_gb and mem < need_gb:
                warning = (f"このMac（メモリ{mem}GB）では動作がかなり遅くなるおそれがあります"
                           f"（目安: メモリ{need_gb}GB以上）。")
            presets.append({
                "id": pid,
                "label": p["label"],
                "tagline": p["tagline"],
                "description": p["description"],
                "model": m["model"],
                "think": m["think"],
                "default_model": p["default_model"],
                "default_think": p["default_think"],
                "is_default": is_default and m["think"] == p["default_think"],
                "installed": found is not None,
                "size_gb": size_gb,
                "size_is_estimate": found is None,
                "loaded": normalize_model_name(m["model"]) in loaded,
                "warning": warning,
            })
        return {
            "ollama": {
                "running": running,
                "starting": self.ollama.starting and not running,
                "version": version,
                "installed": running or self.ollama.find_binary() is not None,
                "started_by_app": self.ollama.started_by_app,
            },
            "system": {"memory_gb": mem, "chip": system.chip_name()},
            "selected": self.settings.selected_preset(),
            "presets": presets,
            "pulling": self.pulling,
            "suggestions": MODEL_SUGGESTIONS,
        }

    def unload_other_models(self, keep_model: str) -> None:
        """選ばれていないプリセットのモデルがメモリに残っていたら下ろす。"""
        keep = normalize_model_name(keep_model)
        try:
            loaded = [normalize_model_name(str(m.get("name") or "")) for m in self.ollama.running_models()]
        except OllamaError:
            return
        ours = {normalize_model_name(self.settings.preset_model(pid)["model"]) for pid in PRESETS}
        for name in loaded:
            if name != keep and name in ours:
                self.ollama.unload(name)

    def shutdown(self) -> None:
        if self.on_shutdown:
            self.on_shutdown()


class StreamWriter:
    """1行1JSON（NDJSON）で少しずつ返すための小さな道具。最初の書き込みでヘッダーを送る。"""

    def __init__(self, handler: BaseHTTPRequestHandler):
        self.handler = handler
        self.started = False

    def send(self, obj: Dict[str, Any]) -> None:
        if not self.started:
            self.started = True
            h = self.handler
            h.send_response(200)
            h.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            h.send_header("Cache-Control", "no-store")
            h.send_header("X-Content-Type-Options", "nosniff")
            h.end_headers()
        self.handler.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.handler.wfile.flush()


class Handler(BaseHTTPRequestHandler):
    server_version = "fxnavi/" + APP_VERSION
    protocol_version = "HTTP/1.0"
    state: AppState  # make_server() で設定

    # -- 共通 ---------------------------------------------------------------
    def log_message(self, fmt: str, *args: Any) -> None:  # アクセスログは出さない
        pass

    def _allowed_hosts(self) -> set:
        port = self.state.port
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _check_host(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        if host not in self._allowed_hosts():
            self._send_json({"error": "このアドレスからは利用できません"}, 403)
            return False
        return True

    def _check_post(self) -> bool:
        origin = self.headers.get("Origin")
        if origin and origin.lower() not in {f"http://{h}" for h in self._allowed_hosts()}:
            self._send_json({"error": "ほかのサイトからの操作はできません"}, 403)
            return False
        if self.headers.get(CSRF_HEADER) != "1":
            self._send_json({"error": "不正なリクエストです"}, 403)
            return False
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send_json({"error": "不正なリクエストです"}, 415)
            return False
        return True

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("too large")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def _send_json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, rel: str) -> None:
        base = STATIC_DIR.resolve()
        try:
            path = (base / rel).resolve()
            path.relative_to(base)
        except (ValueError, OSError):
            self._send_json({"error": "見つかりません"}, 404)
            return
        if not path.is_file():
            self._send_json({"error": "見つかりません"}, 404)
            return
        body = path.read_bytes()
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self._security_headers()
        if path.suffix == ".html":
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )
        self.end_headers()
        self.wfile.write(body)

    # -- GET ----------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        if not self._check_host():
            return
        path, _, query = self.path.partition("?")
        params = urllib.parse.parse_qs(query)
        try:
            if path in ("/", "/index.html"):
                return self._send_static("index.html")
            if path.startswith("/static/"):
                return self._send_static(urllib.parse.unquote(path[len("/static/"):]))
            if path == "/favicon.ico":
                return self._send_static("favicon.svg")
            if path == "/api/ping":
                return self._send_json({"app": APP_ID, "name": APP_NAME, "version": APP_VERSION})
            if path == "/api/market":
                return self._get_market(params)
            if path == "/api/llm/status":
                return self._send_json(self.state.llm_status())
            if path == "/api/settings":
                return self._send_json(self._public_settings())
            self._send_json({"error": "見つかりません"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # pragma: no cover - 想定外のエラーも画面に伝える
            traceback.print_exc()
            self._send_json({"error": "アプリ内部でエラーが発生しました"}, 500)

    def _public_settings(self) -> Dict[str, Any]:
        key = self.state.settings.api_key()
        snap = self.state.settings.snapshot()
        return {
            "timeframe": snap["timeframe"],
            "has_api_key": bool(key),
            "api_key_hint": ("…" + key[-4:]) if key else "",
            "timeframes": [{"id": k, "label": v["label"], "intraday": v["intraday"]} for k, v in TIMEFRAMES.items()],
        }

    def _get_market(self, params: Dict[str, Any]) -> None:
        tf = (params.get("tf") or ["1d"])[0]
        force = (params.get("refresh") or ["0"])[0] == "1"
        if tf not in TIMEFRAMES:
            return self._send_json({"error": "不明な時間足です", "code": "format"}, 400)
        try:
            analysis = self.state.analysis_for(tf, force=force)
        except DataError as e:
            status = 400 if e.code in ("needs_key", "bad_key") else 503 if e.code == "limit" else 502
            return self._send_json({"error": str(e), "code": e.code}, status)
        self.state.settings.set_timeframe(tf)
        self._send_json(analysis)

    # -- POST ---------------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802
        if not self._check_host() or not self._check_post():
            return
        try:
            body = self._read_json()
        except (ValueError, UnicodeDecodeError):
            return self._send_json({"error": "リクエストの形式が正しくありません"}, 400)
        routes = {
            "/api/llm/start": self._post_start,
            "/api/llm/select": self._post_select,
            "/api/llm/model": self._post_model,
            "/api/llm/reset": self._post_reset,
            "/api/llm/pull": self._post_pull,
            "/api/llm/explain": self._post_explain,
            "/api/data/key": self._post_api_key,
            "/api/shutdown": self._post_shutdown,
        }
        route = routes.get(self.path.partition("?")[0])
        if route is None:
            return self._send_json({"error": "見つかりません"}, 404)
        try:
            route(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # pragma: no cover
            traceback.print_exc()
            try:
                self._send_json({"error": "アプリ内部でエラーが発生しました"}, 500)
            except OSError:
                pass

    def _post_start(self, body: Dict[str, Any]) -> None:
        result = self.state.ollama.start()
        self._send_json({"result": result, "status": self.state.llm_status()})

    def _post_select(self, body: Dict[str, Any]) -> None:
        pid = body.get("preset")
        if pid not in PRESETS:
            return self._send_json({"error": "不明なモデルの種類です"}, 400)
        self.state.settings.set_selected(pid)
        keep = self.state.settings.preset_model(pid)["model"]
        threading.Thread(target=self.state.unload_other_models, args=(keep,), daemon=True).start()
        self._send_json({"status": self.state.llm_status()})

    def _post_model(self, body: Dict[str, Any]) -> None:
        pid, model, think = body.get("preset"), body.get("model"), body.get("think")
        if pid not in PRESETS:
            return self._send_json({"error": "不明なモデルの種類です"}, 400)
        model = model.strip() if isinstance(model, str) else model
        if not is_valid_model_name(model):
            return self._send_json({"error": "モデル名の形式が正しくありません（例: qwen3.5:4b）"}, 400)
        self.state.settings.set_preset_model(pid, model, bool(think))
        self._send_json({"status": self.state.llm_status()})

    def _post_reset(self, body: Dict[str, Any]) -> None:
        self.state.settings.reset_models()
        self._send_json({"status": self.state.llm_status()})

    def _post_api_key(self, body: Dict[str, Any]) -> None:
        key = body.get("key", "")
        if not isinstance(key, str):
            return self._send_json({"error": "APIキーの形式が正しくありません"}, 400)
        try:
            self.state.settings.set_api_key(key)
        except ValueError:
            return self._send_json({"error": "APIキーの形式が正しくありません。Twelve Data の画面でコピーしたキーを、そのまま貼り付けてください。"}, 400)
        self.state.market.clear()
        with self.state.analyses_lock:
            self.state.analyses.clear()
        self._send_json(self._public_settings())

    def _post_shutdown(self, body: Dict[str, Any]) -> None:
        self._send_json({"ok": True})
        threading.Thread(target=self.state.shutdown, daemon=True).start()

    # -- モデルの導入（ダウンロード） ---------------------------------------
    def _post_pull(self, body: Dict[str, Any]) -> None:
        pid = body.get("preset")
        if pid not in PRESETS:
            return self._send_json({"error": "不明なモデルの種類です"}, 400)
        model = self.state.settings.preset_model(pid)["model"]
        if not self.state.pull_lock.acquire(blocking=False):
            return self._send_json({"error": "いま別のモデルを導入しています。終わるまでお待ちください。"}, 409)
        out = StreamWriter(self)
        stream = None
        try:
            self.state.pulling = model
            started = self.state.ollama.start()
            if not started["ok"]:
                out.send({"type": "error", "message": started["message"], "code": started["code"]})
                return
            out.send({"type": "start", "model": model})
            layers: Dict[str, Any] = {}
            last_sent = 0.0
            last_status = ""
            stream = self.state.ollama.pull(model)
            for ev in stream:
                status = str(ev.get("status") or "")
                digest = ev.get("digest")
                if digest and ev.get("total"):
                    layers[digest] = (ev.get("completed") or 0, ev["total"])
                total = sum(t for _, t in layers.values())
                done = sum(min(c, t) for c, t in layers.values())
                now = time.time()
                if status != last_status or now - last_sent > 0.25:
                    ja = PULL_STATUS_JA.get(status) or ("ダウンロードしています" if status.startswith("pulling") else status)
                    out.send({"type": "progress", "status": ja, "completed": done, "total": total})
                    last_sent, last_status = now, status
            out.send({"type": "done", "status": self.state.llm_status()})
        except OllamaError as e:
            out.send({"type": "error", "message": str(e), "code": e.code})
        except (BrokenPipeError, ConnectionResetError):
            pass  # 画面側で中止された → 下の finally で Ollama への接続も閉じる（ダウンロードも止まる）
        finally:
            if stream is not None:
                stream.close()
            self.state.pulling = None
            self.state.pull_lock.release()

    # -- AIによる解説 -------------------------------------------------------
    def _post_explain(self, body: Dict[str, Any]) -> None:
        tf = body.get("tf") if body.get("tf") in TIMEFRAMES else "1d"
        if not self.state.explain_lock.acquire(blocking=False):
            return self._send_json({"error": "いま別の解説を作成しています。終わるまでお待ちください。"}, 409)
        out = StreamWriter(self)
        stream = None
        try:
            try:
                analysis = self.state.last_analysis(tf)
            except DataError as e:
                out.send({"type": "error", "message": str(e), "code": e.code})
                return
            pid = self.state.settings.selected_preset()
            preset = PRESETS[pid]
            choice = self.state.settings.preset_model(pid)
            model, think = choice["model"], bool(choice["think"])

            started = self.state.ollama.start()
            if not started["ok"]:
                out.send({"type": "error", "message": started["message"], "code": started["code"]})
                return
            if self.state.ollama.find_model(model) is None:
                out.send({"type": "error", "code": "model_missing",
                          "message": f"「{preset['label']}」（{model}）がまだ導入されていません。モデルの「導入する」ボタンを押してください。"})
                return
            self.state.unload_other_models(model)

            options: Dict[str, Any] = {"num_ctx": preset["num_ctx"], "num_predict": preset["num_predict"]}
            if not think:
                options.update(preset["options_no_think"])
            out.send({
                "type": "start", "model": model, "preset": pid, "preset_label": preset["label"], "think": think,
                "tf": tf, "tf_label": analysis["tf_label"], "data_time": analysis["price_time_text"],
                "signal": analysis["signal"]["label"],
            })
            t0 = time.time()
            first_token_at: Optional[float] = None
            stats: Dict[str, Any] = {}
            stream = self.state.ollama.chat(model, prompt.build_messages(analysis), think, options)
            for ev in stream:
                msg = ev.get("message") or {}
                thinking, content = msg.get("thinking"), msg.get("content")
                if (thinking or content) and first_token_at is None:
                    first_token_at = time.time()
                if thinking:
                    out.send({"type": "thinking", "text": thinking})
                if content:
                    out.send({"type": "content", "text": content})
                if ev.get("done"):
                    eval_count = ev.get("eval_count") or 0
                    eval_ns = ev.get("eval_duration") or 0
                    stats = {
                        "done_reason": ev.get("done_reason"),
                        "tokens": eval_count,
                        "tokens_per_sec": round(eval_count / (eval_ns / 1e9), 1) if eval_ns else None,
                        "load_seconds": round((ev.get("load_duration") or 0) / 1e9, 1),
                    }
            stats["seconds"] = round(time.time() - t0, 1)
            stats["wait_seconds"] = round((first_token_at or time.time()) - t0, 1)
            out.send({"type": "done", **stats})
        except OllamaError as e:
            out.send({"type": "error", "message": str(e), "code": e.code})
        except (BrokenPipeError, ConnectionResetError):
            pass  # 画面側で中止された → finally で生成も止める
        finally:
            if stream is not None:
                stream.close()
            self.state.explain_lock.release()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(state: AppState, port: int, host: str = "127.0.0.1") -> Server:
    handler = type("BoundHandler", (Handler,), {"state": state})
    httpd = Server((host, port), handler)
    state.port = httpd.server_address[1]
    state.httpd = httpd
    return httpd
