// ゆびさき — 操作パネル
'use strict';

const $ = (sel) => document.querySelector(sel);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const els = {
  connectBtn: $('#connectBtn'), connectLabel: $('#connectLabel'), disconnectBtn: $('#disconnectBtn'),
  statusCard: $('#statusCard'), statusBadge: $('#statusBadge'), statusTitle: $('#statusTitle'),
  statusDetail: $('#statusDetail'), statusTimer: $('#statusTimer'), timerNum: $('#timerNum'),
  steps: $('#steps'), stepsPill: $('#stepsPill'),
  screenBox: $('#screenBox'), canvas: $('#screen'), ripples: $('#ripples'),
  offline: $('#offline'), offlineTitle: $('#offlineTitle'), offlineDesc: $('#offlineDesc'),
  busyFlag: $('#busyFlag'), busyText: $('#busyText'),
  kbForm: $('#kbForm'), kbText: $('#kbText'), logList: $('#logList'), toast: $('#toast'),
  kbFlag: $('#kbFlag'), kbFlagText: $('#kbFlagText'), kbFlagMode: $('#kbFlagMode'), modeBtns: document.querySelectorAll('.mode-btn'),
  soundBtn: $('#soundBtn'), soundLabel: $('#soundLabel'), soundVol: $('#soundVol'),
  soundCheck: $('#soundCheck'), soundMeter: $('#soundMeter'), soundMeterText: $('#soundMeterText'), soundTest: $('#soundTest'),
  autoToggle: $('#autoToggle'), autoLabel: $('#autoLabel'), noticeDesc: $('#noticeDesc'),
};

// localStorage は使えないこともある（プライベートウィンドウなど）。使えなくても動くようにする
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : v; } catch (_) { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch (_) {} },
};

let state = null;
let idleLeft = null;

// ------------------------------------------------------------------ API
async function api(method, path, body) {
  const res = await fetch('/api/' + path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

let toastTimer = 0;
function toast(text, ok = false) {
  els.toast.textContent = text;
  els.toast.classList.toggle('ok', ok);
  els.toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { els.toast.hidden = true; }, ok ? 2600 : 6000);
}

async function act(method, path, body) {
  try {
    return await api(method, path, body);
  } catch (e) {
    toast(e.message);
    return null;
  }
}

// ------------------------------------------------------------------ 状態の表示
const PHASE_VIEW = {
  idle: (s) => s.device
    ? { tone: 'ready', badge: '準備OK', title: `${s.device.name} が見えています` }
    : { tone: 'idle', badge: '待機', title: 'iPhone を待っています' },
  connecting: () => ({ tone: 'busy', badge: '接続中', title: 'つないでいます' }),
  live: () => ({ tone: 'live', badge: 'ライブ', title: '画面を映しています' }),
  need_devmode: () => ({ tone: 'warn', badge: '要対応', title: '開発者モードがオフです' }),
  need_ddi: () => ({ tone: 'warn', badge: '要対応', title: '開発者ディスクがありません' }),
  media_in_use: () => ({ tone: 'warn', badge: '要対応', title: 'カメラかマイクを使用中です' }),
  error: () => ({ tone: 'warn', badge: '要対応', title: 'うまくつながりません' }),
};

function render(s) {
  state = s;
  idleLeft = s.idle_left;
  const live = s.phase === 'live';
  let view = (PHASE_VIEW[s.phase] || PHASE_VIEW.error)(s);
  const who = s.busy_label || 'AI';
  if (s.setup_running) view = { tone: 'busy', badge: '準備中', title: s.setup_running + '…' };
  else if (live && s.busy) view = { tone: 'busy', badge: who, title: `${who} が${s.busy}しています` };

  els.statusCard.dataset.tone = view.tone;
  els.statusBadge.textContent = view.badge;
  els.statusTitle.textContent = view.title;
  els.statusDetail.textContent = s.message;
  els.statusTimer.hidden = !live || !s.auto_disconnect;
  renderTimer();
  renderAuto(s);

  // つなぐ・切る
  els.connectBtn.classList.toggle('is-live', live);
  els.connectBtn.disabled = live || s.phase === 'connecting' || !!s.setup_running;
  els.connectLabel.textContent = live ? 'つながっています' : s.phase === 'connecting' ? 'つないでいます…' : 'つなぐ';
  els.disconnectBtn.hidden = !(live || s.phase === 'connecting');

  // 操作ボタンはつながっている間だけ
  document.querySelectorAll('.hw-btn, .key-chip, .kb-send, .mode-btn').forEach((b) => { b.disabled = !live; });

  // AI が操作中の旗
  els.busyFlag.hidden = !(live && s.busy);
  if (s.busy) els.busyText.textContent = `${who} が${s.busy}中`;

  renderSteps(s);
  renderOffline(s);
  Keyboard.render(s);
  Sound.render(s);
  // 見えていないタブでは映像を止める（GPU の動画解読器には数の限りがあるので、隠れたタブで持ち続けない）。音は続ける
  if (live && !document.hidden) Live.start(); else Live.stop();
  if (live) Sound.start(); else { Sound.stop(); Keyboard.releaseAll(); }
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) Live.stop();
  else if (state && state.phase === 'live') Live.start();
});

function renderAuto(s) {
  const minutes = Math.round((s.idle_limit || 600) / 60);
  els.autoToggle.checked = !!s.auto_disconnect;
  els.autoLabel.textContent = s.auto_disconnect ? `操作がなければ ${minutes} 分で自動で切る` : '自動で切らない（オフ）';
  els.noticeDesc.textContent = s.auto_disconnect
    ? `操作がないまま ${minutes} 分たつと自動で切ります。パスコードの入力やロック解除は、あなたが iPhone でしてください。`
    : '自動で切るのをオフにしています。つないだままだと iPhone は自動ロックせず電池も減るので、終わったら「切る」を押してください。パスコードの入力やロック解除は、あなたが iPhone でしてください。';
}

function renderTimer() {
  if (idleLeft == null) return;
  const m = Math.floor(idleLeft / 60), sec = idleLeft % 60;
  els.timerNum.textContent = `${m}:${String(sec).padStart(2, '0')}`;
}
setInterval(() => {
  if (state && state.phase === 'live' && idleLeft > 0) { idleLeft -= 1; renderTimer(); }
}, 1000);

