"""テクニカル指標から売買シグナルを判定する（ルールはすべてプログラム側）。

5つの観点で点数をつけ、合計で総合シグナルを決めます。
  トレンド（移動平均線の並び）…… -2〜+2 点（順張り）
  ゴールデン/デッドクロス ……… -1〜+1 点（順張り）
  MACD ……………………………… -1〜+1 点（順張り）
  RSI ………………………………… -1〜+1 点（逆張り）
  ボリンジャーバンド …………… -1〜+1 点（逆張り）
合計 -6〜+6 点。+4以上=強い買い、+2以上=買い、-2以下=売り、-4以下=強い売り、それ以外=中立。
"""

from __future__ import annotations

import datetime as dt
import statistics
from typing import Any, Dict, List, Optional

from . import indicators
from .indicators import PARAMS
from .marketdata import JST, TIMEFRAMES, fx_market_status

MAX_SCORE = 6
CROSS_LOOKBACK = 5  # 直近何本以内のクロスを「最近のクロス」とみなすか
MACD_LOOKBACK = 3

LEVELS = {
    # id: (ラベル, 短いラベル, 説明)
    "strong_buy": ("強い買いシグナル", "強い買い",
                   "多くの指標が「上がる方向（ドル高・円安）」を示しています。"),
    "buy": ("買いシグナル", "買い",
            "「上がる方向（ドル高・円安）」を示す指標がやや優勢です。"),
    "neutral": ("中立（様子見）", "中立",
                "上がる方向・下がる方向のどちらにも、はっきりとは傾いていません。"),
    "sell": ("売りシグナル", "売り",
             "「下がる方向（ドル安・円高）」を示す指標がやや優勢です。"),
    "strong_sell": ("強い売りシグナル", "強い売り",
                    "多くの指標が「下がる方向（ドル安・円高）」を示しています。"),
}

MEANINGS = {
    "buy": "ここでの「買い」は、ドルを買う（円を売る）方向が有利と判定された、という意味です。",
    "sell": "ここでの「売り」は、ドルを売る（円を買う）方向が有利と判定された、という意味です。",
    "neutral": "無理に売買せず、様子を見る場面と判定されました。",
}


# ---------------------------------------------------------------------------
# 表示用の小さな関数
# ---------------------------------------------------------------------------
def yen(v: float, digits: int = 3) -> str:
    return f"{v:,.{digits}f}"


def signed_yen(v: float, digits: int = 3) -> str:
    return f"{v:+,.{digits}f}"


def sen(v: float) -> str:
    """円の差を「銭」で表す（0.01円 = 1銭）。"""
    return f"{v * 100:+,.1f}銭"


def ago_text(k: int, tf: Dict[str, Any]) -> str:
    if k <= 0:
        return "最新の足で"
    if tf["id"] == "15m":
        minutes = k * 15
        return f"{minutes}分前に" if minutes < 60 else f"約{minutes / 60:.1f}時間前に".replace(".0時間", "時間")
    if tf["id"] == "1h":
        return f"{k}時間前に"
    if tf["id"] == "1d":
        return f"{k}営業日前に"
    return f"{k}週前に"


def ma_names(tf: Dict[str, Any]) -> Dict[str, str]:
    u = tf["ma_unit"]
    return {
        "short": f"{PARAMS['sma_short']}{u}線",
        "mid": f"{PARAMS['sma_mid']}{u}線",
        "long": f"{PARAMS['sma_long']}{u}線",
    }


def _direction(score: int) -> str:
    return "buy" if score > 0 else "sell" if score < 0 else "neutral"


def _rule(key: str, name: str, style: str, score: int, state: str, value_text: str, explanation: str) -> Dict[str, Any]:
    return {
        "key": key,
        "name": name,
        "style": style,  # "trend"（流れに乗る=順張り） / "contrarian"（行き過ぎを見る=逆張り）
        "score": score,
        "direction": _direction(score),
        "state": state,
        "value_text": value_text,
        "explanation": explanation,
    }


