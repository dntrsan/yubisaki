// ゆびさき — iPhone の音を鳴らす AudioWorklet。
// 常駐から届く PCM（16bit・48kHz・ステレオ・左右交互、10ms ずつ）を輪の形の入れ物にためて、少しずつ鳴らす。
// iPhone と PC の時計はわずかにずれるので、たまりすぎたら古い分を捨てて遅れが伸びないようにする。
'use strict';

class PcmPlayer extends AudioWorkletProcessor {
  constructor() {
    super();
    this.size = sampleRate * 2;            // 2 秒ぶん
    this.left = new Float32Array(this.size);
    this.right = new Float32Array(this.size);
    this.readAt = 0;
    this.writeAt = 0;
    this.count = 0;
    this.playing = false;
    this.target = Math.round(sampleRate * 0.08);  // 鳴らし始めるまでにためる量（80ms）
    this.limit = Math.round(sampleRate * 0.3);    // これを超えたら target まで捨てる
    this.port.onmessage = (ev) => {
      if (ev.data === 'reset') { this.readAt = this.writeAt = this.count = 0; this.playing = false; return; }
      this.push(new Int16Array(ev.data));
    };
  }

  push(pcm) {
    const frames = pcm.length >> 1;
    for (let i = 0, j = 0; i < frames; i++, j += 2) {
      this.left[this.writeAt] = pcm[j] / 32768;
      this.right[this.writeAt] = pcm[j + 1] / 32768;
      this.writeAt = (this.writeAt + 1) % this.size;
    }
    this.count += frames;
    if (this.count > this.limit) {
      const drop = this.count - this.target;
      this.readAt = (this.readAt + drop) % this.size;
      this.count -= drop;
    }
  }

  process(_inputs, outputs) {
    const out = outputs[0];
    const L = out[0], R = out[1] || out[0];
    if (!this.playing && this.count >= this.target) this.playing = true;
    for (let i = 0; i < L.length; i++) {
      if (this.playing && this.count > 0) {
        L[i] = this.left[this.readAt];
        R[i] = this.right[this.readAt];
        this.readAt = (this.readAt + 1) % this.size;
        this.count--;
      } else {
        L[i] = 0; R[i] = 0;
        this.playing = false;  // 足りなくなったら、またためてから鳴らす
      }
    }
    return true;
  }
}

registerProcessor('pcm-player', PcmPlayer);
