// Результаты (список, доска, таблица, отказы) и журнал
import { $, el, btn, api, withM, download, fail, when, view as human, sec, p90, mmss, tel, lineNode, dim, table, th, empty, icon, panel, S, ACTIONS, REFUSALS } from "./core.js";
import { liveCard } from "./card.js";
import { filters, fits, words, voicesOf, byDay, hour, fate, stageMark, PERIOD, KIND } from "./filters.js";

const toCall = (r) => btn(r.contact?.name || r.contact?.phone || "Пробный звонок", () => openCall(r.call_id), "link");
const num = (c) => c.type === "number" ? "num" : "";

// «Объём, т» → « т»: в карточке число без единицы непонятно
const unit = (c) => c.type === "number" && c.name.includes(", ") ? " " + c.name.split(", ").pop() : "";

// ---------- результаты ----------
const VIEWS = ["list", "board", "table", "refusals"];
let view = VIEWS.includes(localStorage.look) ? localStorage.look : "list", picked = [];
const NEXT = { manager_review: "Проверить менеджеру", back: "Перезвонить", retry: "Повторить звонок", complete: "Готово" };
// «Включён» само по себе непонятно, а рядом есть вариант «Без НДС»: значит, это «НДС включён»
const told = (c, v) => {
  const text = human(c, v) + unit(c), has = (x) => x.toLowerCase().includes(c.name.toLowerCase());
  return c.type === "bool" || c.type === "choice" && c.options.some(has) && !has(text) ? `${c.name} ${text.toLowerCase()}` : text;
};
const goodsOf = (r, rows = 3, cells = 4) => r.items.slice(0, rows).map((i) => S.manager.columns.filter((c) => i.values[c.key]).slice(0, cells).map((c) => told(c, i.values[c.key].value)).join(", ")).filter(Boolean);
// по чему ищем в итогах: контакт, этап, пересказ, слова клиента и всё, что он назвал
const inside = (r) => words([r.contact?.name, r.contact?.phone, r.stage_name, r.summary, r.stage_quote, r.stop_quote,
  ...[...r.items.flatMap((i) => Object.values(i.values)), ...Object.values(r.fields || {})].filter(Boolean).flatMap((c) => [c.value, c.quote])].join(" ")).join(" ");
const sift = filters($("#res-filters"), "Поиск: имя, номер, товар, слова клиента", [PERIOD, { key: "next", name: "Что дальше", all: "Любое действие", list: NEXT }, KIND], () => results());
const suits = (r, f) => fits(f, r.started, r.sim) && (!f.next || (f.next === "back" ? !!r.callback_at : r.action === f.next)) && words(f.q).every((w) => inside(r).includes(w));

// одна строка — один разговор: с кем, чем кончился, что делать дальше
function brief(r) {
  const goods = goodsOf(r, 2);
  return el("button", { type: "button", className: "deal-row", onclick: () => openCall(r.call_id) },
    el("time", { textContent: hour(r.started) }),
    el("span", { className: "whom" }, el("b", { textContent: r.contact?.name || tel(r.contact?.phone) || "Пробный звонок" }), dim([r.contact?.name && tel(r.contact.phone), r.sim && "имитация"].filter(Boolean).join(", "))),
    el("span", { className: "gist" }, ...(goods.length ? goods.map((g) => el("span", { className: "goods", textContent: g })) : [r.summary || "Итога нет"]), r.items.length > 2 && dim(`и ещё ${r.items.length - 2}`)),
    fate(r));
}

