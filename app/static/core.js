// Общее для всех экранов
export const $ = (s, root = document) => root.querySelector(s);
export const el = (tag, props = {}, ...kids) => {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  return n;
};
export const btn = (text, onclick, className = "small") => el("button", { type: "button", textContent: text, onclick, className });

export const S = { m: localStorage.campaign || "default", manager: {}, managers: [], voices: [], services: [], nets: [], keys: {}, ears: [], bestEar: "", talk: null, contact: null };

export async function api(url, method = "GET", body) {
  const raw = body instanceof Blob;
  const r = await fetch("api/" + url, {
    method, body: body === undefined || raw ? body : JSON.stringify(body),
    headers: body === undefined ? {} : { "Content-Type": raw ? "text/csv" : "application/json" } });
  if (r.status === 401) { location.reload(); throw new Error("Нужно войти заново"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Сервер не ответил");
  return data;
}
export const withM = (url) => url + (url.includes("?") ? "&" : "?") + "m=" + encodeURIComponent(S.m);
export const save = async (patch) => { S.manager = (await api(withM("manager"), "PUT", patch)).manager; return S.manager; };

export const sec = (ms) => (ms / 1000).toFixed(1).replace(".", ",") + " с";
export const p90 = (a) => a.length ? [...a].sort((x, y) => x - y)[Math.ceil(a.length * 0.9) - 1] : null;
export const when = (t) => new Date(t * 1000).toLocaleString("ru", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
// 1 звонок, 2 звонка, 5 звонков
export const many = (n, one, few, lot) => n + " " + (n % 10 === 1 && n % 100 !== 11 ? one : n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14) ? few : lot);
// российский номер показываем привычно: +7 900 123-45-67
export const tel = (v) => (v || "").replace(/^\+7(\d{3})(\d{3})(\d\d)(\d\d)$/, "+7 $1 $2-$3-$4");
export const mmss = (s) => String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(Math.floor(s % 60)).padStart(2, "0");
export const voiceName = (id) => S.voices.find((v) => v.id === id)?.name || "—";
export const show = (v) => typeof v === "number" ? v.toLocaleString("ru") : v;
// значение столбца: даты по-человечески, числа с пробелами
export const view = (col, v) => col.type === "date" ? new Date(v + "T12:00").toLocaleDateString("ru", { day: "numeric", month: "long", year: "numeric" })
  : col.type === "datetime" ? new Date(v).toLocaleString("ru", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" }) : show(v);
export const download = (blob, name) => {
  const a = el("a", { href: URL.createObjectURL(blob), download: name });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
};
export const fail = (box, e) => box.replaceChildren(el("p", { className: "err", textContent: e.message }));

export const dim = (textContent) => el("span", { className: "dim", textContent });
export const th = (textContent, className = "") => el("th", { textContent, className });
export const table = (head, rows) => el("div", { className: "scroll" }, el("table", {}, head && el("thead", {}, el("tr", {}, head)), el("tbody", {}, rows)));
export const empty = (textContent) => el("p", { className: "empty", textContent });
export const icon = (path) => {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = `<path d="${path}"/>`;
  return s;
};
export const panel = (...kids) => el("div", { className: "panel glass" }, ...kids);
// название и значение
export const dots = (rows) => el("dl", { className: "dots" }, rows.map(([name, value, note, cls = ""]) => el("div", { className: cls },
  el("dt", { textContent: name }), el("dd", {}, value), note && el("p", { className: "hint", textContent: note }))));

export const ACTIONS = { complete: "Готово, звонить не нужно", retry: "Повторить звонок", callback_evening: "Перезвонить вечером", schedule_date: "Перезвонить в дату", manager_review: "Проверить менеджеру" };
export const REFUSALS = { active: "Нет отказа", refused_non_target: "Отказ: нецелевой", refused_do_not_call: "Отказ: не звоните" };
export const STATUSES = { queued: "В очереди", dialing: "Набираем", ringing: "Гудки", answered: "Ответил", busy: "Занято", no_answer: "Не ответил", rejected: "Сбросил", failed: "Сбой" };

export const lineNode = (l, bot) => {
  const who = { bot, user: "Клиент", api: "Система" }[l.who];
  const li = el("li", { className: l.who }, el("b", { textContent: who }), el("span", { textContent: l.text }));
  if (l.raw) li.title = `На слух робот записал: «${l.raw}»`;      // после звонка запись прослушали ещё раз и поправили
  if (l.cut) li.lastChild.append(" ", el("i", { textContent: "(перебили)" }));
  return li;
};