function setStep(name, stateName, badge, sub) {
  const li = els.steps.querySelector(`[data-step="${name}"]`);
  li.dataset.state = stateName;
  li.querySelector('[data-badge]').textContent = badge;
  if (sub != null) li.querySelector('[data-sub]').textContent = sub;
  return li;
}

function renderSteps(s) {
  const d = s.device;
  const ddiRunning = (s.setup_running || '').includes('開発者ディスク');
  const devRunning = (s.setup_running || '').includes('開発者モード');
  let done = 0;

  if (d && d.trusted) {
    setStep('device', 'done', '済', `${d.name}・${d.model || 'iPhone'}・iOS ${d.ios}・${d.via}`); done++;
  } else if (d) {
    setStep('device', 'todo', '要対応', 'iPhone のロックを解除して「このコンピュータを信頼」を押す');
  } else {
    setStep('device', 'wait', '待ち', 'ロックを解除して「このコンピュータを信頼」');
  }

  const devLi = s.devmode === true ? setStep('devmode', 'done', '済', 'オンになっています')
    : s.devmode === false ? setStep('devmode', devRunning ? 'doing' : 'todo', devRunning ? '準備中' : '要対応',
        '設定 → プライバシーとセキュリティ → 開発者モード をオンにして再起動')
    : setStep('devmode', 'wait', '待ち', '設定 → プライバシーとセキュリティ のいちばん下');
  if (s.devmode === true) done++;
  devLi.querySelector('[data-setup]').hidden = s.devmode !== false;

  const ddiLi = ddiRunning ? setStep('ddi', 'doing', '準備中', 'ダウンロードして iPhone に入れています（数分）')
    : s.ddi === true ? setStep('ddi', 'done', '済', '入っています')
    : s.phase === 'need_ddi' ? setStep('ddi', 'todo', '要対応', '下のボタンで入れます（Apple の署名サーバーを使うのでネットが必要）')
    : setStep('ddi', 'wait', '待ち', '初回と、iPhone を再起動したあとに 1 回');
  if (s.ddi === true) done++;
  const ddiBtn = ddiLi.querySelector('[data-setup]');
  ddiBtn.hidden = !(s.phase === 'need_ddi' || ddiRunning);
  ddiBtn.disabled = ddiRunning;
  ddiBtn.textContent = ddiRunning ? '入れています…' : '開発者ディスクを入れる';

  if (s.phase === 'live') { setStep('live', 'done', '済', '映っています。AI もパネルも操作できます'); done++; }
  else if (s.phase === 'connecting') setStep('live', 'doing', '接続中', s.message);
  else setStep('live', 'wait', '待ち', '映ったら、AI もパネルも操作できます');

  els.stepsPill.textContent = `${done} / 4`;
}

function renderOffline(s) {
  const live = s.phase === 'live';
  if (live && Live.frames > 0) { els.offline.hidden = true; return; }
  els.offline.hidden = false;
  let title = 'まだつないでいません', desc = '右上の「つなぐ」で画面を映します', tone = '';
  if (live) { title = '映像を待っています…'; desc = 'iPhone の画面が動くと映ります'; tone = 'busy'; }
  else if (s.phase === 'connecting') { title = 'つないでいます…'; desc = s.message; tone = 'busy'; }
  else if (!s.device) { title = 'iPhone が見えません'; desc = 'USB でつないで、ロックを解除してください'; }
  else if (['need_devmode', 'need_ddi', 'media_in_use', 'error'].includes(s.phase)) { title = 'ひと手間いります'; desc = s.message; tone = 'warn'; }
  els.offlineTitle.textContent = title;
  els.offlineDesc.textContent = desc;
  els.offline.dataset.tone = tone;
}

// ------------------------------------------------------------------ 記録と波紋
const ACTION_ICON = {
  tap: '●', long_press: '◉', drag: '↕', type: 'あ', key: '⌨', button: '◎',
  screenshot: '▣', launch: '↗', elements: '≡', setup: '⚙', setting: '⚙', input_mode: 'Aあ',
};

// 操作の出どころ → 色分けの種類（Claude は朱、ほかの AI は山吹、パネルは藍）
function whoClass(source) {
  if (source === 'panel') return 'panel';
  return source === 'claude' ? 'claude' : 'agent';
}
function whoLabel(entry) {
  if (entry.label) return entry.label;
  return entry.source === 'panel' ? 'パネル' : entry.source === 'claude' ? 'Claude' : entry.source;
}

function timeText(t) {
  const d = new Date(t * 1000);
  return d.toTimeString().slice(0, 8);
}

function logItem(entry, isNew) {
  const li = document.createElement('li');
  if (isNew) li.className = 'is-new';
  const icon = document.createElement('span');
  icon.className = 'log-icon ' + whoClass(entry.source);
  icon.textContent = ACTION_ICON[entry.action] || '・';
  const text = document.createElement('span');
  text.className = 'log-text';
  text.textContent = whoLabel(entry) + '：' + entry.text;
  const time = document.createElement('span');
  time.className = 'log-time';
  time.textContent = timeText(entry.t);
  li.append(icon, text, time);
  return li;
}

function renderHistory(list) {
  els.logList.textContent = '';
  if (!list.length) {
    const li = document.createElement('li');
    li.className = 'log-empty';
    li.textContent = 'まだ何も操作していません';
    els.logList.append(li);
    return;
  }
  list.slice().reverse().forEach((e) => els.logList.append(logItem(e, false)));
}

function addLog(entry) {
  const empty = els.logList.querySelector('.log-empty');
  if (empty) empty.remove();
  els.logList.prepend(logItem(entry, true));
  while (els.logList.children.length > 60) els.logList.lastChild.remove();
  if (entry.nx != null) ripple(entry);
}