function kanban(list) {
  const stages = S.manager.stages.map((s) => ({ ...s, deals: [] })), lost = { key: "", name: "Не определён", deals: [] };
  for (const r of list) (stages.find((s) => s.key === r.stage) || lost).deals.push(r);
  const move = async (id, stage) => {
    try { $("#res-note").textContent = ""; await api("results/" + id, "PATCH", { stage }); } catch (e) { $("#res-note").textContent = e.message; }
    results();
  };
  const deal = (r) => {
    const goods = goodsOf(r, 3, 3);
    const put = el("select", { onchange: (e) => move(r.call_id, e.target.value), title: "Перенести на другой этап" }, el("option", { textContent: "Перенести в…", value: "", disabled: true, selected: true }),
      stages.filter((s) => s.key !== r.stage).map((s) => el("option", { value: s.key, textContent: s.name })));
    put.setAttribute("aria-label", "Перенести на другой этап");
    const n = el("article", { className: "deal", draggable: true }, toCall(r), dim([r.contact?.name && tel(r.contact.phone), when(r.started)].filter(Boolean).join(", ")),
      r.sim && el("span", { className: "flag sim", textContent: "Имитация" }), r.action === "manager_review" && el("span", { className: "flag", textContent: "Проверить" }), r.callback_at && el("p", { textContent: "Перезвонить " + when(r.callback_at) }),
      goods.length ? goods.map((g) => el("span", { className: "goods", textContent: g })) : r.summary && el("p", { textContent: r.summary, title: r.summary }),
      el("label", { className: "put" }, icon("M4 7h11M12 4l3 3-3 3M20 17H9M12 14l-3 3 3 3"), put));
    n.onclick = (e) => { if (!e.target.closest(".put,.link")) openCall(r.call_id); };
    n.ondragstart = (e) => { e.dataTransfer.setData("text/plain", r.call_id); e.dataTransfer.effectAllowed = "move"; n.classList.add("drag"); };
    n.ondragend = () => n.classList.remove("drag");
    return n;
  };
  return el("div", { className: "board" }, [...stages, ...(lost.deals.length ? [lost] : [])].map((s) => {
    const n = el("section", { className: "stage" + (s.deals.length ? "" : " slim") }, el("h3", {}, s.name, el("span", { textContent: s.deals.length })), el("div", { className: "cards" }, s.deals.map(deal)));
    n.dataset.stage = s.key || "-";
    if (s.key) {
      n.ondragover = (e) => { e.preventDefault(); n.classList.add("over"); };
      n.ondragleave = (e) => { if (!n.contains(e.relatedTarget)) n.classList.remove("over"); };
      n.ondrop = (e) => { e.preventDefault(); n.classList.remove("over"); const id = e.dataTransfer.getData("text/plain"); if (id) move(id, s.key); };
    }
    return n;
  }));
}

function sheet(list) {
  const cols = S.manager.columns, fields = S.manager.fields;
  const value = (v, c, more = {}) => el("td", { className: num(c) + (v ? "" : " none"), textContent: v ? human(c, v.value) : "—", title: v?.quote ? `«${v.quote}»` : "", ...more });
  const rows = list.map((r) => el("tbody", { className: "deal-rows", onclick: (e) => { if (!e.target.closest("button") && !String(getSelection())) openCall(r.call_id); } }, (r.items.length ? r.items : [null]).map((item, n, a) => el("tr", { className: n < a.length - 1 ? "same" : "" },
    n ? null : el("td", { rowSpan: a.length }, toCall(r), dim(when(r.started) + (r.sim ? ", имитация" : ""))),
    cols.map((c) => value(item?.values[c.key], c)),
    n ? null : fields.map((c) => value(r.fields?.[c.key], c, { rowSpan: a.length })),
    n ? null : el("td", { rowSpan: a.length }, r.stage_name || "Не определён", dim(ACTIONS[r.action] + (r.callback_at ? ", " + when(r.callback_at) : "")))))));
  const t = table([th("Контакт"), ...cols.map((c) => th(c.name, num(c))), ...fields.map((c) => th(c.name, num(c))), th("Этап и действие")], []);
  $("tbody", t).replaceWith(...rows);      // у каждого разговора своя группа строк: под мышкой подсвечивается целиком
  return t;
}

function refusals(list) {
  return table(["Номер", "Предприятие", "Причина", "Когда", "Запись", ""].map((t) => th(t)), list.map((r) => {
    const quote = r.stop_quote || r.stage_quote;
    return el("tr", {},
      el("td", {}, el("b", { textContent: tel(r.contact?.phone) || "Без номера" })), el("td", { textContent: r.contact?.name || "Пробный звонок" }),
      el("td", { className: "said" }, REFUSALS[r.refusal].replace("Отказ: ", "").replace(/^./, (c) => c.toUpperCase()), quote ? dim(`«${quote}»`) : r.rule ? dim("Правило: " + r.rule) : null),
      el("td", {}, when(r.started), r.sim ? dim("Имитация") : null),
      el("td", {}, r.has_audio ? el("audio", { controls: true, preload: "none", src: "audio/call/" + r.call_id }) : "Нет записи"),
      el("td", { className: "acts" }, btn("Расшифровка", () => openCall(r.call_id), "link")));
  }));
}

