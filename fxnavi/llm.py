"""ローカルLLM（Ollama）とのやりとり。

- Ollama が止まっていれば自動で起動する（このアプリが起動したものは、終了時に止める）
- モデルの導入（ダウンロード）の進み具合を返す
- 解説文をストリーミングで生成する（思考モードの内容も別に受け取る）
- 使っていないモデルをメモリから下ろす（メモリ8GBのMacで重くならないように）
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .config import LOG_DIR, OLLAMA_URL


class OllamaError(Exception):
    """code: "not_running" / "not_found" / "memory" / "error" """

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


def normalize_model_name(name: str) -> str:
    """タグのないモデル名は ":latest" を補う（Ollama の一覧の表記に合わせる）。"""
    name = name.strip()
    last = name.rsplit("/", 1)[-1]
    return name if ":" in last else name + ":latest"


def friendly_error(raw: str) -> OllamaError:
    """Ollama の英語のエラーを、画面に出せる日本語にする。"""
    text = raw.lower()
    if "file does not exist" in text or ("not found" in text and "model" in text) or "manifest unknown" in text:
        return OllamaError("このモデルが見つかりませんでした。モデル名が正しいか確認してください。", "not_found")
    if "does not support thinking" in text:
        return OllamaError("このモデルは思考モードに対応していません。", "no_think")
    if "memory" in text and ("require" in text or "insufficient" in text or "not enough" in text):
        return OllamaError("メモリが足りないため、モデルを読み込めませんでした。小型モデルに切り替えるか、ほかのアプリを閉じてからお試しください。", "memory")
    if "no space left" in text:
        return OllamaError("ディスクの空き容量が足りません。不要なファイルを削除してからお試しください。", "disk")
    if any(w in text for w in ("connection", "timeout", "tls", "dial tcp", "eof", "network")):
        return OllamaError("通信が途切れました。インターネット接続を確認して、もう一度お試しください（ダウンロードは途中から再開されます）。", "network")
    return OllamaError("AIエンジン（Ollama）でエラーが発生しました: %s" % raw[:200], "error")


class Ollama:
    def __init__(self, base_url: str = OLLAMA_URL):
        self.base_url = base_url.rstrip("/")
        self._proc: Optional[subprocess.Popen] = None
        self._start_lock = threading.Lock()
        self._starting = False
        self.log_path: Path = LOG_DIR / "ollama.log"

    # -- HTTP ---------------------------------------------------------------
    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 5.0) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            self.base_url + path, data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raise friendly_error(self._http_error_text(e)) from None
        except (urllib.error.URLError, OSError) as e:
            raise OllamaError("AIエンジン（Ollama）に接続できませんでした（%s）" % getattr(e, "reason", e), "not_running") from None
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            return {}

    @staticmethod
    def _http_error_text(e: urllib.error.HTTPError) -> str:
        try:
            payload = json.loads(e.read().decode("utf-8"))
            if isinstance(payload, dict) and payload.get("error"):
                return str(payload["error"])
        except (ValueError, OSError):
            pass
        return "HTTP %d" % e.code

    def _stream(self, path: str, body: Dict[str, Any], timeout: float) -> Iterator[Dict[str, Any]]:
        """1行ずつ JSON が届く応答を読む。途中でやめると接続を閉じ、Ollama 側の処理も止まる。"""
        req = urllib.request.Request(
            self.base_url + path, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            raise friendly_error(self._http_error_text(e)) from None
        except (urllib.error.URLError, OSError) as e:
            raise OllamaError("AIエンジン（Ollama）に接続できませんでした（%s）" % getattr(e, "reason", e), "not_running") from None
        try:
            for raw in resp:
                line = raw.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line.decode("utf-8"))
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("error"):
                    raise friendly_error(str(obj["error"]))
                yield obj
        except (OSError, urllib.error.URLError) as e:
            raise OllamaError("AIエンジン（Ollama）との通信が途切れました（%s）" % e, "not_running") from None
        finally:
            resp.close()

    # -- 状態 ---------------------------------------------------------------
    def version(self) -> Optional[str]:
        try:
            return str(self._request("GET", "/api/version", timeout=2).get("version") or "?")
        except OllamaError:
            return None

    def is_running(self) -> bool:
        return self.version() is not None

    def list_models(self) -> List[Dict[str, Any]]:
        return list(self._request("GET", "/api/tags", timeout=5).get("models") or [])

    def running_models(self) -> List[Dict[str, Any]]:
        return list(self._request("GET", "/api/ps", timeout=5).get("models") or [])

    def find_model(self, name: str, models: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
        target = normalize_model_name(name)
        for m in models if models is not None else self.list_models():
            if normalize_model_name(str(m.get("name") or m.get("model") or "")) == target:
                return m
        return None

    @property
    def started_by_app(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def starting(self) -> bool:
        """いま起動の途中なら True（画面に「起動しています…」と出すため）。"""
        return self._starting

    # -- 起動・停止 ---------------------------------------------------------
    @staticmethod
    def find_binary() -> Optional[str]:
        candidates = [
            shutil.which("ollama"),
            "/opt/homebrew/bin/ollama",
            "/usr/local/bin/ollama",
            "/Applications/Ollama.app/Contents/Resources/ollama",
            str(Path.home() / "Applications/Ollama.app/Contents/Resources/ollama"),
        ]
        for c in candidates:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        return None

    def start(self, wait: float = 25.0) -> Dict[str, Any]:
        """Ollama が止まっていれば起動する。結果を {"ok", "code", "message"} で返す。"""
        with self._start_lock:
            if self.is_running():
                return {"ok": True, "code": "running", "message": "AIエンジンは起動しています。"}
            self._starting = True
            try:
                return self._launch(wait)
            finally:
                self._starting = False

    def _launch(self, wait: float) -> Dict[str, Any]:
        binary = self.find_binary()
        if not binary:
            return {"ok": False, "code": "not_installed",
                    "message": "AIエンジン（Ollama）が見つかりません。インストールしてから、もう一度お試しください。"}
        env = os.environ.copy()
        # メモリを節約する設定（Homebrew版 Ollama の案内と同じもの）
        env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
        env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            log = open(self.log_path, "ab")
        except OSError:
            log = subprocess.DEVNULL  # type: ignore[assignment]
        try:
            self._proc = subprocess.Popen(
                [binary, "serve"], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                env=env, start_new_session=True,
            )
        except OSError as e:
            return {"ok": False, "code": "start_failed", "message": "AIエンジンを起動できませんでした（%s）" % e}
        finally:
            if log is not subprocess.DEVNULL:
                log.close()  # type: ignore[union-attr]
        deadline = time.time() + wait
        while time.time() < deadline:
            if self._proc.poll() is not None:
                self._proc = None
                if self.is_running():  # 別の Ollama が先に起動していた
                    return {"ok": True, "code": "running", "message": "AIエンジンは起動しています。"}
                return {"ok": False, "code": "start_failed",
                        "message": "AIエンジンを起動できませんでした。詳しくは logs/ollama.log をご覧ください。"}
            if self.is_running():
                return {"ok": True, "code": "started", "message": "AIエンジンを起動しました。"}
            time.sleep(0.4)
        return {"ok": False, "code": "timeout", "message": "AIエンジンの起動に時間がかかっています。少し待ってから、もう一度お試しください。"}

    def stop_started(self) -> None:
        """このアプリが起動した Ollama だけを止める（もともと動いていたものは止めない）。"""
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()

    # -- モデル -------------------------------------------------------------
    def pull(self, model: str) -> Iterator[Dict[str, Any]]:
        return self._stream("/api/pull", {"model": model, "stream": True}, timeout=600)

    def unload(self, model: str) -> None:
        try:
            self._request("POST", "/api/generate", {"model": model, "keep_alive": 0}, timeout=30)
        except OllamaError:
            pass

    def chat(self, model: str, messages: List[Dict[str, str]], think: Optional[bool],
             options: Dict[str, Any], keep_alive: str = "10m") -> Iterator[Dict[str, Any]]:
        body: Dict[str, Any] = {
            "model": model, "messages": messages, "stream": True,
            "options": options, "keep_alive": keep_alive,
        }
        if think is not None:
            body["think"] = bool(think)
        stream = self._stream("/api/chat", body, timeout=900)
        try:
            first = next(stream)
        except StopIteration:
            return
        except OllamaError as e:
            if e.code != "no_think" or "think" not in body:
                raise
            # 思考モードに対応していないモデルなら、思考モードなしでやり直す
            body.pop("think")
            stream = self._stream("/api/chat", body, timeout=900)
            try:
                first = next(stream)
            except StopIteration:
                return
        try:
            yield first
            yield from stream
        finally:
            stream.close()
