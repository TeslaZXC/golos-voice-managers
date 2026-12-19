// Уведомления о звонках обзвона: видны на любой странице, пока робот звонит
import { $, el, btn, api, withM, many, S } from "./core.js";
import { openCall } from "./board.js";

const DOING = { dialing: "Набираю номер", ringing: "Гудки, ждём ответа", answered: "Трубку взяли", talking: "Разговор" };
const STAY = 8000;      // столько висит итог звонка
const cards = new Map(), closed = new Set(), met = new Set();      // на экране, закрытые, замеченные живыми
const FIRST = ["talking", "answered", "ended", "ringing", "dialing"];      // кому достанется свободное место
// на «Обзвоне» живые звонки и так перед глазами, там показываем только итоги
const board = () => !$("#p-people").hidden;
const room = () => board() || matchMedia("(max-width:980px)").matches ? 1 : 3;
let timer = null;

function drop(id) {
  closed.add(id);
  cards.get(id)?.remove();
  cards.delete(id);
}

function draw(c) {
  let n = cards.get(c.id);
  if (!n) {
    n = el("article", { className: "toast glass" });
    cards.set(c.id, n);
    $("#toasts").insertBefore(n, $("#toasts-more"));
  }
  const over = c.state === "ended", key = c.state + c.said?.text + c.stage;
  if (n.dataset.key === key) return;
  Object.assign(n.dataset, { key, state: over ? (c.call_id ? "done" : "miss") : c.state });
  const close = btn("×", () => drop(c.id), "toast-x");
  close.setAttribute("aria-label", "Скрыть уведомление");
  n.replaceChildren(el("i", { className: "pulse" }),
    el("div", {}, el("b", { textContent: c.name || c.phone }), el("small", { textContent: [c.name && c.phone, c.sim && "имитация"].filter(Boolean).join(", ") }),
      el("p", { className: "now", textContent: over ? c.stage || c.reason : DOING[c.state] }),
      (over ? c.summary : c.said?.text) && el("p", { textContent: over ? c.summary : c.said.text }),
      over && c.call_id && btn("Открыть разговор", () => { drop(c.id); openCall(c.call_id); }, "link")),
    close);
  if (over) {
    dispatchEvent(new Event("called"));
    const wait = () => setTimeout(() => n.matches(":hover,:focus-within") ? wait() : drop(c.id), STAY);      // читают: не убираем
    wait();
  }
}

async function look() {
  timer = null;
  const m = S.m;
  let r;
  try { r = await api(withM("dialer/live")); } catch { timer ??= setTimeout(look, 2000); return; }      // связь моргнула, спросим ещё раз
  if (m !== S.m) return watch();
  if (S.managers.some((x) => x.id === m && x.on !== r.on)) dispatchEvent(new Event("calling"));      // пометка «звонит» у кампании
  for (const c of r.calls) if (c.state !== "ended") met.add(c.id);
  const fit = r.calls.filter((c) => met.has(c.id) && !closed.has(c.id)), free = fit.filter((c) => !cards.has(c.id) && (!board() || c.state === "ended"));
  for (const id of [...cards.keys()]) if (!fit.some((c) => c.id === id)) drop(id);      // звонок убрали вместе с имитацией
  for (const id of [...cards.keys()].slice(room())) { cards.get(id).remove(); cards.delete(id); }      // места стало меньше: покажем позже
  free.sort((a, b) => FIRST.indexOf(a.state) - FIRST.indexOf(b.state));
  for (const c of [...fit.filter((x) => cards.has(x.id)), ...free.slice(0, Math.max(0, room() - cards.size))]) draw(c);
  const rest = r.calls.filter((c) => c.state !== "ended" && !cards.has(c.id)).length;
  $("#toasts-more").hidden = !rest || board();
  $("#toasts-more").textContent = "Ещё " + many(rest, "звонок", "звонка", "звонков");
  if (r.on || free.length || r.calls.some((c) => c.state !== "ended")) timer ??= setTimeout(look, document.hidden ? 5000 : 1000);
}
/** Следить за звонками, пока обзвон включён. Лишний вызов ничего не портит. */
export function watch() { timer ??= setTimeout(look, 0); }
export function quiet() { for (const id of [...cards.keys()]) drop(id); $("#toasts-more").hidden = true; }
