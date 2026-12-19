// Разговор в браузере: микрофон, воспроизведение, перебивание, замеры
const START = 0.02, TAIL = [0.06, 0.18], FADE = 0.04;   // перебитый робот договаривает слог и гаснет, а не обрывается

export class Talk {
  constructor(on) { this.on = on; this.nodes = []; this.next = 0; this.loud = 0; this.floor = 0.004; this.cushion = 0.03; }

  // Микрофон и звук готовим до соединения: разрешение браузер спросит, пока идут гудки
  async prepare({ headset, room }) {
    this.rate = 24000;
    this.out = new AudioContext();
    this.out.resume();
    // Эхоподавление заодно глушит речь поверх робота, поэтому в наушниках оно выключено
    this.mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: !headset, noiseSuppression: true, voiceIsolation: true, autoGainControl: true, channelCount: 1 } });      // voiceIsolation убирает чужие голоса там, где браузер это умеет
    if (this.over) return this.stop(); // трубку положили, пока браузер спрашивал разрешение
    const track = this.mic.getAudioTracks()[0];
    track.onmute = () => this.on({ type: "mic", ok: false });
    track.onunmute = () => this.on({ type: "mic", ok: true });
    track.onended = () => this.on({ type: "mic", ok: false });
    this.inCtx = new AudioContext({ sampleRate: 16000 });
    await Promise.all([this.inCtx.audioWorklet.addModule("mic.js"), this.out.resume()]);
    if (this.over) return this.stop();
    this.meter = new AnalyserNode(this.out, { fftSize: 512 });
    this.wave = new Float32Array(512);
    this.ears = new AnalyserNode(this.inCtx, { fftSize: 256, smoothingTimeConstant: 0.7 });      // только для рисунка вокруг лица
    this.mouth = this.fresh();
    if (room) fetch(`audio/room/${room}/${this.rate}`).then((r) => r.ok ? r.arrayBuffer() : Promise.reject()).then((b) => this.out.decodeAudioData(b))
      .then((b) => { this.air = b; if (this.ready) this.breathe(); }).catch(() => {});      // без фона разговор всё равно пойдёт
  }

  // фон комнаты: в живом разговоре между фразами не бывает мёртвой тишины
  breathe() {
    if (!this.air || this.over || this.humming) return;
    const g = new GainNode(this.out, { gain: 0 }), n = this.humming = new AudioBufferSourceNode(this.out, { buffer: this.air, loop: true });
    n.connect(g).connect(this.out.destination);
    g.gain.linearRampToValueAtTime(1, this.out.currentTime + 0.4);
    n.start();
  }

  // «угу», пока человек рассказывает: мимо очереди ответа, чтобы не сбить ни замеры, ни перебивание
  // reply — робот отозвался перед ответом: ответ начнётся сразу после этого слова
  nod(text, reply) {
    const raw = Uint8Array.from(atob(text), (c) => c.charCodeAt(0)), n = new AudioBufferSourceNode(this.out, { buffer: this.sound(raw.buffer) });
    n.connect(this.out.destination);
    if (!reply) return n.start();
    const t = this.out.currentTime, at = Math.max(t, this.next, this.fading || 0);
    n.start(at);
    this.after = at + n.buffer.duration;
    if (this.waiting && this.lastLoud) this.metric("latency_ms", this.since(at - t));
  }

  // сколько прошло от последнего слова человека до звука, который начнётся через sec
  since(sec) { return performance.now() - this.lastLoud + (sec + (this.out.outputLatency || 0)) * 1000; }

  dial(query) {
    this.query = query;
    this.connect(3);
  }

  // громкость по частотам для рисунка: кто сейчас говорит, тот и светится
  spectrum(into, mine) {
    const from = mine ? this.ears : this.meter;
    if (from && (mine ? !this.muted : this.playing)) from.getByteFrequencyData(into); else into.fill(0);
    return into;
  }

  // гудки вызова, пока соединяемся: 425 Гц, как в обычном телефоне, с мягкими краями
  ring() {
    const out = this.out, gain = new GainNode(out, { gain: 0 }), o = new OscillatorNode(out, { type: "sine", frequency: 425 });
    o.connect(gain).connect(out.destination);
    o.start();
    let t = out.currentTime + 0.05;
    const plan = () => {
      for (; t < out.currentTime + 4; t += 2.4) {
        gain.gain.setValueAtTime(0, t);
        gain.gain.linearRampToValueAtTime(0.06, t + 0.04);
        gain.gain.setValueAtTime(0.06, t + 0.9);
        gain.gain.linearRampToValueAtTime(0, t + 0.98);
      }
    };
    plan();
    const timer = setInterval(plan, 1000);
    return () => {      // робот взял слово: гудок гаснет, а не щёлкает
      clearInterval(timer);
      if (out.state === "closed") return;
      gain.gain.cancelScheduledValues(0);
      gain.gain.setTargetAtTime(0, out.currentTime, 0.03);
      o.stop(out.currentTime + 0.3);
    };
  }

  // соединение может зависнуть в дороге (мобильная сеть, VPN): дольше пяти секунд не ждём и набираем ещё раз, гудки продолжаются
  connect(retries) {
    let opened = false;
    const ws = this.ws = new WebSocket(new URL(this.query, document.baseURI.replace(/^http/, "ws"))), stuck = setTimeout(() => ws.close(), 5000);
    ws.binaryType = "arraybuffer";
    ws.onmessage = (e) => typeof e.data === "string" ? this.event(JSON.parse(e.data)) : this.play(e.data);
    ws.onopen = () => { opened = true; clearTimeout(stuck); };
    ws.onclose = () => {
      clearTimeout(stuck);
      if (!opened && !this.over && retries) setTimeout(() => this.over || this.connect(retries - 1), 500); else this.stop();
    };
  }

  event(m) {
    if (m.type === "ready") {
      this.ready = true;
      this.breathe();
      this.worklet = new AudioWorkletNode(this.inCtx, "mic");
      this.worklet.port.onmessage = (e) => this.frame(e.data);
      const voice = this.inCtx.createMediaStreamSource(this.mic);
      voice.connect(this.worklet);
      voice.connect(this.ears);
      // без выхода браузер может не запускать обработчик; сам он ничего не играет
      this.worklet.connect(this.inCtx.destination);
    }
    if (m.type === "interrupted" && this.playing && !this.fading) {
      const heard = Math.max(this.loud ? performance.now() - this.loudFrom : 0, m.after || 0);
      this.metric("barge_ms", heard + this.soften() * 1000);
      this.waiting = true;
    }
    if (m.type === "nod") return this.nod(m.pcm, m.reply);
    if (m.type === "echo") this.mic.getAudioTracks()[0].applyConstraints({ echoCancellation: true, noiseSuppression: true, voiceIsolation: true, autoGainControl: true }).catch(() => {});      // наушников на самом деле нет
    this.on(m);
  }

  get playing() { return this.nodes.length > 0 && this.out.currentTime < this.next; }

  frame(buf) {
    if (this.ws.readyState !== 1) return;
    // без звука шлём тишину: сервер видит, что линия жива, и сбросит звонок только по своему правилу тишины
    if (this.muted) { this.userLevel = 0; return this.ws.send(new ArrayBuffer(buf.byteLength)); }
    this.ws.send(buf);
    let sum = 0;
    for (const s of new Int16Array(buf)) sum += s * s;
    const level = Math.sqrt(sum / 640) / 32768, now = performance.now();
    this.userLevel = level;
    const loud = level > Math.max(START, this.floor * 4);
    if (!loud) this.floor = this.floor * 0.98 + level * 0.02;
    if (loud) {
      if (!this.loud++) this.loudFrom = now - 40;
      this.lastLoud = now;
    } else if (now - (this.lastLoud || 0) > 120) this.loud = 0;
    if (loud && !this.playing && this.out.currentTime > (this.after || 0)) { this.waiting = true; this.after = 0; }
  }

  sound(buf) {
    const pcm = new Int16Array(buf), audio = this.out.createBuffer(1, pcm.length, this.rate), ch = audio.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
    return audio;
  }

  play(buf) {
    const audio = this.sound(buf), t = this.out.currentTime, fresh = !this.playing;
    // звук не успел доехать, и голос запнулся: дальше держим запас побольше, чтобы слова не рвались
    if (fresh && !this.waiting && this.next && t - this.next < 0.4) this.cushion = Math.min(0.15, this.cushion + 0.04);
    const at = Math.max(this.next, this.fading || 0, this.after || 0, t + (fresh ? this.cushion : 0.03));
    if (fresh && this.waiting && this.lastLoud) {      // reply_ms — ответ по делу, latency_ms — первый звук робота, если раньше не было короткого отклика
      this.waiting = false;
      if (!this.after) this.metric("latency_ms", this.since(at - t));
      this.metric("reply_ms", this.since(at - t));
    }
    this.after = 0;
    const node = new AudioBufferSourceNode(this.out, { buffer: audio });
    node.connect(this.mouth);
    node.onended = () => { this.nodes = this.nodes.filter((n) => n !== node); };
    node.start(at);
    node.at = at;
    this.next = at + audio.duration;
    this.nodes.push(node);
  }

  // другой голос со следующего ответа
  swap(id) { if (this.ws?.readyState === 1) this.ws.send(JSON.stringify({ type: "voice", id })); }

  // громкость робота сейчас, для индикатора
  botLevel() {
    if (!this.meter || !this.playing) return 0;
    this.meter.getFloatTimeDomainData(this.wave);
    let sum = 0;
    for (const s of this.wave) sum += s * s;
    return Math.sqrt(sum / this.wave.length);
  }

  // через эту громкость идёт весь голос робота: её и гасим, когда его перебили
  fresh() {
    const g = new GainNode(this.out);
    g.connect(this.out.destination);
    g.connect(this.meter);
    return g;
  }

  // Ищем в ближайших миллисекундах самое тихое место, там голос и заканчивается. Возвращает, через сколько секунд.
  soften() {
    const now = this.out.currentTime, win = 0.02, step = 0.01;
    const power = (t) => {
      const n = this.nodes.find((x) => x.at <= t && t < x.at + x.buffer.duration);
      if (!n) return 0;
      const ch = n.buffer.getChannelData(0), i = Math.floor((t - n.at) * this.rate);
      let sum = 0;
      for (let k = i; k < Math.min(ch.length, i + win * this.rate); k++) sum += ch[k] * ch[k];
      return sum;
    };
    let best = TAIL[0], low = Infinity;
    for (let d = TAIL[0]; d <= TAIL[1]; d += step) { const p = power(now + d); if (p < low) { low = p; best = d; } }
    const end = now + best + win, old = this.mouth, gone = this.nodes;
    old.gain.setValueAtTime(1, end - FADE);
    old.gain.linearRampToValueAtTime(0, end);
    for (const n of gone) { n.onended = null; n.stop(Math.max(end, n.at)); }
    this.nodes = [];
    this.next = 0;
    this.fading = end;
    this.mouth = this.fresh();
    setTimeout(() => { old.disconnect(); this.fading = 0; }, (best + win) * 1000 + 60);
    return best + win;
  }

  clear() {
    for (const n of this.nodes) { n.onended = null; n.stop(); }
    this.nodes = [];
    this.next = 0;
  }

  metric(name, value) {
    value = Math.round(value);
    this.ws.send(JSON.stringify({ type: "metric", name, value }));
    this.on({ type: "metric", name, value });
  }

  stop() {
    this.mic?.getTracks().forEach((t) => t.stop());
    if (this.out) this.clear();
    for (const c of [this.inCtx, this.out]) if (c && c.state !== "closed") c.close();
    if (this.ws?.readyState <= 1) this.ws.close();
    if (this.over) return;
    this.over = true;
    this.on({ type: "closed" });
  }
}
