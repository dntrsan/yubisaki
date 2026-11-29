"""ゆびさきの窓口（127.0.0.1:7760）。

  /             千代紙ポップの操作パネル（web/ フォルダ）
  /api/...      パネルと AI エージェント（MCP や curl）が使う API。使い方は AGENTS.md
  /sw/...       内部の ScreenStreamServer（serve-web）への中継。映像（/sw/codec, /sw/stream.bin）と音（/sw/audio.bin）

AI エージェントは X-Yubi-Source に自分の名前（claude、codex など英小文字）を付けて呼ぶ。付けない要求はパネル扱い。
依存を増やさないため、HTTP は asyncio で直接さばく（pymobiledevice3 の serve-web と同じやり方）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import socket
import urllib.parse
from typing import Any, Optional

from .core import ROOT, SHOT_WIDTH, STREAM_PORT, Yubisaki, YubiError, agent_label

log = logging.getLogger("yubisaki.web")

WEB_DIR = ROOT / "web"
# 高頻度で飛ぶ入力 API は 1 本の TCP 接続を使いまわす（毎フレームの接続張替えによるガタつきをなくす）
KEEPALIVE_PATHS = {"/api/touch", "/api/keys"}
KEEPALIVE_TIMEOUT = 60.0
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
REASONS = {200: "OK", 204: "No Content", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
           409: "Conflict", 500: "Internal Server Error", 503: "Service Unavailable"}


class Request:
    def __init__(self, method: str, target: str, headers: dict[str, str]) -> None:
        self.method = method
        self.target = target
        self.headers = headers
        path, _, query = target.partition("?")
        self.path = path
        self.query = {k: v[-1] for k, v in urllib.parse.parse_qs(query).items()}
        self.body = b""

    @property
    def source(self) -> str:
        """操作の出どころ。X-Yubi-Source がなければパネル、あればそのエージェント名。"""
        raw = self.headers.get("x-yubi-source", "").strip().lower()
        if not raw or raw == "panel":
            return "panel"
        return raw if re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,23}", raw) else "ai"

    def json(self) -> dict[str, Any]:
        if not self.body:
            return {}
        try:
            data = json.loads(self.body)
        except json.JSONDecodeError as e:
            raise YubiError(f"JSON が読めません: {e}") from e
        if not isinstance(data, dict):
            raise YubiError("JSON はオブジェクトで送ってください")
        return data


def _response(
    status: int, body: bytes, ctype: str, extra: Optional[dict[str, str]] = None, keep_alive: bool = False
) -> bytes:
    headers = {
        "Content-Type": ctype,
        "Content-Length": str(len(body)),
        "Cache-Control": "no-store",
        "X-Frame-Options": "DENY",
        "Connection": "keep-alive" if keep_alive else "close",
    }
    headers.update(extra or {})
    head = f"HTTP/1.1 {status} {REASONS.get(status, 'OK')}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    return head.encode("latin-1") + b"\r\n" + body


def _json_response(status: int, data: Any, keep_alive: bool = False) -> bytes:
    return _response(
        status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", keep_alive=keep_alive
    )


class Front:
    def __init__(self, core: Yubisaki, host: str, port: int) -> None:
        self.core = core
        self.host = host
        self.port = port
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        # Python 3.10 の start_server は接続ごとのタスクを強く持たないので、処理中の応答が
        # ガベージコレクションで消えることがあった（「Task was destroyed but it is pending」）。ここで持つ。
        self._tasks: set[asyncio.Task] = set()

    async def serve(self) -> None:
        server = await asyncio.start_server(self._handle, self.host, self.port)
        log.info("panel: http://%s:%d/", self.host, self.port)
        async with server:
            await server.serve_forever()

    # ------------------------------------------------------------------ 受け口
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        # 60〜120Hz の小さなタッチ応答で Nagle 遅延が入らないようにする
        sock = writer.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            first = True
            while True:
                if first:
                    req = await self._read_request(reader)
                    first = False
                else:
                    try:
                        req = await asyncio.wait_for(self._read_request(reader), KEEPALIVE_TIMEOUT)
                    except asyncio.TimeoutError:
                        return
                if req is None:
                    return
                if not self._allowed(req):
                    writer.write(_response(403, b"forbidden", "text/plain"))
                    return
                if req.path.startswith("/sw/"):
                    await self._proxy(req, reader, writer)
                    return
                if req.path == "/api/events":
                    await self._events(writer)
                    return
                try:
                    req.body = await self._read_body(reader, req.headers)
                except YubiError as e:
                    writer.write(_json_response(400, {"error": str(e)}))
                    return
                want_keep = (
                    req.method == "POST"
                    and req.path in KEEPALIVE_PATHS
                    and req.headers.get("connection", "").lower() != "close"
                )
                if req.path.startswith("/api/"):
                    resp = await self._api(req, keep_alive=want_keep)
                else:
                    resp = self._static(req.path)
                writer.write(resp)
                await writer.drain()
                if not (want_keep and b"\r\nConnection: keep-alive\r\n" in resp):
                    return
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception:
            log.exception("request failed")
            with contextlib.suppress(Exception):
                writer.write(_json_response(500, {"error": "内部エラー（yubisaki.log を見てください）"}))
        finally:
            with contextlib.suppress(Exception):
                await writer.drain()
            writer.close()

    @staticmethod
    async def _read_request(reader: asyncio.StreamReader) -> Optional[Request]:
        line = await reader.readline()
        if not line:
            return None
        parts = line.decode("latin-1").split()
        if len(parts) < 2:
            return None
        headers: dict[str, str] = {}
        while True:
            h = await reader.readline()
            if h in (b"\r\n", b"\n", b""):
                break
            name, _, value = h.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        return Request(parts[0].upper(), parts[1], headers)

    @staticmethod
    async def _read_body(reader: asyncio.StreamReader, headers: dict[str, str], limit: int = 1 << 20) -> bytes:
        try:
            length = int(headers.get("content-length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        if length > limit:
            raise YubiError("本文が大きすぎます")
        return await reader.readexactly(length)

    def _allowed(self, req: Request) -> bool:
        # 別のサイトのページから iPhone を動かされないように、Host と Origin を確かめる（DNS rebinding・CSRF 対策）
        if req.headers.get("host", "").lower() not in self.allowed_hosts:
            return False
        origin = req.headers.get("origin")
        if origin and origin != "null":
            return urllib.parse.urlsplit(origin).netloc.lower() in self.allowed_hosts
        return True

    # ------------------------------------------------------------------ 静的ファイル
    def _static(self, path: str) -> bytes:
        if path in ("/", "/index.html"):
            path = "/index.html"
        rel = path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if WEB_DIR.resolve() not in target.parents or not target.is_file():
            return _response(404, b"not found", "text/plain")
        ctype = STATIC_TYPES.get(target.suffix.lower(), "application/octet-stream")
        return _response(200, target.read_bytes(), ctype)

    # ------------------------------------------------------------------ 変化の通知（SSE）
    async def _events(self, writer: asyncio.StreamWriter) -> None:
        q = self.core.subscribe()
        try:
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\n"
                b"Cache-Control: no-store\r\nConnection: close\r\n\r\n"
            )
            writer.write(self._sse("state", self.core.state()))
            writer.write(self._sse("history", list(self.core.history)[-40:]))
            await writer.drain()
            while True:
                try:
                    kind, payload = await asyncio.wait_for(q.get(), 15)
                    writer.write(self._sse(kind, payload))
                except asyncio.TimeoutError:
                    writer.write(b": ping\n\n")
                await writer.drain()
        finally:
            self.core.unsubscribe(q)

    @staticmethod
    def _sse(kind: str, payload: Any) -> bytes:
        return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

    # ------------------------------------------------------------------ serve-web への中継
    async def _proxy(self, req: Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.core.phase != "live":
            writer.write(_response(503, b"not connected", "text/plain"))
            return
        try:
            up_r, up_w = await asyncio.open_connection("127.0.0.1", STREAM_PORT)
        except OSError:
            writer.write(_response(503, b"stream server unreachable", "text/plain"))
            return
        target = req.target[len("/sw"):] or "/"
        lines = [f"{req.method} {target} HTTP/1.1", f"Host: 127.0.0.1:{STREAM_PORT}", "Connection: close"]
        for k, v in req.headers.items():
            if k in ("host", "origin", "referer", "connection", "keep-alive"):
                continue
            lines.append(f"{k}: {v}")
        up_w.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        body = await self._read_body(reader, req.headers)
        if body:
            up_w.write(body)
        await up_w.drain()
        try:
            while True:
                chunk = await up_r.read(65536)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        finally:
            up_w.close()

    # ------------------------------------------------------------------ API
    async def _api(self, req: Request, keep_alive: bool = False) -> bytes:
        core = self.core
        name = req.path[len("/api/"):]
        try:
            if req.method == "GET":
                if name == "state":
                    return _json_response(200, core.state())
                if name == "history":
                    return _json_response(200, list(core.history))
                if name == "screenshot":
                    width = int(req.query.get("width", SHOT_WIDTH))
                    jpeg, w, h = await core.screenshot(width, req.source)
                    return _response(200, jpeg, "image/jpeg", {"X-Shot-Width": str(w), "X-Shot-Height": str(h)})
                if name == "apps":
                    return _json_response(200, await core.list_apps())
                if name == "elements":
                    return _json_response(200, await core.elements(source=req.source))
                return _json_response(404, {"error": f"知らない API です: {name}"})

            if req.method != "POST":
                return _json_response(400, {"error": "GET か POST で呼んでください"})
            data = req.json()
            space = str(data.get("space", "shot"))
            src = req.source
            if name == "connect":
                await core.connect()
                return _json_response(200, core.state())
            if name == "disconnect":
                await core.disconnect("パネルから切りました" if src == "panel" else f"{agent_label(src)} が切りました")
                return _json_response(200, core.state())
            if name == "client_log":
                # パネルが映像を出せなかったときなどの知らせ。どのブラウザで起きたかわかるよう、版も残す
                ua = req.headers.get("user-agent", "")
                browser = re.findall(r"(Edg|Chrome|Firefox|Claude)/(\d+)", ua)
                log.warning("panel[%s]: %s", " ".join("/".join(b) for b in browser) or ua[:60], str(data.get("message", ""))[:600])
                return _json_response(200, {"ok": True})
            if name == "heartbeat":
                if data.get("visible"):
                    core.touch_activity()
                return _json_response(200, {"idle_left": core.state()["idle_left"]})
            if name == "settings":
                if "auto_disconnect" not in data:
                    return _json_response(400, {"error": "auto_disconnect（true / false）を送ってください"})
                return _json_response(200, core.set_auto_disconnect(bool(data["auto_disconnect"]), src))
            if name == "touch":
                await core.panel_touch(str(data.get("type")), float(data["nx"]), float(data["ny"]))
                return _json_response(200, {"ok": True}, keep_alive=keep_alive)
            if name == "keys":
                await core.panel_keys([int(u) for u in data.get("usages", [])])
                return _json_response(200, {"ok": True}, keep_alive=keep_alive)
            if name == "input_mode":
                return _json_response(200, await core.set_input_mode(str(data.get("mode", "toggle")), src))
            if name == "tap":
                return _json_response(200, await core.tap(float(data["x"]), float(data["y"]), space, src))
            if name == "long_press":
                return _json_response(200, await core.long_press(
                    float(data["x"]), float(data["y"]), float(data.get("seconds", 0.8)), space, src))
            if name == "drag":
                return _json_response(200, await core.drag(
                    float(data["x1"]), float(data["y1"]), float(data["x2"]), float(data["y2"]),
                    float(data.get("seconds", 0.35)), space, src))
            if name == "type":
                return _json_response(200, await core.type_text(str(data.get("text", "")), src, str(data.get("method", "paste"))))
            if name == "key":
                return _json_response(200, await core.key(str(data.get("name")), int(data.get("count", 1)), src))
            if name == "button":
                return _json_response(200, await core.button(str(data.get("name")), src))
            if name == "launch":
                return _json_response(200, await core.launch(str(data.get("bundle_id")), src))
            if name.startswith("setup/"):
                return _json_response(200, {"result": await core.setup(name[len("setup/"):])})
            return _json_response(404, {"error": f"知らない API です: {name}"})
        except YubiError as e:
            return _json_response(409, {"error": str(e), "state": core.state()})
        except (KeyError, TypeError, ValueError) as e:
            return _json_response(400, {"error": f"引数が足りないか、形が違います: {e!r}"})
        except asyncio.TimeoutError:
            return _json_response(409, {"error": "iPhone からの返事が時間内に来ませんでした"})
        except Exception as e:
            log.exception("api %s failed", name)
            return _json_response(409, {"error": f"{type(e).__name__}: {e}"})


async def wait_port_free(host: str, port: int) -> bool:
    """もう別のゆびさきが動いていれば False。"""
    try:
        _r, w = await asyncio.open_connection(host, port)
    except OSError:
        return True
    w.close()
    return False

