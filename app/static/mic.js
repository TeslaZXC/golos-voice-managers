// Микрофон: 16 кГц, куски по 40 мс в PCM16
class Mic extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Int16Array(640); this.n = 0; }
  process([input]) {
    const ch = input[0];
    if (ch) for (const s of ch) {
      this.buf[this.n++] = Math.max(-1, Math.min(1, s)) * 32767;
      if (this.n === 640) { this.port.postMessage(this.buf.slice().buffer); this.n = 0; }
    }
    return true;
  }
}
registerProcessor("mic", Mic);
