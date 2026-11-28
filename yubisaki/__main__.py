"""python -m yubisaki で常駐を始める。"""

from __future__ import annotations

import asyncio
import http.server
import logging
import logging.handlers
import os
import socket
import sys
import threading
import time
from pathlib import Path

# core と web は pymobiledevice3 ごと読み込んで 6〜8 秒かかるので、常駐を起こすときだけ main() で読む
ROOT = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
PORT = int(os.environ.get("YUBISAKI_PORT", "7760"))


class _DropKnownNoise(logging.Filter):
    """害のない決まったエラーを記録から外す。

    - PyAV がなくて音の解読器を差し替えられなかったとき、serve-web の macOS 専用の解読器がつなぐたびに失敗する
      （映像には関係ない。差し替えは audio.py）
    - パネルが映像や音の接続を閉じると、serve-web 側に ConnectionAbortedError が残る
    """

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        exc = record.exc_info[1] if record.exc_info else None
        if exc is not None:
            text += f" {type(exc).__name__} {exc}"
        if "AudioToolbox AAC-ELD decoder failed to open" in text:
            return False
        if "Task exception was never retrieved" in text and "ConnectionAbortedError" in text:
            return False
        return True


def _setup_logging() -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(ROOT / "yubisaki.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(_DropKnownNoise())
    root.addHandler(fh)
    if sys.stderr is not None and sys.stderr.isatty() or os.environ.get("YUBISAKI_CONSOLE"):
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        sh.addFilter(_DropKnownNoise())
        root.addHandler(sh)
    # pymobiledevice3 の細かい記録は警告以上だけ
    logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)


async def main() -> None:
    from .core import Yubisaki
    from .web import Front, wait_port_free

    if not await wait_port_free(HOST, PORT):
        logging.getLogger("yubisaki").info("already running on %s:%d", HOST, PORT)
        return
    core = Yubisaki()
    front = Front(core, HOST, PORT)
    await asyncio.gather(core.run(), front.serve())


def _port_in_use() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((HOST, PORT)) == 0


def _print_new(log: Path, pos: int) -> int:
    """記録の増えた分を出す。回転して小さくなっていたら頭から読む。"""
    try:
        size = log.stat().st_size
    except FileNotFoundError:
        return 0
    if size < pos:
        pos = 0
    if size == pos:
        return pos
    # 開いたままにすると、常駐が記録を回転する（名前を付け替える）邪魔になるので毎回閉じる
    with log.open("rb") as f:
        f.seek(pos)
        chunk = f.read()
    sys.stdout.write(chunk.decode("utf-8", "replace"))
    sys.stdout.flush()
    return pos + len(chunk)


def _serve_redirect(port: int) -> None:
    """プレビューが割り当てた別のポートへ来た要求を、動いている常駐のパネルへ回す。

    常駐は Host と Origin が 7760 以外の要求を断るので、中継ではなく転送（307）にして、
    ブラウザに 7760 のページを開き直させる。
    """
    target = f"http://{HOST}:{PORT}"

    class Redirect(http.server.BaseHTTPRequestHandler):
        def _go(self) -> None:
            self.send_response(307)
            self.send_header("Location", target + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_HEAD = do_POST = _go

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def follow_running() -> None:
    """もう動いている常駐に乗る。その記録をここに流し、常駐が止まったら終わる。

    launch.json（Claude のアプリのプレビュー）は、起こしたプロセスがすぐ終わると起動に失敗したとみなす。
    常駐が別に動いているとき（MCP や pythonw で起こしたもの）は、ここで待ち続けて同じパネルを見せる。
    7760 がふさがっているとプレビューは別のポートを PORT で渡してくるので、そこから 7760 へ転送する。
    このプロセスを止めても常駐は止まらない。
    """
    log = ROOT / "yubisaki.log"
    print(f"ゆびさきはもう {HOST}:{PORT} で動いています。その記録をここに流します（ここを止めても常駐は止まりません）", flush=True)
    given = os.environ.get("PORT", "")
    if given.isdigit() and int(given) != PORT:
        try:
            _serve_redirect(int(given))
            print(f"{given} 番へ来たページは {PORT} 番のパネルへ回します", flush=True)
        except OSError as e:
            print(f"{given} 番を開けませんでした（{e}）。パネルは http://{HOST}:{PORT}/ で開いてください", flush=True)
    pos = log.stat().st_size if log.exists() else 0
    misses = 0
    while misses < 3:
        time.sleep(1)
        pos = _print_new(log, pos)
        misses = 0 if _port_in_use() else misses + 1
    print("常駐が止まったので終わります", flush=True)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        # プレビューのようにパイプへ出すときも日本語が化けないよう UTF-8 にする（pythonw では None）
        if stream is not None:
            stream.reconfigure(encoding="utf-8", errors="replace")
    if os.environ.get("YUBISAKI_FOLLOW") and _port_in_use():
        try:
            follow_running()
        except KeyboardInterrupt:
            pass
        sys.exit(0)
    _setup_logging()
    if sys.platform == "win32":
        # pymobiledevice3 の DTX 系サービスは Windows の Proactor ループで壊れるので Selector を使う
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
