// Лучи вокруг лица робота: зелёные от его голоса, янтарные от голоса человека
const RAYS = 96, INNER = 0.50, REACH = 0.42, LEAST = 0.012;

export function orb(canvas) {
  const g = canvas.getContext("2d"), half = canvas.width / 2, bins = new Uint8Array(256);
  const now = { bot: new Float32Array(RAYS), me: new Float32Array(RAYS) };
  const still = matchMedia("(prefers-reduced-motion:reduce)");
  let ink = null;
  // голос живёт примерно от 100 до 3500 Гц; рисунок зеркальный, низкие частоты внизу
  const listen = (t, mine) => {
    t.spectrum(bins, mine);
    const last = mine ? 54 : 38, to = now[mine ? "me" : "bot"];
    for (let i = 0; i < RAYS; i++) {
      const k = Math.abs((i / RAYS) * 2 - 1), want = still.matches ? 0 : (bins[2 + Math.round((1 - k) ** 1.4 * last)] / 255) ** 1.6;
      to[i] += (want - to[i]) * (want > to[i] ? 0.5 : 0.16);
    }
  };
  const ring = (levels, color) => {
    g.strokeStyle = color;
    g.beginPath();
    for (let i = 0; i < RAYS; i++) {
      if (levels && levels[i] < 0.02) continue;
      const a = (i / RAYS) * 2 * Math.PI - Math.PI / 2, from = half * INNER, to = from + half * (LEAST + (levels ? levels[i] * REACH : 0));
      g.moveTo(half + Math.cos(a) * from, half + Math.sin(a) * from);
      g.lineTo(half + Math.cos(a) * to, half + Math.sin(a) * to);
    }
    g.stroke();
  };
  const paint = (t) => {
    const css = ink ||= getComputedStyle(canvas);
    g.clearRect(0, 0, canvas.width, canvas.height);
    g.lineWidth = half * 0.016;
    g.lineCap = "round";
    ring(null, css.getPropertyValue("--ray-idle"));
    if (!t) { now.bot.fill(0); now.me.fill(0); return; }
    listen(t, false);
    listen(t, true);
    ring(now.me, css.getPropertyValue("--ray-me"));
    ring(now.bot, css.getPropertyValue("--ray-bot"));
  };
  matchMedia("(prefers-color-scheme:dark)").addEventListener("change", () => paint(null));
  requestAnimationFrame(() => paint(null));
  return paint;
}
