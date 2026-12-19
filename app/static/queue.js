// Обзвон: звонки по очереди на стенде и сама очередь контактов
import { $, el, btn, api, withM, fail, when, tel, dim, many, mmss, table, th, empty, dots, S, STATUSES, ACTIONS, REFUSALS } from "./core.js";
import { openCall } from "./board.js";
import { quiet, watch } from "./notify.js";

const SHOWN = 200;
const visible = () => !$("#p-people").hidden && !document.hidden;

// ---------- автообзвон ----------
const PHONE = { dialing: "Набираем", ringing: "Гудки", answered: "Ответил", talking: "Разговор" };
const cards = new Map();      // звонок → его карточка: обновляем на месте, чтобы кнопки не убегали из-под руки
let last = "", now = new Map();      // кто сейчас на линии: контакт → что с ним

function callCard(c) {
  const over = c.state === "ended", key = [c.state, c.said?.text, c.stage, c.summary].join("|");
  let n = cards.get(c.id);
  if (!n) cards.set(c.id, n = el("article", { className: "call" }));
  if (n.dataset.key !== key) {
    Object.assign(n.dataset, { key, state: over ? c.call_id ? "done" : "miss" : c.state });
    const said = over ? c.summary : c.said && (c.said.who === "bot" ? "Робот: " : "Клиент: ") + c.said.text;
    n.replaceChildren(...[el("i", { className: "pulse" }), el("b", { textContent: c.name || c.phone }), el("time"),
      el("span", { textContent: over ? c.stage || c.reason : PHONE[c.state] }), el("p", { textContent: said || (over ? "" : c.phone) }),
      over ? c.call_id && btn("Открыть разговор", () => openCall(c.call_id), "link") : btn("Положить трубку", () => api(`dialer/calls/${c.id}/hangup`, "POST").then(dialer, dialer), "link")].filter(Boolean));
  }
  n.querySelector("time").textContent = c.sec ? mmss(c.sec) : "";
  return n;
}
function live(s) {
  const going = s.calls.filter((c) => c.state !== "ended").length, shown = s.calls.map(callCard), box = $("#live-calls");
  $("#live").hidden = !shown.length;
  $("#live-title").textContent = going ? "Сейчас " + many(going, "звонок", "звонка", "звонков") + (going > 1 ? " сразу" : "") : "Последние звонки";
  for (const [id, n] of cards) if (!shown.includes(n)) { n.remove(); cards.delete(id); }
  shown.forEach((n, i) => { if (box.children[i] !== n) box.insertBefore(n, box.children[i] || null); });
}
function howMany(s) {
  $("#many").replaceChildren(...[1, 2, 3, 5, 10].filter((n) => n <= s.most && (s.most < 5 || n !== 2)).map((n) => {
    const b = el("button", { type: "button", textContent: n, className: n === s.together ? "on" : "" });
    b.setAttribute("aria-pressed", n === s.together);
    b.onclick = () => n !== s.together && act({ on: s.on, together: n });
    return b;
  }));
}
// под свою кампанию стенду нужны свои разговоры: их один раз придумывает нейросеть
function scenes(s) {
  const p = $("#scenes"), own = s.scenes === "own";
  if (p.dataset.busy) return;
  p.hidden = s.scenes === "grain" || s.on;
  p.replaceChildren(own ? "Разговоры на стенде придуманы под эту кампанию" : "Разговоры на стенде пока общие",
    btn(own ? "Придумать другие" : "Придумать под эту кампанию", async () => {
      p.dataset.busy = "1";
      p.replaceChildren("Придумываю разговоры, это до минуты…");
      let text;
      try { const r = await api(withM("dialer/scenes"), "POST"); text = `Придумано разговоров: ${r.count}. Стоило ${r.rub.toLocaleString("ru", { maximumFractionDigits: 2 })} ₽`; } catch (e) { text = e.message; }
      p.replaceChildren(text);
      setTimeout(() => { delete p.dataset.busy; again(); }, 6000);
    }, "link"));
}
async function act(body) {
  $("#dialer-err").textContent = "";
  try { await api(withM("dialer"), "POST", body); } catch (e) { $("#dialer-err").textContent = e.message; }
  watch();
  await dialer();
}