export async function results() {
  const box = $("#table"), off = view === "refusals";
  for (const b of $("#view").children) mark(b, b.dataset.v === view);
  let all;
  try { all = (await api(withM("results"))).filter((r) => r.status === "done"); } catch (e) { return fail(box, e); }
  const base = off ? all.filter((r) => r.refusal !== "active") : all, fit = base.filter((r) => suits(r, sift.state));
  funnel(off || view === "board" ? null : fit);
  const list = off || view === "board" || !stage ? fit : fit.filter((r) => (r.stage || "-") === stage);
  picked = list.filter((r) => !r.sim).map((r) => r.call_id);
  for (const b of document.querySelectorAll("[data-export]")) { b.disabled = !picked.length; b.title = picked.length ? "" : "Скачать нечего: имитация в файл не попадает"; }
  $("#res-filters").hidden = !base.length;
  sift.shown(list.length, base.length);
  if (!base.length) return box.replaceChildren(empty(off ? "Отказов нет. Номера тех, кто попросил не звонить, попадут сюда и больше не набираются." : "Разобранных разговоров пока нет. Сделайте пробный звонок или запустите обзвон."));
  if (!list.length) return box.replaceChildren(empty("По этим условиям ничего не нашлось"));
  const was = $(".board", box), at = was && { x: was.scrollLeft, y: new Map([...was.children].map((n) => [n.dataset.stage, $(".cards", n).scrollTop])) };
  box.replaceChildren(...(off ? [panel(refusals(list))] : view === "list" ? byDay(list, (r) => r.started, brief) : [view === "board" ? kanban(list) : panel(sheet(list))]));
  const board = at && $(".board", box);
  if (!board) return;
  board.scrollLeft = at.x;      // карточку перенесли или пришёл звонок: доска остаётся там, где её смотрели
  for (const n of board.children) $(".cards", n).scrollTop = at.y.get(n.dataset.stage) || 0;
}
// воронка одной строкой: этапы по порядку, нажатие оставляет только его
let stage = "";
function funnel(list) {
  const box = $("#funnel");
  box.hidden = !list;
  if (!list) return;
  const all = [...S.manager.stages.map((s) => [s.key, s.name]), ["-", "Не определён"]].map(([k, name]) => [k, name, list.filter((r) => (r.stage || "-") === k).length]).filter((x) => x[2] || x[0] === stage);
  if (!all.some((x) => x[0] === stage)) stage = "";
  box.replaceChildren(...[["", "Все", list.length], ...all].map(([k, name, n]) => {
    const b = el("button", { type: "button", onclick: () => { stage = k; results(); } }, k && k !== "-" ? stageMark(k, name) : name, el("b", { textContent: n }));
    mark(b, k === stage);
    return b;
  }));
}
const mark = (b, on) => { b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); };
$("#view").onclick = (e) => { const b = e.target.closest("button"); if (b) { view = localStorage.look = b.dataset.v; results(); } };
// скачиваем то, что осталось после фильтров; имитация в файл не попадает
for (const b of document.querySelectorAll("[data-export]")) b.onclick = async () => {
  const kind = b.dataset.export, r = await fetch("api/" + withM("export." + kind), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids: picked }) });
  if (!r.ok) { $("#res-note").textContent = "Не получилось собрать файл"; return; }
  download(await r.blob(), `итоги.${kind}`);
};

