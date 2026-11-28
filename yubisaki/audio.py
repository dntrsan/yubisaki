"""iPhone の音を Windows でも鳴らすための解読器。

pymobiledevice3 の画面配信（serve-web）は、iPhone から届く音（AAC-ELD、48kHz ステレオ、1 包み 480 サンプル）を
macOS の AudioToolbox で PCM に直して /audio.bin で配る。Windows では解読器が開けず、音は捨てられていた。
同じ形（decode(au) -> s16le 48kHz ステレオのバイト列）の解読器を FFmpeg（PyAV）で作り、差し替える。
"""

from __future__ import annotations

import logging
import sys

log = logging.getLogger("yubisaki.audio")

# iPhone が名乗る設定（F8 E6 40 00）は ER AAC ELD・48kHz・ステレオだが、フレーム長の印が 512 サンプルになっている。
# 実際の包みは 480 サンプル（10ms）なので、印（frameLengthFlag）を立てた F8 E6 50 00 を FFmpeg に渡す。
# （pymobiledevice3 も AudioToolbox に 480 を手で指定していた。指定しないと音が割れたそう）
ASC_48K_STEREO_480 = bytes([0xF8, 0xE6, 0x50, 0x00])
SAMPLE_RATE = 48000


class FfmpegAacEldDecoder:
    """pymobiledevice3 の AACELDDecoder と同じ使い方をする、FFmpeg 版の AAC-ELD 解読器。"""

    def __init__(self, magic_cookie: bytes = b"") -> None:  # 引数は元の解読器と形を合わせるためだけ
        import av

        self._av = av
        ctx = av.CodecContext.create("aac", "r")
        ctx.extradata = ASC_48K_STEREO_480
        # FFmpeg 8 の aac は ER 系（ELD）の包みを解いたとき、出す音にサンプルレートを入れてくれない。
        # 空のまま出ると「解読器のバグ」（AVERROR_BUG）として全部捨てられたので、先にこちらで決めておく
        ctx.sample_rate = SAMPLE_RATE
        ctx.layout = "stereo"
        self._ctx = ctx
        # FFmpeg の aac は浮動小数の平面形式で出すので、配る形（16bit 整数・左右交互）に直す
        self._resampler = av.AudioResampler(format="s16", layout="stereo", rate=SAMPLE_RATE)

    def decode(self, au: bytes) -> bytes:
        out = bytearray()
        for frame in self._ctx.decode(self._av.Packet(au)):
            for pcm in self._resampler.resample(frame):
                out += bytes(pcm.planes[0])[: pcm.samples * 4]
        return bytes(out)


def install() -> bool:
    """serve-web の解読器を FFmpeg 版に差し替える。音を出せる状態になったら True。"""
    if sys.platform == "darwin":
        return True  # macOS では元の AudioToolbox 版がそのまま動く
    try:
        import av

        av.Codec("aac", "r")
    except Exception as e:
        log.warning("PyAV（FFmpeg）が使えないので音は出せません: %r", e)
        return False
    from pymobiledevice3.remote.core_device import screen_stream

    screen_stream.AACELDDecoder = FfmpegAacEldDecoder
    # /audio.bin は「macOS 以外は 503」で断るので、その確認も外す
    screen_stream.ScreenStreamServer._missing_audio_deps = staticmethod(lambda: [])
    return True