let poll = null;
async function dialer() {
  let s;
  try { s = await api(withM("dialer")); } catch (e) {
    $("#dialer-err").textContent = e.message;
    clearTimeout(poll);
    poll = setTimeout(again, 2500);
    return;
  }
  if (S.managers.some((m) => m.id === S.m && m.on !== s.on)) dispatchEvent(new Event("calling"));
  const b = $("#dialer");
  $("#dialer-title").textContent = s.on ? "Идёт обзвон" : "Обзвон остановлен";
  $("#dialer-note").textContent = s.on ? "Это стенд: разговоры разыгрываются, на настоящие номера звонков нет"
    : s.note || "Робот обзвонит очередь на стенде: увидите разговоры, уведомления и итоги. На настоящие номера звонков не будет." + (s.total ? "" : " Очередь пустая, поэтому возьмёт учебные номера.");
  b.textContent = s.on ? "Остановить" : "Начать обзвон";
  b.className = s.on ? "main stop" : "main";
  b.disabled = false;
  $("#sim-drop").hidden = !s.pretended || s.on;
  b.onclick = async () => {
    b.disabled = true;
    await act({ on: !s.on });
    contacts();
  };
  howMany(s);
  scenes(s);
  $("#counts").replaceWith(Object.assign(dots([["Всего номеров", s.total], ["В очереди", s.waiting], s.calls.some((c) => c.state !== "ended") ? ["Звоним сейчас", s.calls.filter((c) => c.state !== "ended").length] : ["Можно звонить сейчас", s.now], ["Разговор состоялся", s.done], ["Отказались", s.refused]]), { id: "counts", className: "dots tiles" }));
  live(s);
  now = new Map(s.calls.filter((c) => c.state !== "ended" && c.contact_id).map((c) => [c.contact_id, c.state]));
  const key = JSON.stringify([s.total, s.waiting, s.done, s.refused, s.calls.map((c) => c.state === "ended" && c.stage)]);
  if (last && key !== last) contacts();
  else document.querySelectorAll("#queue-list [data-id]").forEach((n) => n.draw());
  last = key;
  clearTimeout(poll);      // пока звонят, смотрим каждую секунду
  poll = setTimeout(again, s.calls.some((c) => c.state !== "ended") ? 1000 : 2500);
}
const again = () => visible() ? dialer() : (poll = setTimeout(again, 2500));

$("#sim-drop").onclick = async () => {
  if (!confirm("Убрать звонки и карточки, созданные имитацией? Очередь станет такой, какой была до неё.")) return;
  try { await api(withM("dialer/sim"), "DELETE"); quiet(); } catch (e) { $("#dialer-err").textContent = e.message; }
  refresh();
};