# ---------------------------------------------------------------------------
# 各ルール
# ---------------------------------------------------------------------------
def rule_trend(i: int, closes: List[float], ind: Dict[str, List[Optional[float]]], tf: Dict[str, Any]) -> Dict[str, Any]:
    names = ma_names(tf)
    c, s25, s75 = closes[i], ind["sma25"][i], ind["sma75"][i]
    s25_prev = ind["sma25"][i - 5] if i >= 5 else None
    atr_now = ind["atr"][i] or 0.0
    title = "トレンド（移動平均線の並び）"
    if s25 is None or s75 is None or s25_prev is None:
        return _rule("trend", title, "trend", 0, "判定できません", "データ不足",
                     "移動平均線を計算するためのデータが足りません。")
    slope = s25 - s25_prev
    flat = max(atr_now * 0.1, c * 0.0002)  # 傾きがこれより小さければ「横ばい」
    rising, falling = slope > flat, slope < -flat
    slope_word = "上向き" if rising else "下向き" if falling else "横ばい"
    value = f"価格 {yen(c)} ／ {names['mid']} {yen(s25)}（{slope_word}） ／ {names['long']} {yen(s75)}"
    # 小さなAIでも取り違えないよう、線の役割（中期・長期）を名前に添える
    mid, long_ = f"中期線（{names['mid']}）", f"長期線（{names['long']}）"

    if c > s25 > s75:
        if rising:
            return _rule("trend", title, "trend", 2, "上昇トレンド", value,
                         f"価格が{mid}と{long_}の上にあり、中期線も上向きです。"
                         "上昇の流れが続いていると考えられます。")
        return _rule("trend", title, "trend", 1, "上昇気味（勢いは弱め）", value,
                     f"価格は{mid}と{long_}の上にありますが、中期線は{slope_word}で、"
                     "上昇の勢いは強くありません。")
    if c < s25 < s75:
        if falling:
            return _rule("trend", title, "trend", -2, "下降トレンド", value,
                         f"価格が{mid}と{long_}の下にあり、中期線も下向きです。"
                         "下落の流れが続いていると考えられます。")
        return _rule("trend", title, "trend", -1, "下落気味（勢いは弱め）", value,
                     f"価格は{mid}と{long_}の下にありますが、中期線は{slope_word}で、"
                     "下落の勢いは強くありません。")
    if c > s25 and rising:
        return _rule("trend", title, "trend", 1, "上向きに変わりつつある", value,
                     f"価格が上向きの{mid}を上回っています。ただし中期線と{long_}の並びは"
                     "まだそろっておらず、はっきりした上昇トレンドとまでは言えません。")
    if c < s25 and falling:
        return _rule("trend", title, "trend", -1, "下向きに変わりつつある", value,
                     f"価格が下向きの{mid}を下回っています。ただし中期線と{long_}の並びは"
                     "まだそろっておらず、はっきりした下降トレンドとまでは言えません。")
    return _rule("trend", title, "trend", 0, "方向感なし（もみ合い）", value,
                 "価格と移動平均線の位置関係がそろっておらず、はっきりした流れは出ていません。")


