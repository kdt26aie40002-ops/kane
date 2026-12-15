#!/usr/bin/env python3
"""ドル円シグナルナビを起動します。

    python3 app.py              # ブラウザが自動で開きます
    python3 app.py --no-browser # ブラウザを開かずに起動
    python3 app.py --port 8800  # ポート番号を変える

終了するには、画面右上の「終了」ボタンを押すか、このウィンドウで Ctrl+C を押します。
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import urllib.request
import webbrowser

if sys.version_info < (3, 8):
    sys.exit("Python 3.8 以上が必要です。")

from fxnavi import APP_ID, APP_NAME, APP_VERSION  # noqa: E402
from fxnavi.config import DEFAULT_PORT  # noqa: E402
from fxnavi.server import AppState, make_server  # noqa: E402


def already_running(port: int) -> bool:
    """同じアプリがすでに起動していれば True（二重に起動しないため）。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode("utf-8")).get("app") == APP_ID
    except Exception:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} を起動します")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="使うポート番号（初期値 %(default)s）")
    parser.add_argument("--no-browser", action="store_true", help="ブラウザを自動で開かない")
    parser.add_argument("--no-ollama", action="store_true", help="起動時に AIエンジン（Ollama）を自動で起動しない")
    args = parser.parse_args()

    if already_running(args.port):
        url = f"http://127.0.0.1:{args.port}/"
        print(f"{APP_NAME} はすでに起動しています。ブラウザで開きます: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    state = AppState()
    httpd = None
    for port in range(args.port, args.port + 20):
        try:
            httpd = make_server(state, port)
            break
        except OSError:
            continue
    if httpd is None:
        print("使えるポートが見つかりませんでした。--port で別の番号を指定してください。", file=sys.stderr)
        return 1

    url = f"http://127.0.0.1:{state.port}/"
    stopping = threading.Event()

    def stop() -> None:
        if stopping.is_set():
            return
        stopping.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    state.on_shutdown = stop
    signal.signal(signal.SIGTERM, lambda *_: stop())

    line = "=" * 60
    print(line)
    print(f" {APP_NAME} v{APP_VERSION}")
    print(f" 画面のアドレス: {url}")
    print(" ブラウザが開かないときは、上のアドレスをブラウザに入力してください。")
    print(" 終了するには、画面右上の「終了」を押すか、ここで Ctrl+C を押します。")
    print(" ※ このアプリは売買の発注を行いません（表示と解説のみ）。")
    print(line, flush=True)

    if not args.no_ollama:
        # AIエンジンの起動は時間がかかることがあるので、裏で進める
        threading.Thread(target=state.ollama.start, daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        if state.ollama.started_by_app:
            print("AIエンジン（Ollama）を停止しています…", flush=True)
        state.ollama.stop_started()
        print(f"{APP_NAME} を終了しました。このウィンドウは閉じてかまいません。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