// ---------- очередь ----------
const report = (text, bad) => { $("#import-note").textContent = text; $("#import-note").className = bad ? "err" : ""; };
async function past(c, row) {
  if (row.nextSibling?.dataset.past) return row.nextSibling.remove();
  const list = await api(`contacts/${c.id}/history`);
  const outcome = async (status) => {
    try { await api(`contacts/${c.id}/event`, "POST", { event_id: crypto.randomUUID(), status }); contacts(); } catch (e) { report(e.message, true); }
  };
  const calls = list.map((h) => el("li", {}, btn(when(h.started), () => openCall(h.id), "link"), " " + [h.stage, h.summary || h.reason].filter(Boolean).join(". ")));
  const about = [c.consent && "Согласие: " + c.consent, c.tz && "Часовой пояс: " + c.tz, c.note && "Заметка: " + c.note].filter(Boolean);
  const more = el("tr", {}, el("td", { colSpan: 5 }, el("ul", { className: "past" },
    about.map((textContent) => el("li", { textContent })), calls.length ? calls : el("li", { textContent: "Разговоров ещё не было" }),
    !hard(c) && !training(c) && el("li", { className: "save" }, "Отметить вручную:", btn("Занято", () => outcome("busy"), "link"), btn("Не ответил", () => outcome("no_answer"), "link")))));
  more.dataset.past = "1";
  row.after(more);
}
const training = (c) => c.id.startsWith("sim-");
const hard = (c) => ["Отказ", "Номер", "Нет согласия"].some((x) => c.blocked.startsWith(x));
// что с контактом дальше: сначала запреты, потом назначенное время, потом решение по итогу разговора
function ahead(c) {
  if (c.refusal !== "active") return [REFUSALS[c.refusal], "Больше не звоним"];
  if (hard(c)) return [c.blocked];
  if (training(c) && c.status === "queued") return ["Ждёт имитации"];
  if (!c.next_at) return [ACTIONS[c.action] || "Звонить не нужно"];
  const later = c.next_at > Date.now() / 1000;
  if (later) return [ACTIONS[c.action] || "Повторить звонок", when(c.next_at)];
  return [c.blocked && !training(c) ? c.blocked : "Можно звонить"];
}
async function contacts() {
  const box = $("#queue-list");
  let list;
  try { list = await api(withM("contacts")); } catch (e) { return fail(box, e); }
  if (!list.length) return box.replaceChildren(empty("Номеров пока нет. Загрузите таблицу или добавьте номер вручную."));
  const drop = async (c) => {
    if (!confirm(`Удалить контакт ${c.name || c.phone}?`)) return;
    await api("contacts/" + c.id, "DELETE");
    contacts();
  };
  box.replaceChildren(table(["Контакт", "Дозвон", "Этап", "Что дальше", ""].map((t) => th(t)), list.slice(0, SHOWN).map((c) => {
    const call = btn("Пробный звонок", () => { S.contact = c; location.hash = "#talk"; }, "link");
    call.disabled = hard(c);
    const status = el("td"), next = el("td"), [what, time] = ahead(c);
    const row = el("tr", {},
      el("td", {}, el("b", { textContent: c.name || "Без названия" }), dim(tel(c.phone) + (training(c) ? ", учебный" : ""))),
      status, el("td", { textContent: c.stage || "—", className: c.stage ? "" : "none" }), next,
      el("td", { className: "acts" }, call, btn("История", () => past(c, row), "link"), btn("Удалить", () => drop(c), "link")));
    row.dataset.id = c.id;
    let was;
    row.draw = () => {      // звонок идёт прямо сейчас: это важнее прошлого состояния
      const state = now.get(c.id);
      if (state === was && was !== undefined) return;
      was = state || null;
      status.replaceChildren(...[state ? el("span", { className: "on-line" }, el("i", { className: "pulse" }), PHONE[state]) : STATUSES[c.status], c.attempts && dim("попыток: " + c.attempts)].filter(Boolean));
      status.dataset.state = state || "";
      next.replaceChildren(...(state ? ["Идёт звонок"] : [what, time && dim(time)].filter(Boolean)));
    };
    row.draw();
    return row;
  })));
  if (list.length > SHOWN) box.append(el("p", { className: "hint", textContent: `Показаны первые ${SHOWN} из ${list.length.toLocaleString("ru")}, в порядке очереди` }));
}
const told = (r) => {
  const bad = r.bad.slice(0, 8).map((b) => `${b.line} (${b.why})`).join(", ") + (r.bad.length > 8 ? "…" : "");
  report(`Добавлено: ${r.added}. Уже были: ${r.doubles}.` + (r.bad.length ? ` Не приняты строки: ${bad}` : ""), r.bad.length && !r.added);
};
const refresh = () => { contacts(); dialer(); };
$("#csv").onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  try { told(await api(withM("contacts"), "POST", new Blob([file], { type: "text/csv" }))); refresh(); } catch (err) { report(err.message, true); }
  e.target.value = "";
};
$("#add-open").onclick = (e) => {
  const open = $("#add").hidden;
  $("#add").hidden = !open;
  e.target.setAttribute("aria-expanded", open);
  if (open) $("#add").phone.focus();
};
$("#add").onsubmit = async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    const r = await api(withM("contacts"), "POST", Object.fromEntries(new FormData(f)));
    told(r);
    if (r.added) f.reset();
    refresh();
  } catch (err) { report(err.message, true); }
};
const SAMPLE = "\ufeffПредприятие;Телефон;Часовой пояс;Согласие;Заметка\nООО Пример;+79120000000;МСК+2;договор от 01.12.2026;сеет пшеницу\n";
$("#sample").href = URL.createObjectURL(new Blob([SAMPLE], { type: "text/csv" }));

export function queue() {
  last = "";
  for (const n of cards.values()) n.remove();
  cards.clear();
  contacts();
  dialer();
}
