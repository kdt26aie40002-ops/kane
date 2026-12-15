"""テクニカル指標の計算（すべてプログラム側で計算し、LLMには計算させません）。

どの関数も入力と同じ長さのリストを返し、計算に必要な本数がそろっていない位置は None です。
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence

Series = List[Optional[float]]


def sma(values: Sequence[float], n: int) -> Series:
    """単純移動平均（SMA）。"""
    out: Series = [None] * len(values)
    if n <= 0:
        return out
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def ema(values: Sequence[Optional[float]], n: int) -> Series:
    """指数平滑移動平均（EMA）。先頭の None は飛ばし、最初の n 本の単純平均を起点にする。"""
    out: Series = [None] * len(values)
    start = next((i for i, v in enumerate(values) if v is not None), None)
    if start is None or n <= 0:
        return out
    seed_end = start + n - 1
    if seed_end >= len(values):
        return out
    window = values[start:seed_end + 1]
    if any(v is None for v in window):
        raise ValueError("EMA の入力の途中に欠損があります")
    prev = sum(window) / n  # type: ignore[arg-type]
    out[seed_end] = prev
    k = 2.0 / (n + 1)
    for i in range(seed_end + 1, len(values)):
        v = values[i]
        if v is None:
            raise ValueError("EMA の入力の途中に欠損があります")
        prev = v * k + prev * (1 - k)
        out[i] = prev
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def rsi(closes: Sequence[float], n: int = 14) -> Series:
    """RSI（ワイルダーの平滑化）。0〜100。"""
    out: Series = [None] * len(closes)
    if len(closes) <= n:
        return out
    gain = loss = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gain += max(d, 0.0)
        loss += max(-d, 0.0)
    avg_gain, avg_loss = gain / n, loss / n
    out[n] = _rsi_value(avg_gain, avg_loss)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (n - 1) + max(d, 0.0)) / n
        avg_loss = (avg_loss * (n - 1) + max(-d, 0.0)) / n
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def macd(closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> Dict[str, Series]:
    """MACD 線（短期EMA−長期EMA）、シグナル線（MACDのEMA）、ヒストグラム（差）。"""
    ema_fast = ema(closes, fast)
    ema_slow = ema(closes, slow)
    line: Series = [
        (f - s) if (f is not None and s is not None) else None for f, s in zip(ema_fast, ema_slow)
    ]
    sig = ema(line, signal)
    hist: Series = [(m - s) if (m is not None and s is not None) else None for m, s in zip(line, sig)]
    return {"macd": line, "signal": sig, "hist": hist}


def bollinger(closes: Sequence[float], n: int = 20, k: float = 2.0) -> Dict[str, Series]:
    """ボリンジャーバンド（中心=SMA、上下=±kσ。σは母標準偏差）。%B とバンド幅(%)も返す。"""
    size = len(closes)
    mid = sma(closes, n)
    upper: Series = [None] * size
    lower: Series = [None] * size
    pct_b: Series = [None] * size
    width: Series = [None] * size
    for i in range(n - 1, size):
        m = mid[i]
        if m is None:
            continue
        window = closes[i - n + 1:i + 1]
        sd = math.sqrt(sum((x - m) ** 2 for x in window) / n)
        up, lo = m + k * sd, m - k * sd
        upper[i], lower[i] = up, lo
        pct_b[i] = (closes[i] - lo) / (up - lo) if up > lo else 0.5
        width[i] = (up - lo) / m * 100.0 if m else None
    return {"upper": upper, "mid": mid, "lower": lower, "pct_b": pct_b, "width": width}


def atr(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], n: int = 14) -> Series:
    """ATR（平均的な値動きの幅。ワイルダーの平滑化）。"""
    size = len(closes)
    out: Series = [None] * size
    if size < n:
        return out
    tr: List[float] = []
    for i in range(size):
        if i == 0:
            tr.append(highs[i] - lows[i])
        else:
            pc = closes[i - 1]
            tr.append(max(highs[i] - lows[i], abs(highs[i] - pc), abs(lows[i] - pc)))
    prev = sum(tr[:n]) / n
    out[n - 1] = prev
    for i in range(n, size):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i] = prev
    return out


def crosses(fast: Series, slow: Series) -> List[Dict[str, object]]:
    """短期線が長期線を上抜け（golden）・下抜け（dead）した位置の一覧。"""
    result: List[Dict[str, object]] = []
    prev_diff: Optional[float] = None
    for i, (f, s) in enumerate(zip(fast, slow)):
        if f is None or s is None:
            prev_diff = None
            continue
        diff = f - s
        if prev_diff is not None:
            if prev_diff <= 0 < diff:
                result.append({"i": i, "type": "golden"})
            elif prev_diff >= 0 > diff:
                result.append({"i": i, "type": "dead"})
        if diff != 0:
            prev_diff = diff
        elif prev_diff is None:
            prev_diff = diff
    return result


# 使う指標のパラメータ（画面の説明やLLMへの説明と共通）
PARAMS = {
    "sma_short": 5,
    "sma_mid": 25,
    "sma_long": 75,
    "rsi": 14,
    "macd": (12, 26, 9),
    "bb": (20, 2.0),
    "atr": 14,
}


def compute_all(candles: Sequence[Dict[str, float]]) -> Dict[str, Series]:
    closes = [c["c"] for c in candles]
    highs = [c["h"] for c in candles]
    lows = [c["l"] for c in candles]
    fast, slow, sig = PARAMS["macd"]
    bb_n, bb_k = PARAMS["bb"]
    m = macd(closes, fast, slow, sig)
    bb = bollinger(closes, bb_n, bb_k)
    return {
        "sma5": sma(closes, PARAMS["sma_short"]),
        "sma25": sma(closes, PARAMS["sma_mid"]),
        "sma75": sma(closes, PARAMS["sma_long"]),
        "rsi": rsi(closes, PARAMS["rsi"]),
        "macd": m["macd"],
        "macd_signal": m["signal"],
        "macd_hist": m["hist"],
        "bb_upper": bb["upper"],
        "bb_mid": bb["mid"],
        "bb_lower": bb["lower"],
        "bb_pct_b": bb["pct_b"],
        "bb_width": bb["width"],
        "atr": atr(highs, lows, closes, PARAMS["atr"]),
    }
