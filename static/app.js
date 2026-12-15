/* ドル円シグナルナビ — 画面の動き */
(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var POST_HEADERS = { "Content-Type": "application/json", "X-FXNavi": "1" };
  var AUTO_REFRESH_MS = 3 * 60 * 1000;

  var HELP = {
    trend: "移動平均線は、一定の本数の終値を平均してつないだ線です。価格が線より上にあって線が上向きなら上昇の流れ、下にあって下向きなら下落の流れと考えます。短期・中期・長期の線が順番に並んでいると、流れがはっきりしているサインです。",
    cross: "短期の移動平均線が中期の線を下から上に抜けることを「ゴールデンクロス」（上昇のサイン）、上から下に抜けることを「デッドクロス」（下落のサイン）といいます。チャートでは ▲▼ の印で示しています。",
    macd: "MACD（マックディー）は、短期と長期の移動平均の差（MACD線）と、その平均（シグナル線）を比べて、勢いの変化をとらえる指標です。MACD線がシグナル線を下から上に抜けると、上昇の勢いが強まったサインとされます。",
    rsi: "RSIは、一定期間の値上がり幅と値下がり幅の割合から、買われすぎ・売られすぎを0〜100で表す指標です。70以上は買われすぎ（下がりやすい）、30以下は売られすぎ（上がりやすい）の目安です。",
    bb: "ボリンジャーバンドは、移動平均線の上下に、値動きのばらつき（標準偏差）の2倍の幅で引いた帯です。価格の多く（約95%）はこの帯の中に収まるとされ、上限に届くと行き過ぎ、下限に届くと下げすぎの目安になります。",
  };
  var STYLE_TEXT = { trend: "流れに乗る指標（順張り）", contrarian: "行き過ぎを見る指標（逆張り）" };

  var state = {
    tf: "1d",
    timeframes: [],
    hasKey: false,
    keyHint: "",
    analysis: null,
    llm: null,
    explaining: null,
    explainTf: null,
    explainText: "",
    pulling: null,
    autoTimer: null,
    statusTimer: null,
    engineStarting: false, // 「起動する」を押して、起動を待っているあいだ true
    marketSeq: 0,
  };

  // ------------------------------------------------------------------
  // 通信
  // ------------------------------------------------------------------
  function makeError(data, status) {
    var e = new Error((data && data.error) || "通信に失敗しました（HTTP " + status + "）");
    e.code = data && data.code;
    e.status = status;
    return e;
  }

  function getJSON(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw makeError(data, r.status);
        return data;
      });
    });
  }

  function postJSON(url, body) {
    return fetch(url, { method: "POST", headers: POST_HEADERS, body: JSON.stringify(body || {}) }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw makeError(data, r.status);
        return data;
      });
    });
  }

  // 1行1JSONで少しずつ届く応答を読む
  async function postStream(url, body, onEvent, signal) {
    var r = await fetch(url, { method: "POST", headers: POST_HEADERS, body: JSON.stringify(body || {}), signal: signal });
    var ctype = r.headers.get("Content-Type") || "";
    if (!r.ok || ctype.indexOf("ndjson") < 0) {
      var data = await r.json().catch(function () { return {}; });
      throw makeError(data, r.status);
    }
    var reader = r.body.getReader();
    var decoder = new TextDecoder();
    var buf = "";
    for (;;) {
      var chunk = await reader.read();
      if (chunk.done) break;
      buf += decoder.decode(chunk.value, { stream: true });
      var idx;
      while ((idx = buf.indexOf("\n")) >= 0) {
        var line = buf.slice(0, idx).trim();
        buf = buf.slice(idx + 1);
        if (line) onEvent(JSON.parse(line));
      }
    }
    if (buf.trim()) onEvent(JSON.parse(buf));
  }

  // ------------------------------------------------------------------
  // 表示用の小さな関数
  // ------------------------------------------------------------------
  function make(tag, cls, text, parent) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  }
  function sign(v) { return v > 0 ? "+" : v < 0 ? "−" : "±"; }
  function yen(v, d) {
    if (d === undefined) d = 3;
    return Number(v).toLocaleString("ja-JP", { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function signedYen(v, d) { return sign(v) + yen(Math.abs(v), d); }
  function pct(v) { return sign(v) + Math.abs(v).toFixed(2) + "%"; }
  function sen(v) { return sign(v) + Math.abs(v * 100).toFixed(1) + "銭"; }
  function dirClass(v) { return v > 0 ? "up" : v < 0 ? "down" : ""; }
  function arrow(v) { return v > 0 ? "▲" : v < 0 ? "▼" : "―"; }
  function signedInt(v) { return v > 0 ? "+" + v : v < 0 ? "−" + Math.abs(v) : "0"; }

  var toastTimer = null;
  function toast(msg) {
    var t = $("toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.hidden = true; }, 3500);
  }

  // お知らせ（エラーや補足）
  var notices = {};
  function setNotice(key, opt) {
    var box = $("notices");
    var node = notices[key];
    if (!node) {
      node = make("div", "notice");
      notices[key] = node;
      box.appendChild(node);
    }
    node.className = "notice " + (opt.kind || "");
    node.setAttribute("role", opt.kind === "error" ? "alert" : "status");
    node.textContent = "";
    var textBox = make("div", null, null, node);
    if (opt.title) make("strong", null, opt.title, textBox);
    if (opt.text) make("span", null, opt.text, textBox);
    if (opt.actions && opt.actions.length) {
      var acts = make("div", "notice-actions", null, node);
      opt.actions.forEach(function (a) {
        var b = make("button", "btn small" + (a.primary ? " primary" : ""), a.label, acts);
        b.type = "button";
        b.addEventListener("click", a.onClick);
      });
    }
  }
  function clearNotice(key) {
    var node = notices[key];
    if (node) { node.remove(); delete notices[key]; }
  }

  // ------------------------------------------------------------------
  // 時間足
  // ------------------------------------------------------------------
  function tfInfo(id) {
    return state.timeframes.find(function (t) { return t.id === id; }) || { id: id, label: id, intraday: false };
  }

  function renderTfTabs() {
    var box = $("tf-tabs");
    box.textContent = "";
    state.timeframes.forEach(function (tf) {
      var b = make("button", null, tf.label, box);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(tf.id === state.tf));
      if (tf.intraday && !state.hasKey) {
        make("span", "lock", "要設定", b);
        b.title = "Twelve Data の無料APIキーを設定すると使えます";
      }
      b.addEventListener("click", function () { selectTf(tf.id); });
    });
  }

  function showNeedsKey(label) {
    setNotice("market", {
      kind: "info",
      title: label + "を見るには、データの設定が必要です",
      text: "設定不要で使える欧州中央銀行（ECB）の参考レートは1日1回の値のため、日足・週足だけを表示できます。Twelve Data の無料APIキーを設定すると、15分足・1時間足も使えるようになります。",
      actions: [
        { label: "APIキーを設定する", primary: true, onClick: openDataDialog },
        { label: "閉じる", onClick: function () { clearNotice("market"); } },
      ],
    });
  }

  function selectTf(id) {
    var info = tfInfo(id);
    if (info.intraday && !state.hasKey) {
      showNeedsKey(info.label);
      return;
    }
    if (id === state.tf && state.analysis) return;
    state.tf = id;
    renderTfTabs();
    loadMarket({});
  }

  // ------------------------------------------------------------------
  // 相場データ
  // ------------------------------------------------------------------
  function setLoading(on) {
    ["kpis"].forEach(function (id) { $(id).classList.toggle("is-loading", on); });
    document.querySelector(".chart-card").classList.toggle("is-loading", on);
    document.querySelector(".rules-card").classList.toggle("is-loading", on);
    $("btn-refresh").disabled = on;
    if (on) $("data-status").textContent = "データを取得しています…";
  }

  async function loadMarket(opt) {
    var seq = ++state.marketSeq;
    var tf = state.tf;
    setLoading(true);
    try {
      var a = await getJSON("/api/market?tf=" + encodeURIComponent(tf) + (opt && opt.refresh ? "&refresh=1" : ""));
      if (seq !== state.marketSeq) return;
      state.analysis = a;
      clearNotice("market");
      renderAll(a);
    } catch (e) {
      if (seq !== state.marketSeq) return;
      showMarketError(e);
    } finally {
      if (seq === state.marketSeq) setLoading(false);
      updateDataStatus();
    }
  }

  function showMarketError(e) {
    var label = tfInfo(state.tf).label;
    if (e.code === "needs_key") {
      showNeedsKey(label);
    } else if (e.code === "bad_key") {
      setNotice("market", { kind: "error", title: "APIキーを確認してください", text: e.message, actions: [{ label: "APIキーを確認する", primary: true, onClick: openDataDialog }] });
    } else if (e.code === "limit") {
      setNotice("market", { kind: "", title: "少し時間をおいてください", text: e.message, actions: [{ label: "もう一度試す", onClick: function () { loadMarket({}); } }] });
    } else {
      setNotice("market", { kind: "error", title: "レートを取得できませんでした", text: e.message, actions: [{ label: "もう一度試す", primary: true, onClick: function () { loadMarket({ refresh: true }); } }] });
    }
    if (!state.analysis) {
      $("rate-value").textContent = "—";
      $("verdict").textContent = "—";
    }
  }

  function updateDataStatus() {
    var a = state.analysis;
    if (!a) { $("data-status").textContent = ""; return; }
    var fetched = new Date(a.fetched_at * 1000);
    var hh = String(fetched.getHours()).padStart(2, "0");
    var mm = String(fetched.getMinutes()).padStart(2, "0");
    $("data-status").textContent = "データ: " + a.source_label + "（" + hh + ":" + mm + " に取得）";
  }

  function renderAll(a) {
    renderRate(a);
    renderSignal(a);
    renderStatus(a);
    renderLegend(a);
    chart.setData(a);
    $("chart-title").textContent = "チャート（" + a.tf_label + "）";
    if (!$("table-view").hidden) FXChart.renderTable($("table-view"), a, 60);
    renderRules(a);
    renderCautions(a);
    renderSourceNotices(a);
    renderExplainScope();
    renderExplainButton();
  }

  function renderRate(a) {
    var s = a.summary;
    var v = $("rate-value");
    v.textContent = yen(s.price);
    make("span", "unit", "円", v);
    var d = $("rate-delta");
    d.className = "delta " + dirClass(s.change);
    d.textContent = "";
    make("span", null, arrow(s.change) + " " + signedYen(s.change) + "円（" + sen(s.change) + "・" + pct(s.change_pct) + "）", d);
    make("span", "delta-label", s.change_label, d);
    var dl = $("rate-comparisons");
    dl.textContent = "";
    s.comparisons.forEach(function (c) {
      var row = make("div", null, null, dl);
      make("dt", null, c.label, row);
      make("dd", dirClass(c.change), arrow(c.change) + " " + signedYen(c.change) + "円（" + pct(c.pct) + "）", row);
    });
    $("rate-meta").textContent = a.source_label + "・" + a.price_time_text + (a.price_time_kind === "取得時刻" ? " 取得" : "");
  }

  function renderSignal(a) {
    var sig = a.signal;
    $("signal-title").textContent = "総合シグナル（" + a.tf_label + "）";
    var v = $("verdict");
    v.className = "verdict " + sig.level;
    var mark = sig.level === "strong_buy" ? "▲▲" : sig.level === "buy" ? "▲" : sig.level === "strong_sell" ? "▼▼" : sig.level === "sell" ? "▼" : "―";
    v.textContent = mark + " " + sig.label;

    var m = $("score-meter");
    m.textContent = "";
    m.setAttribute("aria-label", "スコア " + signedInt(sig.score) + "点（−" + sig.max + "〜+" + sig.max + "点）");
    var track = make("div", "meter-track", null, m);
    var pos = (sig.score + sig.max) / (2 * sig.max) * 100;
    if (sig.score !== 0) {
      var fill = make("div", "meter-fill " + (sig.score > 0 ? "pos" : "neg"), null, track);
      fill.style.left = Math.min(50, pos) + "%";
      fill.style.width = Math.abs(pos - 50) + "%";
    }
    make("div", "meter-center", null, track);
    var dot = make("div", "meter-dot", null, track);
    dot.style.left = pos + "%";
    var labels = make("div", "meter-labels", null, m);
    make("span", null, "◀ 売り優勢", labels);
    var mid = make("span", null, "スコア ", labels);
    make("b", null, signedInt(sig.score) + "点", mid);
    mid.appendChild(document.createTextNode("（−" + sig.max + "〜+" + sig.max + "）"));
    make("span", null, "買い優勢 ▶", labels);

    $("verdict-desc").textContent = sig.description;
    $("verdict-meaning").textContent = sig.meaning;
    $("verdict-counts").textContent = "内訳: 買い寄り " + sig.counts.buy + "・売り寄り " + sig.counts.sell + "・中立 " + sig.counts.neutral;
  }

  function renderStatus(a) {
    var s = a.summary;
    var dl = $("status-list");
    dl.textContent = "";
    var add = function (label, value, small) {
      var row = make("div", null, null, dl);
      make("dt", null, label, row);
      var dd = make("dd", null, value, row);
      if (small) make("small", null, small, dd);
      return dd;
    };
    add("流れ（トレンド）", s.trend_state);
    add("値動きの大きさ", s.vol_state, s.atr ? "1本あたり平均 " + yen(s.atr) + "円（" + s.atr_pct.toFixed(2) + "%）" : "");
    var dd = add("期間内の位置", s.range_zone);
    var bar = make("div", "range-bar", null, dd);
    var dot = make("i", null, null, bar);
    dot.style.left = (Math.max(0, Math.min(1, s.range_pos)) * 100) + "%";
    bar.setAttribute("role", "img");
    bar.setAttribute("aria-label", s.range_label + "の安値から高値までの " + Math.round(s.range_pos * 100) + "% の位置");
    var ends = make("div", "range-ends", null, dd);
    make("span", null, "安値 " + yen(s.range_low, 2), ends);
    make("span", null, "高値 " + yen(s.range_high, 2), ends);
    make("small", null, s.range_label, dd);
    add("市場", a.market_status.open ? "取引時間中" : "週末のためお休み");
    $("status-headline").textContent = s.headline;
  }

  // ------------------------------------------------------------------
  // チャートの凡例と表
  // ------------------------------------------------------------------
  var VIS_KEY = "fxnavi.visible";
  function loadVisible() {
    try { return JSON.parse(localStorage.getItem(VIS_KEY)) || {}; } catch (e) { return {}; }
  }
  var chart = new FXChart($("chart"), $("chart-tooltip"), { visible: loadVisible() });

  function renderLegend(a) {
    var box = $("legend");
    box.textContent = "";
    var st = make("span", "static", null, box);
    make("i", a.ohlc ? "key candle" : "key key-close", null, st);
    st.appendChild(document.createTextNode(a.ohlc ? "ローソク足（赤=上昇・青=下落）" : "参考レート（終値）"));
    var items = [
      ["sma5", "key key-sma5", a.ma_names.short + "（短期）"],
      ["sma25", "key key-sma25", a.ma_names.mid + "（中期）"],
      ["sma75", "key key-sma75", a.ma_names.long + "（長期）"],
      ["bb", "key band", "ボリンジャーバンド"],
      ["marks", "key tri", "クロスの印"],
    ];
    items.forEach(function (it) {
      var b = make("button", null, null, box);
      b.type = "button";
      b.setAttribute("aria-pressed", String(chart.visible[it[0]] !== false));
      b.title = "クリックで表示・非表示を切り替え";
      make("i", it[1], null, b);
      b.appendChild(document.createTextNode(it[2]));
      b.addEventListener("click", function () {
        var on = b.getAttribute("aria-pressed") !== "true";
        b.setAttribute("aria-pressed", String(on));
        chart.setVisible(it[0], on);
        try { localStorage.setItem(VIS_KEY, JSON.stringify(chart.visible)); } catch (e) { /* 保存できなくても続ける */ }
      });
    });
  }

  $("btn-table").addEventListener("click", function () {
    var tv = $("table-view");
    var open = tv.hidden;
    tv.hidden = !open;
    this.setAttribute("aria-pressed", String(open));
    this.textContent = open ? "表を閉じる" : "表で見る";
    if (open) FXChart.renderTable(tv, state.analysis, 60);
  });

  // ------------------------------------------------------------------
  // 指標ごとの判定・注意点・お知らせ
  // ------------------------------------------------------------------
  function renderRules(a) {
    var box = $("rules");
    box.textContent = "";
    a.rules.forEach(function (r) {
      var art = make("article", "rule", null, box);
      var head = make("div", "rule-head", null, art);
      var titleBox = make("div", null, null, head);
      make("h3", null, r.name, titleBox);
      make("span", "rule-style", STYLE_TEXT[r.style] || "", titleBox);
      var label = r.direction === "buy" ? "▲ 買い寄り " : r.direction === "sell" ? "▼ 売り寄り " : "― 中立 ";
      make("span", "pill " + r.direction, label + signedInt(r.score), head);
      make("p", "rule-state", r.state, art);
      make("p", "rule-values", r.value_text, art);
      make("p", "rule-expl", r.explanation, art);
      if (HELP[r.key]) {
        var det = make("details", null, null, art);
        make("summary", null, "この指標とは？", det);
        make("p", null, HELP[r.key], det);
      }
    });
  }

  function renderCautions(a) {
    var box = $("cautions");
    var list = $("cautions-list");
    list.textContent = "";
    (a.cautions || []).forEach(function (c) { make("li", null, c, list); });
    box.hidden = !(a.cautions && a.cautions.length);
  }

  function renderSourceNotices(a) {
    if (a.warning) setNotice("stale", { kind: "", title: "お知らせ", text: a.warning });
    else clearNotice("stale");
    if (!a.market_status.open) setNotice("closed", { kind: "info", title: "市場はお休み中です", text: a.market_status.note });
    else clearNotice("closed");
    if (a.source === "ecb" && !state.hasKey && !localStorage.getItem("fxnavi.ecbNoticeClosed")) {
      setNotice("source", {
        kind: "info",
        title: "いまは「欧州中央銀行（ECB）の参考レート」を表示しています",
        text: a.source_note + " 15分足・1時間足やリアルタイムに近いレートを使いたいときは、データの取得元を設定してください。",
        actions: [
          { label: "データの取得元を設定", onClick: openDataDialog },
          { label: "閉じる", onClick: function () { localStorage.setItem("fxnavi.ecbNoticeClosed", "1"); clearNotice("source"); } },
        ],
      });
    } else {
      clearNotice("source");
    }
  }

  // ------------------------------------------------------------------
  // AIエンジン・モデル
  // ------------------------------------------------------------------
  async function loadLLMStatus() {
    try {
      state.llm = await getJSON("/api/llm/status");
    } catch (e) {
      state.llm = null;
    }
    renderLLM();
    scheduleStatusPoll();
  }

  function scheduleStatusPoll() {
    clearTimeout(state.statusTimer);
    var o = state.llm && state.llm.ollama;
    // 動作中はたまに確認、起動の途中はこまめに確認（起動し終わったらすぐ表示を切り替える）
    var delay = o && o.running ? 30000 : ((o && o.starting) || state.engineStarting ? 2000 : 10000);
    state.statusTimer = setTimeout(function () {
      if (!state.pulling && !state.explaining) loadLLMStatus();
      else scheduleStatusPoll();
    }, delay);
  }

  function selectedPreset() {
    if (!state.llm) return null;
    var id = state.llm.selected;
    return state.llm.presets.find(function (p) { return p.id === id; }) || null;
  }

  function renderEngine() {
    var box = $("engine-status");
    box.textContent = "";
    var info = state.llm;
    var dot = make("span", "dot", null, box);
    var text = make("div", "engine-text", null, box);
    if (!info) {
      dot.classList.add("ng");
      text.appendChild(document.createTextNode("AIエンジンの状態を確認できませんでした。"));
      return;
    }
    var sys = info.system || {};
    var machine = [sys.chip, sys.memory_gb ? "メモリ" + sys.memory_gb + "GB" : null].filter(Boolean).join("・");
    if (info.ollama.running) {
      dot.classList.add("ok");
      text.appendChild(document.createTextNode("AIエンジン（Ollama " + info.ollama.version + "）は動作中です"));
      if (machine) make("small", null, "このパソコン: " + machine, text);
    } else if (info.ollama.installed) {
      var starting = info.ollama.starting || state.engineStarting;
      dot.classList.add("wait");
      text.appendChild(document.createTextNode(starting ? "AIエンジン（Ollama）を起動しています…" : "AIエンジン（Ollama）が止まっています"));
      make("small", null, starting ? "初回は数秒〜数十秒かかることがあります。" : "「起動する」を押すと、このアプリから起動します。", text);
      if (!starting) {
        var b = make("button", "btn small", "起動する", box);
        b.type = "button";
        b.addEventListener("click", startEngine);
      }
    } else {
      dot.classList.add("ng");
      text.appendChild(document.createTextNode("AIエンジン（Ollama）が見つかりません"));
      var sm = make("small", null, "ターミナルで ", text);
      make("code", null, "brew install ollama", sm);
      sm.appendChild(document.createTextNode(" を実行するか、公式サイトからアプリを入れてから、もう一度確認してください。"));
      var link = make("a", "btn small", "公式サイトを開く", box);
      link.href = "https://ollama.com/download";
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      var again = make("button", "btn small ghost", "もう一度確認", box);
      again.type = "button";
      again.addEventListener("click", loadLLMStatus);
    }
  }

  async function startEngine() {
    state.engineStarting = true;
    renderEngine();
    try {
      var res = await postJSON("/api/llm/start", {});
      state.llm = res.status;
      if (!res.result.ok) toast(res.result.message);
    } catch (e) {
      toast(e.message);
    }
    state.engineStarting = false;
    renderLLM();
    scheduleStatusPoll();
  }

  function sizeText(p) {
    if (!p.size_gb) return "";
    return (p.size_is_estimate ? "約" : "") + p.size_gb.toFixed(1) + "GB";
  }

  function renderModels() {
    var box = $("model-list");
    box.textContent = "";
    var info = state.llm;
    if (!info) return;
    info.presets.forEach(function (p) {
      var opt = make("div", "model-option" + (info.selected === p.id ? " selected" : ""), null, box);
      var label = make("label", null, null, opt);
      var radio = make("input", null, null, label);
      radio.type = "radio";
      radio.name = "preset";
      radio.value = p.id;
      radio.checked = info.selected === p.id;
      radio.addEventListener("change", function () { if (radio.checked) selectPreset(p.id); });
      var body = make("div", null, null, label);
      var head = make("div", "mo-head", null, body);
      make("span", "mo-title", p.label, head);
      if (p.id === "small") make("span", "tag", "おすすめ・初期設定", head);
      var st = make("span", "mo-state " + (p.installed ? "ok" : "missing"), p.installed ? "✓ 導入済み" : (info.ollama.running ? "未導入" : ""), head);
      if (p.installed && p.loaded) st.textContent = "✓ 導入済み・準備OK";
      var meta = make("div", "mo-meta", null, body);
      make("code", null, p.model, meta);
      var bits = [sizeText(p), p.think ? "思考モードあり" : "思考モードなし", p.tagline];
      meta.appendChild(document.createTextNode("　" + bits.filter(Boolean).join("・")));
      make("p", "mo-desc", p.is_default ? p.description : "詳細設定で変更したモデルを使います。", body);
      if (p.warning) make("p", "mo-warn", "⚠ " + p.warning, body);

      if (state.pulling && state.pulling.preset === p.id) {
        var prog = make("div", "progress", null, opt);
        prog.id = "progress-" + p.id;
        var track = make("div", "progress-track", null, prog);
        make("div", "progress-fill", null, track);
        make("div", "progress-text", "準備しています…", prog);
        var acts = make("div", "mo-actions", null, opt);
        acts.style.marginLeft = "28px";
        var cancel = make("button", "btn small ghost", "中止する", acts);
        cancel.type = "button";
        cancel.addEventListener("click", function () { state.pulling.controller.abort(); });
        updatePullProgress();
      } else if (!p.installed && info.ollama.running) {
        var actions = make("div", "mo-actions", null, opt);
        var btn = make("button", "btn small" + (info.selected === p.id ? " primary" : ""), "導入する" + (p.size_gb ? "（" + sizeText(p) + "のダウンロード）" : ""), actions);
        btn.type = "button";
        btn.disabled = !!state.pulling || !!info.pulling;
        btn.addEventListener("click", function () { installPreset(p); });
      }
    });
  }

  function updatePullProgress() {
    var pr = state.pulling;
    if (!pr) return;
    var box = $("progress-" + pr.preset);
    if (!box) return;
    var ratio = pr.total ? pr.completed / pr.total : 0;
    box.querySelector(".progress-fill").style.width = (ratio * 100).toFixed(1) + "%";
    var t = pr.status || "";
    if (pr.total) t += "　" + (pr.completed / 1e9).toFixed(2) + "GB / " + (pr.total / 1e9).toFixed(2) + "GB（" + Math.floor(ratio * 100) + "%）";
    box.querySelector(".progress-text").textContent = t;
  }

  function renderExplainButton() {
    var btn = $("btn-explain");
    var hint = $("explain-hint");
    if (state.explaining) {
      btn.textContent = "中止する";
      btn.disabled = false;
      btn.classList.remove("primary");
      return;
    }
    btn.textContent = "AIに解説してもらう";
    btn.classList.add("primary");
    var p = selectedPreset();
    var info = state.llm;
    if (!info || !info.ollama.installed) {
      btn.disabled = true;
      hint.textContent = "AIエンジン（Ollama）を入れると使えます。";
    } else if (!info.ollama.running) {
      btn.disabled = false;
      hint.textContent = "押すとAIエンジンを起動してから解説を作ります。";
    } else if (p && !p.installed) {
      btn.disabled = true;
      hint.textContent = "先に「" + p.label + "」の「導入する」ボタンでモデルを入れてください。";
    } else if (!state.analysis) {
      btn.disabled = true;
      hint.textContent = "レートの取得が終わると押せるようになります。";
    } else {
      btn.disabled = false;
      hint.textContent = p && p.think
        ? "じっくり考えるため、数分かかることがあります。"
        : "30秒〜1分ほどでできあがります。";
    }
  }

  function renderLLM() {
    renderEngine();
    renderModels();
    renderExplainButton();
    if (!$("advanced-forms").childElementCount && state.llm) renderAdvanced();
  }

  async function selectPreset(id) {
    try {
      var res = await postJSON("/api/llm/select", { preset: id });
      state.llm = res.status;
      var p = selectedPreset();
      if (p) toast("「" + p.label + "」に切り替えました" + (p.installed ? "" : "。「導入する」を押すと使えるようになります"));
    } catch (e) {
      toast(e.message);
    }
    renderLLM();
  }

  async function installPreset(p) {
    if (state.pulling) return;
    var msg = "「" + p.label + "」（" + p.model + (p.size_gb ? "・" + sizeText(p) : "") + "）をダウンロードして導入します。";
    if (p.warning) msg += "\n\n⚠ " + p.warning;
    msg += "\n\nよろしいですか？（途中で中止しても、次回は続きから再開されます）";
    if (!window.confirm(msg)) return;
    var controller = new AbortController();
    state.pulling = { preset: p.id, controller: controller, completed: 0, total: 0, status: "準備しています…" };
    renderModels();
    var failed = null;
    try {
      await postStream("/api/llm/pull", { preset: p.id }, function (ev) {
        if (ev.type === "progress") {
          state.pulling.status = ev.status;
          state.pulling.completed = ev.completed || 0;
          state.pulling.total = ev.total || 0;
          updatePullProgress();
        } else if (ev.type === "error") {
          failed = ev.message;
        } else if (ev.type === "done") {
          if (ev.status) state.llm = ev.status;
        }
      }, controller.signal);
      if (failed) toast(failed);
      else toast("「" + p.label + "」の導入が完了しました。");
    } catch (e) {
      toast(e.name === "AbortError" ? "導入を中止しました（次回は続きから再開されます）。" : e.message);
    } finally {
      state.pulling = null;
      await loadLLMStatus();
    }
  }

  // ------------------------------------------------------------------
  // 詳細設定
  // ------------------------------------------------------------------
  function renderAdvanced() {
    var box = $("advanced-forms");
    box.textContent = "";
    var dl = $("model-suggestions");
    dl.textContent = "";
    (state.llm.suggestions || []).forEach(function (s) {
      var o = make("option", null, null, dl);
      o.value = s.model;
      o.label = s.note;
    });
    state.llm.presets.forEach(function (p) {
      var form = make("form", "adv-form", null, box);
      make("h4", null, p.label, form);
      var row = make("div", "adv-row", null, form);
      var input = make("input", null, null, row);
      input.type = "text";
      input.value = p.model;
      input.setAttribute("list", "model-suggestions");
      input.setAttribute("aria-label", p.label + "で使うモデル名");
      input.spellcheck = false;
      input.autocomplete = "off";
      var lab = make("label", "check", null, row);
      var cb = make("input", null, null, lab);
      cb.type = "checkbox";
      cb.checked = !!p.think;
      lab.appendChild(document.createTextNode("思考モード"));
      var save = make("button", "btn small", "保存", row);
      save.type = "submit";
      var err = make("p", "form-error", "", form);
      make("p", "small", "初期設定: " + p.default_model + "（思考モード" + (p.default_think ? "あり" : "なし") + "）", form);
      form.addEventListener("submit", async function (e) {
        e.preventDefault();
        err.textContent = "";
        try {
          var res = await postJSON("/api/llm/model", { preset: p.id, model: input.value.trim(), think: cb.checked });
          state.llm = res.status;
          renderLLM();
          toast("「" + p.label + "」の設定を保存しました。");
        } catch (ex) {
          err.textContent = ex.message;
        }
      });
    });
  }

  $("btn-reset-models").addEventListener("click", async function () {
    if (!window.confirm("モデルの設定を初期設定に戻しますか？（ダウンロード済みのモデルは消えません）")) return;
    try {
      var res = await postJSON("/api/llm/reset", {});
      state.llm = res.status;
      renderAdvanced();
      renderLLM();
      toast("初期設定に戻しました。");
    } catch (e) {
      toast(e.message);
    }
  });

  // ------------------------------------------------------------------
  // AIによる解説
  // ------------------------------------------------------------------
  function appendInline(parent, text) {
    text.split(/(\*\*[^*]+\*\*)/g).forEach(function (part) {
      if (/^\*\*[^*]+\*\*$/.test(part)) make("strong", null, part.slice(2, -2), parent);
      else if (part) parent.appendChild(document.createTextNode(part));
    });
  }

  // AIの文章（Markdown）を安全に表示する（HTMLとしては解釈しない）
  function renderMarkdown(container, text) {
    container.textContent = "";
    text = text.replace(/<think>[\s\S]*?(<\/think>|$)/g, "");
    var list = null;
    var para = null;
    text.split(/\r?\n/).forEach(function (raw) {
      var line = raw.trim();
      var m;
      if (!line || /^(-{3,}|\*{3,})$/.test(line)) { list = null; para = null; return; }
      if ((m = /^#{1,6}\s*(.+)$/.exec(line))) {
        list = null; para = null;
        appendInline(make("h3", null, null, container), m[1].replace(/\*\*/g, ""));
        return;
      }
      if ((m = /^(?:[-*•]\s+|・\s*|(\d+)[.)、]\s*)(.+)$/.exec(line))) {
        var ordered = !!m[1];
        if (!list || (list.tagName === "OL") !== ordered) list = make(ordered ? "ol" : "ul", null, null, container);
        appendInline(make("li", null, null, list), m[2]);
        para = null;
        return;
      }
      list = null;
      if (!para) para = make("p", null, null, container);
      else para.appendChild(document.createElement("br"));
      appendInline(para, line);
    });
  }

  function renderExplainScope() {
    if (!state.explainTf || state.explaining) return;
    var note = $("explain-meta").dataset.base || "";
    if (state.explainTf !== state.tf) {
      $("explain-meta").textContent = note + "　※この解説は「" + tfInfo(state.explainTf).label + "」のデータをもとにしています。いまの表示で作り直すには、もう一度ボタンを押してください。";
    } else {
      $("explain-meta").textContent = note;
    }
  }

  async function explain() {
    if (state.explaining) { state.explaining.abort(); return; }
    var tf = state.tf;
    var controller = new AbortController();
    state.explaining = controller;
    renderExplainButton();

    $("explain-placeholder").hidden = true;
    $("explain-body").textContent = "";
    $("explain-meta").textContent = "";
    $("explain-meta").dataset.base = "";
    $("explain-after").hidden = true;
    $("thinking").hidden = true;
    $("thinking").open = false;
    $("thinking-text").textContent = "";
    $("explain-progress").hidden = false;
    var errorBox = $("explain-error");
    if (errorBox) errorBox.remove();

    var started = Date.now();
    var phase = "loading";
    var info = null, done = null, error = null, aborted = false;
    var content = "", thinking = "";
    var think = (selectedPreset() || {}).think;
    var progressText = function () {
      var sec = Math.round((Date.now() - started) / 1000);
      if (phase === "loading") return "AIを準備しています…（モデルの読み込みと、分析結果の読み取り中）" + sec + "秒";
      if (phase === "thinking") return "AIがじっくり考えています…" + sec + "秒（考え終わると解説を書き始めます）";
      return "解説を書いています…" + sec + "秒";
    };
    $("explain-progress-text").textContent = progressText();
    var timer = setInterval(function () { $("explain-progress-text").textContent = progressText(); }, 500);
    var raf = 0;
    var paint = function () {
      raf = 0;
      if (content) renderMarkdown($("explain-body"), content);
      if (thinking) {
        var pre = $("thinking-text");
        var atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
        pre.textContent = thinking;
        if (atBottom) pre.scrollTop = pre.scrollHeight;
      }
    };
    var schedule = function () { if (!raf) raf = requestAnimationFrame(paint); };

    try {
      await postStream("/api/llm/explain", { tf: tf }, function (ev) {
        if (ev.type === "start") {
          info = ev;
        } else if (ev.type === "thinking") {
          thinking += ev.text;
          if (phase === "loading") { phase = "thinking"; $("thinking").hidden = false; }
          schedule();
        } else if (ev.type === "content") {
          content += ev.text;
          phase = "writing";
          schedule();
        } else if (ev.type === "done") {
          done = ev;
        } else if (ev.type === "error") {
          error = ev;
        }
      }, controller.signal);
    } catch (e) {
      if (e.name === "AbortError") aborted = true;
      else error = { message: e.message, code: e.code };
    } finally {
      clearInterval(timer);
      if (raf) cancelAnimationFrame(raf);
      paint();
      state.explaining = null;
      $("explain-progress").hidden = true;
      renderExplainButton();
    }

    var visible = content.replace(/<think>[\s\S]*?(<\/think>|$)/g, "").trim();
    state.explainText = visible;
    if (!error && !aborted && done && !visible) {
      error = { message: done.done_reason === "length"
        ? "AIが考えている途中で、文章の長さの上限に達しました。もう一度試すか、小型モデルに切り替えてください。"
        : "AIから文章が返ってきませんでした。もう一度お試しください。" };
    }
    if (error) {
      var eb = make("p", "form-error", error.message, null);
      eb.id = "explain-error";
      eb.setAttribute("role", "alert");
      $("explain").insertBefore(eb, $("explain-body"));
      if (error.code === "model_missing" || error.code === "not_installed") loadLLMStatus();
    }
    if (aborted) {
      $("explain-meta").textContent = "解説の作成を中止しました。";
    } else if (info && done && visible) {
      var base = "対象: " + info.tf_label + "（" + info.data_time + "）のデータ ／ " + info.preset_label + "（" + info.model + (info.think ? "・思考モード" : "") + "）／ " + done.seconds + "秒で作成";
      $("explain-meta").dataset.base = base;
      $("explain-meta").textContent = base;
      $("explain-after").hidden = false;
      state.explainTf = tf;
      renderExplainScope();
    }
    if (!visible && !error && !aborted) $("explain-placeholder").hidden = false;
    loadLLMStatus();
  }

  $("btn-explain").addEventListener("click", explain);
  $("btn-copy").addEventListener("click", function () {
    if (!state.explainText) return;
    navigator.clipboard.writeText(state.explainText).then(function () { toast("解説の文章をコピーしました。"); }, function () { toast("コピーできませんでした。"); });
  });

  // ------------------------------------------------------------------
  // データの取得元（Twelve Data の APIキー）
  // ------------------------------------------------------------------
  function openDataDialog() {
    $("api-key-input").value = "";
    $("api-key-error").textContent = "";
    $("api-key-state").textContent = state.hasKey
      ? "いまの状態: APIキーを設定済み（" + state.keyHint + "）。Twelve Data のデータを使っています。"
      : "いまの状態: APIキーは未設定です。ECBの参考レートを使っています。";
    $("btn-key-clear").hidden = !state.hasKey;
    $("data-dialog").showModal();
  }

  async function saveKey(key) {
    $("api-key-error").textContent = "";
    try {
      var res = await postJSON("/api/data/key", { key: key });
      state.hasKey = res.has_api_key;
      state.keyHint = res.api_key_hint;
      $("data-dialog").close();
      if (!state.hasKey && tfInfo(state.tf).intraday) state.tf = "1d";
      renderTfTabs();
      clearNotice("market");
      clearNotice("source");
      toast(state.hasKey ? "APIキーを保存しました。データを取り直します。" : "APIキーを削除しました。ECBの参考レートに戻します。");
      state.analysis = null;
      loadMarket({ refresh: true });
    } catch (e) {
      $("api-key-error").textContent = e.message;
    }
  }

  $("btn-data").addEventListener("click", openDataDialog);
  $("btn-key-close").addEventListener("click", function () { $("data-dialog").close(); });
  $("btn-key-save").addEventListener("click", function () {
    var key = $("api-key-input").value.trim();
    if (!key) { $("api-key-error").textContent = "APIキーを貼り付けてください。"; return; }
    saveKey(key);
  });
  $("btn-key-clear").addEventListener("click", function () {
    if (window.confirm("APIキーを削除しますか？")) saveKey("");
  });

  // ------------------------------------------------------------------
  // そのほかのボタン
  // ------------------------------------------------------------------
  $("btn-refresh").addEventListener("click", function () { loadMarket({ refresh: true }); });

  $("auto-refresh").addEventListener("change", function () {
    clearInterval(state.autoTimer);
    if (this.checked) {
      state.autoTimer = setInterval(function () { if (!document.hidden) loadMarket({}); }, AUTO_REFRESH_MS);
      toast("3分ごとに自動で更新します（AIの解説は自動では作り直しません）。");
    }
  });

  $("btn-guide").addEventListener("click", function () { $("guide-dialog").showModal(); });
  $("guide-dialog").addEventListener("close", function () {
    try { localStorage.setItem("fxnavi.guideSeen", "1"); } catch (e) { /* 続ける */ }
  });

  $("btn-quit").addEventListener("click", async function () {
    if (!window.confirm("ドル円シグナルナビを終了しますか？")) return;
    try { await postJSON("/api/shutdown", {}); } catch (e) { /* すでに止まっていても続ける */ }
    document.body.textContent = "";
    var box = make("div", "goodbye", null, document.body);
    make("h1", null, "ドル円シグナルナビを終了しました", box);
    make("p", null, "このタブは閉じてかまいません。もう一度使うときは「起動.command」をダブルクリックしてください。", box);
  });

  // ------------------------------------------------------------------
  // はじめに
  // ------------------------------------------------------------------
  async function init() {
    try {
      var s = await getJSON("/api/settings");
      state.timeframes = s.timeframes;
      state.hasKey = s.has_api_key;
      state.keyHint = s.api_key_hint;
      var saved = s.timeframe;
      state.tf = tfInfo(saved).intraday && !state.hasKey ? "1d" : saved;
    } catch (e) {
      state.timeframes = [{ id: "1d", label: "日足", intraday: false }];
    }
    renderTfTabs();
    renderLLM();
    loadMarket({});
    loadLLMStatus();
    var seen = false;
    try { seen = !!localStorage.getItem("fxnavi.guideSeen"); } catch (e) { /* 続ける */ }
    if (!seen && location.hash !== "#noguide") $("guide-dialog").showModal();
  }

  init();
})();