const RIPPLE_COLOR = { claude: '#E64833', agent: '#DF980B', panel: '#1F4E8C' };
function ripple(entry) {
  const who = whoClass(entry.source);
  const at = (nx, ny) => ({ left: (nx * 100) + '%', top: (ny * 100) + '%' });
  const end = entry.nx2 != null ? { x: entry.nx2, y: entry.ny2 } : { x: entry.nx, y: entry.ny };
  if (entry.nx2 != null) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'swipe-line');
    svg.setAttribute('viewBox', '0 0 100 100');
    svg.setAttribute('preserveAspectRatio', 'none');
    const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
    line.setAttribute('x1', entry.nx * 100); line.setAttribute('y1', entry.ny * 100);
    line.setAttribute('x2', entry.nx2 * 100); line.setAttribute('y2', entry.ny2 * 100);
    line.setAttribute('stroke', RIPPLE_COLOR[who]);
    line.setAttribute('stroke-width', '6');
    line.setAttribute('stroke-linecap', 'round');
    line.setAttribute('vector-effect', 'non-scaling-stroke');
    line.setAttribute('stroke-opacity', '0.55');
    svg.append(line);
    els.ripples.append(svg);
    setTimeout(() => svg.remove(), 1200);
  }
  const r = document.createElement('span');
  r.className = 'ripple ' + who;
  Object.assign(r.style, at(end.x, end.y));
  els.ripples.append(r);
  setTimeout(() => r.remove(), 950);
  if (who !== 'panel') {
    const tag = document.createElement('span');
    tag.className = 'ripple-tag' + (who === 'agent' ? ' agent' : '');
    tag.textContent = whoLabel(entry);
    Object.assign(tag.style, at(end.x, end.y));
    els.ripples.append(tag);
    setTimeout(() => tag.remove(), 1450);
  }
}

// ------------------------------------------------------------------ 変化の購読（SSE）
function listen() {
  const es = new EventSource('/api/events');
  es.addEventListener('state', (ev) => render(JSON.parse(ev.data)));
  es.addEventListener('history', (ev) => renderHistory(JSON.parse(ev.data)));
  es.addEventListener('log', (ev) => addLog(JSON.parse(ev.data)));
  es.onerror = () => {
    if (state) {
      els.statusCard.dataset.tone = 'warn';
      els.statusBadge.textContent = '停止';
      els.statusTitle.textContent = 'ゆびさき本体に届きません';
      els.statusDetail.textContent = 'start.cmd で起動してください。起動すれば自動でつながり直します';
    }
  };
}

// パネルで起きた問題を常駐の記録（yubisaki.log）に残す。同じ知らせは 1 回だけ
const reported = new Set();
function report(message) {
  if (reported.has(message)) return;
  reported.add(message);
  fetch('/api/client_log', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message }),
  }).catch(() => {});
}

