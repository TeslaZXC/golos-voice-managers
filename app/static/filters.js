// Панель фильтров для «Результатов» и «Журнала»: поиск, списки, «Сбросить» и сколько осталось
import { el, btn, voiceName, when, S, ACTIONS } from "./core.js";

const DAY = 86400;
export const PERIOD = { key: "period", name: "Когда", all: "За всё время", list: { 1: "Сегодня", 2: "Со вчера", 7: "За 7 дней", 30: "За 30 дней" } };
export const KIND = { key: "kind", name: "Какие звонки", all: "Все звонки", list: { real: "Настоящие", sim: "Имитация" } };

const midnight = () => new Date().setHours(0, 0, 0, 0) / 1000;
/** Подходит ли запись под период и вид звонка. Остальные условия у каждой страницы свои. */
export const fits = (f, started, sim) => (!f.period || started >= midnight() - (f.period - 1) * DAY) && (!f.kind || (f.kind === "sim") === !!sim);
export const words = (q) => q.toLowerCase().replaceAll("ё", "е").split(/[^\p{L}\p{N}]+/u).filter(Boolean);

/** selects: [{ key, name, all, list }]. changed(asked) вызывается после каждой правки, asked — поменялся ли поиск. */
export function filters(box, placeholder, selects, changed) {
  const state = { q: "", ...Object.fromEntries(selects.map((s) => [s.key, ""])) };
  let typing = null;
  const search = el("input", { type: "search", placeholder });
  search.setAttribute("aria-label", placeholder);
  search.oninput = () => { clearTimeout(typing); typing = setTimeout(() => { state.q = search.value.trim(); changed(true); }, 250); };
  const picks = new Map(selects.map((s) => {
    const n = el("select", { onchange: () => { state[s.key] = n.value; changed(false); } });
    n.setAttribute("aria-label", s.name);
    return [s.key, n];
  }));
  const options = (key, list) => {
    const s = selects.find((x) => x.key === key), n = picks.get(key);
    if (state[key] && !(state[key] in list)) state[key] = "";
    n.replaceChildren(el("option", { value: "", textContent: s.all }), ...Object.entries(list).map(([v, t]) => el("option", { value: v, textContent: t })));
    n.value = state[key];
  };
  for (const s of selects) if (s.list) options(s.key, s.list);
  const note = el("span", { role: "status" });
  const reset = btn("Сбросить", () => { search.value = ""; for (const k in state) state[k] = ""; for (const n of picks.values()) n.value = ""; changed(true); }, "link");
  const found = el("div", { className: "found-note" }, note, reset);
  box.replaceChildren(search, ...picks.values(), found);
  return {
    state, options,
    set(key, value) { state[key] = value; if (picks.has(key)) picks.get(key).value = value; },
    shown(n, total) {
      const on = Object.values(state).some(Boolean);
      for (const p of picks.values()) p.classList.toggle("on", !!p.value);
      reset.hidden = !on;
      note.textContent = on ? `Показано ${n.toLocaleString("ru")} из ${total.toLocaleString("ru")}` : "";
    },
  };
}

/** Голоса, которые встречаются в списке: {номер: имя}. */
export const voicesOf = (list) => Object.fromEntries([...new Set(list.map((c) => c.voice).filter(Boolean))].map((v) => [v, voiceName(v)]).sort((a, b) => a[1].localeCompare(b[1], "ru")));

// «Сегодня», «Вчера», «17 декабря»: по этим заголовкам разложены списки
export function byDay(list, time, draw) {
  const out = new Map(), name = (t) => {
    const ago = Math.floor((midnight() - t) / DAY) + 1;
    return t >= midnight() ? "Сегодня" : ago === 1 ? "Вчера" : new Date(t * 1000).toLocaleDateString("ru", { day: "numeric", month: "long" });
  };
  for (const x of list) { const d = name(time(x)); out.has(d) ? out.get(d).push(x) : out.set(d, [x]); }
  return [...out].map(([d, part]) => el("section", { className: "day panel glass flush" }, el("h2", {}, d, el("small", { textContent: part.length })), part.map(draw)));
}
export const hour = (t) => new Date(t * 1000).toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" });

// чем кончился разговор и что дальше: одинаково в «Результатах» и в «Журнале»
const SOON = { manager_review: "Проверить менеджеру", retry: "Повторить звонок", complete: "Готово" };
export function fate(r) {
  const next = r.callback_at ? "Перезвонить " + when(r.callback_at) : (r.refusal || "active") !== "active" ? "Больше не звоним" : SOON[r.action] || ACTIONS[r.action] || "";
  return el("span", { className: "fate" }, stageMark(r.stage, r.stage_name),
    el("span", { className: r.action === "manager_review" ? "todo" : "dim", textContent: r.status === "processing" ? "Разбирается" : r.status === "error" ? "Разбор не вышел" : next }));
}

// цвет точки у этапа: зелёный — есть товар, жёлтый — вернуться позже, серый — отказ или пусто
export function stageMark(key, name) {
  const s = S.manager.stages.find((x) => x.key === key);
  const tone = !s || s.refusal !== "active" ? "off" : s.action === "complete" || s.items ? "good" : "wait";
  const n = el("span", { className: "badge", textContent: name || s?.name || "Не определён" });
  n.dataset.tone = tone;
  return n;
}

