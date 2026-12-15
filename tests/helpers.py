"""テスト用の小さな道具（合成データ・偽の取得元・偽の Ollama）。"""

from __future__ import annotations

import datetime as dt
import math
import os
import sys
from typing import Any, Dict, Iterator, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fxnavi.marketdata import TIMEFRAMES, UTC, bar_label  # noqa: E402

BASE_T = int(dt.datetime(2026, 1, 5, tzinfo=UTC).timestamp())


def make_candles(closes: List[float], tf: str = "1d", spread: float = 0.3) -> List[Dict[str, Any]]:
    cfg = TIMEFRAMES[tf]
    out = []
    prev = closes[0]
    for n, c in enumerate(closes):
        o = prev
        t = BASE_T + n * cfg["seconds"]
        out.append({
            "t": t, "o": round(o, 4), "h": round(max(o, c) + spread, 4), "l": round(min(o, c) - spread, 4),
            "c": round(c, 4), "d": bar_label(t, cfg),
        })
        prev = c
    return out


def market(closes: List[float], tf: str = "1d", source: str = "twelvedata", **extra: Any) -> Dict[str, Any]:
    candles = make_candles(closes, tf)
    data = {
        "tf": tf,
        "source": source,
        "source_label": "テスト用データ",
        "source_note": "",
        "ohlc": source != "ecb",
        "forming_bar": source != "ecb",
        "candles": candles,
        "price": candles[-1]["c"],
        "price_time": candles[-1]["t"] + TIMEFRAMES[tf]["seconds"],
        "price_time_kind": "取得時刻",
        "fetched_at": candles[-1]["t"],
        "stale": False,
        "warning": "",
    }
    data.update(extra)
    return data


def uptrend(n: int = 300) -> List[float]:
    return [140 + i * 0.08 + math.sin(i / 3) * 0.25 for i in range(n)]


def downtrend(n: int = 300) -> List[float]:
    return [170 - i * 0.08 + math.sin(i / 3) * 0.25 for i in range(n)]


def ranging(n: int = 300) -> List[float]:
    return [150 + math.sin(i / 2.5) * 0.6 for i in range(n)]


def rebound(n: int = 300) -> List[float]:
    """上昇の流れの中で少し押し目をつけ、直近で再び上がり始めた形（ゴールデンクロス直後）。"""
    xs, v = [], 140.0
    for i in range(n):
        if i < n - 11:
            v += 0.05
        elif i < n - 5:
            v -= 0.15
        else:
            v += 0.2
        xs.append(v + (0.2 if i % 2 else -0.2))
    return xs


def mirror(xs: List[float], center: float = 150.0) -> List[float]:
    """上下を反転した値動き（上昇↔下落）。"""
    return [2 * center - x for x in xs]


def frankfurter_payload(days: int = 200, start: dt.date = dt.date(2026, 1, 1), base: float = 150.0) -> Dict[str, Any]:
    """Frankfurter API の応答と同じ形のデータ（平日だけ）。"""
    rates = {}
    day = start
    n = 0
    while len(rates) < days:
        if day.weekday() < 5:
            rates[day.isoformat()] = {"JPY": round(base + n * 0.05, 3)}
            n += 1
        day += dt.timedelta(days=1)
    return {"amount": 1.0, "base": "USD", "start_date": start.isoformat(), "end_date": day.isoformat(), "rates": rates}


def twelvedata_payload(n: int = 120, interval_seconds: int = 3600, newest_first: bool = True) -> Dict[str, Any]:
    """Twelve Data の time_series の応答と同じ形のデータ。"""
    values = []
    for i in range(n):
        t = dt.datetime(2026, 3, 2, tzinfo=UTC) + dt.timedelta(seconds=i * interval_seconds)
        c = 150 + i * 0.01
        values.append({
            "datetime": t.strftime("%Y-%m-%d %H:%M:%S"),
            "open": f"{c - 0.005:.5f}", "high": f"{c + 0.02:.5f}", "low": f"{c - 0.02:.5f}", "close": f"{c:.5f}",
        })
    if newest_first:
        values.reverse()
    return {"meta": {"symbol": "USD/JPY", "interval": "1h"}, "values": values, "status": "ok"}


class FakeStream:
    """Ollama のストリーミング応答の代わり（close されたかを記録する）。"""

    def __init__(self, events: List[Dict[str, Any]]):
        self._events = iter(events)
        self.closed = False

    def __iter__(self) -> Iterator[Dict[str, Any]]:
        return self

    def __next__(self) -> Dict[str, Any]:
        return next(self._events)

    def close(self) -> None:
        self.closed = True


class FakeOllama:
    """llm.Ollama と同じ使い方ができる偽物（ネットワークもモデルも使わない）。"""

    def __init__(self, running: bool = True, models: Optional[List[str]] = None):
        self.running = running
        self.models = [{"name": m, "size": 3_400_000_000} for m in (models or ["qwen3.5:4b"])]
        self.loaded: List[str] = []
        self.unloaded: List[str] = []
        self.chat_calls: List[Dict[str, Any]] = []
        self.streams: List[FakeStream] = []
        self.started_by_app = False
        self.starting = False

    def version(self) -> Optional[str]:
        return "0.0-test" if self.running else None

    def list_models(self) -> List[Dict[str, Any]]:
        return list(self.models)

    def running_models(self) -> List[Dict[str, Any]]:
        return [{"name": m} for m in self.loaded]

    def find_model(self, name: str, models: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
        from fxnavi.llm import normalize_model_name

        for m in models if models is not None else self.models:
            if normalize_model_name(m["name"]) == normalize_model_name(name):
                return m
        return None

    @staticmethod
    def find_binary() -> Optional[str]:
        return "/usr/bin/true"

    def start(self, wait: float = 0) -> Dict[str, Any]:
        if self.running:
            return {"ok": True, "code": "running", "message": "running"}
        return {"ok": False, "code": "not_installed", "message": "AIエンジン（Ollama）が見つかりません。"}

    def unload(self, model: str) -> None:
        self.unloaded.append(model)
        if model in self.loaded:
            self.loaded.remove(model)

    def pull(self, model: str) -> FakeStream:
        stream = FakeStream([
            {"status": "pulling manifest"},
            {"status": "pulling abc", "digest": "sha256:abc", "total": 100, "completed": 40},
            {"status": "pulling abc", "digest": "sha256:abc", "total": 100, "completed": 100},
            {"status": "success"},
        ])
        self.streams.append(stream)
        self.models.append({"name": model, "size": 1_000_000_000})
        return stream

    def chat(self, model: str, messages: List[Dict[str, str]], think: Optional[bool], options: Dict[str, Any],
             keep_alive: str = "10m") -> FakeStream:
        self.chat_calls.append({"model": model, "messages": messages, "think": think, "options": options})
        self.loaded = [model]
        events = []
        if think:
            events.append({"message": {"role": "assistant", "thinking": "考え中…"}, "done": False})
        events += [
            {"message": {"role": "assistant", "content": "## いまの相場\n"}, "done": False},
            {"message": {"role": "assistant", "content": "テストです。"}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop",
             "eval_count": 20, "eval_duration": 1_000_000_000, "load_duration": 0},
        ]
        stream = FakeStream(events)
        self.streams.append(stream)
        return stream