// ------------------------------------------------------------------ ライブ映像（serve-web の /stream.bin を WebCodecs で再生）
// 動画（HEVC）を再生できないブラウザや、動画が届かないときは、静止画（1 秒に 1〜2 回）に切り替える
const Live = {
  running: false, frames: 0, decoded: 0, abort: null, decoder: null, config: null, reader: null,
  stills: false, forceStills: false, lastError: '',
  pending: null, last: null, raf: false, display: null, cropW: 0, cropH: 0,
  // 何回目に始めた再生か。切る → つなぐ が素早く続くと、前の回の読み込みが止まりきる前に次の回が始まり、
  // 二つの読み込みが同じ解読器を取り合って映らなくなった。古い回は gen が合わなくなった時点で抜ける
  gen: 0,
  ctx: els.canvas.getContext('2d'),
  det: document.createElement('canvas'),

  start() {
    if (this.running) return;
    this.running = true;
    this.frames = 0;
    this.decoded = 0;
    this.stills = false;
    this.forceStills = false;
    this.stillsReason = '';
    this.startedAt = performance.now();
    this.abort = new AbortController();
    this.loop(++this.gen, this.abort.signal);
  },

  // つないだのに 5 秒たっても 1 枚も映らないときは、iPhone に「全体の 1 枚（キーフレーム）」を頼み直す。
  // 画面が動かないと iPhone は何も送ってこないので、待っているだけだと止まって見えた。
  // 12 秒たっても 1 枚も解読できなければ、静止画に切り替える（Chrome Beta だけ映らなかったことがある）
  nudge() {
    if (!this.running || this.stills || this.decoded > 0) return;
    const waited = performance.now() - this.startedAt;
    if (waited < 5000) return;
    fetch('/sw/pli', { method: 'POST', cache: 'no-store' }).catch(() => {});
    if (waited > 12000 && !this.forceStills) {
      report(`動画が 12 秒届かないので静止画に切り替え（codec=${this.config && this.config.codec}, `
        + `decoder=${this.decoder && this.decoder.state}, hidden=${document.hidden}, error=${this.lastError || 'なし'}）`);
      this.forceStills = true;
      this.reader?.cancel().catch(() => {});
    }
  },

  async runStills(gen, signal, why) {
    this.stills = true;
    try { this.decoder?.close(); } catch (_) {}
    this.decoder = null;
    toast(`${why}。静止画（1 秒に 1〜2 回）で映します。タップやキーボードはそのまま使えます`);
    while (this.alive(gen)) {
      const t0 = performance.now();
      try {
        const r = await fetch('/api/screenshot?width=720', { cache: 'no-store', signal });
        if (r.ok) {
          const bmp = await createImageBitmap(await r.blob());
          if (!this.alive(gen)) { bmp.close(); return; }
          if (els.canvas.width !== bmp.width || els.canvas.height !== bmp.height) {
            els.canvas.width = bmp.width; els.canvas.height = bmp.height;
          }
          this.ctx.drawImage(bmp, 0, 0);
          bmp.close();
          this.frames++;
          if (this.frames === 1 && state) renderOffline(state);
        }
      } catch (e) {
        if (signal.aborted) return;
      }
      await sleep(Math.max(150, 500 - (performance.now() - t0)));
    }
  },

  stop() {
    if (!this.running) return;
    this.running = false;
    this.gen++;
    this.abort?.abort();
    try { this.decoder?.close(); } catch (_) {}
    this.decoder = null;
    this.frames = 0;
  },

  alive(gen) { return this.running && gen === this.gen; },

  async loop(gen, signal) {
    while (this.alive(gen)) {
      try {
        await this.run(gen, signal);
      } catch (e) {
        if (!this.alive(gen)) return;
        console.warn('live:', e);
      }
      if (this.alive(gen)) await sleep(1500);
    }
  },

  async fetchCodec(gen, signal) {
    for (let i = 0; this.alive(gen) && i < 40; i++) {
      try {
        const r = await fetch('/sw/codec', { cache: 'no-store', signal });
        if (r.ok) return await r.json();
      } catch (e) {
        if (signal.aborted) throw e;
      }
      await sleep(Math.min(400 * (i + 1), 3000));
    }
    throw new Error('codec unavailable');
  },

  applyConfig(info) {
    const desc = Uint8Array.from(atob(info.description), (c) => c.charCodeAt(0));
    this.config = { codec: info.codec.trim(), description: desc, optimizeForLatency: true };
    if (info.display && info.display.width > 0) {
      this.display = info.display;
      document.documentElement.style.setProperty('--screen-ratio', `${info.display.width} / ${info.display.height}`);
    }
  },

  build() {
    try { this.decoder?.close(); } catch (_) {}
    this.decoder = new VideoDecoder({
      output: (frame) => {
        this.decoded++;
        if (this.decoded === 1) report(`動画を解読できた（codec=${this.config.codec}）`);
        if (this.pending) { try { this.pending.close(); } catch (_) {} }
        this.pending = frame;
        if (!this.raf) { this.raf = true; requestAnimationFrame(() => this.draw()); }
      },
      error: (e) => {
        console.warn('decode error', e);
        this.lastError = String((e && e.message) || e);
        report('解読エラー: ' + this.lastError);
        // 「対応していない設定」は、ブラウザが GPU の動画解読器を使えない状態のときに出た（2026-11-28 の Chrome Beta 159。
        // 同じ版を新しく起動すると映った）。待っても直らないので、すぐ静止画に切り替える
        if ((e && e.name === 'NotSupportedError') || /Unsupported configuration/i.test(this.lastError)) {
          if (!this.forceStills) {
            this.forceStills = true;
            this.stillsReason = 'このブラウザはいま GPU の動画解読器を使えないようです（ブラウザを一度終了して開き直すと直ることがあります）';
            this.reader?.cancel().catch(() => {});
          }
          return;
        }
        this.needsResync = true;
        fetch('/sw/pli', { method: 'POST', cache: 'no-store' }).catch(() => {});
      },
    });
    this.decoder.configure(this.config);
  },

  async run(gen, signal) {
    if (this.forceStills) return this.runStills(gen, signal, this.stillsReason || '動画が届きません');
    if (!('VideoDecoder' in window)) {
      report('WebCodecs（VideoDecoder）がない');
      return this.runStills(gen, signal, 'このブラウザは動画の再生（WebCodecs）に対応していません');
    }
    const info = await this.fetchCodec(gen, signal);
    if (!this.alive(gen)) return;
    this.applyConfig(info);
    let supported = false, why = '';
    try { supported = !!(await VideoDecoder.isConfigSupported(this.config)).supported; } catch (e) { why = e.message; }
    if (!this.alive(gen)) return;
    if (!supported) {
      report(`HEVC を再生できない（codec=${this.config.codec}）${why}`);
      return this.runStills(gen, signal, 'このブラウザは iPhone の動画（HEVC）を再生できません');
    }
    try { this.build(); } catch (e) {
      report('解読器を用意できない: ' + e.message);
      return this.runStills(gen, signal, '動画の解読器を用意できませんでした');
    }
    const resp = await fetch('/sw/stream.bin', { cache: 'no-store', signal });
    if (!resp.ok) throw new Error('stream HTTP ' + resp.status);
    const reader = this.reader = resp.body.getReader();
    let buf = new Uint8Array(0);
    let ts = 0, gotKey = false;
    this.needsResync = false;
    while (this.alive(gen)) {
      const { value, done } = await reader.read();
      if (done) return;
      if (!this.alive(gen)) { reader.cancel().catch(() => {}); return; }
      const merged = new Uint8Array(buf.length + value.length);
      merged.set(buf); merged.set(value, buf.length);
      buf = merged;
      while (buf.length >= 4) {
        const len = (buf[0] << 24) | (buf[1] << 16) | (buf[2] << 8) | buf[3];
        if (buf.length < 4 + len) break;
        const type = buf[4];
        const data = buf.slice(5, 4 + len);
        buf = buf.subarray(4 + len);
        // 0=キー 1=差分 2=キー（作り直し） 3=新しい設定 4=回転 5=オンライン状態
        if (type === 5 || type === 4) continue;
        if (type === 3) {
          try { this.applyConfig(JSON.parse(new TextDecoder().decode(data))); this.build(); gotKey = false; } catch (_) {}
          continue;
        }
        if (type === 2 || (type === 0 && this.needsResync)) { this.build(); this.needsResync = false; }
        if (type === 0 || type === 2) gotKey = true;
        if (!gotKey || this.needsResync) continue;
        if (this.decoder.state !== 'configured') { this.build(); this.needsResync = true; continue; }
        try {
          this.decoder.decode(new EncodedVideoChunk({ type: type === 1 ? 'delta' : 'key', timestamp: ts, data }));
          ts += 16666;
        } catch (_) { this.needsResync = true; }
      }
    }
  },

  // 動きが速いと iPhone は左上に縮めた映像を送ってくるので、中身の範囲を見つけて引き伸ばす（serve-web と同じ考え方）
  detectCrop(f) {
    const fw = f.displayWidth, fh = f.displayHeight, H = 344;
    const W = Math.max(8, Math.round(H * fw / fh));
    this.det.width = W; this.det.height = H;
    const dctx = this.det.getContext('2d', { willReadFrequently: true });
    try {
      dctx.drawImage(f, 0, 0, W, H);
      const d = dctx.getImageData(0, 0, W, H).data;
      const gray = (x, y) => { const i = (y * W + x) * 4; return Math.abs(d[i] - 128) < 6 && Math.abs(d[i + 1] - 128) < 6 && Math.abs(d[i + 2] - 128) < 6; };
      let cr = 0, cb = 0;
      for (let x = 0; x < W; x++) { let g = 0, n = 0; for (let y = 0; y < H; y += 4) { n++; if (gray(x, y)) g++; } if (g / n < 0.6) cr = x; }
      for (let y = 0; y < H; y++) { let g = 0, n = 0; for (let x = 0; x < W; x += 4) { n++; if (gray(x, y)) g++; } if (g / n < 0.6) cb = y; }
      const cw = Math.round(cr / W * fw), ch = Math.round(cb / H * fh);
      if (cw > fw * 0.2 && cw < fw * 0.92 && ch > fh * 0.2 && ch < fh * 0.92) { this.cropW = cw; this.cropH = ch; }
      else { this.cropW = 0; this.cropH = 0; }
    } catch (_) {}
  },

  draw() {
    this.raf = false;
    const f = this.pending;
    this.pending = null;
    if (!f) return;
    this.detectCrop(f);
    let fw = f.displayWidth, fh = f.displayHeight;
    if (this.display) {
      const scale = Math.min(1, fw / this.display.width);
      fw = Math.min(fw, Math.round(this.display.width * scale));
      fh = Math.min(fh, Math.round(this.display.height * scale));
    }
    if (els.canvas.width !== fw || els.canvas.height !== fh) { els.canvas.width = fw; els.canvas.height = fh; }
    this.ctx.drawImage(f, 0, 0, this.cropW || fw, this.cropH || fh, 0, 0, fw, fh);
    if (this.last && this.last !== f) { try { this.last.close(); } catch (_) {} }
    this.last = f;
    this.frames++;
    if (this.frames === 1 && state) renderOffline(state);
  },
};

