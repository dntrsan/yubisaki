# ゆびさき

AI エージェント（Claude Code・Codex・opencode など）が実機の iPhone の画面を見て、タップ・スワイプ・文字入力をするための道具。Mac なし・Windows だけで動く。
人もブラウザのパネルから同じ iPhone を触れる（マウスで指、PC のキーボードで文字、iPhone の音も PC で聞ける）。

- iPhone とのやりとりは [pymobiledevice3](https://github.com/doronz88/pymobiledevice3)。iOS 27 から入った画面配信（Xcode の「デバイスの画面」と同じもの）と、音、タッチ・ボタン・キーボードの入力を使う
- トンネルは管理者権限のいらないユーザー空間トンネル（iOS 17.4 以降）。WebDriverAgent も Sideloadly も要らない
- 見た目は `wafu-swiftui/screens/15_chiyogami`（千代紙ポップ）の配色と部品を流用

## 要るもの

- iOS 27 以降の iPhone（14 Pro / iOS 27.2 を想定）を USB でつなぐ
- iPhone 側: 「このコンピュータを信頼」、開発者モード オン、開発者ディスク（DDI）が入っていること
  - DDI はパネルの「開発者ディスクを入れる」で入る（iOS 27 は Cryptex1 DDI。約 18MB を doronz88/DeveloperDiskImage から落とし、Apple の署名サーバーで iPhone 用に署名する。iPhone を再起動したらもう一度）
  - 置き場所は `.pmd3-home\.pymobiledevice3`（Claude から起動したプロセスは本物のホームに書けなかったので、`core.py` で USERPROFILE をここへ寄せている）
- Windows 側: iTunes か Apple デバイスアプリ（Apple Mobile Device Service）

## 動かし方

はじめに（[uv](https://docs.astral.sh/uv/) を使う。Python 3.10 で確かめている）:

```powershell
git clone https://github.com/dntrsan/yubisaki.git
cd yubisaki
uv venv .venv --python 3.10
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
```

起動:

```powershell
.\start.cmd
```

http://127.0.0.1:7760/ が操作パネル（Chrome か Edge で開く）。常駐がもう動いているとき（MCP が起こしたものなど）は、`start.cmd` は二つ目を起こさず、動いている常駐の記録をこの窓に流し続ける。窓を閉じても常駐は止まらない。Claude Code のアプリのプレビュー（`.claude/launch.json` に `start.cmd` を登録）からも、常駐の有無にかかわらず開ける。

窓を出さずに動かすとき（ログイン時に起動したいなら、これを呼ぶショートカットをスタートアップに置く）:

```powershell
Start-Process .venv\Scripts\pythonw.exe -ArgumentList '-m', 'yubisaki' -WorkingDirectory .
```

止めるときはタスクマネージャーで `pythonw.exe`（コマンドラインに `-m yubisaki`）を終了する。

## パネルでできること（http://127.0.0.1:7760/）

- **指**: 画面をクリックでタップ、ドラッグでスワイプ、ホイールでスクロール（`Shift`+ホイールで横）。下のボタンでホーム・ロック・音量・画面の回転（パネル表示だけの回転と、本体を回す回転の 2 種類。自動では回らず、横向き表示時は上段に大きく広がる）
- **キーボード**: 画面をクリックすると、PC のキーボードがそのまま iPhone のキーボードになる（画面の下に「キーボード入力中」の札が出る。ほかの所をクリックすると戻る）
  - `半角/全角` で英数とかなを切り替え（`無変換` は英数、`変換` と `カタカナひらがな` は かな）。中身は Apple の JIS キーボードの「英数」「かな」キー（HID の LANG2 / LANG1）
  - かな漢字変換は iPhone 側でする（Windows の IME は通らない）。変換は スペース、確定は Enter
  - `Ctrl` は ⌘ として送る（Ctrl+C・Z・A・矢印など）。`Ctrl`+`V` は PC でコピーした文字を iPhone に貼る
  - 記号がずれるときは iPhone の 設定 → 一般 → キーボード → ハードウェアキーボード で配列（JIS / US）を PC に合わせる
  - `Ctrl`+`W`・`Ctrl`+`T`・`Ctrl`+`N` はブラウザが先に取るので iPhone には届かない（タブが閉じるので注意）
- **音**: 「iPhone の音を聞く」で iPhone の音を PC で鳴らす（遅れは 0.1 秒ほど）。音量はつまみで。ブラウザの決まりで、ページを開き直したら一度クリックしてから鳴る
  - **Apple Music など著作権保護のかかった音は、iPhone が流してこない**（メーターも 0 のまま）。TikTok などふつうのアプリの音は聞こえる（2026-11-28 に実機で確認）
  - 聞こえないときは、下のメーターと「試し音」で切り分ける。メーターが動かない → iPhone から音が来ていない。試し音も聞こえない → PC かブラウザの音が出ていない（別のブラウザで開くか、Windows の音量ミキサーを見る）
- キーボードの状態（入力中か、英数かかなか）は iPhone の枠の下に出す（画面に重ねると入力している所が隠れたため）
- **自動で切る**: 下の注意のスイッチで、操作がないまま 10 分で切るかどうかを選ぶ（`settings.json` に残る）

## AI エージェントから使う（MCP・HTTP）

使い方と守ること（写真・SNS を見ない、取り消せない操作は確かめる、など）は [AGENTS.md](AGENTS.md)。
MCP への登録は、このフォルダで次を実行する（使うエージェントの分だけ）。どのエージェントの操作かはパネルの記録と色（Claude は朱、ほかの AI は山吹、パネルは藍）でわかる。

```powershell
claude mcp add --scope user yubisaki -- "$PWD\.venv\Scripts\python.exe" "$PWD\yubisaki\mcp_server.py"
codex mcp add yubisaki --env YUBISAKI_AGENT=codex -- "$PWD\.venv\Scripts\python.exe" "$PWD\yubisaki\mcp_server.py"
opencode mcp add --global --env YUBISAKI_AGENT=opencode yubisaki -- "$PWD\.venv\Scripts\python.exe" "$PWD\yubisaki\mcp_server.py"
```

エージェントの名前は `YUBISAKI_AGENT` があればそれ、なければ MCP の接続で相手が名乗った名前（clientInfo。Claude Code は claude-code）から決める。
常駐が止まっていれば MCP が WMI で起こす（エージェントを閉じても常駐は残る）。

| 道具 | すること |
| --- | --- |
| `iphone_screenshot` | 画面を撮る（既定 600px 幅）。この画素が以降の座標になる（エージェントごとに覚える） |
| `iphone_tap` / `iphone_long_press` / `iphone_swipe` | 指の操作。既定で操作後のスクショを返す |
| `iphone_type` / `iphone_key` | 文字とキー。文字は既定で貼り付け（クリップボード経由で ⌘V、あとで元に戻す） |
| `iphone_input_mode` | キーボード入力を かな / 英数 に切り替える |
| `iphone_button` | home / lock / volume-up / volume-down / mute / siri |
| `iphone_open_app` / `iphone_list_apps` | バンドル ID でアプリを開く・探す |
| `iphone_read_elements` | 前面アプリの読み上げ項目を VoiceOver の順に読む |
| `iphone_auto_disconnect` | 操作がないとき自動で切るかどうか |
| `iphone_status` / `iphone_connect` / `iphone_disconnect` | つながり具合と接続・切断 |

## しくみ

```
AI エージェント ─MCP(stdio)─ mcp_server.py ─HTTP─┐
（curl などで直接 HTTP でも）─────────────────────┤
ブラウザ（パネル）───────────────────────────────┤ 127.0.0.1:7760  yubisaki（常駐）
                                                   │   ├ /api/*  入力・スクショ・状態（SSE）
                                                   │   └ /sw/*   → 127.0.0.1:7762 ScreenStreamServer（serve-web の中身）
                                                   └─ ユーザー空間トンネル ─ USB ─ iPhone
```

- パネルの映像は `/sw/stream.bin`（HEVC）をブラウザの WebCodecs で再生する。Chrome か Edge で開く
  - HEVC を再生できないブラウザや、12 秒たっても 1 枚も解読できないときは、静止画（`/api/screenshot` を 1 秒に 1〜2 回）に切り替える
  - 映らなかった理由や「解読できた」はパネルから `/api/client_log` で送られ、yubisaki.log に `panel[Chrome/159]: …` のように残る（2026-11-28、Chrome Beta 159 だけ映らないと言われて足した）
  - そのときの理由は「Unsupported configuration」。ところが同じ Chrome Beta 159 を新しいプロファイルで起動すると映った。いつものブラウザが GPU の動画解読器を使えない状態になっていたと見ている（GPU のプロセスが落ちると、その起動の間は使わなくなる）。ブラウザを完全に終了して開き直す。`chrome://gpu` の Video Decode が Hardware accelerated かで確かめられる
  - http://127.0.0.1:7760/diag.html を開くと、そのブラウザで動画を再生できるかを渡し方を変えて試し、結果を yubisaki.log に残す
  - 見えていないタブでは映像を止める（GPU の動画解読器を持ち続けない）。音は続ける
- 音は `/sw/audio.bin`（16bit・48kHz・ステレオの PCM）を AudioWorklet（`web/audio-worklet.js`）で鳴らす。iPhone から届くのは AAC-ELD で、serve-web は macOS の AudioToolbox で解くので Windows では鳴らなかった。`audio.py` で FFmpeg（PyAV）の解読器に差し替えている
- PC のキーボードは、押されているキーの全部（HID の番号）を `/api/keys` で送る。タッチと同じ待ち行列に入るので順番が崩れない
- AI 向けのスクショは ScreenCaptureService の PNG を縮めた JPEG
- 座標は 0〜65535 に正規化して送る（縦持ち前提。横向きの画面はまだ考えていない）
- 別サイトのページから操作されないよう、Host と Origin が 127.0.0.1:7760 / localhost:7760 以外の要求は断る

## 実機で確かめたこと（2026-11-28、iPhone 14 Pro / iOS 27.3 ベータ、USB）

- DDI の取り付け 6.4 秒、つなぐ 1.4 秒、スクショ 0.7〜1.2 秒
- タップ、長押し（メニューが出る）、スワイプ（「設定」のリストがスクロール）、キー、Backspace、貼り付け（日本語）、クリップボードの復元
- 本体ボタン（ホーム、音量）、アプリ一覧（192 個を 1 秒）とアプリを開く、読み上げ項目（36 個を 4.4 秒）
- パネルのライブ映像（約 60fps、HEVC を WebCodecs で再生）とパネルからのタップ、切断
- つないだ直後に入力すると、最初の映像が届く前に入力面を開いてしまい、その接続の間はタッチが全部捨てられた。いまは最初の映像を待ってから入力面を開く（`core.py` の connect と `_wait_stream_ready`）
- 長押しは、押している間も同じ位置を送り続けないとタップになった
- ロックボタンと Siri は試していない（ロックすると人が解除するまで操作できない）
- 0.2 で足したもの（同じ日）:
  - キーボード: 英数で「abc」、かなで「ka」→「か」（変換候補も出た）。パネルの本物のキー入力が `/api/keys` に届くこと、半角/全角で 1 回ずつ切り替わること
  - 音: 設定の「バックグラウンドサウンド」のサンプル（雨）が、解読 → パネル → AudioWorklet の出口まで届いた。割れなし、10ms の包みの境目に段差なし
  - FFmpeg 8 の aac は ELD の包みを解くと出す音にサンプルレートを入れず、全部「解読器のバグ（AVERROR_BUG）」で捨てられた。先に 48kHz・ステレオを指定して直した（`audio.py`）
  - iPhone が名乗る設定（F8 E6 40 00）はフレーム長が 512 になっているが、実際は 480。印を立てた F8 E6 50 00 を渡している
  - 自動で切るのオン・オフ（`settings.json`）、Codex・Gemini 名義の MCP 呼び出しがパネルの記録に名前つきで出ること

## 気をつけること

- **つないでいる間は iPhone が自動ロックしない**（配信が止まらないよう serve-web が電源の保持をかける）。操作がないまま 10 分たつと自動で切る。時間は `YUBISAKI_IDLE_MINUTES` で変えられる。パネルのタイマーを押すと戻る。パネルのスイッチ（か `iphone_auto_disconnect`）で自動で切らないようにもできるが、そのときは終わったら自分で切る
- 一度キーボード入力（AI の貼り付けも含む）をすると、iPhone は「ハードウェアキーボードがある」と見て画面のキーボードを出さなくなる。切ると戻る
- 英数かかなかは iPhone から読めないので、こちらで切り替えた結果を覚えて表示している。iPhone を直接触って切り替えると表示とずれる（パネルの「A 英数 / あ かな」を押せば合う）
- USB が一瞬切れるなどで思いがけず外れたときは、iPhone が戻ってきたら自動でつなぎ直す（6 回まで、間を 6・12・24…秒とあける）。「切る」や自動切断のあとはつなぎ直さない。何度も外れるときはケーブルか差し込み口を疑う（2026-11-28 の夕方に、iPhone ごと PC から見えなくなる切断が 5 回あった）
- パスコードの入力とロック解除は人がする。Claude にはさせない
- 文字をキーとして打つ（`method: keys`）と iPhone の日本語入力を通るので、ローマ字入力中は「yubisaki test」が「指先てst」になる。だから既定は貼り付け
- カメラやマイクを使うアプリが前面にあると配信が始まらない（iOS の決まり）
- Windows では pymobiledevice3 を Selector のイベントループで動かす必要がある（`__main__.py`）
- `pymobiledevice3` の内部（`ScreenStreamServer` の `_handle_touch` など）を直接呼んでいるので、版は `requirements.txt` で固定している。上げるときは動作を確かめる
- `http://127.0.0.1:7760/?demo` で、つないだあとの見た目を偽の状態で見られる
