"""USD/JPY のレート取得。

取得元（どちらも、プログラムからの利用が認められている公開APIです）
  1. 欧州中央銀行（ECB）の参考レート（Frankfurter API 経由）
       … 設定不要。日足・週足。1営業日に1回（日本時間の夜）更新される終値のみ。
  2. Twelve Data（任意。無料のAPIキーを登録すると使えます）
       … 15分足・1時間足・日足・週足。始値・高値・安値・終値と、ほぼリアルタイムのレート。
APIキーが設定されていれば Twelve Data を優先し、取得できないときは ECB に切り替えます。
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Deque, Dict, List, Optional

from . import APP_VERSION

JST = dt.timezone(dt.timedelta(hours=9), "JST")
UTC = dt.timezone.utc

# 取得元のサーバーに、どんなプログラムからのアクセスかを正直に伝える
USER_AGENT = "fxnavi/%s (USD/JPY signal viewer; local desktop app)" % APP_VERSION

# 時間足ごとの設定
#   display     : チャートに表示する本数（指標の計算には、その前のデータも使います）
#   comparisons : 「◯◯前比」の計算に使う時間（秒）
TIMEFRAMES: Dict[str, Dict[str, Any]] = {
    "15m": {
        "id": "15m", "label": "15分足", "bar": "15分", "ma_unit": "本",
        "td_interval": "15min", "td_size": 400, "seconds": 15 * 60,
        "display": 160, "intraday": True, "prev_label": "15分前比",
        "comparisons": [("1時間前比", 3600), ("24時間前比", 86400)],
        "ttl": {"twelvedata": 60},
    },
    "1h": {
        "id": "1h", "label": "1時間足", "bar": "1時間", "ma_unit": "時間",
        "td_interval": "1h", "td_size": 400, "seconds": 3600,
        "display": 200, "intraday": True, "prev_label": "1時間前比",
        "comparisons": [("24時間前比", 86400), ("1週間前比", 7 * 86400)],
        "ttl": {"twelvedata": 120},
    },
    "1d": {
        "id": "1d", "label": "日足", "bar": "1日", "ma_unit": "日",
        "td_interval": "1day", "td_size": 500, "seconds": 86400,
        "display": 250, "intraday": False, "prev_label": "前日比",
        "comparisons": [("1週間前比", 7 * 86400), ("1ヶ月前比", 30 * 86400)],
        "ttl": {"twelvedata": 300, "ecb": 900},
        "ecb_days": 800,
    },
    "1wk": {
        "id": "1wk", "label": "週足", "bar": "1週間", "ma_unit": "週",
        "td_interval": "1week", "td_size": 520, "seconds": 7 * 86400,
        "display": 260, "intraday": False, "prev_label": "前週比",
        "comparisons": [("1ヶ月前比", 30 * 86400), ("1年前比", 365 * 86400)],
        "ttl": {"twelvedata": 1800, "ecb": 1800},
        "ecb_days": 3700,
    },
}

MIN_BARS = 80  # 75本移動平均線などを計算するのに最低限ほしい本数


class DataError(Exception):
    """レートを取得・解釈できなかったときのエラー（メッセージは画面に出せる日本語）。

    code: 画面側で案内を出し分けるための種類（"needs_key" / "bad_key" / "limit" / "network" / "format"）
    """

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


_SSL_CONTEXT = _ssl_context()


def _curl_get(url: str, timeout: float) -> bytes:
    """Python 側の証明書設定に問題があるときだけ使う。macOS 標準の curl はシステムの証明書を使える。"""
    curl = shutil.which("curl") or "/usr/bin/curl"
    try:
        proc = subprocess.run(
            [curl, "-sS", "-L", "-m", str(int(timeout)), "-A", USER_AGENT, "-H", "Accept: application/json", url],
            capture_output=True, timeout=timeout + 5,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise DataError("接続できませんでした", "network") from e
    if proc.returncode != 0:
        raise DataError("接続できませんでした", "network")
    return proc.stdout


def http_get_json(url: str, timeout: float = 20.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        # エラーでも JSON の説明が返ることがある（Twelve Data など）
        try:
            payload = json.loads(e.read().decode("utf-8"))
            if isinstance(payload, dict):
                payload.setdefault("code", e.code)
                payload.setdefault("status", "error")
                return payload
        except (ValueError, OSError):
            pass
        if e.code == 429:
            raise DataError("アクセス回数の上限に達しました（HTTP 429）。少し待ってからお試しください。", "limit") from e
        raise DataError("サーバーがエラーを返しました（HTTP %d）" % e.code, "network") from e
    except (urllib.error.URLError, ssl.SSLError, OSError) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(e).upper():
            body = _curl_get(url, timeout)
        else:
            raise DataError("接続できませんでした（%s）" % (reason,), "network") from e
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError as e:
        raise DataError("受け取ったデータの形式が正しくありません", "format") from e


# ---------------------------------------------------------------------------
# 補助関数
# ---------------------------------------------------------------------------
def _r4(x: float) -> float:
    return round(float(x), 4)


def _to_float(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f > 0 else None  # NaN と 0 以下を除外


def bar_label(t: int, cfg: Dict[str, Any]) -> str:
    """画面表示用の日時。分足・時間足は日本時間、日足・週足は日付（UTC基準）。"""
    if cfg["intraday"]:
        return dt.datetime.fromtimestamp(t, JST).strftime("%Y-%m-%d %H:%M")
    return dt.datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Twelve Data（APIキーが必要。無料プランは1分8回・1日800回まで）
# ---------------------------------------------------------------------------
class RateLimiter:
    """1分あたりの呼び出し回数を数え、上限に近づいたら止める。"""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self._calls: Deque[float] = collections.deque()
        self._lock = threading.Lock()

    def acquire(self) -> bool:
        now = time.time()
        with self._lock:
            while self._calls and now - self._calls[0] > 60:
                self._calls.popleft()
            if len(self._calls) >= self.per_minute:
                return False
            self._calls.append(now)
            return True


_TD_LIMITER = RateLimiter(per_minute=7)  # 無料枠（1分8回）より少し控えめに


def parse_twelvedata(payload: Any, cfg: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise DataError("Twelve Data のデータ形式が想定と異なります", "format")
    if payload.get("status") == "error" or "values" not in payload:
        code = payload.get("code")
        message = str(payload.get("message") or "")
        if code in (401, 403) or "apikey" in message.lower() or "api key" in message.lower():
            raise DataError("Twelve Data の APIキーが正しくないか、使えない状態です。設定を確認してください。", "bad_key")
        if code == 429 or "credits" in message.lower():
            raise DataError("Twelve Data の無料枠の上限（1分8回・1日800回）に達しました。少し待ってからお試しください。", "limit")
        raise DataError("Twelve Data がエラーを返しました（%s）" % (message[:120] or code), "format")

    candles: List[Dict[str, Any]] = []
    for row in payload.get("values") or []:
        try:
            stamp = str(row["datetime"])
            if len(stamp) == 10:
                when = dt.datetime.strptime(stamp, "%Y-%m-%d").replace(tzinfo=UTC)
            else:
                when = dt.datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        except (KeyError, ValueError, TypeError):
            continue
        o, h, low, c = (_to_float(row.get(k)) for k in ("open", "high", "low", "close"))
        if c is None:
            continue
        o = o or c
        h = max(h or c, o, c)
        low = min(low or c, o, c)
        candles.append({"t": int(when.timestamp()), "o": _r4(o), "h": _r4(h), "l": _r4(low), "c": _r4(c)})

    candles.sort(key=lambda x: x["t"])
    deduped: List[Dict[str, Any]] = []
    for c in candles:
        if deduped and deduped[-1]["t"] == c["t"]:
            deduped[-1] = c
        else:
            deduped.append(c)
    if len(deduped) < MIN_BARS:
        raise DataError("Twelve Data から受け取ったデータの本数が足りません（%d本）" % len(deduped), "format")
    for c in deduped:
        c["d"] = bar_label(c["t"], cfg)
    now = int(time.time())
    return {
        "source": "twelvedata",
        "source_label": "Twelve Data",
        "source_note": "",
        "ohlc": True,
        "forming_bar": True,  # 最新の足はまだ確定していない
        "candles": deduped,
        "price": deduped[-1]["c"],
        "price_time": max(now, deduped[-1]["t"]),
        "price_time_kind": "取得時刻",
    }


def fetch_twelvedata(cfg: Dict[str, Any], api_key: str) -> Dict[str, Any]:
    if not _TD_LIMITER.acquire():
        raise DataError("Twelve Data の1分あたりの回数制限に近づいています。1分ほど待ってから更新してください。", "limit")
    query = urllib.parse.urlencode({
        "symbol": "USD/JPY",
        "interval": cfg["td_interval"],
        "outputsize": cfg["td_size"],
        "timezone": "UTC",
        "apikey": api_key,
    })
    return parse_twelvedata(http_get_json("https://api.twelvedata.com/time_series?" + query), cfg)


# ---------------------------------------------------------------------------
# 欧州中央銀行（ECB）の参考レート（Frankfurter API。設定不要・日足の終値のみ）
# ---------------------------------------------------------------------------
def parse_frankfurter(payload: Any, cfg: Dict[str, Any]) -> Dict[str, Any]:
    try:
        rates = payload["rates"]
        items = sorted(
            (d, float(v["JPY"])) for d, v in rates.items() if isinstance(v, dict) and v.get("JPY")
        )
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise DataError("参考レートのデータ形式が想定と異なります", "format") from e

    daily: List[Dict[str, Any]] = []
    for d, v in items:
        day = dt.date.fromisoformat(d)
        # ECB の参考レートは中央ヨーロッパ時間 16:00 ごろに公表される（= UTC 15:00 ごろ）
        t = int(dt.datetime(day.year, day.month, day.day, 15, 0, tzinfo=UTC).timestamp())
        daily.append({"t": t, "o": _r4(v), "h": _r4(v), "l": _r4(v), "c": _r4(v), "d": d})

    candles = daily
    points: Optional[List[Dict[str, Any]]] = None
    if cfg["id"] == "1wk":
        weeks: List[Dict[str, Any]] = []
        keys: List[Any] = []
        for c in daily:
            key = dt.date.fromisoformat(c["d"]).isocalendar()[:2]
            if keys and keys[-1] == key:
                w = weeks[-1]
                w["h"] = max(w["h"], c["c"])
                w["l"] = min(w["l"], c["c"])
                w["c"] = c["c"]
            else:
                weeks.append(dict(c))
                keys.append(key)
        candles = weeks
        # 週足の「1ヶ月前比」などは、週の途中の値も使えるように日々の値から計算する
        points = [{"t": c["t"], "c": c["c"]} for c in daily]

    if len(candles) < MIN_BARS:
        raise DataError("参考レートの本数が足りません（%d本）" % len(candles), "format")
    last = daily[-1]  # 週足でも、いまのレートは最後に公表された日の値
    return {
        "source": "ecb",
        "source_label": "欧州中央銀行（ECB）の参考レート",
        "source_note": "1営業日に1回（日本時間の夜）公表される参考レートです。日中の細かい値動きや高値・安値は含まれないため、チャートは終値の線で表示します。",
        "ohlc": False,
        "forming_bar": False,
        "candles": candles,
        "points": points,
        "price": last["c"],
        "price_time": last["t"],
        "price_date": last["d"],
        "price_time_kind": "公表時刻",
    }


def fetch_frankfurter(cfg: Dict[str, Any]) -> Dict[str, Any]:
    if cfg["intraday"]:
        raise DataError(
            "15分足・1時間足を表示するには、Twelve Data の無料APIキーの設定が必要です（設定不要のECB参考レートは日足・週足のみです）。",
            "needs_key",
        )
    start = (dt.date.today() - dt.timedelta(days=cfg["ecb_days"])).isoformat()
    errors = []
    for base in ("https://api.frankfurter.dev/v1", "https://api.frankfurter.app"):
        try:
            return parse_frankfurter(http_get_json("%s/%s..?base=USD&symbols=JPY" % (base, start)), cfg)
        except DataError as e:
            errors.append(e)
    raise errors[-1]


# ---------------------------------------------------------------------------
# 市場が開いているか（目安）
# ---------------------------------------------------------------------------
def fx_market_status(now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """FX市場は平日24時間。日本時間で土曜の朝〜月曜の朝はお休み（夏時間で1時間ずれる）。"""
    now = (now or dt.datetime.now(UTC)).astimezone(JST)
    wd, h = now.weekday(), now.hour  # 月=0 … 日=6
    closed = (wd == 5 and h >= 7) or wd == 6 or (wd == 0 and h < 7)
    if closed:
        return {"open": False, "note": "いまは週末のため為替市場がお休みです（日本時間で土曜の朝〜月曜の朝）。レートは週末の間ほとんど動きません。"}
    return {"open": True, "note": ""}


# ---------------------------------------------------------------------------
# 取得とキャッシュ
# ---------------------------------------------------------------------------
class MarketData:
    """時間足ごとにレートを取得して、しばらく使い回す（取得元に負担をかけないため）。"""

    def __init__(self, api_key_getter: Optional[Callable[[], Optional[str]]] = None,
                 providers: Optional[Dict[str, Callable[..., Dict[str, Any]]]] = None):
        self._get_key = api_key_getter or (lambda: None)
        self._providers = providers or {"twelvedata": fetch_twelvedata, "ecb": fetch_frankfurter}
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._fetch_locks = {tf: threading.Lock() for tf in TIMEFRAMES}

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def get(self, tf: str, force: bool = False) -> Dict[str, Any]:
        if tf not in TIMEFRAMES:
            raise DataError("不明な時間足です", "format")
        cfg = TIMEFRAMES[tf]
        key = self._get_key()
        with self._fetch_locks[tf]:  # 同じ時間足を同時に何度も取りに行かない
            now = time.time()
            with self._lock:
                hit = self._cache.get(tf)
            if hit and hit.get("_key_set") == bool(key):
                age = now - hit["fetched_at"]
                ttl = cfg["ttl"].get(hit["source"], 300)
                if age < ttl and not (force and age > 15):
                    return hit

            plan = []
            if key:
                plan.append(("twelvedata", lambda: self._providers["twelvedata"](cfg, key)))
            plan.append(("ecb", lambda: self._providers["ecb"](cfg)))

            errors: List[DataError] = []
            data: Optional[Dict[str, Any]] = None
            for _name, run in plan:
                try:
                    data = run()
                    break
                except DataError as e:
                    errors.append(e)
            if data is None:
                if hit and hit.get("_key_set") == bool(key):  # 前回のデータがあれば「古いデータ」として返す
                    stale = dict(hit)
                    stale["stale"] = True
                    stale["warning"] = "最新のレートを取得できなかったため、前回取得したデータを表示しています（%s）" % errors[0]
                    return stale
                first = errors[0]
                if first.code == "network":
                    raise DataError("レートを取得できませんでした。インターネット接続を確認して、もう一度お試しください。（%s）" % first, "network")
                raise first
            if errors:  # Twelve Data に失敗して ECB に切り替えた
                data["warning"] = "Twelve Data から取得できなかったため、ECBの参考レートで表示しています（%s）" % errors[0]
            else:
                data["warning"] = ""
            data["tf"] = tf
            data["fetched_at"] = time.time()
            data["stale"] = False
            data["_key_set"] = bool(key)
            with self._lock:
                self._cache[tf] = data
            return data