// ------------------------------------------------------------------ PC のキーボード → iPhone（画面を選んでいる間だけ）
// KeyboardEvent.code（キーの位置）を HID のキー番号に直して、押されているキーの全部を送る。
// 押しっぱなしの連打は iPhone が自分でするので、PC 側の連打（e.repeat）は送らない。
// Windows の日本語入力は通さない（画面は入力欄ではないので IME が動かない）。かな漢字変換は iPhone 側でする。
const CODE_TO_HID = (() => {
  const m = {};
  for (let i = 0; i < 26; i++) m['Key' + String.fromCharCode(65 + i)] = 0x04 + i;
  for (let i = 1; i <= 9; i++) m['Digit' + i] = 0x1D + i;
  m.Digit0 = 0x27;
  for (let i = 1; i <= 12; i++) m['F' + i] = 0x39 + i;
  for (let i = 1; i <= 9; i++) m['Numpad' + i] = 0x58 + i;
  Object.assign(m, {
    Enter: 0x28, Escape: 0x29, Backspace: 0x2A, Tab: 0x2B, Space: 0x2C,
    Minus: 0x2D, Equal: 0x2E, BracketLeft: 0x2F, BracketRight: 0x30, Backslash: 0x31,
    Semicolon: 0x33, Quote: 0x34, Backquote: 0x35, Comma: 0x36, Period: 0x37, Slash: 0x38,
    CapsLock: 0x39, Insert: 0x49, Home: 0x4A, PageUp: 0x4B, Delete: 0x4C, End: 0x4D, PageDown: 0x4E,
    ArrowRight: 0x4F, ArrowLeft: 0x50, ArrowDown: 0x51, ArrowUp: 0x52,
    NumpadDivide: 0x54, NumpadMultiply: 0x55, NumpadSubtract: 0x56, NumpadAdd: 0x57, NumpadEnter: 0x58,
    Numpad0: 0x62, NumpadDecimal: 0x63, IntlBackslash: 0x64,
    IntlRo: 0x87,   // JIS の「＼ ろ」
    IntlYen: 0x89,  // JIS の「￥」
    ShiftLeft: 0xE1, ShiftRight: 0xE5, AltLeft: 0xE2, AltRight: 0xE6,
    // Windows の Ctrl は iPhone の ⌘ にする（Ctrl+C・V・Z・A がそのまま効くように）。Win キーは Control
    ControlLeft: 0xE3, ControlRight: 0xE7, MetaLeft: 0xE0, MetaRight: 0xE4,
  });
  return m;
})();
const HID_GUI = 0xE3, HID_V = 0x19;
const ZENKAKU_KEYS = new Set(['Zenkaku', 'Hankaku', 'ZenkakuHankaku', 'KanjiMode']);

