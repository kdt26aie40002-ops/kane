/* ドル円シグナルナビ — チャート（SVG・外部ライブラリなし）
   価格（ローソク足＋移動平均線＋ボリンジャーバンド）、RSI、MACD の3段で表示します。
   マウス・タッチ・キーボード（←→）で、その時点の値をツールチップに表示します。 */
(function () {
  "use strict";

  var SVGNS = "http://www.w3.org/2000/svg";
  var WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];

  function el(tag, attrs, parent) {
    var node = document.createElementNS(SVGNS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (attrs[k] !== undefined && attrs[k] !== null) node.setAttribute(k, attrs[k]);
      });
    }
    if (parent) parent.appendChild(node);
    return node;
  }

  function html(tag, cls, text, parent) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  }

  function isNum(v) { return typeof v === "number" && isFinite(v); }

  function niceStep(range, count) {
    var raw = range / Math.max(1, count);
    if (!(raw > 0)) return 1;
    var mag = Math.pow(10, Math.floor(Math.log10(raw)));
    var norm = raw / mag;
    var step = norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10;
    return step * mag;
  }

  function makeTicks(min, max, count) {
    var step = niceStep(max - min, count);
    var out = [];
    for (var v = Math.ceil(min / step) * step; v <= max + step * 1e-9; v += step) out.push(Number(v.toFixed(10)));
    return { values: out, step: step };
  }

  function decimalsFor(step) {
    return Math.max(0, Math.min(4, -Math.floor(Math.log10(step) + 1e-9)));
  }

  function linePath(values, x, y) {
    var d = "";
    var pen = false;
    for (var i = 0; i < values.length; i++) {
      var v = values[i];
      if (!isNum(v)) { pen = false; continue; }
      d += (pen ? "L" : "M") + x(i).toFixed(1) + "," + y(v).toFixed(1);
      pen = true;
    }
    return d;
  }

  function bandPath(upper, lower, x, y) {
    var d = "";
    var n = upper.length;
    var i = 0;
    while (i < n) {
      while (i < n && !(isNum(upper[i]) && isNum(lower[i]))) i++;
      var s = i;
      while (i < n && isNum(upper[i]) && isNum(lower[i])) i++;
      var e = i - 1;
      if (e > s) {
        var j;
        d += "M" + x(s).toFixed(1) + "," + y(upper[s]).toFixed(1);
        for (j = s + 1; j <= e; j++) d += "L" + x(j).toFixed(1) + "," + y(upper[j]).toFixed(1);
        for (j = e; j >= s; j--) d += "L" + x(j).toFixed(1) + "," + y(lower[j]).toFixed(1);
        d += "Z";
      }
    }
    return d;
  }

  function fmt(v, digits) {
    return isNum(v) ? v.toFixed(digits) : "—";
  }

  function signed(v, digits) {
    return isNum(v) ? (v > 0 ? "+" : v < 0 ? "−" : "±") + Math.abs(v).toFixed(digits) : "—";
  }

  // "2026-12-14" や "2026-12-14 17:00" を部品に分ける
  function parts(label) {
    var m = /^(\d{4})-(\d{2})-(\d{2})(?: (\d{2}):(\d{2}))?$/.exec(label || "");
    if (!m) return null;
    return { y: +m[1], mo: +m[2], d: +m[3], h: m[4] ? +m[4] : null, mi: m[5] ? +m[5] : null };
  }

  function dateText(label, tf) {
    var p = parts(label);
    if (!p) return label;
    var wd = WEEKDAYS[new Date(Date.UTC(p.y, p.mo - 1, p.d)).getUTCDay()];
    var base = p.y + "/" + p.mo + "/" + p.d + "（" + wd + "）";
    if (p.h !== null) return base + " " + String(p.h).padStart(2, "0") + ":" + String(p.mi).padStart(2, "0");
    return tf === "1wk" ? base + " の週" : base;
  }

  // x軸の目盛り（月の始め・日の始めなど、区切りのよい位置）
  function xTicks(candles, tf) {
    var out = [];
    var prev = null;
    candles.forEach(function (c, i) {
      var p = parts(c.d);
      if (!p) return;
      var label = null;
      if (tf === "1wk") {
        if (prev && p.y !== prev.y) label = p.y + "年";
      } else if (tf === "1d") {
        if (prev && p.mo !== prev.mo) label = p.mo === 1 ? p.y + "年1月" : p.mo + "月";
      } else if (tf === "1h") {
        if (prev && p.d !== prev.d) label = p.mo + "/" + p.d;
      } else {
        if (prev && p.h !== prev.h && p.h % 6 === 0) label = p.h === 0 ? p.mo + "/" + p.d : String(p.h).padStart(2, "0") + ":00";
      }
      if (label) out.push({ i: i, label: label });
      prev = p;
    });
    return out;
  }

  function FXChart(container, tooltip, options) {
    options = options || {};
    this.container = container;
    this.tooltip = tooltip;
    this.visible = Object.assign({ sma5: true, sma25: true, sma75: true, bb: true, marks: true }, options.visible || {});
    this.data = null;
    this.hover = null;
    this.geom = null;
    this._lastWidth = 0;
    var self = this;
    if (window.ResizeObserver) {
      this._ro = new ResizeObserver(function () {
        if (Math.abs(container.clientWidth - self._lastWidth) > 2) {
          cancelAnimationFrame(self._raf);
          self._raf = requestAnimationFrame(function () { self.render(); });
        }
      });
      this._ro.observe(container);
    }
    container.addEventListener("keydown", function (e) { self._onKey(e); });
    container.addEventListener("blur", function () { self._setHover(null); });
  }

  FXChart.prototype.setData = function (analysis) {
    this.data = analysis;
    this.hover = null;
    this.render();
  };

  FXChart.prototype.setVisible = function (key, on) {
    this.visible[key] = !!on;
    this.render();
  };

  FXChart.prototype.render = function () {
    var c = this.container;
    var d = this.data;
    var self = this;
    c.textContent = "";
    this._hideTooltip();
    if (!d) return;

    var candles = d.chart.candles;
    var S = d.chart.series;
    var n = candles.length;
    var vis = this.visible;
    var W = Math.max(320, Math.floor(c.clientWidth || 800));
    this._lastWidth = c.clientWidth;
    var narrow = W < 560;
    var padL = 8;
    var padR = narrow ? 54 : 64;
    var padT = 20;
    var priceH = Math.round(Math.max(210, Math.min(380, W * 0.36)));
    var rsiH = narrow ? 72 : 86;
    var macdH = narrow ? 82 : 98;
    var gap = 30;
    var axisH = 26;
    var top = { price: padT, rsi: padT + priceH + gap, macd: padT + priceH + gap + rsiH + gap };
    var bottom = top.macd + macdH;
    var H = bottom + axisH;
    var plotW = W - padL - padR;
    var slot = plotW / n;
    var right = padL + plotW;
    var cx = function (i) { return padL + slot * (i + 0.5); };

    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H, "aria-hidden": "true", focusable: "false" }, c);

    // ---- 価格の範囲 ----
    var lo = Infinity, hi = -Infinity;
    var include = function (arr) {
      if (!arr) return;
      for (var i = 0; i < n; i++) if (isNum(arr[i])) { lo = Math.min(lo, arr[i]); hi = Math.max(hi, arr[i]); }
    };
    candles.forEach(function (k) { lo = Math.min(lo, k.l); hi = Math.max(hi, k.h); });
    if (vis.bb) { include(S.bb_upper); include(S.bb_lower); }
    if (vis.sma5) include(S.sma5);
    if (vis.sma25) include(S.sma25);
    if (vis.sma75) include(S.sma75);
    var pad = (hi - lo) * 0.07 || 0.5;
    lo -= pad; hi += pad;
    var yP = function (v) { return top.price + (hi - v) / (hi - lo) * priceH; };

    // ---- RSI / MACD の範囲 ----
    var yR = function (v) { return top.rsi + (100 - v) / 100 * rsiH; };
    var mLo = 0, mHi = 0;
    ["macd", "macd_signal", "macd_hist"].forEach(function (k) {
      (S[k] || []).forEach(function (v) { if (isNum(v)) { mLo = Math.min(mLo, v); mHi = Math.max(mHi, v); } });
    });
    var mPad = (mHi - mLo) * 0.12 || 0.1;
    mLo -= mPad; mHi += mPad;
    var yM = function (v) { return top.macd + (mHi - v) / (mHi - mLo) * macdH; };

    // ---- 目盛り・グリッド ----
    var gGrid = el("g", {}, svg);
    var xt = xTicks(candles, d.tf);
    var minGap = narrow ? 56 : 70;
    var lastX = -Infinity;
    var shownX = [];
    xt.forEach(function (t) {
      var x = cx(t.i);
      if (x - lastX >= minGap && x > padL + 16 && x < right - 16) { shownX.push(t); lastX = x; }
    });
    shownX.forEach(function (t) {
      var x = Math.round(cx(t.i)) + 0.5;
      el("line", { x1: x, x2: x, y1: top.price, y2: bottom, class: "grid" }, gGrid);
      var label = el("text", { x: x, y: bottom + 17, "text-anchor": "middle" }, svg);
      label.textContent = t.label;
    });

    var lastClose = candles[n - 1].c;
    var tagY = yP(lastClose);
    var pt = makeTicks(lo, hi, narrow ? 4 : 6);
    var pdig = Math.max(decimalsFor(pt.step), 0);
    pt.values.forEach(function (v) {
      var y = Math.round(yP(v)) + 0.5;
      el("line", { x1: padL, x2: right, y1: y, y2: y, class: "grid" }, gGrid);
      if (Math.abs(y - tagY) > 12) {
        var t = el("text", { x: right + 6, y: y + 4 }, svg);
        t.textContent = v.toFixed(pdig);
      }
    });
    [50].forEach(function (v) {
      var y = Math.round(yR(v)) + 0.5;
      el("line", { x1: padL, x2: right, y1: y, y2: y, class: "grid" }, gGrid);
    });
    var mt = makeTicks(mLo, mHi, 3);
    var mdig = decimalsFor(mt.step);
    mt.values.forEach(function (v) {
      var y = Math.round(yM(v)) + 0.5;
      if (Math.abs(v) > mt.step * 1e-6) el("line", { x1: padL, x2: right, y1: y, y2: y, class: "grid" }, gGrid);
      var t = el("text", { x: right + 6, y: y + 4 }, svg);
      t.textContent = Math.abs(v) < mt.step * 1e-6 ? "0" : v.toFixed(mdig);
    });

    // 各段の下の線
    [top.price + priceH, top.rsi + rsiH, bottom].forEach(function (y) {
      el("line", { x1: padL, x2: right, y1: Math.round(y) + 0.5, y2: Math.round(y) + 0.5, class: "axis" }, svg);
    });

    // 段のタイトル
    var t1 = el("text", { x: padL, y: top.price - 7, class: "pane-title" }, svg);
    t1.textContent = d.ohlc ? "価格（円）・ローソク足" : "価格（円）・終値";
    var t2 = el("text", { x: padL, y: top.rsi - 8, class: "pane-title" }, svg);
    t2.textContent = "RSI（" + d.params.rsi + "）";
    var t3 = el("text", { x: padL, y: top.macd - 8, class: "pane-title" }, svg);
    t3.textContent = "MACD（" + d.params.macd.join(",") + "）";
    // MACD の凡例（線の見本）
    var lgx = padL + (narrow ? 112 : 128);
    [["s-macd", "MACD線"], ["s-signal", "シグナル線"]].forEach(function (item) {
      el("line", { x1: lgx, x2: lgx + 14, y1: top.macd - 12, y2: top.macd - 12, class: "line " + item[0] }, svg);
      var t = el("text", { x: lgx + 18, y: top.macd - 8, class: "mini-legend" }, svg);
      t.textContent = item[1];
      lgx += 18 + item[1].length * 11 + 14;
    });

    // ---- ボリンジャーバンド ----
    if (vis.bb) {
      el("path", { d: bandPath(S.bb_upper, S.bb_lower, cx, yP), class: "s-bb-fill" }, svg);
      el("path", { d: linePath(S.bb_upper, cx, yP), class: "line s-bb" }, svg);
      el("path", { d: linePath(S.bb_lower, cx, yP), class: "line s-bb" }, svg);
    }

    // ---- ローソク足（高値・安値がないデータは終値の線） ----
    if (d.ohlc) {
      var gC = el("g", {}, svg);
      var bw = Math.max(1, Math.min(slot * 0.62, 14));
      candles.forEach(function (k, i) {
        var up = k.c >= k.o;
        var x = Math.round(cx(i)) + 0.5;
        el("line", { x1: x, x2: x, y1: yP(k.h), y2: yP(k.l), class: up ? "wick-up" : "wick-down" }, gC);
        var yTop = yP(Math.max(k.o, k.c));
        var yBot = yP(Math.min(k.o, k.c));
        el("rect", { x: (cx(i) - bw / 2).toFixed(1), y: yTop.toFixed(1), width: bw.toFixed(1), height: Math.max(1, yBot - yTop).toFixed(1), class: up ? "body-up" : "body-down" }, gC);
      });
    } else {
      el("path", { d: linePath(candles.map(function (k) { return k.c; }), cx, yP), class: "line s-close" }, svg);
    }

    // ---- 移動平均線 ----
    [["sma75", "s-sma75"], ["sma25", "s-sma25"], ["sma5", "s-sma5"]].forEach(function (item) {
      if (vis[item[0]]) el("path", { d: linePath(S[item[0]], cx, yP), class: "line " + item[1] }, svg);
    });

    // ---- ゴールデンクロス・デッドクロスの印 ----
    if (vis.marks) {
      (d.chart.crosses || []).forEach(function (m) {
        if (m.i < 0 || m.i >= n) return;
        var x = cx(m.i);
        var k = candles[m.i];
        var pts;
        if (m.type === "golden") {
          var yb = Math.min(yP(k.l) + 13, top.price + priceH - 6);
          pts = [x, yb - 6, x - 6, yb + 4, x + 6, yb + 4];
        } else {
          var yt = Math.max(yP(k.h) - 13, top.price + 6);
          pts = [x, yt + 6, x - 6, yt - 4, x + 6, yt - 4];
        }
        el("polygon", { points: pts.map(function (v) { return v.toFixed(1); }).join(" "), class: m.type === "golden" ? "mark-golden" : "mark-dead" }, svg);
      });
    }

    // ---- 最新値のライン・ラベル ----
    var ly = Math.round(tagY) + 0.5;
    el("line", { x1: padL, x2: right, y1: ly, y2: ly, class: "last-line" }, svg);
    el("rect", { x: right + 2, y: tagY - 9.5, width: padR - 4, height: 19, rx: 4, class: "tag-bg" }, svg);
    var tagText = el("text", { x: right + 2 + (padR - 4) / 2, y: tagY + 4, "text-anchor": "middle", class: "tag-text" }, svg);
    tagText.textContent = lastClose.toFixed(narrow ? 2 : 3);

    // ---- RSI ----
    el("rect", { x: padL, y: yR(100), width: plotW, height: yR(70) - yR(100), class: "zone" }, svg);
    el("rect", { x: padL, y: yR(30), width: plotW, height: yR(0) - yR(30), class: "zone" }, svg);
    [70, 30].forEach(function (v) {
      el("line", { x1: padL, x2: right, y1: Math.round(yR(v)) + 0.5, y2: Math.round(yR(v)) + 0.5, class: "threshold" }, svg);
    });
    [70, 50, 30].forEach(function (v) {
      var t = el("text", { x: right + 6, y: yR(v) + 4 }, svg);
      t.textContent = String(v);
    });
    el("path", { d: linePath(S.rsi, cx, yR), class: "line s-rsi" }, svg);
    // ゾーンの名前は線の上に、背景色のふちを付けて描く（線と重なっても読めるように）
    var z1 = el("text", { x: padL + 6, y: yR(100) + 12, class: "zone-label" }, svg);
    z1.textContent = "買われすぎ（70以上）";
    var z2 = el("text", { x: padL + 6, y: yR(0) - 5, class: "zone-label" }, svg);
    z2.textContent = "売られすぎ（30以下）";

    // ---- MACD ----
    var y0 = yM(0);
    el("line", { x1: padL, x2: right, y1: Math.round(y0) + 0.5, y2: Math.round(y0) + 0.5, class: "axis" }, svg);
    var hw = Math.max(1, Math.min(slot * 0.6, 10));
    var gH = el("g", {}, svg);
    (S.macd_hist || []).forEach(function (v, i) {
      if (!isNum(v)) return;
      var y1 = yM(v);
      el("rect", { x: (cx(i) - hw / 2).toFixed(1), y: Math.min(y0, y1).toFixed(1), width: hw.toFixed(1), height: Math.max(0.5, Math.abs(y1 - y0)).toFixed(1), class: v >= 0 ? "hist-up" : "hist-down" }, gH);
    });
    el("path", { d: linePath(S.macd, cx, yM), class: "line s-macd" }, svg);
    el("path", { d: linePath(S.macd_signal, cx, yM), class: "line s-signal" }, svg);

    // ---- ホバー用のレイヤー ----
    var gHover = el("g", { visibility: "hidden" }, svg);
    var vline = el("line", { y1: top.price, y2: bottom, class: "crosshair" }, gHover);
    var hline = el("line", { x1: padL, x2: right, class: "crosshair" }, gHover);
    var hdot = el("circle", { r: 4, class: "hover-dot" }, gHover);
    var htag = el("rect", { x: right + 2, width: padR - 4, height: 19, rx: 4, class: "tag-bg" }, gHover);
    var htext = el("text", { x: right + 2 + (padR - 4) / 2, "text-anchor": "middle", class: "tag-text" }, gHover);
    var overlay = el("rect", { x: padL, y: top.price, width: plotW, height: bottom - top.price, class: "overlay" }, svg);

    this.geom = {
      W: W, n: n, slot: slot, padL: padL, cx: cx, yP: yP, top: top, priceH: priceH, lo: lo, hi: hi, pdig: pdig,
      svg: svg, gHover: gHover, vline: vline, hline: hline, hdot: hdot, htag: htag, htext: htext,
    };

    var toIndex = function (evt) {
      var rect = svg.getBoundingClientRect();
      var scale = rect.width / W;
      var x = (evt.clientX - rect.left) / scale;
      var y = (evt.clientY - rect.top) / scale;
      var i = Math.floor((x - padL) / slot);
      return { i: Math.max(0, Math.min(n - 1, i)), y: y };
    };
    overlay.addEventListener("pointermove", function (evt) {
      var p = toIndex(evt);
      self._setHover(p.i, p.y);
    });
    overlay.addEventListener("pointerdown", function (evt) {
      var p = toIndex(evt);
      self._setHover(p.i, p.y);
    });
    overlay.addEventListener("pointerleave", function () {
      if (document.activeElement !== self.container) self._setHover(null);
    });

    if (this.hover !== null && this.hover < n) this._setHover(this.hover, null);
  };

  FXChart.prototype._setHover = function (i, y) {
    var g = this.geom;
    this.hover = i;
    if (!g || i === null || i === undefined) {
      if (g) g.gHover.setAttribute("visibility", "hidden");
      this._hideTooltip();
      return;
    }
    var k = this.data.chart.candles[i];
    var x = Math.round(g.cx(i)) + 0.5;
    g.vline.setAttribute("x1", x);
    g.vline.setAttribute("x2", x);
    g.hdot.setAttribute("cx", g.cx(i));
    g.hdot.setAttribute("cy", g.yP(k.c));
    var inPrice = typeof y === "number" && y >= g.top.price && y <= g.top.price + g.priceH;
    var vis = inPrice ? "visible" : "hidden";
    g.hline.setAttribute("visibility", vis);
    g.htag.setAttribute("visibility", vis);
    g.htext.setAttribute("visibility", vis);
    if (inPrice) {
      var yy = Math.round(y) + 0.5;
      var price = g.hi - (y - g.top.price) / g.priceH * (g.hi - g.lo);
      g.hline.setAttribute("y1", yy);
      g.hline.setAttribute("y2", yy);
      g.htag.setAttribute("y", y - 9.5);
      g.htext.setAttribute("y", y + 4);
      g.htext.textContent = price.toFixed(Math.max(2, g.pdig));
    }
    g.gHover.setAttribute("visibility", "visible");
    this._showTooltip(i);
  };

  FXChart.prototype._hideTooltip = function () {
    if (this.tooltip) this.tooltip.hidden = true;
  };

  FXChart.prototype._showTooltip = function (i) {
    var tt = this.tooltip;
    if (!tt) return;
    var d = this.data;
    var S = d.chart.series;
    var k = d.chart.candles[i];
    var names = d.ma_names;
    var vis = this.visible;
    tt.textContent = "";
    html("div", "tt-date", dateText(k.d, d.tf), tt);
    var price = html("div", "tt-price", k.c.toFixed(3), tt);
    html("small", null, d.ohlc ? "終値（円）" : "参考レート（円）", price);
    if (d.ohlc) html("div", "tt-ohlc", "始 " + k.o.toFixed(3) + "　高 " + k.h.toFixed(3) + "　安 " + k.l.toFixed(3), tt);

    var row = function (keyClass, label, value) {
      var r = html("div", "tt-row", null, tt);
      var key = html("i", "tt-key", null, r);
      if (keyClass) key.classList.add(keyClass); else key.style.borderTopColor = "transparent";
      html("span", null, label, r);
      html("b", null, value, r);
    };
    html("div", "tt-sep", null, tt);
    if (vis.sma5) row("key-sma5", names.short, fmt(S.sma5[i], 3));
    if (vis.sma25) row("key-sma25", names.mid, fmt(S.sma25[i], 3));
    if (vis.sma75) row("key-sma75", names.long, fmt(S.sma75[i], 3));
    if (vis.bb) row(null, "バンド上限／下限", fmt(S.bb_upper[i], 2) + "／" + fmt(S.bb_lower[i], 2));
    html("div", "tt-sep", null, tt);
    row(null, "RSI", fmt(S.rsi[i], 1));
    row(null, "MACD／シグナル", signed(S.macd[i], 3) + "／" + signed(S.macd_signal[i], 3));
    (d.chart.crosses || []).forEach(function (m) {
      if (m.i === i) {
        var flag = html("div", "tt-flag " + (m.type === "golden" ? "up-text" : "down-text"),
          m.type === "golden" ? "▲ ゴールデンクロス（" + names.short + "が" + names.mid + "を上抜け）" : "▼ デッドクロス（" + names.short + "が" + names.mid + "を下抜け）", tt);
        flag.setAttribute("role", "note");
      }
    });

    tt.hidden = false;
    var g = this.geom;
    var rect = g.svg.getBoundingClientRect();
    var wrap = this.container.getBoundingClientRect();
    var scale = rect.width / g.W;
    var px = g.cx(i) * scale + (rect.left - wrap.left);
    var w = tt.offsetWidth;
    var left = px + 16;
    if (left + w > wrap.width - 4) left = px - w - 16;
    tt.style.left = Math.max(4, left) + "px";
    tt.style.top = Math.max(4, g.top.price * scale + 8) + "px";
  };

  FXChart.prototype._onKey = function (e) {
    if (!this.data) return;
    var n = this.data.chart.candles.length;
    var i = this.hover === null ? n - 1 : this.hover;
    if (e.key === "ArrowLeft") i = Math.max(0, i - 1);
    else if (e.key === "ArrowRight") i = Math.min(n - 1, i + 1);
    else if (e.key === "Home") i = 0;
    else if (e.key === "End") i = n - 1;
    else if (e.key === "Escape") { this._setHover(null); return; }
    else return;
    e.preventDefault();
    this._setHover(i, null);
  };

  // 表で見る（チャートと同じ内容を数値で。新しい順）
  FXChart.renderTable = function (container, d, rows) {
    container.textContent = "";
    if (!d) return;
    var table = html("table", null, null, container);
    var cap = html("caption", null, null, table);
    cap.className = "sr-only";
    cap.textContent = d.tf_label + "のデータ（新しい順・直近" + rows + "本）";
    var thead = html("thead", null, null, table);
    var hr = html("tr", null, null, thead);
    var cols = d.ohlc ? ["日時", "始値", "高値", "安値", "終値"] : ["日付", "参考レート"];
    cols = cols.concat([d.ma_names.short, d.ma_names.mid, d.ma_names.long, "RSI", "MACD", "シグナル"]);
    cols.forEach(function (c) { var th = html("th", null, c, hr); th.scope = "col"; });
    var tbody = html("tbody", null, null, table);
    var S = d.chart.series;
    var candles = d.chart.candles;
    for (var i = candles.length - 1; i >= Math.max(0, candles.length - rows); i--) {
      var k = candles[i];
      var tr = html("tr", null, null, tbody);
      var th = html("th", null, dateText(k.d, d.tf), tr);
      th.scope = "row";
      th.style.fontWeight = "500";
      var vals = d.ohlc ? [k.o, k.h, k.l, k.c] : [k.c];
      vals.forEach(function (v) { html("td", null, fmt(v, 3), tr); });
      html("td", null, fmt(S.sma5[i], 3), tr);
      html("td", null, fmt(S.sma25[i], 3), tr);
      html("td", null, fmt(S.sma75[i], 3), tr);
      html("td", null, fmt(S.rsi[i], 1), tr);
      html("td", null, signed(S.macd[i], 3), tr);
      html("td", null, signed(S.macd_signal[i], 3), tr);
    }
  };

  FXChart.dateText = dateText;
  window.FXChart = FXChart;
})();
