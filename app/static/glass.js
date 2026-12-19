// Преломление по краю стекла, как в толстой линзе. Умеет только Chrome и Edge, в остальных браузерах остаётся обычное размытие. Телефону это тяжело, там стекло простое.
const EDGE = 26, BEND = 46;
const able = !!window.chrome && matchMedia("(min-width:981px)").matches && CSS.supports("backdrop-filter", "url(#x)") && !matchMedia("(prefers-reduced-transparency:reduce),(prefers-contrast:more)").matches;
const NS = "http://www.w3.org/2000/svg";
const node = (tag, props) => { const n = document.createElementNS(NS, tag); for (const k in props) n.setAttribute(k, props[k]); return n; };

// карта смещений: красный — по горизонтали, зелёный — по вертикали, середина (128) — без сдвига
function map(w, h, r) {
  const k = 2, c = document.createElement("canvas"), cw = c.width = Math.ceil(w / k), ch = c.height = Math.ceil(h / k);
  const g = c.getContext("2d"), img = g.createImageData(cw, ch), R = Math.min(r, w / 2, h / 2);
  for (let y = 0; y < ch; y++) for (let x = 0; x < cw; x++) {
    const px = x * k - w / 2, py = y * k - h / 2, qx = Math.abs(px) - (w / 2 - R), qy = Math.abs(py) - (h / 2 - R);
    const ox = Math.max(qx, 0), oy = Math.max(qy, 0), len = Math.hypot(ox, oy);
    const depth = R - len - Math.min(Math.max(qx, qy), 0);      // сколько до края внутрь
    let dx = 0, dy = 0;
    if (depth < EDGE) {
      const f = (1 - Math.max(depth, 0) / EDGE) ** 2;
      if (len > 0) { dx = ox / len * Math.sign(px); dy = oy / len * Math.sign(py); } else if (qx > qy) dx = Math.sign(px); else dy = Math.sign(py);
      dx *= -f; dy *= -f;
    }
    const i = (y * cw + x) * 4;
    img.data[i] = 128 + dx * 127; img.data[i + 1] = 128 + dy * 127; img.data[i + 2] = 128; img.data[i + 3] = 255;
  }
  g.putImageData(img, 0, 0);
  return c.toDataURL();
}

if (able) {
  const svg = node("svg", { width: 0, height: 0, style: "position:absolute", "aria-hidden": "true" });
  document.body.append(svg);
  document.querySelectorAll(".lens").forEach((box, n) => {
    const id = "lens" + n, filter = node("filter", { id, x: 0, y: 0, "color-interpolation-filters": "sRGB", filterUnits: "userSpaceOnUse", primitiveUnits: "userSpaceOnUse" });
    const image = node("feImage", { x: 0, y: 0, preserveAspectRatio: "none", result: "map" });
    filter.append(image, node("feDisplacementMap", { in: "SourceGraphic", in2: "map", scale: BEND, xChannelSelector: "R", yChannelSelector: "G" }));
    svg.append(filter);
    let was = "";
    new ResizeObserver(() => {
      const w = box.offsetWidth, h = box.offsetHeight;
      if (!w || !h || was === w + "x" + h) return;
      was = w + "x" + h;
      for (const t of [filter, image]) { t.setAttribute("width", w); t.setAttribute("height", h); }
      image.setAttribute("href", map(w, h, parseFloat(getComputedStyle(box).borderRadius) || 0));
      box.style.backdropFilter = `blur(10px) url(#${id}) saturate(1.7)`;
    }).observe(box);
  });
}