const Keyboard = {
  pressed: new Set(),
  q: Promise.resolve(),
  lastSpecial: 0,
  specialDown: null,
  pasteWanted: 0,

  active() { return document.activeElement === els.canvas && !!state && state.phase === 'live'; },

  // 日本語キーボードの切り替えキー → 'toggle' / 'ja' / 'en'（それ以外は null）
  special(e) {
    if (ZENKAKU_KEYS.has(e.key)) return 'toggle';
    if (e.code === 'Backquote' && e.altKey) return 'toggle';                       // US 配列の Alt+` も同じ
    if (e.code === 'Backquote' && e.key !== '`' && e.key !== '~' && e.key !== 'Dead') return 'toggle';  // JIS の半角/全角
    if (e.code === 'Convert' || e.code === 'KanaMode' || e.key === 'Hiragana' || e.key === 'Katakana' || e.key === 'HiraganaKatakana') return 'ja';
    if (e.code === 'NonConvert' || e.key === 'Eisu' || e.key === 'Alphanumeric') return 'en';
    return null;
  },

  send() {
    const usages = [...this.pressed];
    this.q = this.q.then(() => fetch('/api/keys', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ usages }),
    })).catch(() => {});
  },

  setMode(mode) {
    this.q = this.q.then(() => api('POST', 'input_mode', { mode })).catch((e) => toast(e.message));
  },

  releaseAll() {
    if (!this.pressed.size) return;
    this.pressed.clear();
    this.send();
  },

  press(usage) { if (!this.pressed.has(usage)) { this.pressed.add(usage); this.send(); } },
  release(usage) { if (this.pressed.delete(usage)) this.send(); },

  onSpecial(kind) {
    const now = performance.now();
    if (now - this.lastSpecial < 300) return;  // 半角/全角は押す・離すの片方しか来ないことがあるので、まとめて 1 回にする
    this.lastSpecial = now;
    this.setMode(kind);
  },

  keydown(e) {
    if (!this.active()) return;
    const kind = this.special(e);
    if (kind) {
      e.preventDefault();
      if (!e.repeat) { this.specialDown = e.code; this.onSpecial(kind); }
      return;
    }
    // Ctrl+V は PC でコピーした文字を貼る。既定の動きを止めずに、続く paste イベントで中身を受け取る
    if (e.code === 'KeyV' && e.ctrlKey && !e.altKey && !e.metaKey) {
      if (!e.repeat) this.expectPaste();
      return;
    }
    const usage = CODE_TO_HID[e.code];
    if (usage === undefined) return;
    e.preventDefault();
    if (e.repeat) return;
    // 最初の 1 打の前に、iPhone の入力を PC と同じ「英数」から始める（どちらになっているかは iPhone から読めないため）
    if (state.input_mode == null && usage < 0xE0) { state.input_mode = 'en'; this.setMode('en'); }
    this.press(usage);
  },

  keyup(e) {
    if (!this.active()) return;
    const kind = this.special(e);
    if (kind) {
      e.preventDefault();
      // 押したときに切り替えていれば、離したときは何もしない。離す側しか来なかったときだけ、ここで切り替える
      if (this.specialDown === e.code) this.specialDown = null;
      else this.onSpecial(kind);
      return;
    }
    const usage = CODE_TO_HID[e.code];
    if (usage === undefined) return;
    e.preventDefault();
    this.release(usage);
  },

  expectPaste() {
    const at = this.pasteWanted = performance.now();
    // paste イベントが来なければ（中身が文字でないなど）、iPhone 側のクリップボードを貼る（⌘V）
    setTimeout(() => {
      if (this.pasteWanted !== at) return;
      this.pasteWanted = 0;
      const ctrl = this.ctrlHeld;
      this.press(HID_GUI); this.press(HID_V);
      this.q = this.q.then(() => sleep(50));  // 押してすぐ離すと iPhone が取りこぼすので、少し押しておく
      this.release(HID_V);
      if (!ctrl) this.release(HID_GUI);
    }, 160);
  },

  async onPaste(e) {
    if (!this.pasteWanted && !this.active()) return;
    const text = e.clipboardData ? e.clipboardData.getData('text/plain') : '';
    if (!text) return;  // 文字がなければ expectPaste の ⌘V に任せる
    e.preventDefault();
    this.pasteWanted = 0;
    this.q = this.q.then(() => api('POST', 'type', { text, method: 'paste' })).catch((err) => toast(err.message));
  },

  get ctrlHeld() { return this.pressed.has(0xE3) || this.pressed.has(0xE7); },

  render(s) {
    const live = s.phase === 'live';
    const focused = document.activeElement === els.canvas && live;
    els.kbFlag.dataset.active = String(focused);
    els.kbFlagText.textContent = focused ? 'キーボード入力中'
      : live ? '画面をクリックするとキーボードで打てます' : 'つなぐとキーボードで打てます';
    els.kbFlag.title = focused ? 'ほかの所をクリックすると、PC のキーボードは iPhone に届かなくなります' : '';
    const mode = s.input_mode;
    els.kbFlagMode.dataset.mode = mode || '';
    els.kbFlagMode.textContent = mode === 'ja' ? 'あ かな' : mode === 'en' ? 'A 英数' : '—';
    els.modeBtns.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
  },
};

els.canvas.addEventListener('keydown', (e) => Keyboard.keydown(e));
els.canvas.addEventListener('keyup', (e) => Keyboard.keyup(e));
els.canvas.addEventListener('focus', () => state && Keyboard.render(state));
els.canvas.addEventListener('blur', () => { Keyboard.releaseAll(); if (state) Keyboard.render(state); });
document.addEventListener('paste', (e) => Keyboard.onPaste(e));
window.addEventListener('blur', () => Keyboard.releaseAll());
document.addEventListener('visibilitychange', () => { if (document.hidden) Keyboard.releaseAll(); });
window.addEventListener('pagehide', () => {
  if (!Keyboard.pressed.size) return;
  Keyboard.pressed.clear();
  try { navigator.sendBeacon('/api/keys', new Blob([JSON.stringify({ usages: [] })], { type: 'application/json' })); } catch (_) {}
});
els.modeBtns.forEach((b) => b.addEventListener('click', () => Keyboard.setMode(b.dataset.mode)));