def rule_cross(i: int, ind: Dict[str, List[Optional[float]]], tf: Dict[str, Any]) -> Dict[str, Any]:
    names = ma_names(tf)
    s5, s25 = ind["sma5"][i], ind["sma25"][i]
    title = "ゴールデンクロス／デッドクロス"
    if s5 is None or s25 is None:
        return _rule("cross", title, "trend", 0, "判定できません", "データ不足", "移動平均線のデータが足りません。")
    value = f"{names['short']} {yen(s5)} ／ {names['mid']} {yen(s25)}"
    short, mid = f"短期線（{names['short']}）", f"中期線（{names['mid']}）"
    all_crosses = indicators.crosses(ind["sma5"], ind["sma25"])
    recent = [x for x in all_crosses if int(x["i"]) > i - CROSS_LOOKBACK]
    if recent:
        last = recent[-1]
        when = ago_text(i - int(last["i"]), tf)
        if last["type"] == "golden":
            return _rule("cross", title, "trend", 1, "ゴールデンクロス", value,
                         f"{when}、{short}が{mid}を下から上に抜けました（ゴールデンクロス）。"
                         "上昇に転じるサインとされます。")
        return _rule("cross", title, "trend", -1, "デッドクロス", value,
                     f"{when}、{short}が{mid}を上から下に抜けました（デッドクロス）。"
                     "下落に転じるサインとされます。")
    pos = "上" if s5 > s25 else "下"
    text = f"直近{CROSS_LOOKBACK}本の間に、{short}と{mid}の交差（クロス）はありません。"
    if all_crosses:
        last = all_crosses[-1]
        kind = "ゴールデンクロス" if last["type"] == "golden" else "デッドクロス"
        text += f"最後のクロスは{ago_text(i - int(last['i']), tf)}起きた{kind}です。"
    return _rule("cross", title, "trend", 0, f"クロスなし（{names['short']}が{pos}）", value, text)


def rule_macd(i: int, ind: Dict[str, List[Optional[float]]], tf: Dict[str, Any]) -> Dict[str, Any]:
    m, s, h = ind["macd"][i], ind["macd_signal"][i], ind["macd_hist"][i]
    title = "MACD（勢いの変化）"
    if m is None or s is None or h is None:
        return _rule("macd", title, "trend", 0, "判定できません", "データ不足", "MACDを計算するためのデータが足りません。")
    value = f"MACD {m:+.3f} ／ シグナル {s:+.3f}"
    # 直近でヒストグラムの符号が変わったか（= MACD線とシグナル線のクロス）
    crossed_at = None
    for j in range(i, max(i - MACD_LOOKBACK, 0), -1):
        a, b = ind["macd_hist"][j - 1], ind["macd_hist"][j]
        if a is not None and b is not None and (a <= 0 < b or a >= 0 > b):
            crossed_at = j
            break
    if h > 0:
        if crossed_at is not None:
            text = f"{ago_text(i - crossed_at, tf)}、MACD線がシグナル線を下から上に抜けました。上昇の勢いが強まり始めたサインです。"
            state = "上抜け（買いのサイン）"
        else:
            text = "MACD線がシグナル線より上にあり、上昇の勢いが優勢です。"
            state = "上昇の勢いが優勢"
        if m < 0:
            text += "ただしMACDはまだ0より下で、下落からの戻りの途中とも考えられます。"
        return _rule("macd", title, "trend", 1, state, value, text)
    if h < 0:
        if crossed_at is not None:
            text = f"{ago_text(i - crossed_at, tf)}、MACD線がシグナル線を上から下に抜けました。下落の勢いが強まり始めたサインです。"
            state = "下抜け（売りのサイン）"
        else:
            text = "MACD線がシグナル線より下にあり、下落の勢いが優勢です。"
            state = "下落の勢いが優勢"
        if m > 0:
            text += "ただしMACDはまだ0より上で、上昇の途中の一休みとも考えられます。"
        return _rule("macd", title, "trend", -1, state, value, text)
    return _rule("macd", title, "trend", 0, "勢いは中立", value, "MACD線とシグナル線がほぼ同じ位置にあり、勢いに偏りはありません。")


def rule_rsi(i: int, ind: Dict[str, List[Optional[float]]]) -> Dict[str, Any]:
    r = ind["rsi"][i]
    title = f"RSI（{PARAMS['rsi']}本・買われすぎ／売られすぎ）"
    if r is None:
        return _rule("rsi", title, "contrarian", 0, "判定できません", "データ不足", "RSIを計算するためのデータが足りません。")
    value = f"RSI {r:.1f}（0〜100）"
    if r >= 70:
        return _rule("rsi", title, "contrarian", -1, "買われすぎ", value,
                     f"RSIが{r:.1f}で、目安の70以上です。短い期間に買われすぎていて、反落（下がる）に注意が必要な水準です。")
    if r <= 30:
        return _rule("rsi", title, "contrarian", 1, "売られすぎ", value,
                     f"RSIが{r:.1f}で、目安の30以下です。短い期間に売られすぎていて、反発（上がる）しやすい水準です。")
    if r >= 50:
        return _rule("rsi", title, "contrarian", 0, "やや強い（過熱感なし）", value,
                     f"RSIは{r:.1f}で、真ん中の50より上です。上昇の勢いがやや強いものの、買われすぎ（70以上）ではありません。")
    return _rule("rsi", title, "contrarian", 0, "やや弱い（売られすぎではない）", value,
                 f"RSIは{r:.1f}で、真ん中の50より下です。下落の勢いがやや強いものの、売られすぎ（30以下）ではありません。")


