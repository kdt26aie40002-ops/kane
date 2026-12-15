"""LLM に渡す文章（プロンプト）を作る。

数値の計算と売買シグナルの判定はプログラムが済ませてあり、LLM の役割は
「結果の要約」と「判定理由の説明」だけです。小さなモデルでも間違えにくいように、
指標の正しい意味もいっしょに渡します。
"""

from __future__ import annotations

from typing import Any, Dict, List

from .signals import sen, signed_yen, yen

SYSTEM_PROMPT = """あなたは、FX（外国為替）の初心者に、テクニカル分析の結果をやさしく説明するアシスタントです。

【必ず守ること】
1. 数値と判定は、プログラムが計算済みです。渡された数値と判定をそのまま使い、計算し直したり、判定を変えたりしないでください。
2. 渡されていない情報（ニュース、金利、経済指標、要人の発言など）は書かないでください。
3. 「必ず上がる」「絶対」などの断定や、「今すぐ買うべき」などの売買のすすめはしないでください。
4. 指標の意味は【指標の意味】の説明どおりに説明してください。専門用語には短い言いかえを添えてください。
5. 日本語の「です・ます」調で、中学生にも分かる言葉で書いてください。

【出力の形式】Markdown で、見出しは次の3つだけにしてください。
## いまの相場
2〜3文で、いまのレート、流れ（トレンド）、値動きの大きさをまとめる。
## シグナルの理由
総合判定がなぜその結果になったのかを、指標ごとに箇条書き（「- 」で始める）で3〜5個説明する。
## 気をつけたいこと
指標どうしの食い違い、シグナルが外れる可能性など、注意点を箇条書きで2〜3個書く。

全体で400〜700字程度にしてください。免責の文（投資は自己責任です、など）は画面に表示済みなので不要です。"""

GLOSSARY = [
    ("ローソク足", "一定の期間の始値・高値・安値・終値を1本で表したもの。"),
    ("移動平均線", "一定の本数の終値の平均を結んだ線。価格が線より上なら上昇の勢い、下なら下落の勢いがあると考える。"),
    ("ゴールデンクロス／デッドクロス", "短期の移動平均線が中期の線を下から上に抜けるのがゴールデンクロス（上昇のサイン）、上から下に抜けるのがデッドクロス（下落のサイン）。"),
    ("RSI", "一定期間の値上がり幅と値下がり幅の割合から、買われすぎ・売られすぎを0〜100で表す指標。70以上は買われすぎ（下がりやすい）、30以下は売られすぎ（上がりやすい）の目安。"),
    ("MACD", "短期と長期の移動平均の差（MACD線）と、その平均（シグナル線）で勢いの変化を見る指標。MACD線がシグナル線より上なら上昇の勢い、下なら下落の勢い。"),
    ("ボリンジャーバンド", "移動平均線の上下に、値動きのばらつき（標準偏差）の2倍の幅で引いた帯。価格の多く（約95%）はこの帯の中に収まるとされ、上限に届くと行き過ぎ、下限に届くと下げすぎの目安。"),
    ("ATR", "1本の足で平均してどれくらい値が動くかを表す数値。大きいほど値動きが荒い。"),
    ("順張り・逆張り", "順張りは今の流れに乗る考え方、逆張りは行き過ぎからの戻りをねらう考え方。"),
]

_DIRECTION_JA = {"buy": "買い寄り", "sell": "売り寄り", "neutral": "中立"}
_STYLE_JA = {"trend": "順張りの指標", "contrarian": "逆張りの指標"}


def format_facts(a: Dict[str, Any]) -> str:
    s = a["summary"]
    sig = a["signal"]
    lines: List[str] = []
    lines.append("【基本情報】")
    lines.append("- 通貨ペア: USD/JPY（ドル円）。レートが上がる＝ドル高・円安、下がる＝ドル安・円高")
    names = a["ma_names"]
    lines.append(f"- 時間足: {a['tf_label']}（ローソク足1本＝{a['bar']}）")
    lines.append(f"- 移動平均線の呼び方: {names['short']}＝短期線、{names['mid']}＝中期線、{names['long']}＝長期線")
    when = a["price_time_text"] if a.get("source") == "ecb" else a["price_time_text"] + "（日本時間）"
    lines.append(f"- データの{a.get('price_time_kind', '時刻')}: {when}／取得元: {a['source_label']}")
    lines.append(f"- 現在のレート: {yen(s['price'])}円")
    lines.append(f"- {s['change_label']}: {signed_yen(s['change'])}円（{sen(s['change'])}、{s['change_pct']:+.2f}%）")
    for comp in s["comparisons"]:
        lines.append(f"- {comp['label']}: {signed_yen(comp['change'])}円（{comp['pct']:+.2f}%）")
    lines.append(
        f"- {s['range_label']}の高値 {yen(s['range_high'])}円・安値 {yen(s['range_low'])}円。"
        f"期間の安値を0%、高値を100%とすると、現在は{round(s['range_pos'] * 100)}%の位置（{s['range_zone']}）"
    )
    if s.get("atr"):
        lines.append(
            f"- 値動きの大きさ（ATR{a['params']['atr']}）: 1本あたり平均 {s['atr']:.3f}円（{s['atr_pct']:.2f}%）。"
            f"ふだんと比べて「{s['vol_state']}」"
        )
    if a.get("market_status", {}).get("note"):
        lines.append(f"- 市場: {a['market_status']['note']}")

    lines.append("")
    lines.append("【指標ごとの判定（プログラムによる）】")
    for n, r in enumerate(a["rules"], 1):
        lines.append(f"{n}. {r['name']}（{_STYLE_JA.get(r['style'], '')}）: {r['state']} → {_DIRECTION_JA[r['direction']]}（{r['score']:+d}点）")
        lines.append(f"   数値: {r['value_text']}")
        lines.append(f"   説明: {r['explanation']}")

    lines.append("")
    lines.append("【総合判定（プログラムによる）】")
    counts = sig["counts"]
    lines.append(
        f"- 合計 {sig['score']:+d}点（-{sig['max']}〜+{sig['max']}点。+4以上=強い買い、+2以上=買い、"
        f"-2以下=売り、-4以下=強い売り、それ以外=中立）"
    )
    lines.append(f"- 総合判定: 「{sig['label']}」。{sig['description']}")
    lines.append(f"- 内訳: 買い寄り{counts['buy']}・売り寄り{counts['sell']}・中立{counts['neutral']}")
    lines.append(f"- 補足: {sig['meaning']}")
    if a.get("cautions"):
        lines.append("")
        lines.append("【プログラムが見つけた注意点】")
        for c in a["cautions"]:
            lines.append(f"- {c}")

    lines.append("")
    lines.append("【指標の意味】")
    for term, desc in GLOSSARY:
        lines.append(f"- {term}: {desc}")
    return "\n".join(lines)


def build_messages(analysis: Dict[str, Any]) -> List[Dict[str, str]]:
    user = (
        "以下は、プログラムが計算した USD/JPY（ドル円）の分析結果です。"
        "この内容だけをもとに、FXの初心者向けに説明してください。\n\n" + format_facts(analysis)
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]