// ------------------------------------------------------------------ iPhone の音（serve-web の /audio.bin を AudioWorklet で鳴らす）
const Sound = {
  wanted: store.get('yubisaki.sound', 'off') === 'on',
  ctx: null, node: null, gain: null, running: false, abort: null, available: true,
  gen: 0,  // 映像と同じく、切る → つなぐ が続いても古い読み込みが残らないように
  peak: 0, packets: 0,  // メーター用。直近 0.25 秒に iPhone から届いた音の最大値と包みの数

  async ensureContext() {
    if (this.ctx) { if (this.ctx.state === 'suspended') await this.ctx.resume(); return true; }
    try {
      const ctx = new AudioContext({ sampleRate: 48000, latencyHint: 'interactive' });
      await ctx.audioWorklet.addModule('/audio-worklet.js');
      const node = new AudioWorkletNode(ctx, 'pcm-player', { numberOfInputs: 0, outputChannelCount: [2] });
      const gain = ctx.createGain();
      gain.gain.value = Number(els.soundVol.value);
      node.connect(gain).connect(ctx.destination);
      await ctx.resume();
      Object.assign(this, { ctx, node, gain });
      return true;
    } catch (e) {
      console.warn('sound:', e);
      toast('音を鳴らす準備ができませんでした: ' + e.message);
      return false;
    }
  },

  async toggle() {
    if (this.wanted) {
      this.wanted = false;
      store.set('yubisaki.sound', 'off');
      this.stop();
      if (this.ctx) { try { await this.ctx.close(); } catch (_) {} this.ctx = this.node = this.gain = null; }
    } else {
      this.wanted = true;
      store.set('yubisaki.sound', 'on');
      if (await this.ensureContext()) this.start();
    }
    if (state) this.render(state);
  },

  start() {
    if (!this.wanted || this.running || !state || state.phase !== 'live' || !state.audio) return;
    if (!this.ctx) return;  // 前回オンだったときは、最初のクリックで用意する（ブラウザは操作なしで音を出させない）
    this.running = true;
    this.abort = new AbortController();
    this.loop(++this.gen, this.abort.signal);
  },

  stop() {
    if (!this.running) return;
    this.running = false;
    this.gen++;
    this.abort?.abort();
    this.node?.port.postMessage('reset');
  },

  alive(gen) { return this.running && gen === this.gen; },

  async loop(gen, signal) {
    while (this.alive(gen)) {
      try { await this.pump(gen, signal); } catch (e) { if (!this.alive(gen)) return; console.warn('sound stream:', e); }
      if (this.alive(gen)) await sleep(1200);
    }
  },

  async pump(gen, signal) {
    const resp = await fetch('/sw/audio.bin', { cache: 'no-store', signal });
    if (!resp.ok) throw new Error('audio HTTP ' + resp.status);
    const reader = resp.body.getReader();
    let buf = new Uint8Array(0);
    while (this.alive(gen)) {
      const { value, done } = await reader.read();
      if (done) return;
      if (!this.alive(gen)) { reader.cancel().catch(() => {}); return; }
      const merged = new Uint8Array(buf.length + value.length);
      merged.set(buf); merged.set(value, buf.length);
      buf = merged;
      // 4 バイト（長さ・ビッグエンディアン）＋ PCM の並び
      while (buf.length >= 4) {
        const len = ((buf[0] << 24) | (buf[1] << 16) | (buf[2] << 8) | buf[3]) >>> 0;
        if (buf.length < 4 + len) break;
        const pcm = buf.slice(4, 4 + len);
        buf = buf.subarray(4 + len);
        if (pcm.length < 4) continue;
        const samples = new Int16Array(pcm.buffer);
        let p = this.peak;
        for (let i = 0; i < samples.length; i += 4) { const v = samples[i] < 0 ? -samples[i] : samples[i]; if (v > p) p = v; }
        this.peak = p;
        this.packets++;
        this.node.port.postMessage(pcm.buffer, [pcm.buffer]);
      }
    }
  },

  // 届いている音の大きさを見せる。「メーターは動くのに聞こえない」なら PC 側、「動かない」なら iPhone 側の問題とわかる
  meter() {
    if (!this.running) { els.soundMeter.style.width = '0%'; els.soundMeterText.textContent = 'iPhone から: —'; return; }
    const level = Math.min(1, Math.sqrt(this.peak / 32768) * 1.15);
    els.soundMeter.style.width = (level * 100).toFixed(0) + '%';
    els.soundMeterText.textContent = this.packets === 0 ? 'iPhone から届いていません'
      : this.peak < 40 ? 'iPhone は無音です' : 'iPhone の音が届いています';
    this.peak = 0;
    this.packets = 0;
  },

  // PC 側だけで短い音を鳴らす（iPhone は関係なし）。これが聞こえなければ、PC かブラウザの音が出ていない
  async testTone() {
    if (!(await this.ensureContext())) return;
    const ctx = this.ctx, t = ctx.currentTime + 0.02;
    const osc = ctx.createOscillator(), env = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(660, t);
    osc.frequency.setValueAtTime(880, t + 0.16);
    env.gain.setValueAtTime(0, t);
    env.gain.linearRampToValueAtTime(0.35, t + 0.02);
    env.gain.setValueAtTime(0.35, t + 0.3);
    env.gain.linearRampToValueAtTime(0, t + 0.36);
    osc.connect(env).connect(this.gain);
    osc.start(t);
    osc.stop(t + 0.4);
  },

  render(s) {
    const live = s.phase === 'live';
    const waiting = this.wanted && !this.ctx;
    els.soundCheck.hidden = !this.wanted;
    els.soundBtn.disabled = !s.audio;
    els.soundBtn.setAttribute('aria-pressed', String(this.wanted && !!this.ctx));
    els.soundBtn.dataset.waiting = String(waiting);
    els.soundLabel.textContent = !s.audio ? '音は使えません（PyAV がありません）'
      : waiting ? 'クリックで音を再開'
      : this.wanted ? (live ? 'iPhone の音を再生中' : 'つないだら音を流します')
      : 'iPhone の音を聞く';
    els.soundVol.disabled = !this.wanted;
  },
};

function resumeSound() {
  Sound.ensureContext().then((ok) => { if (ok) Sound.start(); if (state) Sound.render(state); });
}
els.soundBtn.addEventListener('click', () => {
  if (Sound.wanted && !Sound.ctx) { resumeSound(); return; }
  Sound.toggle();
});
// 前回「音を聞く」にしていたら、ページの最初のクリックかキーで再開する（ブラウザは操作なしで音を出させない）
['pointerdown', 'keydown'].forEach((type) => document.addEventListener(type, (ev) => {
  if (ev.target === els.soundBtn || !Sound.wanted || Sound.ctx) return;
  resumeSound();
}, true));
els.soundTest.addEventListener('click', () => Sound.testTone());
setInterval(() => Live.nudge(), 3000);
setInterval(() => Sound.meter(), 250);
els.soundVol.value = store.get('yubisaki.volume', '0.8');
els.soundVol.addEventListener('input', () => {
  store.set('yubisaki.volume', els.soundVol.value);
  if (Sound.gain) Sound.gain.gain.value = Number(els.soundVol.value);
});