def rule_bollinger(i: int, closes: List[float], ind: Dict[str, List[Optional[float]]]) -> Dict[str, Any]:
    n, k = PARAMS["bb"]
    u, mid, lo, pb = ind["bb_upper"][i], ind["bb_mid"][i], ind["bb_lower"][i], ind["bb_pct_b"][i]
    title = f"ボリンジャーバンド（{n}本・±{k:g}σ）"
    if u is None or lo is None or mid is None or pb is None:
        return _rule("bb", title, "contrarian", 0, "判定できません", "データ不足", "バンドを計算するためのデータが足りません。")
    c = closes[i]
    value = f"上限 {yen(u)} ／ 中心 {yen(mid)} ／ 下限 {yen(lo)}"
    if u - lo <= max(1e-9, abs(c) * 1e-6):
        # 値動きがほとんどなく、バンドの幅がゼロに近い（上限・下限の判定が意味を持たない）
        return _rule("bb", title, "contrarian", 0, "バンドの幅がほぼゼロ", value,
                     "この期間は値動きがほとんどなく、バンドの幅がほぼゼロのため、行き過ぎの判定はしていません。")
    if c >= u:
        return _rule("bb", title, "contrarian", -1, "上限に到達（行き過ぎ）", value,
                     f"価格がバンドの上限（{yen(u)}円）に届いています。統計的には行き過ぎで、いったん下がりやすい位置です。"
                     "ただし強い上昇トレンドでは、上限に沿って上がり続けることもあります（バンドウォーク）。")
    if c <= lo:
        return _rule("bb", title, "contrarian", 1, "下限に到達（下げすぎ）", value,
                     f"価格がバンドの下限（{yen(lo)}円）に届いています。統計的には下げすぎで、いったん上がりやすい位置です。"
                     "ただし強い下降トレンドでは、下限に沿って下がり続けることもあります（バンドウォーク）。")
    where = "上限に近い位置" if pb >= 0.8 else "下限に近い位置" if pb <= 0.2 else "中ほど"
    return _rule("bb", title, "contrarian", 0, f"バンドの内側（{where}）", value,
                 f"価格はバンドの内側の{where}にあります（%B {pb:.2f}。0=下限、1=上限）。行き過ぎのサインは出ていません。")


# ---------------------------------------------------------------------------
# 相場の状況
# ---------------------------------------------------------------------------
def _price_at_or_before(candles: List[Dict[str, Any]], target_t: float, seconds: int) -> Optional[float]:
    """target_t の時点ですでに確定していた値。

    seconds > 0 のときは「足」（t から seconds の間）として、その時点までに終わった足の終値を使う。
    seconds == 0 のときは「時点の値」（ECBの参考レートなど）として、t が target_t 以前の値を使う。
    """
    for c in reversed(candles):
        if c["t"] + seconds <= target_t:
            return c["c"]
    return None


def _span_text(seconds: float) -> str:
    days = seconds / 86400
    if days < 2:
        return f"約{max(1, round(seconds / 3600))}時間"
    if days < 14:
        return f"約{round(days)}日"
    if days < 60:
        return f"約{round(days / 7)}週間"
    if days < 700:
        return f"約{round(days / 30.4)}ヶ月"
    return f"約{round(days / 365)}年"


