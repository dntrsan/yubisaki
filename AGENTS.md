# AI エージェントから使う

ゆびさきは、この PC に USB でつないだ iPhone（ユーザー本人のもの）を見て、指で触るための道具です。
どの AI エージェントからでも使えます。MCP が使えるなら MCP で、使えなければ HTTP（curl など）で呼びます。

## 守ること

- **写真アプリと SNS（X など）は開かない・中身を見ない**。うっかり開いたら、中身を読まずにすぐ離れる
- パスコード、Apple ID のパスワード、支払いの情報は入力しない。ロック解除はユーザーに頼む
- 送信・購入・削除・投稿など取り消せない操作は、押す前にユーザーに確かめる
- ほかのエージェントやユーザー（パネル）が同じ iPhone を同時に触っていることがある。**タップの前には毎回スクショを撮り直す**（古いスクショの座標で押すと、別のものを押す）
- 作業のたびに接続を切らなくてよい（自動で切る設定なら、操作がないまま 10 分で切れる）

## MCP で使う

Claude Code・Codex・opencode への登録のしかたは README。ほかのエージェントに登録するときは、stdio の MCP サーバーとして次を起動させる（`<repo>` はこのリポジトリを置いたフォルダ）。

```
command: <repo>\.venv\Scripts\python.exe
args:    <repo>\yubisaki\mcp_server.py
env:     YUBISAKI_AGENT=<自分の名前（英小文字。省くと MCP の clientInfo から決める）>
```

常駐が止まっていれば MCP が起こします。道具は `iphone_status`、`iphone_screenshot`、`iphone_tap`、`iphone_long_press`、`iphone_swipe`、
`iphone_type`、`iphone_key`、`iphone_input_mode`、`iphone_button`、`iphone_open_app`、`iphone_list_apps`、`iphone_read_elements`、
`iphone_auto_disconnect`、`iphone_connect`、`iphone_disconnect`。

## HTTP で使う

窓口は `http://127.0.0.1:7760`（この PC の中からだけ）。**`X-Yubi-Source: <自分の名前>` を必ず付ける**（付けないとパネルの操作として記録され、スクショの座標も共有になる）。
常駐が止まっていたら `start.cmd` を起動する。

```sh
H='X-Yubi-Source: myagent'
curl -s -H "$H" http://127.0.0.1:7760/api/state                                   # 状態
curl -s -H "$H" -X POST http://127.0.0.1:7760/api/connect                          # つなぐ（ほかの操作でも自動でつなぐ）
curl -s -H "$H" -o shot.jpg -D - "http://127.0.0.1:7760/api/screenshot?width=600"  # スクショ（X-Shot-Width/Height が座標の基準）
curl -s -H "$H" -H 'Content-Type: application/json' -X POST -d '{"x":300,"y":640}' http://127.0.0.1:7760/api/tap
```

座標は、**同じ名前で最後に撮ったスクショ**の画素（左上が 0,0）。`"space": "norm"` を付けると 0〜1 の割合で指定できる。

| メソッド・パス | 本文（JSON） | すること |
| --- | --- | --- |
| GET `/api/state` | | つながり具合、`auto_disconnect`、`input_mode`（ja / en / null）、操作中のエージェント |
| GET `/api/screenshot?width=600` | | JPEG。幅は 200〜1400 |
| GET `/api/elements` | | 前面アプリの読み上げ項目（VoiceOver の順） |
| GET `/api/apps` | | アプリの名前とバンドル ID |
| GET `/api/history` | | 直近の操作の記録 |
| POST `/api/tap` | `{x, y}` | タップ |
| POST `/api/long_press` | `{x, y, seconds}` | 長押し（0.2〜5 秒） |
| POST `/api/drag` | `{x1, y1, x2, y2, seconds}` | スワイプ・ドラッグ |
| POST `/api/type` | `{text, method}` | 文字を入れる。`paste`（既定・日本語可・クリップボードは戻す）か `keys`（英数字をキーで打つ） |
| POST `/api/key` | `{name, count}` | enter / backspace / tab / escape / left / right / up / down |
| POST `/api/input_mode` | `{mode}` | キーボード入力を ja（かな）/ en（英数）/ toggle に |
| POST `/api/button` | `{name}` | home / lock / volume-up / volume-down / mute / siri |
| POST `/api/launch` | `{bundle_id}` | アプリを開く（例: com.apple.Preferences） |
| POST `/api/settings` | `{auto_disconnect}` | 操作がないとき自動で切るか（true / false）。ユーザーに頼まれたときだけ変える |
| POST `/api/keys` | `{usages: [HID の番号…]}` | いま押されているキーの全部（パネルのキーボード用。離すときは空の配列） |
| POST `/api/connect` / `/api/disconnect` | `{}` | 接続・切断 |

失敗すると 409（`{"error": "…"}`、iPhone 側の理由）か 400（引数の誤り）が返ります。
本文に日本語を入れるときは UTF-8 で送る（Windows の Git Bash の `curl -d '…日本語…'` は文字コードが崩れることがあるので、`\uXXXX` で書くかファイルから `--data-binary @file` で送る）。