// ------------------------------------------------------------------ パネルからの操作
let sendQ = Promise.resolve();
function sendTouch(type, nx, ny) {
  const body = JSON.stringify({ type, nx, ny });
  sendQ = sendQ.then(() => fetch('/api/touch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body }))
    .catch(() => {});
}

(function bindPointer() {
  const c = els.canvas;
  let down = false, pendingMove = null, moveScheduled = false;
  const norm = (ev) => {
    const r = c.getBoundingClientRect();
    return [Math.min(Math.max((ev.clientX - r.left) / r.width, 0), 1), Math.min(Math.max((ev.clientY - r.top) / r.height, 0), 1)];
  };
  c.addEventListener('pointerdown', (ev) => {
    if (!state || state.phase !== 'live' || ev.button !== 0) return;
    ev.preventDefault();
    c.focus({ preventScroll: true });  // 画面を選ぶと、PC のキーボードが iPhone に届くようになる
    c.setPointerCapture(ev.pointerId);
    down = true;
    sendTouch('contact', ...norm(ev));
  });
  c.addEventListener('pointermove', (ev) => {
    if (!down) return;
    pendingMove = norm(ev);
    if (!moveScheduled) {
      moveScheduled = true;
      requestAnimationFrame(() => { moveScheduled = false; if (down && pendingMove) sendTouch('contact', ...pendingMove); });
    }
  });
  const up = (ev) => {
    if (!down) return;
    down = false;
    sendTouch('release', ...norm(ev));
  };
  c.addEventListener('pointerup', up);
  c.addEventListener('pointercancel', up);
  c.addEventListener('contextmenu', (ev) => ev.preventDefault());
})();

els.connectBtn.addEventListener('click', async () => {
  els.connectBtn.disabled = true;
  await act('POST', 'connect', {});
});
els.disconnectBtn.addEventListener('click', () => act('POST', 'disconnect', {}));
els.statusTimer.addEventListener('click', async () => {
  const r = await act('POST', 'heartbeat', { visible: true });
  if (r) { idleLeft = r.idle_left; renderTimer(); toast('自動で切るまでの時間を戻しました', true); }
});
els.statusTimer.title = 'クリックで時間を戻す';
els.autoToggle.addEventListener('change', async () => {
  const on = els.autoToggle.checked;
  const r = await act('POST', 'settings', { auto_disconnect: on });
  if (r) { render(r); toast(on ? '操作がなければ自動で切ります' : '自動で切らないようにしました。終わったら「切る」を押してください', true); }
  else if (state) renderAuto(state);
});

document.querySelectorAll('.hw-btn').forEach((b) => b.addEventListener('click', () => act('POST', 'button', { name: b.dataset.button })));
document.querySelectorAll('.key-chip').forEach((b) => b.addEventListener('click', () => act('POST', 'key', { name: b.dataset.key, count: 1 })));
els.kbForm.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const text = els.kbText.value;
  if (!text) return;
  const r = await act('POST', 'type', { text });
  if (r) els.kbText.value = '';
});
document.querySelectorAll('[data-setup]').forEach((b) => b.addEventListener('click', async () => {
  b.disabled = true;
  const r = await act('POST', 'setup/' + b.dataset.setup, {});
  if (r) toast('できました ' + (r.result || ''), true);
  b.disabled = false;
}));

// ?demo はつないだあとの見た目を偽の状態で見せる（iPhone なしで見た目を確かめる用。操作は送らない）
function demo() {
  Live.start = () => {};
  Live.frames = 1;
  const c = els.canvas, g = c.getContext('2d');
  c.width = 1179; c.height = 2556;
  const grad = g.createLinearGradient(0, 0, 0, c.height);
  grad.addColorStop(0, '#2B3A67'); grad.addColorStop(1, '#C96B6B');
  g.fillStyle = grad; g.fillRect(0, 0, c.width, c.height);
  g.fillStyle = 'rgba(255,255,255,0.92)';
  g.font = '700 150px sans-serif'; g.textAlign = 'center';
  g.fillText('9:41', c.width / 2, 520);
  for (let i = 0; i < 24; i++) {
    g.fillStyle = `hsl(${i * 37 % 360} 60% 62%)`;
    const x = 95 + (i % 4) * 270, y = 820 + Math.floor(i / 4) * 300;
    g.beginPath(); g.roundRect(x, y, 180, 180, 42); g.fill();
  }
  const now = Date.now() / 1000;
  render({ phase: 'live', message: 'つながっています。画面を映しています', device: { name: 'iPhone', model: 'iPhone 14 Pro', ios: '27.2', via: 'USB', trusted: true },
    devmode: true, ddi: true, live_since: now - 120, auto_disconnect: true, idle_left: 512, idle_limit: 600,
    busy: 'タップ', busy_by: 'claude', busy_label: 'Claude', input_mode: 'ja', audio: true, setup_running: null, shot_size: [600, 1301] });
  renderHistory([
    { id: 1, t: now - 90, source: 'claude', action: 'screenshot', text: 'スクショ 600×1301' },
    { id: 2, t: now - 70, source: 'codex', label: 'Codex', action: 'launch', text: 'com.apple.Preferences を開いた' },
    { id: 3, t: now - 40, source: 'panel', action: 'drag', text: 'スワイプ', nx: 0.5, ny: 0.8, nx2: 0.5, ny2: 0.3 },
    { id: 4, t: now - 30, source: 'panel', action: 'input_mode', text: '入力を「かな」に' },
    { id: 5, t: now - 20, source: 'claude', action: 'type', text: '入力（貼り付け）「こんにちは」' },
  ]);
  const show = () => {
    addLog({ id: 6, t: Date.now() / 1000, source: 'claude', action: 'tap', text: 'タップ（312, 540）', nx: 0.52, ny: 0.415 });
    addLog({ id: 7, t: Date.now() / 1000, source: 'codex', label: 'Codex', action: 'tap', text: 'タップ（120, 900）', nx: 0.2, ny: 0.69 });
    addLog({ id: 8, t: Date.now() / 1000, source: 'panel', action: 'drag', text: 'スワイプ', nx: 0.3, ny: 0.75, nx2: 0.7, ny2: 0.62 });
  };
  show();
  setInterval(show, 2500);
}

const params = new URLSearchParams(location.search);
if (params.has('demo')) {
  demo();
} else if (params.has('static')) {
  // ?static は 1 回だけ読んで終わる（ヘッドレスのブラウザで見た目を撮るとき用。SSE を開くと撮影が終わらない）
  Promise.all([api('GET', 'state'), api('GET', 'history')]).then(([s, h]) => { render(s); renderHistory(h); });
} else {
  listen();
}