def market_summary(candles: List[Dict[str, Any]], ind: Dict[str, List[Optional[float]]], tf: Dict[str, Any],
                   start: int, price_time: int, point_data: bool = False,
                   points: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """points: 足より細かい「時点の値」（ECBの週足のときの日々の値）。あれば「◯◯前比」に使う。"""
    i = len(candles) - 1
    closes = [c["c"] for c in candles]
    c = closes[i]
    prev = closes[i - 1]
    change = c - prev
    comparisons = []
    ref, span = (points, 0) if points else (candles, 0 if point_data else tf["seconds"])
    for label, secs in tf["comparisons"]:
        base = _price_at_or_before(ref, price_time - secs, span)
        if base:
            comparisons.append({"label": label, "change": round(c - base, 4), "pct": round((c - base) / base * 100, 2)})
    window = candles[start:]
    hi = max(x["h"] for x in window)
    lo = min(x["l"] for x in window)
    pos = (c - lo) / (hi - lo) if hi > lo else 0.5
    atr_now = ind["atr"][i]
    atr_window = [v for v in ind["atr"][start:] if v is not None]
    vol_state, vol_ratio = "判定できません", None
    if atr_now and atr_window:
        med = statistics.median(atr_window)
        vol_ratio = atr_now / med if med else None
        if vol_ratio is not None:
            vol_state = "いつもより大きい" if vol_ratio >= 1.3 else "いつもより小さい" if vol_ratio <= 0.75 else "普段並み"
    zone = "高値圏" if pos >= 0.8 else "安値圏" if pos <= 0.2 else "中ほど"
    return {
        "price": c,
        "prev_close": prev,
        "change": round(change, 4),
        "change_pct": round(change / prev * 100, 2) if prev else 0.0,
        "change_label": tf["prev_label"],
        "comparisons": comparisons,
        "range_high": hi,
        "range_low": lo,
        "range_pos": round(pos, 3),
        "range_zone": zone,
        "range_label": f"表示期間（{_span_text(window[-1]['t'] - window[0]['t'] + tf['seconds'])}）",
        "atr": round(atr_now, 4) if atr_now else None,
        "atr_pct": round(atr_now / c * 100, 2) if atr_now else None,
        "vol_ratio": round(vol_ratio, 2) if vol_ratio else None,
        "vol_state": vol_state,
    }


def level_for(score: int) -> str:
    if score >= 4:
        return "strong_buy"
    if score >= 2:
        return "buy"
    if score <= -4:
        return "strong_sell"
    if score <= -2:
        return "sell"
    return "neutral"


def _verdict(score: int) -> Dict[str, Any]:
    level = level_for(score)
    label, short, desc = LEVELS[level]
    kind = "buy" if level in ("buy", "strong_buy") else "sell" if level in ("sell", "strong_sell") else "neutral"
    return {"level": level, "kind": kind, "label": label, "short": short, "description": desc, "meaning": MEANINGS[kind]}


def _fmt_time(t: int) -> str:
    return dt.datetime.fromtimestamp(t, JST).strftime("%Y/%m/%d %H:%M")


def _price_time_text(market: Dict[str, Any]) -> str:
    if market.get("source") == "ecb":
        # ECB の参考レートは「何日の分か」が分かるように日付で示す（週足でも、最後に公表された日）
        day = market.get("price_date") or market["candles"][-1]["d"]
        return day.replace("-", "/") + " 公表分"
    return _fmt_time(int(market["price_time"]))


def _round_series(values: List[Optional[float]]) -> List[Optional[float]]:
    return [None if v is None else round(v, 4) for v in values]


# ---------------------------------------------------------------------------
# まとめ
# ---------------------------------------------------------------------------
def analyze(market: Dict[str, Any]) -> Dict[str, Any]:
    tf = TIMEFRAMES[market["tf"]]
    candles: List[Dict[str, Any]] = market["candles"]
    closes = [c["c"] for c in candles]
    ind = indicators.compute_all(candles)
    i = len(candles) - 1
    start = max(0, len(candles) - tf["display"])

    rules = [
        rule_trend(i, closes, ind, tf),
        rule_cross(i, ind, tf),
        rule_macd(i, ind, tf),
        rule_rsi(i, ind),
        rule_bollinger(i, closes, ind),
    ]
    score = int(sum(r["score"] for r in rules))
    verdict = _verdict(score)
    buys = sum(1 for r in rules if r["score"] > 0)
    sells = sum(1 for r in rules if r["score"] < 0)
    neutrals = len(rules) - buys - sells
    conflict = buys > 0 and sells > 0

    point_data = not market.get("forming_bar", False) and not market.get("ohlc", True)
    summary = market_summary(candles, ind, tf, start, market["price_time"], point_data=point_data,
                             points=market.get("points"))
    trend_state = rules[0]["state"]
    summary["trend_state"] = trend_state
    summary["headline"] = (
        f"ドル円は{yen(summary['price'])}円です。流れは「{trend_state}」、"
        f"値動きの大きさは「{summary['vol_state']}」です。"
    )

    # 注意点（プログラムが機械的に出すもの）
    cautions: List[str] = []
    if conflict:
        cautions.append(f"指標の見方が分かれています（買い寄り{buys}・売り寄り{sells}）。シグナルの信頼度は低めです。")
    if rules[0]["score"] > 0 and rules[3]["score"] < 0:
        cautions.append("上昇の流れは続いていますが、RSIでは買われすぎです。急な反落に注意しましょう。")
    if rules[0]["score"] < 0 and rules[3]["score"] > 0:
        cautions.append("下落の流れは続いていますが、RSIでは売られすぎです。急な反発に注意しましょう。")
    widths = [w for w in ind["bb_width"][max(0, i - 120):i + 1] if w is not None]
    if len(widths) > 20 and ind["bb_width"][i] is not None and ind["bb_width"][i] <= min(widths) * 1.1:
        cautions.append("ボリンジャーバンドの幅が最近でいちばん狭くなっています（スクイーズ）。近いうちに大きく動く前触れのことがあります。")
    if summary["vol_state"] == "いつもより大きい":
        cautions.append("値動きがいつもより大きくなっています。予想と逆に動いたときの損失も大きくなりやすい状況です。")
    if market.get("forming_bar"):
        cautions.append("最新の足はまだ確定していないため、値動きによって判定が変わることがあります。")
    if market.get("source") == "ecb":
        cautions.append("ECBの参考レートは1営業日に1回の値なので、日中の値動きは反映されていません。")

    status = fx_market_status()
    names = ma_names(tf)
    chart_crosses = [
        {"i": int(x["i"]) - start, "type": x["type"]}
        for x in indicators.crosses(ind["sma5"], ind["sma25"]) if int(x["i"]) >= start
    ]
    series = {k: _round_series(v[start:]) for k, v in ind.items() if k not in ("bb_width",)}

    return {
        "tf": tf["id"],
        "tf_label": tf["label"],
        "bar": tf["bar"],
        "ma_names": names,
        "params": {"rsi": PARAMS["rsi"], "macd": list(PARAMS["macd"]), "bb": list(PARAMS["bb"]), "atr": PARAMS["atr"]},
        "source": market["source"],
        "source_label": market["source_label"],
        "source_note": market.get("source_note", ""),
        "ohlc": market["ohlc"],
        "stale": market.get("stale", False),
        "warning": market.get("warning", ""),
        "fetched_at": int(market["fetched_at"]),
        "price_time": int(market["price_time"]),
        "price_time_text": _price_time_text(market),
        "price_time_kind": market.get("price_time_kind", "時刻"),
        "forming_bar": bool(market.get("forming_bar")),
        "market_status": status,
        "summary": summary,
        "rules": rules,
        "signal": dict(
            verdict,
            score=score,
            max=MAX_SCORE,
            counts={"buy": buys, "sell": sells, "neutral": neutrals},
            conflict=conflict,
        ),
        "cautions": cautions,
        "chart": {
            "candles": candles[start:],
            "series": series,
            "crosses": chart_crosses,
        },
    }
