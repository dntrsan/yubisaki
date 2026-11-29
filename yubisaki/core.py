"""ゆびさきの中心部分。iPhone とのつながりを持ち、画面の取得と入力をまとめる。

つながる仕組み（どれも pymobiledevice3 のもの）:
  - トンネル: UserspaceRsdTunnel（管理者権限なしの iOS 17.4+ 用トンネル。1 プロセスに 1 本）
  - 画面の映像と入力: ScreenStreamServer（serve-web の中身）を内部ポートで動かす
  - AI エージェント向けの静止画: ScreenCaptureService
  - 音: serve-web の /audio.bin（AAC-ELD の解読を audio.py で FFmpeg に差し替えている）
つないでいる間は ScreenStreamServer が iPhone の自動ロックを止めるので、
操作がないまま IDLE_LIMIT たったら自分で切る（settings.json の auto_disconnect でオフにできる）。

操作の出どころ（source）は "panel"（ブラウザのパネル）か、AI エージェントの名前（"claude"、"codex" など）。
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import io
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent

# pymobiledevice3 は ~/.pymobiledevice3（Windows では USERPROFILE の下）に開発者ディスクなどを置く。
# Claude から起動したプロセスは本物のホームに書けないことがあるので、読み込む前にプロジェクト内へ寄せる。
# 子プロセス（mounter auto-mount など）も環境変数を引き継ぐので同じ場所を使う。
PMD3_HOME = ROOT / ".pmd3-home"
PMD3_HOME.mkdir(exist_ok=True)
os.environ["USERPROFILE"] = str(PMD3_HOME)

from PIL import Image  # noqa: E402
from pymobiledevice3.exceptions import InvalidServiceError  # noqa: E402
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.remote.core_device.app_service import AppServiceService
from pymobiledevice3.remote.core_device.display_service import is_media_in_use_error
from pymobiledevice3.remote.core_device.hid_service import (
    ASCII_TO_HID,
    KEY_BACKSPACE,
    KEY_DOWN,
    KEY_ENTER,
    KEY_ESC,
    KEY_LEFT,
    KEY_LEFT_GUI,
    KEY_LEFT_SHIFT,
    KEY_RIGHT,
    KEY_TAB,
    KEY_UP,
)
from pymobiledevice3.remote.core_device.pasteboard_service import (
    PasteboardService,
    data_item,
    snapshot_image,
    snapshot_text,
)
from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer
from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel
from pymobiledevice3.services.accessibilityaudit import AccessibilityAudit
from pymobiledevice3.usbmux import list_devices

from . import audio  # noqa: E402

log = logging.getLogger("yubisaki")

PMD3 = ROOT / ".venv" / "Scripts" / "pymobiledevice3.exe"
SETTINGS_FILE = ROOT / "settings.json"
STREAM_PORT = int(os.environ.get("YUBISAKI_STREAM_PORT", "7762"))
IDLE_LIMIT = float(os.environ.get("YUBISAKI_IDLE_MINUTES", "10")) * 60
SHOT_WIDTH = 600
HID_MAX = 65535
AUDIO_OK = audio.install()

# 入力の切り替え。Apple の JIS キーボードの「かな」「英数」キーと同じ HID の番号（LANG1 / LANG2）
KEY_LANG_KANA = 0x90
KEY_LANG_EISU = 0x91
INPUT_MODES = {"ja": (KEY_LANG_KANA, "かな"), "en": (KEY_LANG_EISU, "英数")}
# パネルのキーが押されたまま知らせが途絶えたら（タブを閉じたなど）、iPhone 側で連打にならないよう離す
HELD_KEY_GUARD = 20.0

AGENT_LABELS = {
    "claude": "Claude", "codex": "Codex", "opencode": "opencode", "gemini": "Gemini", "cursor": "Cursor", "system": "自動",
}
# 思いがけず外れたとき（USB が一瞬切れたなど）に、つなぎ直しを試す回数と待ち時間
RECONNECT_TRIES = 6


def agent_label(source: str) -> str:
    """操作の出どころを、人に見せる名前にする。"""
    if source == "panel":
        return "パネル"
    return AGENT_LABELS.get(source, source)


def _load_settings() -> dict[str, Any]:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        log.warning("settings.json を読めませんでした。既定の設定で動きます", exc_info=True)
        return {}

KEYS = {
    "enter": KEY_ENTER,
    "backspace": KEY_BACKSPACE,
    "tab": KEY_TAB,
    "escape": KEY_ESC,
    "left": KEY_LEFT,
    "right": KEY_RIGHT,
    "up": KEY_UP,
    "down": KEY_DOWN,
}
BUTTONS = ("home", "lock", "volume-up", "volume-down", "mute", "siri")
BUTTON_LABELS = {
    "home": "ホーム",
    "lock": "ロック",
    "volume-up": "音量＋",
    "volume-down": "音量−",
    "mute": "消音",
    "siri": "Siri",
}
KEY_V = ASCII_TO_HID["v"][0]


class YubiError(Exception):
    """パネルや Claude にそのまま見せてよい失敗。"""


def _clamp01(v: float) -> float:
    return min(max(float(v), 0.0), 1.0)


def _hid(n: float) -> int:
    return round(_clamp01(n) * HID_MAX)


class Yubisaki:
    def __init__(self) -> None:
        self.phase = "idle"
        self.message = "USB でつないで、ロックを解除してください"
        self.device: Optional[dict[str, Any]] = None
        self.devmode: Optional[bool] = None
        self.ddi: Optional[bool] = None
        self.tunnel: Optional[UserspaceRsdTunnel] = None
        self.rsd: Any = None
        self.server: Optional[ScreenStreamServer] = None
        self.serve_task: Optional[asyncio.Task] = None
        self.live_since: Optional[float] = None
        self.last_activity = time.time()
        self.busy: Optional[str] = None
        self.busy_by: Optional[str] = None
        self.setup_running: Optional[str] = None
        self.shot_size: Optional[tuple[int, int]] = None
        # スクショの大きさはエージェントごとに持つ（別のエージェントが別の幅で撮っても座標がずれないように）
        self._shot_sizes: dict[str, tuple[int, int]] = {}
        self.settings = _load_settings()
        self.auto_disconnect = bool(self.settings.get("auto_disconnect", True))
        # iPhone の入力が「かな」か「英数」か。iPhone から読めないので、こちらで切り替えた結果を覚えておく
        self.input_mode: Optional[str] = None
        self.history: collections.deque[dict[str, Any]] = collections.deque(maxlen=200)
        self._seq = 0
        self._subscribers: set[asyncio.Queue] = set()
        self._session_lock = asyncio.Lock()
        self._input_lock = asyncio.Lock()
        self._panel_touch_start: Optional[tuple[float, float, float]] = None
        self._panel_touch_moved = 0.0
        self._panel_keys: list[int] = []
        self._panel_keys_at = 0.0
        self._stopping = False
        # つないでおきたいか。つないだら True、「切る」や自動切断で False。思いがけず外れたときは True のままなので、
        # iPhone が戻ってきたら自動でつなぎ直す
        self._keep_live = False
        self._reconnect_failures = 0
        self._next_reconnect_at = 0.0

    # ------------------------------------------------------------------ 状態と通知
    def state(self) -> dict[str, Any]:
        idle_left = None
        if self.phase == "live" and self.auto_disconnect:
            idle_left = max(0, int(IDLE_LIMIT - (time.time() - self.last_activity)))
        return {
            "phase": self.phase,
            "message": self.message,
            "device": self.device,
            "devmode": self.devmode,
            "ddi": self.ddi,
            "live_since": self.live_since,
            "auto_disconnect": self.auto_disconnect,
            "idle_left": idle_left,
            "idle_limit": int(IDLE_LIMIT),
            "busy": self.busy,
            "busy_by": self.busy_by,
            "busy_label": agent_label(self.busy_by) if self.busy_by else None,
            "input_mode": self.input_mode,
            "audio": AUDIO_OK,
            "setup_running": self.setup_running,
            "shot_size": list(self.shot_size) if self.shot_size else None,
        }

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def _emit(self, kind: str, payload: Any) -> None:
        for q in list(self._subscribers):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait((kind, payload))

    def _emit_state(self) -> None:
        self._emit("state", self.state())

    def _set_phase(self, phase: str, message: str) -> None:
        self.phase = phase
        self.message = message
        log.info("phase=%s %s", phase, message)
        self._emit_state()

    def touch_activity(self) -> None:
        self.last_activity = time.time()

    def record(self, source: str, action: str, text: str, **points: float) -> dict[str, Any]:
        self._seq += 1
        entry = {
            "id": self._seq, "t": time.time(), "source": source, "label": agent_label(source), "action": action, "text": text,
        }
        entry.update({k: round(v, 4) for k, v in points.items()})
        self.history.append(entry)
        self.touch_activity()
        log.info("[%s] %s %s", source, action, text)
        self._emit("log", entry)
        return entry

    # ------------------------------------------------------------------ 常駐の見張り
    async def run(self) -> None:
        await asyncio.gather(self._watch_devices(), self._watch_idle())

    async def _watch_devices(self) -> None:
        known_serial: Optional[str] = None
        while True:
            try:
                devices = await list_devices()
            except Exception as e:  # Apple Mobile Device Service が止まっているなど
                log.debug("usbmux list failed", exc_info=True)
                if self.phase in ("idle", "error") and self.device is not None:
                    self.device = None
                    self._set_phase("idle", f"usbmux に届きません（{type(e).__name__}）。Apple Mobile Device Service を確かめてください")
                await asyncio.sleep(3)
                continue
            usb = [d for d in devices if d.is_usb]
            chosen = (usb or devices or [None])[0]
            if self.phase in ("live", "connecting"):
                await asyncio.sleep(2)
                continue
            if chosen is None:
                if self.device is not None or known_serial is not None:
                    known_serial = None
                    self.device = None
                    self.devmode = None
                    self.ddi = None
                    if self._keep_live:
                        self._set_phase("idle", "iPhone が PC から見えなくなりました（USB が外れた？）。戻ってきたら自動でつなぎ直します")
                    else:
                        self._set_phase("idle", "USB でつないで、ロックを解除してください")
            elif chosen.serial != known_serial or (self.device or {}).get("via") != self._via(chosen):
                known_serial = chosen.serial
                await self._read_device(chosen)
            if chosen is not None:
                await self._maybe_reconnect()
            await asyncio.sleep(2)

    async def _maybe_reconnect(self) -> None:
        """思いがけず外れたあと、iPhone がまた見えていればつなぎ直す（失敗したら間をあけて数回まで）。"""
        if not self._keep_live or self.phase not in ("idle", "error") or self.setup_running:
            return
        if not (self.device or {}).get("trusted") or time.time() < self._next_reconnect_at:
            return
        log.info("auto reconnect (attempt %d)", self._reconnect_failures + 1)
        if await self.connect():
            self._reconnect_failures = 0
            self.record("system", "setup", "外れたので、自動でつなぎ直しました")
            return
        self._reconnect_failures += 1
        if self._reconnect_failures >= RECONNECT_TRIES:
            self._keep_live = False
            self._reconnect_failures = 0
            self._set_phase(self.phase, f"自動でつなぎ直せませんでした（{self.message}）。「つなぐ」を押してください")
            return
        self._next_reconnect_at = time.time() + min(60.0, 3.0 * 2 ** self._reconnect_failures)

    @staticmethod
    def _via(mux: Any) -> str:
        return "USB" if mux.is_usb else "Wi-Fi"

    async def _read_device(self, mux: Any) -> None:
        info: dict[str, Any] = {"udid": mux.serial, "via": self._via(mux)}
        try:
            lockdown = await asyncio.wait_for(create_using_usbmux(serial=mux.serial, autopair=False), 15)
        except Exception as e:
            log.info("lockdown failed: %r", e)
            info.update(name="iPhone", ios=None, model=None, trusted=False)
            self.device = info
            self._set_phase("idle", "iPhone で「このコンピュータを信頼」を押してください（ロックを解除した状態で）")
            return
        try:
            values = lockdown.all_values
            info.update(
                name=values.get("DeviceName") or "iPhone",
                ios=values.get("ProductVersion"),
                model=lockdown.display_name or values.get("ProductType"),
                trusted=True,
            )
            with contextlib.suppress(Exception):
                self.devmode = bool(await lockdown.get_developer_mode_status())
        finally:
            with contextlib.suppress(Exception):
                await lockdown.close()
        self.device = info
        if self.devmode is False:
            self._set_phase("need_devmode", "開発者モードがオフです。設定アプリでオンにしてください")
        else:
            self._set_phase("idle", f"{info['name']}（iOS {info['ios']}）が見えています。「つなぐ」で画面を映します")

    async def _watch_idle(self) -> None:
        while True:
            await asyncio.sleep(5)
            if self.phase != "live":
                continue
            if self._panel_keys and time.time() - self._panel_keys_at > HELD_KEY_GUARD:
                log.info("panel keys held without updates; releasing %s", self._panel_keys)
                await self.panel_keys([])
            if self.auto_disconnect and self.busy is None and time.time() - self.last_activity > IDLE_LIMIT:
                minutes = int(IDLE_LIMIT // 60)
                await self.disconnect(f"{minutes} 分操作がなかったので切りました（自動ロックを戻すため）")
            else:
                self._emit_state()

    def set_auto_disconnect(self, on: bool, source: str) -> dict[str, Any]:
        """操作がないときに自動で切るかどうか。settings.json に残すので、常駐を起こし直しても続く。"""
        self.auto_disconnect = bool(on)
        self.settings["auto_disconnect"] = self.auto_disconnect
        try:
            SETTINGS_FILE.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError:
            log.warning("settings.json に書けませんでした（この起動の間だけ有効）", exc_info=True)
        self.touch_activity()
        minutes = int(IDLE_LIMIT // 60)
        text = f"自動で切る: オン（{minutes} 分）" if self.auto_disconnect else "自動で切る: オフ"
        self.record(source, "setting", text)
        self._emit_state()
        return self.state()

    # ------------------------------------------------------------------ つなぐ・切る
    async def connect(self) -> bool:
        async with self._session_lock:
            if self.phase == "live":
                return True
            if self.device is None:
                raise YubiError("iPhone が見つかりません。USB でつないで、ロックを解除してください")
            udid = self.device["udid"]
            self._set_phase("connecting", "トンネルを張っています…")
            try:
                lockdown = await asyncio.wait_for(create_using_usbmux(serial=udid, autopair=True), 30)
                try:
                    self.devmode = bool(await lockdown.get_developer_mode_status())
                finally:
                    with contextlib.suppress(Exception):
                        await lockdown.close()
            except Exception as e:
                self._set_phase("error", f"iPhone と話せませんでした: {e}")
                return False
            if not self.devmode:
                self._set_phase("need_devmode", "開発者モードがオフです。設定アプリでオンにしてください")
                return False

            tunnel = UserspaceRsdTunnel(serial=udid)
            try:
                rsd = await asyncio.wait_for(tunnel.aopen(), 45)
            except Exception as e:
                log.exception("tunnel failed")
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(tunnel.aclose(), 5)
                self._set_phase("error", f"トンネルを張れませんでした: {e}")
                return False

            self._set_phase("connecting", "画面の配信を始めています…")
            server = ScreenStreamServer(rsd, bind="127.0.0.1", http_port=STREAM_PORT, audio_default_on=False)
            serve_task = asyncio.create_task(server.serve(), name="yubisaki-stream")
            started = await self._wait_stream_up(serve_task)
            if not started:
                exc = serve_task.exception() if serve_task.done() and not serve_task.cancelled() else None
                if not serve_task.done():
                    serve_task.cancel()
                    with contextlib.suppress(BaseException):
                        await asyncio.wait_for(serve_task, 15)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(tunnel.aclose(), 5)
                self._classify_start_failure(exc)
                return False

            # backboardd は「配信が立ち上がった後に開いた入力面」にしか認証を付けない。最初の映像（キーフレーム）が
            # 届く前にタップすると、認証のない入力面を開いてしまい、その後の指の操作が全部捨てられた（実機で確認）。
            # なので最初の映像を待ってから入力面を開いておく
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(server._stream_ready.wait(), 20)
            with contextlib.suppress(Exception):
                await server._stop_hid()
                await server._ensure_hid()

            self.tunnel, self.rsd, self.server, self.serve_task = tunnel, rsd, server, serve_task
            self._keep_live = True
            self.ddi = True
            self.live_since = time.time()
            self.touch_activity()
            serve_task.add_done_callback(self._on_serve_done)
            self._set_phase("live", "つながっています。画面を映しています")
            return True

    async def _wait_stream_up(self, serve_task: asyncio.Task) -> bool:
        deadline = time.time() + 60
        while time.time() < deadline:
            if serve_task.done():
                return False
            try:
                _r, w = await asyncio.open_connection("127.0.0.1", STREAM_PORT)
                w.close()
                return True
            except OSError:
                await asyncio.sleep(0.5)
        return False

    def _classify_start_failure(self, exc: Optional[BaseException]) -> None:
        text = f"{type(exc).__name__}: {exc}" if exc else "時間内に配信が始まりませんでした"
        log.warning("stream start failed: %s", text)
        if exc is not None and is_media_in_use_error(exc):
            self._set_phase("media_in_use", "カメラかマイクを使っているアプリが前面にあります。閉じてからもう一度つないでください")
        elif exc is not None and (isinstance(exc, InvalidServiceError) or "DeveloperDiskImage" in str(exc)):
            self.ddi = False
            self._set_phase("need_ddi", "開発者ディスク（DDI）が入っていません。「開発者ディスクを入れる」を押してください")
        elif exc is not None and "needs iOS" in str(exc):
            self._set_phase("error", "画面の配信は iOS 27 以降が必要です")
        else:
            self._set_phase("error", f"画面の配信を始められませんでした（{text}）")

    def _on_serve_done(self, task: asyncio.Task) -> None:
        if self._stopping or task is not self.serve_task:
            return
        exc = None if task.cancelled() else task.exception()
        reason = "iPhone が外れました。戻ってきたら自動でつなぎ直します" if exc else "配信が止まりました。自動でつなぎ直します"
        self._next_reconnect_at = time.time() + 2.0
        log.info("stream ended: %r", exc)
        asyncio.get_running_loop().create_task(self._teardown(reason))

    async def disconnect(self, reason: str = "切りました") -> None:
        """人か AI が切ったとき・自動切断のとき。思いがけず外れたときと違い、自動ではつなぎ直さない。"""
        self._keep_live = False
        self._reconnect_failures = 0
        async with self._session_lock:
            await self._teardown_locked(reason)

    async def _teardown(self, reason: str) -> None:
        async with self._session_lock:
            await self._teardown_locked(reason)

    async def _teardown_locked(self, reason: str) -> None:
        if self.serve_task is None and self.tunnel is None:
            if self.phase in ("live", "connecting"):
                self._set_phase("idle", reason)
            return
        self._stopping = True
        try:
            task, self.serve_task = self.serve_task, None
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(task, 20)
            tunnel, self.tunnel = self.tunnel, None
            if tunnel is not None:
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(tunnel.aclose(), 5)
        finally:
            self._stopping = False
        self.rsd = None
        self.server = None
        self.live_since = None
        self.busy = None
        self.busy_by = None
        self.input_mode = None  # つなぎ直すとキーボードも作り直すので、どちらの入力かはわからなくなる
        self._panel_touch_start = None
        self._panel_touch_moved = 0.0
        self._panel_keys = []
        self._set_phase("idle", reason)

    async def ensure_live(self) -> None:
        if self.phase == "live" and self.server is not None:
            return
        ok = await self.connect()
        if not ok:
            raise YubiError(self.message)

    # ------------------------------------------------------------------ 座標
    def to_norm(self, x: float, y: float, space: str, source: str = "panel") -> tuple[float, float]:
        if space == "norm":
            return _clamp01(x), _clamp01(y)
        size = self._shot_sizes.get(source) or self.shot_size
        if not size:
            raise YubiError("先にスクリーンショットを撮ってください（座標はスクショの画素で指定します）")
        w, h = size
        return _clamp01(x / w), _clamp01(y / h)

    # ------------------------------------------------------------------ 入力（AI エージェントからもパネルからも）
    async def _touch(self, kind: str, nx: float, ny: float) -> None:
        assert self.server is not None
        body = json.dumps({"type": kind, "x": _hid(nx), "y": _hid(ny)}).encode()
        code, msg = await self.server._handle_touch(body)
        if code != 200:
            raise YubiError(msg.decode("utf-8", "replace"))

    async def _keys(self, usages: list[int]) -> None:
        assert self.server is not None
        code, msg = await self.server._handle_key(json.dumps({"usages": usages}).encode())
        if code != 200:
            raise YubiError(msg.decode("utf-8", "replace"))

    async def _wait_stream_ready(self) -> None:
        """配信が作り直し中なら、立ち上がるまで待ってから入力面を開き直させる（認証の付け直しのため）。"""
        server = self.server
        if server is None or server._stream_ready.is_set():
            return
        try:
            await asyncio.wait_for(server._stream_ready.wait(), 15)
        except asyncio.TimeoutError as e:
            raise YubiError("画面の配信が立ち上がりません。いったん切って、つなぎ直してください") from e
        await server._stop_hid()

    @contextlib.asynccontextmanager
    async def _acting(self, source: str, what: str):
        await self.ensure_live()
        await self._wait_stream_ready()
        async with self._input_lock:
            if source != "panel":
                self.busy = what
                self.busy_by = source
                self._emit_state()
            try:
                yield
            finally:
                if source != "panel":
                    self.busy = None
                    self.busy_by = None
                    self._emit_state()
                self.touch_activity()

    async def tap(self, x: float, y: float, space: str, source: str) -> dict[str, Any]:
        nx, ny = self.to_norm(x, y, space, source)
        async with self._acting(source, "タップ"):
            await self._touch("tap", nx, ny)
        return self.record(source, "tap", f"タップ（{x:g}, {y:g}）", nx=nx, ny=ny)

    async def long_press(self, x: float, y: float, seconds: float, space: str, source: str) -> dict[str, Any]:
        nx, ny = self.to_norm(x, y, space, source)
        seconds = min(max(seconds, 0.2), 5.0)
        async with self._acting(source, "長押し"):
            # 触れたまま黙っていると、iOS はふつうのタップとして扱った（実機で確認）。
            # 本物の画面と同じく、押している間も同じ位置を送り続ける
            loop = asyncio.get_running_loop()
            end = loop.time() + seconds
            while loop.time() < end:
                await self._touch("contact", nx, ny)
                await asyncio.sleep(1 / 60)
            await self._touch("release", nx, ny)
        return self.record(source, "long_press", f"長押し {seconds:g} 秒（{x:g}, {y:g}）", nx=nx, ny=ny)

    async def drag(
        self, x1: float, y1: float, x2: float, y2: float, seconds: float, space: str, source: str
    ) -> dict[str, Any]:
        a = self.to_norm(x1, y1, space, source)
        b = self.to_norm(x2, y2, space, source)
        seconds = min(max(seconds, 0.08), 5.0)
        steps = max(6, int(seconds * 60))
        async with self._acting(source, "スワイプ"):
            for i in range(steps):
                t = i / steps
                await self._touch("contact", a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                await asyncio.sleep(seconds / steps)
            await self._touch("contact", *b)
            await self._touch("release", *b)
        return self.record(
            source, "drag", f"スワイプ（{x1:g}, {y1:g}）→（{x2:g}, {y2:g}）", nx=a[0], ny=a[1], nx2=b[0], ny2=b[1]
        )

    async def button(self, name: str, source: str) -> dict[str, Any]:
        if name not in BUTTONS:
            raise YubiError(f"知らないボタンです: {name}（{', '.join(BUTTONS)}）")
        async with self._acting(source, BUTTON_LABELS[name]):
            assert self.server is not None
            code, msg = await self.server._handle_button(json.dumps({"name": name, "state": "press"}).encode())
            if code != 200:
                raise YubiError(msg.decode("utf-8", "replace"))
        return self.record(source, "button", f"{BUTTON_LABELS[name]}ボタン")

    async def type_text(self, text: str, source: str, method: str = "paste") -> dict[str, Any]:
        """文字を入れる。

        既定は貼り付け（iPhone のクリップボードに入れて ⌘V、終わったら元の中身に戻す）。
        キーとして打つと iPhone の日本語入力を通ってしまい、ローマ字入力中だと
        「yubisaki test」が「指先てst」に変換された（実機で確認）。keys は英数字だけ。"""
        if not text:
            raise YubiError("文字が空です")
        if len(text) > 2000:
            raise YubiError("一度に送れるのは 2000 文字までです")
        if method not in ("paste", "keys"):
            raise YubiError("method は paste か keys です")
        if method == "keys" and not all(ch in ASCII_TO_HID for ch in text):
            raise YubiError("keys で打てるのは英数字と記号だけです。日本語は paste を使ってください")
        restored = True
        async with self._acting(source, "文字入力"):
            if method == "keys":
                for ch in text:
                    usage, shift = ASCII_TO_HID[ch]
                    if shift:
                        await self._keys([KEY_LEFT_SHIFT])
                        await asyncio.sleep(0.04)
                    await self._keys([KEY_LEFT_SHIFT, usage] if shift else [usage])
                    await asyncio.sleep(0.04)
                    await self._keys([])
                    await asyncio.sleep(0.02)
            else:
                restored = await self._paste(text)
        shown = text if len(text) <= 40 else text[:39] + "…"
        how = "（キー）" if method == "keys" else "" if restored else "（クリップボードは戻せず）"
        return self.record(source, "type", f"入力{how}「{shown}」")

    async def _paste(self, text: str) -> bool:
        """text を貼り付ける。戻り値は、元のクリップボードを戻せたか。"""
        before: Optional[dict[str, Any]] = None
        async with PasteboardService(self.rsd) as pb:
            with contextlib.suppress(Exception):
                before = await asyncio.wait_for(pb.get(), 5)
            await asyncio.wait_for(pb.set_text(text), 5)
        await asyncio.sleep(0.15)
        await self._keys([KEY_LEFT_GUI])
        await asyncio.sleep(0.05)
        await self._keys([KEY_LEFT_GUI, KEY_V])
        await asyncio.sleep(0.06)
        await self._keys([])
        await asyncio.sleep(0.4)  # 貼り付けが読み終わる前に戻すと、戻した方が貼られてしまう
        if before is None:
            return False
        prev_image = snapshot_image(before)
        prev_text = snapshot_text(before)
        try:
            async with PasteboardService(self.rsd) as pb:
                if prev_image is not None:
                    await asyncio.wait_for(pb.set([data_item(*prev_image)]), 5)
                elif prev_text is not None:
                    await asyncio.wait_for(pb.set_text(prev_text), 5)
                else:
                    await asyncio.wait_for(pb.set([]), 5)
            return True
        except Exception:
            log.warning("clipboard restore failed", exc_info=True)
            return False

    async def key(self, name: str, count: int, source: str) -> dict[str, Any]:
        if name not in KEYS:
            raise YubiError(f"知らないキーです: {name}（{', '.join(KEYS)}）")
        count = min(max(int(count), 1), 50)
        async with self._acting(source, "キー"):
            for _ in range(count):
                await self._keys([KEYS[name]])
                await asyncio.sleep(0.04)
                await self._keys([])
                await asyncio.sleep(0.03)
        return self.record(source, "key", f"{name} キー ×{count}")

    async def panel_keys(self, usages: list[int]) -> None:
        """パネル（PC のキーボード）でいま押されているキーの全部。押す・離すのたびに送られてくる。

        iPhone 側のキーの連打（押しっぱなし）は iPhone が自分でするので、ここは押された・離されたを伝えるだけ。
        タッチと同じ待ち行列に入れて順番を守る。"""
        if self.phase != "live" or self.server is None:
            return
        clean: list[int] = []
        for u in usages[:16]:
            u = int(u)
            if 0 < u < 240 and u not in clean:
                clean.append(u)
        if clean == self._panel_keys:
            return
        self._panel_keys = clean
        self._panel_keys_at = time.time()
        self.server._hid_queue.put_nowait(("/key", json.dumps({"usages": clean}).encode()))
        self.touch_activity()

    async def set_input_mode(self, mode: str, source: str) -> dict[str, Any]:
        """iPhone の入力を「かな」（日本語）か「英数」に切り替える。mode は ja / en / toggle。

        Apple の JIS キーボードの「かな」「英数」キー（HID の LANG1 / LANG2）を押したことにする。
        どちらの入力になっているかは iPhone から読めないので、toggle はこちらで覚えている状態から決める。"""
        if mode == "toggle":
            mode = "en" if self.input_mode == "ja" else "ja"
        if mode not in INPUT_MODES:
            raise YubiError("mode は ja（かな）か en（英数）か toggle です")
        usage, label = INPUT_MODES[mode]
        async with self._acting(source, "入力の切り替え"):
            assert self.server is not None
            # パネルの打鍵が待ち行列に残っていたら、それが iPhone に届いてから切り替える
            for _ in range(50):
                if self.server._hid_queue.empty():
                    break
                await asyncio.sleep(0.01)
            await self._keys([*self._panel_keys, usage])
            await asyncio.sleep(0.06)
            await self._keys(list(self._panel_keys))
        self.input_mode = mode
        self._emit_state()
        return self.record(source, "input_mode", f"入力を「{label}」に")

    async def panel_touch(self, kind: str, nx: float, ny: float) -> None:
        """パネルの指（マウス）の動き。順番が大事なので serve-web と同じ待ち行列に入れる。"""
        if self.phase != "live" or self.server is None:
            return
        nx, ny = _clamp01(nx), _clamp01(ny)
        body = json.dumps({"type": kind, "x": _hid(nx), "y": _hid(ny)}).encode()
        self.server._hid_queue.put_nowait(("/touch", body))
        self.touch_activity()
        if kind == "contact":
            if self._panel_touch_start is None:
                self._panel_touch_start = (nx, ny, time.time())
                self._panel_touch_moved = 0.0
            else:
                sx, sy, _ = self._panel_touch_start
                self._panel_touch_moved = max(self._panel_touch_moved, abs(nx - sx) + abs(ny - sy))
        elif kind == "release":
            start = self._panel_touch_start or (nx, ny, time.time())
            moved = max(self._panel_touch_moved, abs(nx - start[0]) + abs(ny - start[1]))
            self._panel_touch_start = None
            self._panel_touch_moved = 0.0
            held = time.time() - start[2]
            if moved < 0.015:
                label = "長押し" if held > 0.5 else "タップ"
                self.record("panel", "tap", label, nx=nx, ny=ny)
            else:
                self.record("panel", "drag", "スワイプ", nx=start[0], ny=start[1], nx2=nx, ny2=ny)

    # ------------------------------------------------------------------ 見る
    async def screenshot(self, width: int = SHOT_WIDTH, source: str = "panel") -> tuple[bytes, int, int]:
        width = min(max(int(width), 200), 1400)
        await self.ensure_live()
        async with ScreenCaptureService(self.rsd) as svc:
            uid = await svc.active_display_unique_id()
            resp = await asyncio.wait_for(svc.capture_screenshot(display_unique_id=uid), 30)
        img = Image.open(io.BytesIO(resp["image"])).convert("RGB")
        height = round(img.height * width / img.width)
        img = img.resize((width, height), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82, optimize=True)
        if source != "panel":
            self.shot_size = (width, height)
            self._shot_sizes[source] = (width, height)
            self.record(source, "screenshot", f"スクショ {width}×{height}")
        return buf.getvalue(), width, height

    async def list_apps(self) -> list[dict[str, Any]]:
        await self.ensure_live()
        async with AppServiceService(self.rsd) as svc:
            apps = await asyncio.wait_for(
                svc.list_apps(include_app_clips=False, include_hidden_apps=False, include_internal_apps=False), 30
            )
        out = []
        for app in apps:
            bundle = app.get("bundleIdentifier") or app.get("bundleID")
            if not bundle:
                continue
            out.append({
                "name": app.get("name") or app.get("displayName") or bundle,
                "bundle_id": bundle,
                "removable": bool(app.get("isRemovable", False)),
            })
        out.sort(key=lambda a: (a["name"] or "").lower())
        return out

    async def launch(self, bundle_id: str, source: str) -> dict[str, Any]:
        async with self._acting(source, "アプリを開く"):
            async with AppServiceService(self.rsd) as svc:
                await asyncio.wait_for(svc.launch_application(bundle_id, [], kill_existing=False), 30)
        return self.record(source, "launch", f"{bundle_id} を開いた")

    async def elements(self, limit: int = 80, source: str = "panel") -> list[dict[str, Any]]:
        """前面のアプリの読み上げ項目（ボタン名や文字）を、VoiceOver の順に読む。"""
        await self.ensure_live()
        items: list[dict[str, Any]] = []
        async with self._input_lock:
            async with AccessibilityAudit(self.rsd) as audit:

                async def collect() -> None:
                    async for el in audit.iter_elements():
                        d = el.to_dict()
                        items.append({"caption": d.get("caption"), "spoken": d.get("spoken_description")})
                        if len(items) >= limit:
                            return

                with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
                    await asyncio.wait_for(collect(), 25)
        self.record(source, "elements", f"画面の項目を {len(items)} 個読んだ")
        return items

    # ------------------------------------------------------------------ 下準備
    async def setup(self, what: str) -> str:
        if self.setup_running:
            raise YubiError(f"いま「{self.setup_running}」をしています")
        if self.phase in ("live", "connecting"):
            raise YubiError("いったん切ってから行ってください")
        if self.device is None:
            raise YubiError("iPhone が見つかりません")
        labels = {"ddi": "開発者ディスクを入れる", "devmode": "開発者モードの項目を出す"}
        if what not in labels:
            raise YubiError(f"知らない下準備です: {what}")
        label = labels[what]
        self.setup_running = label
        self._emit_state()
        try:
            if what == "ddi":
                out, ok = await self._install_ddi(self.device["udid"])
            else:
                out, ok = await self._run_pmd3(["amfi", "reveal-developer-mode"], 60)
        finally:
            self.setup_running = None
        tail = out.splitlines()[-1] if out else ""
        self.record("panel", "setup", f"{label}: {'できました' if ok else '失敗'} {tail[:120]}")
        if ok and what == "ddi":
            self.ddi = True
            self._set_phase("idle", "開発者ディスクが入りました。「つなぐ」を押してください")
        elif ok and what == "devmode":
            self._set_phase(
                "need_devmode",
                "設定 → プライバシーとセキュリティ → 開発者モード をオンにして、iPhone を再起動してください",
            )
        else:
            self._emit_state()
        if not ok:
            raise YubiError(f"{label}に失敗しました: {tail or out[-300:]}")
        return tail

    async def _install_ddi(self, udid: str) -> tuple[str, bool]:
        """開発者ディスクを入れる。iOS 27 からは Cryptex1 DDI を cryptexd に入れるので RSD トンネルが要る。
        CLI の mounter auto-mount に任せるとネットワーク経由のトンネル（RemotePairing）を選んで切れたことが
        あったので、つなぐときと同じ USB のユーザー空間トンネルを自分で張って入れる。"""
        from pymobiledevice3.exceptions import AlreadyMountedError
        from pymobiledevice3.services.mobile_image_mounter import auto_mount

        async with self._session_lock:
            tunnel = UserspaceRsdTunnel(serial=udid)
            try:
                rsd = await asyncio.wait_for(tunnel.aopen(), 45)
                try:
                    await asyncio.wait_for(auto_mount(rsd), 600)
                    return "開発者ディスクを入れました", True
                except AlreadyMountedError:
                    return "開発者ディスクはもう入っていました", True
            except Exception as e:
                log.exception("ddi install failed")
                return f"{type(e).__name__}: {e}", False
            finally:
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(tunnel.aclose(), 5)

    async def _run_pmd3(self, args: list[str], timeout: float) -> tuple[str, bool]:
        assert self.device is not None
        env = dict(os.environ, PYMOBILEDEVICE3_UDID=self.device["udid"], NO_COLOR="1")
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                [str(PMD3), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return "時間切れ", False
        return ((proc.stdout or "") + (proc.stderr or "")).strip(), proc.returncode == 0
