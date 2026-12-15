#!/bin/bash
# ドル円シグナルナビを起動します（このファイルをダブルクリックしてください）
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

PY="$(command -v python3)"
if [ -z "$PY" ]; then
  echo "Python 3 が見つかりませんでした。"
  echo "ターミナルで「xcode-select --install」を実行してから、もう一度ダブルクリックしてください。"
  read -r -p "Enterキーを押すと閉じます" _
  exit 1
fi

"$PY" app.py "$@"
status=$?
if [ "$status" -ne 0 ]; then
  echo ""
  read -r -p "エラーで終了しました（上のメッセージをご確認ください）。Enterキーを押すと閉じます" _
fi
exit "$status"