// ---------- разговор в шторке: открывается с любой страницы ----------
const drawer = $("#sheet");
$("#sheet-close").onclick = () => drawer.close();
drawer.onclick = (e) => { if (e.target === drawer) drawer.close(); };
let refresh = null;      // что обновить под шторкой: в ней могли поправить этап
drawer.onclose = () => { $("#sheet-body").replaceChildren(); if (location.hash.startsWith("#journal/")) history.replaceState(null, "", "#journal"); refresh?.(); refresh = null; };
export async function openCall(id) {
  const body = el("div", { className: "body" });
  $("#sheet-title").textContent = "Разговор";
  $("#sheet-body").replaceChildren(body);
  if (!drawer.open) drawer.showModal();
  refresh = !$("#p-results").hidden ? results : !$("#p-journal").hidden ? journal : null;
  try { await details(await api("calls/" + id), body); } catch (e) { fail(body, e); }
}
async function details(full, body) {
  const c = full, result = el("div");
  $("#sheet-title").textContent = `${full.contact || "Пробный звонок"}, ${when(full.started)}`;
  if (c.has_audio) body.append(el("audio", { controls: true, preload: "none", src: "audio/call/" + c.id }));
  const slow = p90(c.metrics.latency_ms || []), full90 = p90(c.metrics.reply_ms || []), cost = (c.metrics.spent_rub || 0) + (c.metrics.gemini_rub || 0);
  body.append(el("p", { className: "hint", textContent: [c.metrics.sim && "Имитация: этого звонка не было", c.reason, slow && (full90 ? `В 90% случаев робот отзывался быстрее ${sec(slow)}, отвечал по делу быстрее ${sec(full90)}` : "90% ответов быстрее " + sec(slow)), c.metrics.tempo && c.metrics.tempo !== 1 && `Робот говорил на ${Math.round(Math.abs(1 - c.metrics.tempo) * 100)}% ${c.metrics.tempo < 1 ? "медленнее" : "быстрее"} обычного`, cost && `Стоимость ${cost.toLocaleString("ru", { maximumFractionDigits: 2 })} ₽`].filter(Boolean).join(". ") }));
  body.append(result, el("h3", { textContent: "Расшифровка" }),
    el("ol", { className: "lines counted" }, full.transcript.map((l) => lineNode(l, full.config.robot_name))));
  if (full.api_log.length) {
    body.append(el("h3", { textContent: "Запросы во внешние системы" }), table(null, full.api_log.map((a) => el("tr", {},
      el("td", {}, a.name, dim(a.id)), el("td", { textContent: `${a.status}, ${a.ms} мс` }),
      el("td", {}, el("code", { textContent: JSON.stringify(a.request) })), el("td", {}, el("code", { textContent: JSON.stringify(a.response) }))))));
  }
  body.append(btn("Удалить разговор", async () => {
    if (!confirm("Удалить запись, текст и карточку этого разговора? Вернуть их будет нельзя.")) return;
    await api("calls/" + c.id, "DELETE");
    drawer.close();
  }, "link"));
  liveCard(result, c.id);
}
const hunt = filters($("#call-filters"), "Поиск по словам разговора", [PERIOD, { key: "stage", name: "Итог", all: "Любой итог" }, { key: "voice", name: "Голос", all: "Любой голос" }, KIND], () => journal());
// слова запроса внутри найденной реплики выделены
function quote(text, want) {
  const out = [], parts = text.split(/([^\p{L}\p{N}]+)/u);
  for (const p of parts) out.push(p && want.some((w) => p.toLowerCase().replaceAll("ё", "е").includes(w)) ? el("mark", { textContent: p }) : p);
  return el("span", { className: "gist" }, ...out);
}
function talkRow(c) {
  const want = words(hunt.state.q);
  return el("button", { type: "button", className: "deal-row", onclick: () => openCall(c.id) },
    el("time", { textContent: hour(c.started) }),
    el("span", { className: "whom" }, el("b", { textContent: c.contact || "Пробный звонок" }), dim([c.ended ? mmss(c.ended - c.started) : "идёт", c.metrics.sim ? "имитация" : c.voice_name].join(", "))),
    c.hit && want.length ? quote(c.hit, want) : el("span", { className: "gist", textContent: c.summary || c.reason || "" }),
    fate(c));
}
let turn = 0;
export async function journal(openId) {
  const box = $("#calls"), mine = ++turn, f = hunt.state;
  let calls, total;
  try {
    calls = await api(withM("calls" + (f.q ? "?q=" + encodeURIComponent(f.q) : "")));
    total = f.q ? (await api(withM("calls"))) : calls;
  } catch (e) { return fail(box, e); }
  if (mine !== turn) return;      // пока искали, запрос уже поменяли
  hunt.options("voice", voicesOf(total));
  hunt.options("stage", Object.fromEntries([...S.manager.stages.map((s) => [s.key, s.name]), ["-", "Не определён"]].filter(([k]) => total.some((c) => (c.stage || "-") === k))));
  $("#call-filters").hidden = !total.length;
  $("#speed").hidden = true;
  if (!total.length) return box.replaceChildren(empty("Разговоров ещё не было"));
  const list = calls.filter((c) => fits(f, c.started, c.metrics.sim) && (!f.stage || (c.stage || "-") === f.stage) && (!f.voice || c.voice === f.voice));
  hunt.shown(list.length, total.length);
  const real = list.filter((c) => !c.metrics.sim), all = (k) => real.flatMap((c) => c.metrics[k] || []), waits = all("latency_ms"), replies = all("reply_ms"), stops = all("barge_ms");
  const half = (a) => a.length ? sec([...a].sort((x, y) => x - y)[Math.floor(a.length / 2)]) : "—";
  $("#speed").hidden = !waits.length;
  $("#speed").replaceChildren(...[["Ответов робота", waits.length.toLocaleString("ru")], ["Робот отзывается через", half(waits)], ["90% откликов быстрее", waits.length ? sec(p90(waits)) : "—"], replies.length && ["Отвечает по делу через", half(replies)], ["Замолкает при перебивании за", half(stops)]].filter(Boolean)
    .map(([t, v]) => el("div", {}, el("dt", { textContent: t }), el("dd", { textContent: v }))));
  box.replaceChildren(...(list.length ? byDay(list, (c) => c.started, talkRow) : [empty("По этим условиям ничего не нашлось")]));
  if (openId) openCall(openId);
}
