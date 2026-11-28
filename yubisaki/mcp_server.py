"""AI エージェント（Claude Code・Codex・opencode など）から iPhone を操作するための MCP サーバー（stdio）。

中身は常駐プログラム（python -m yubisaki、127.0.0.1:7760）の API を呼ぶだけ。
常駐が動いていなければ WMI（Win32_Process.Create）で起こす。WMI が作ったプロセスは呼び出し元の
ジョブに入らないので、エージェントを閉じても常駐は消えない（explorer.exe 経由はこの環境では止まった）。

どのエージェントの操作かは、環境変数 YUBISAKI_AGENT か、MCP の接続で相手が名乗った名前（clientInfo）で決め、
X-Yubi-Source で常駐に伝える。パネルの記録と色分けに出る。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

# core を読み込むと pymobiledevice3 ごと読み込んで起動が遅くなるので、場所だけここで求める
ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:7760"
SETTLE = 0.7  # 操作のあと、画面が落ち着くのを待つ秒数
AGENT_ENV = os.environ.get("YUBISAKI_AGENT", "").strip().lower()
KNOWN_AGENTS = ("claude", "codex", "opencode", "gemini", "cursor")

mcp = MCPServer(
    "yubisaki",
    instructions=(
        "ユーザー本人の実機 iPhone を、USB 越しに見て操作する道具です。"
        "まず iphone_screenshot で画面を見て、座標はそのスクショの画素（左上が 0,0）で指定します。"
        "操作する道具は、既定で操作後のスクショを返します。"
        "パスコードや Apple ID のパスワードは入力しないでください（ロック解除はユーザーに頼む）。"
        "送信・購入・削除・投稿など取り消せない操作は、押す前にユーザーに確かめてください。"
        "ほかの AI エージェントやユーザーが同じ iPhone を同時に触っていることがあるので、操作の前には画面を撮り直してください。"
    ),
)


def _agent(ctx: Optional[Context]) -> str:
    """この操作をしているエージェントの名前（英小文字）。"""
    if AGENT_ENV:
        return AGENT_ENV
    name = ""
    with contextlib.suppress(Exception):
        params = ctx.session.client_params  # type: ignore[union-attr]
        info = getattr(params, "client_info", None) or getattr(params, "clientInfo", None)
        name = str(getattr(info, "name", "") or "").lower()
    for key in KNOWN_AGENTS:
        if key in name:
            return key
    return re.sub(r"[^a-z0-9_.-]+", "-", name).strip("-.")[:24] or "ai"


def _start_daemon() -> None:
    exe = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    script = (
        "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
        f"@{{CommandLine='\"{exe}\" -m yubisaki'; CurrentDirectory='{ROOT}'}} | Out-Null"
    )
    # 日本語のパスを確実に渡すため、UTF-16LE の Base64 で渡す
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _http(
    method: str, path: str, body: Optional[dict[str, Any]], timeout: float, source: str
) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-Yubi-Source": source}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


async def _request(
    ctx: Optional[Context], method: str, path: str, body: Optional[dict[str, Any]] = None
) -> tuple[int, dict[str, str], bytes]:
    """常駐に HTTP で頼む。動いていなければ起こしてから頼む。"""
    source = _agent(ctx)
    try:
        return await asyncio.to_thread(_http, method, path, body, 120, source)
    except urllib.error.URLError as e:
        if not isinstance(e.reason, ConnectionRefusedError):
            raise
    _start_daemon()
    deadline = time.time() + 40  # pymobiledevice3 の読み込みに 6〜8 秒かかる
    while time.time() < deadline:
        await asyncio.sleep(0.8)
        try:
            await asyncio.to_thread(_http, "GET", "/api/state", None, 3, source)
            break
        except urllib.error.URLError:
            continue
    else:
        raise ToolError("ゆびさきの常駐（127.0.0.1:7760）を起動できませんでした。start.cmd を手で実行してください")
    return await asyncio.to_thread(_http, method, path, body, 120, source)


async def _call(ctx: Optional[Context], method: str, path: str, body: Optional[dict[str, Any]] = None) -> Any:
    status, headers, raw = await _request(ctx, method, path, body)
    data: Any = json.loads(raw) if headers.get("content-type", "").startswith("application/json") else raw
    if status >= 400:
        raise ToolError(data.get("error") if isinstance(data, dict) else raw.decode("utf-8", "replace"))
    return data


async def _shot(ctx: Optional[Context], width: int = 600) -> tuple[Image, str]:
    status, headers, raw = await _request(ctx, "GET", "/api/screenshot?" + urllib.parse.urlencode({"width": width}))
    if status >= 400:
        raise ToolError(json.loads(raw).get("error", "スクショを撮れませんでした"))
    w, h = headers.get("x-shot-width"), headers.get("x-shot-height")
    return Image(data=raw, format="jpeg"), f"スクショ {w}×{h}（座標はこの画素で指定）"


async def _after(ctx: Optional[Context], result: dict[str, Any], screenshot_after: bool) -> list[Any]:
    text = result.get("text", "できました")
    if not screenshot_after:
        return [text]
    await asyncio.sleep(SETTLE)
    img, caption = await _shot(ctx)
    return [f"{text}。{caption}", img]


def _status_text(s: dict[str, Any]) -> str:
    d = s.get("device") or {}
    dev = f"{d.get('name')}（{d.get('model')} / iOS {d.get('ios')} / {d.get('via')}）" if d else "なし"
    lines = [f"状態: {s['phase']} — {s['message']}", f"端末: {dev}"]
    if not s.get("auto_disconnect", True):
        lines.append("自動で切る: オフ（終わったら iphone_disconnect で切るか、ユーザーに任せる）")
    elif s.get("idle_left") is not None:
        lines.append(f"自動で切るまで: {s['idle_left']} 秒（操作するたびに戻る）")
    mode = {"ja": "かな（日本語）", "en": "英数"}.get(s.get("input_mode") or "", "不明（まだ切り替えていない）")
    lines.append(f"キーボードの入力: {mode}")
    if s.get("busy"):
        lines.append(f"操作中: {s.get('busy_label') or 'AI'} が{s['busy']}")
    if s.get("shot_size"):
        lines.append(f"直近のスクショの大きさ: {s['shot_size'][0]}×{s['shot_size'][1]}")
    return "\n".join(lines)


@mcp.tool(structured_output=False)
async def iphone_status(ctx: Context) -> str:
    """iPhone とのつながり具合を見る（つながっているか、端末名、iOS、自動で切るまでの秒数、入力が英数かかなか）。"""
    return _status_text(await _call(ctx, "GET", "/api/state"))


@mcp.tool(structured_output=False)
async def iphone_connect(ctx: Context) -> str:
    """iPhone につないで画面の配信を始める。ほかの道具は必要なら自動でつなぐので、普通は呼ばなくてよい。"""
    return _status_text(await _call(ctx, "POST", "/api/connect", {}))


@mcp.tool(structured_output=False)
async def iphone_disconnect(ctx: Context) -> str:
    """iPhone との接続を切る。ユーザーに頼まれたときに使う（作業のたびに切らなくてよい。
    放っておいても、自動で切る設定なら操作がないまま 10 分で切れる）。"""
    return _status_text(await _call(ctx, "POST", "/api/disconnect", {}))


@mcp.tool(structured_output=False)
async def iphone_auto_disconnect(on: bool, ctx: Context) -> str:
    """操作がないまま 10 分たったら自動で切るかどうかを変える（on=true で自動で切る、false で切らない）。
    つないでいる間は iPhone が自動ロックしないので、オフにするのはユーザーに頼まれたときだけ。設定は残る。"""
    return _status_text(await _call(ctx, "POST", "/api/settings", {"auto_disconnect": on}))


@mcp.tool(structured_output=False)
async def iphone_screenshot(ctx: Context, width: int = 600) -> list[Any]:
    """iPhone の今の画面を撮る。返る画像の画素が、tap などで使う座標になる（左上が 0,0）。width は 200〜1400。"""
    img, caption = await _shot(ctx, width)
    return [caption, img]


@mcp.tool(structured_output=False)
async def iphone_tap(x: float, y: float, ctx: Context, screenshot_after: bool = True) -> list[Any]:
    """直近のスクショの画素座標 (x, y) をタップする。"""
    return await _after(ctx, await _call(ctx, "POST", "/api/tap", {"x": x, "y": y}), screenshot_after)


@mcp.tool(structured_output=False)
async def iphone_long_press(
    x: float, y: float, ctx: Context, seconds: float = 0.8, screenshot_after: bool = True
) -> list[Any]:
    """(x, y) を長押しする（メニューを出す、アイコンを動かす準備など）。seconds は 0.2〜5。"""
    body = {"x": x, "y": y, "seconds": seconds}
    return await _after(ctx, await _call(ctx, "POST", "/api/long_press", body), screenshot_after)


@mcp.tool(structured_output=False)
async def iphone_swipe(
    x1: float, y1: float, x2: float, y2: float, ctx: Context, seconds: float = 0.35, screenshot_after: bool = True
) -> list[Any]:
    """指を (x1, y1) から (x2, y2) まで動かす。スクロールは指の向きに注意（下へ読み進めるなら下から上へ）。
    画面下端から上へ速く動かすとホームに戻る。seconds を長くするとゆっくり（ドラッグ）になる。"""
    body = {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "seconds": seconds}
    return await _after(ctx, await _call(ctx, "POST", "/api/drag", body), screenshot_after)


@mcp.tool(structured_output=False)
async def iphone_type(text: str, ctx: Context, method: str = "paste", screenshot_after: bool = True) -> list[Any]:
    """入力欄に文字を入れる（先に欄をタップしてカーソルを出しておく）。
    既定の paste は iPhone のクリップボード経由で貼り付け、終わったら元のクリップボードに戻す。日本語もそのまま入る。
    method="keys" はキーボードとして英数字を打つ。iPhone の入力が「かな」だとローマ字変換されるので、
    keys を使うなら先に iphone_input_mode("en") にする。改行で送信・確定したいときは、このあと iphone_key("enter")。"""
    body = {"text": text, "method": method}
    return await _after(ctx, await _call(ctx, "POST", "/api/type", body), screenshot_after)


@mcp.tool(structured_output=False)
async def iphone_key(name: str, ctx: Context, count: int = 1, screenshot_after: bool = True) -> list[Any]:
    """キーを押す。name は enter / backspace / tab / escape / left / right / up / down。"""
    body = {"name": name, "count": count}
    return await _after(ctx, await _call(ctx, "POST", "/api/key", body), screenshot_after)


@mcp.tool(structured_output=False)
async def iphone_input_mode(mode: str, ctx: Context, screenshot_after: bool = False) -> list[Any]:
    """iPhone のキーボード入力を切り替える。mode は ja（かな・日本語）/ en（英数）/ toggle。
    JIS キーボードの「かな」「英数」キーを押したのと同じ。どちらになっているかは iphone_status で見られる。"""
    return await _after(ctx, await _call(ctx, "POST", "/api/input_mode", {"mode": mode}), screenshot_after)


@mcp.tool(structured_output=False)
async def iphone_button(name: str, ctx: Context, screenshot_after: bool = True) -> list[Any]:
    """本体のボタンを押す。name は home / lock / volume-up / volume-down / mute / siri。
    lock を押すと画面が消える（つなぎ直しても、ロック解除はユーザーにしかできない）。"""
    return await _after(ctx, await _call(ctx, "POST", "/api/button", {"name": name}), screenshot_after)


@mcp.tool(structured_output=False)
async def iphone_open_app(bundle_id: str, ctx: Context, screenshot_after: bool = True) -> list[Any]:
    """バンドル ID でアプリを開く（例: com.apple.Preferences は設定、com.apple.mobilesafari は Safari）。
    わからなければ iphone_list_apps で探す。"""
    return await _after(ctx, await _call(ctx, "POST", "/api/launch", {"bundle_id": bundle_id}), screenshot_after)


@mcp.tool(structured_output=False)
async def iphone_list_apps(ctx: Context, query: str = "") -> str:
    """入っているアプリの名前とバンドル ID の一覧。query で名前かバンドル ID を絞り込む。"""
    apps = await _call(ctx, "GET", "/api/apps")
    q = query.strip().lower()
    if q:
        apps = [a for a in apps if q in (a["name"] or "").lower() or q in a["bundle_id"].lower()]
    if not apps:
        return "見つかりませんでした"
    return "\n".join(f"{a['name']}\t{a['bundle_id']}" for a in apps[:300])


@mcp.tool(structured_output=False)
async def iphone_read_elements(ctx: Context) -> str:
    """前面のアプリの読み上げ項目（ボタン名・見出し・文字）を VoiceOver の順に読む。小さな文字の確認や、
    画像だけでは読みにくいときに使う。座標は返らない。数十秒かかることがある。"""
    items = await _call(ctx, "GET", "/api/elements")
    if not items:
        return "読めませんでした（ロック中か、読み上げ項目がない画面）"
    lines = []
    for i in items:
        caption, spoken = i.get("caption") or "", i.get("spoken") or ""
        # iOS 27 では caption と読み上げ文が同じことが多い。違うときだけ添える
        lines.append(f"- {caption}" + (f"（{spoken}）" if spoken and spoken != caption else ""))
    return "\n".join(lines)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
