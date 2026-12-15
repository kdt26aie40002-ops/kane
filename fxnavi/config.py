"""アプリの設定（モデルのプリセット、保存される利用者の設定）。"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
SETTINGS_PATH = Path(os.environ.get("FXNAVI_SETTINGS", str(BASE_DIR / "settings.json")))
LOG_DIR = BASE_DIR / "logs"

DEFAULT_PORT = 8765
OLLAMA_URL = os.environ.get("FXNAVI_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")

# ---------------------------------------------------------------------------
# モデルのプリセット
#   small     : 初期設定。メモリ8GBのM3 Macでも軽快に動く小型モデル（思考モードOFFで速く答える）
#   reasoning : 推論力重視。より大きいモデル＋思考モードONで、じっくり考えてから説明する
# 画面の「詳細設定」から、各プリセットで使うモデル名と思考モードを変更できます。
# ---------------------------------------------------------------------------
PRESETS: Dict[str, Dict[str, Any]] = {
    "small": {
        "id": "small",
        "label": "小型モデル",
        "tagline": "速くて軽い（おすすめ）",
        "description": "メモリ8GBのMacでも快適に動きます。解説は数十秒ほどでできあがります。",
        "default_model": "qwen3.5:4b",
        "default_think": False,
        "approx_size_gb": 4.0,
        "recommended_ram_gb": 8,
        # 生成の設定（思考モードOFF向け。Qwen3.5 の推奨値に近い控えめな設定）
        "num_ctx": 8192,
        "num_predict": 1500,
        "options_no_think": {"temperature": 0.6, "top_p": 0.8, "top_k": 20},
    },
    "reasoning": {
        "id": "reasoning",
        "label": "推論力重視モデル",
        "tagline": "じっくり考えて丁寧に説明",
        "description": "答える前にじっくり考えるので、理由の説明がより丁寧になります。そのぶん時間がかかり、メモリを多く使います。",
        "default_model": "qwen3.5:9b",
        "default_think": True,
        "approx_size_gb": 7.0,
        "recommended_ram_gb": 16,
        "num_ctx": 16384,
        "num_predict": 8192,
        "options_no_think": {"temperature": 0.6, "top_p": 0.8, "top_k": 20},
    },
}
DEFAULT_PRESET = "small"

# 詳細設定の入力欄に出す候補（どれも Ollama の公式ライブラリにあるモデル）
MODEL_SUGGESTIONS = [
    {"model": "qwen3.5:2b", "note": "さらに軽い（約2.7GB）"},
    {"model": "qwen3.5:4b", "note": "小型の標準（約4GB）"},
    {"model": "qwen3.5:9b", "note": "推論力重視の標準（約7GB・メモリ16GB以上推奨）"},
]

MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/:]{0,99}$")

TIMEFRAME_IDS = ("15m", "1h", "1d", "1wk")
DEFAULT_TIMEFRAME = "1d"


def is_valid_model_name(name: Any) -> bool:
    return isinstance(name, str) and bool(MODEL_NAME_RE.match(name))


TWELVEDATA_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{8,128}$")


def is_valid_api_key(key: Any) -> bool:
    return isinstance(key, str) and bool(TWELVEDATA_KEY_RE.match(key))


def default_settings() -> Dict[str, Any]:
    return {
        "selected_preset": DEFAULT_PRESET,
        "timeframe": DEFAULT_TIMEFRAME,
        "twelvedata_api_key": "",
        "models": {
            pid: {"model": p["default_model"], "think": p["default_think"]}
            for pid, p in PRESETS.items()
        },
    }


class Settings:
    """settings.json に保存される利用者の設定。スレッドセーフ。"""

    def __init__(self, path: Path = SETTINGS_PATH):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data = self._load()

    # -- 読み込み・検証 -------------------------------------------------------
    def _load(self) -> Dict[str, Any]:
        data = default_settings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return data
        if not isinstance(raw, dict):
            return data
        if raw.get("selected_preset") in PRESETS:
            data["selected_preset"] = raw["selected_preset"]
        if raw.get("timeframe") in TIMEFRAME_IDS:
            data["timeframe"] = raw["timeframe"]
        if is_valid_api_key(raw.get("twelvedata_api_key")):
            data["twelvedata_api_key"] = raw["twelvedata_api_key"]
        models = raw.get("models")
        if isinstance(models, dict):
            for pid in PRESETS:
                entry = models.get(pid)
                if not isinstance(entry, dict):
                    continue
                if is_valid_model_name(entry.get("model")):
                    data["models"][pid]["model"] = entry["model"]
                if isinstance(entry.get("think"), bool):
                    data["models"][pid]["think"] = entry["think"]
        return data

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    # -- 参照・更新 -----------------------------------------------------------
    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def selected_preset(self) -> str:
        with self._lock:
            return self._data["selected_preset"]

    def preset_model(self, preset_id: str) -> Dict[str, Any]:
        with self._lock:
            return dict(self._data["models"][preset_id])

    def set_selected(self, preset_id: str) -> None:
        if preset_id not in PRESETS:
            raise ValueError("unknown preset")
        with self._lock:
            self._data["selected_preset"] = preset_id
            self._save_locked()

    def set_timeframe(self, tf: str) -> None:
        if tf not in TIMEFRAME_IDS:
            return
        with self._lock:
            if self._data["timeframe"] != tf:
                self._data["timeframe"] = tf
                self._save_locked()

    def set_preset_model(self, preset_id: str, model: str, think: bool) -> None:
        if preset_id not in PRESETS:
            raise ValueError("unknown preset")
        if not is_valid_model_name(model):
            raise ValueError("invalid model name")
        with self._lock:
            self._data["models"][preset_id] = {"model": model, "think": bool(think)}
            self._save_locked()

    def api_key(self) -> str:
        """Twelve Data の APIキー（環境変数 FXNAVI_TWELVEDATA_KEY があればそちらを優先）。"""
        env = os.environ.get("FXNAVI_TWELVEDATA_KEY", "").strip()
        if is_valid_api_key(env):
            return env
        with self._lock:
            return self._data.get("twelvedata_api_key", "")

    def set_api_key(self, key: str) -> None:
        key = (key or "").strip()
        if key and not is_valid_api_key(key):
            raise ValueError("invalid api key")
        with self._lock:
            self._data["twelvedata_api_key"] = key
            self._save_locked()

    def reset_models(self) -> None:
        with self._lock:
            self._data["models"] = default_settings()["models"]
            self._save_locked()
