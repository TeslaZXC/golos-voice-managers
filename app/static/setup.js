// Настройка кампании: всё без кода. Справа видно, в каком разделе вы сейчас
import { $, el, btn, api, withM, save, show, S, ACTIONS, REFUSALS } from "./core.js";

const form = $("#form"), saved = $("#saved");
const TYPES = { text: "Текст", person: "Имя человека", number: "Число", choice: "Варианты", bool: "Да или нет", date: "Дата", datetime: "Дата и время" };
const METHODS = { GET: "GET", POST: "POST", PUT: "PUT", PATCH: "PATCH" };
const OPS = { empty: "не узнали", filled: "узнали", eq: "равно", ne: "не равно", gt: "больше", lt: "меньше", contains: "содержит" };
export let dirty = false;
const touch = () => { dirty = true; saved.textContent = "Есть несохранённые изменения"; saved.className = ""; };

const field = (label, node) => el("label", {}, label, node);
const input = (row, key, props = {}) => el("input", { value: row[key] ?? "", ...props, oninput: (e) => { row[key] = e.target.value; touch(); } });
const pick = (row, key, options, after) => el("select", { onchange: (e) => { row[key] = e.target.value; touch(); after?.(); } },
  Object.entries(options).map(([v, t]) => el("option", { value: v, textContent: t, selected: v === row[key] })));
const tick = (row, key, text) => el("label", { className: "check" },
  el("input", { type: "checkbox", checked: !!row[key], onchange: (e) => { row[key] = e.target.checked; touch(); } }), text);

let rows = {};
function editor(box, list, draw, blank, addText, after) {
  const move = (i, d) => { const [x] = list.splice(i, 1); list.splice(i + d, 0, x); touch(); render(); };
  const render = () => {
    const sets = list.map((row, i) => el("fieldset", {}, draw(row, render), el("div", { className: "tools" },
      i > 0 && btn("Выше", () => move(i, -1), "link"),
      i < list.length - 1 && btn("Ниже", () => move(i, 1), "link"),
      btn("Удалить", () => { list.splice(i, 1); touch(); render(); after?.(); }, "link"))));
    box.replaceChildren(...sets, btn(addText, () => { list.push(blank()); touch(); render(); after?.(); box.children[list.length - 1].querySelector("input,select")?.focus(); }));
  };
  render();
  return render;
}

const drawColumn = (c, render) => [
  el("div", { className: "line" }, field("Что узнать", input(c, "name", { maxLength: 60 })), field("Вид", pick(c, "type", TYPES, render)), tick(c, "required", "Обязательно")),
  c.type === "choice" && field("Варианты через запятую", el("input", {
    value: (c.options || []).join(", "),
    oninput: (e) => { c.options = e.target.value.split(",").map((x) => x.trim()).filter(Boolean); touch(); } })),
  c.type === "number" && el("div", { className: "two" }, field("Обычно от", input(c, "low", { inputMode: "decimal" })), field("до", input(c, "high", { inputMode: "decimal" }))),
  c.type === "number" && el("p", { className: "hint", textContent: "Если назовут другое число, робот переспросит, а карточка уйдёт на проверку" }),
  field("Подсказка роботу", input(c, "hint", { maxLength: 300 }))];
const drawStage = (s) => [
  el("div", { className: "line" }, field("Этап", input(s, "name", { maxLength: 60 })), field("Что делать дальше", pick(s, "action", ACTIONS)), field("Отказ", pick(s, "refusal", REFUSALS))),
  field("Когда выбирать этот этап", input(s, "when", { maxLength: 400 })),
  tick(s, "items", "На этом этапе должна быть заполнена таблица")];
// В правилах выбираем из того, что уже есть в кампании. Ключ новой строки появится после сохранения.
const named = (list) => Object.fromEntries(list.filter((x) => x.key).map((x) => [x.key, x.name]));
const drawRule = (r, render) => {
  const bare = r.op === "empty" || r.op === "filled";
  return el("div", { className: "line" },
    field("Если", pick(r, "field", named([...rows.columns, ...rows.fields]))), field("Условие", pick(r, "op", OPS, render)),
    bare ? el("span") : field("Значение", input(r, "value", { maxLength: 100 })), field("Тогда этап", pick(r, "stage", named(rows.stages))));
};
const drawParam = (p) => el("div", { className: "line" }, field("Что передать", input(p, "name")), field("Подсказка", input(p, "hint")), tick(p, "required", "Обязательно"));
const drawAction = (a) => {
  const params = el("div", { className: "sub" });
  editor(params, a.params, drawParam, () => ({ name: "", hint: "", required: true }), "Добавить параметр");
  return [tick(a, "enabled", "Включено"),
    el("div", { className: "line" }, field("Название", input(a, "name", { maxLength: 80 })), field("Метод", pick(a, "method", METHODS)), field("Адрес", input(a, "url", { placeholder: "https://…" }))),
    field("Когда вызывать", input(a, "when", { maxLength: 400 })),
    field("Заголовок Authorization, если нужен", input(a, "auth", { autocomplete: "off" })), params];
};

export function fill() {
  const m = S.manager;
  for (const f of form.elements) if (f.name) f.type === "checkbox" ? f.checked = m[f.name] : f.value = m[f.name];
  rows = structuredClone({ columns: m.columns, fields: m.fields, stages: m.stages, rules: m.rules, actions: m.actions });
  const blank = () => ({ name: "", type: "text", options: [], hint: "", required: false });
  editor($("#fields"), rows.fields, drawColumn, blank, "Добавить вопрос");
  editor($("#columns"), rows.columns, drawColumn, blank, "Добавить столбец");
  editor($("#stages"), rows.stages, drawStage, () => ({ name: "", when: "", action: "complete", refusal: "active", items: false }), "Добавить этап");
  editor($("#rules"), rows.rules, drawRule, () => ({ field: rows.columns.find((c) => c.key)?.key, op: "empty", value: "", stage: rows.stages.find((s) => s.key)?.key }), "Добавить правило");
  editor($("#actions"), rows.actions, drawAction, () => ({ name: "", when: "", method: "POST", url: "", auth: "", enabled: true, params: [] }), "Добавить действие");
  dirty = false;
  saved.textContent = "";
}

// ---------- справочники ----------
export async function catalogs() {
  const box = $("#catalogs");
  let list;
  try { list = await api(withM("catalogs")); } catch (e) { return box.replaceChildren(el("p", { className: "err", textContent: e.message })); }
  const note = el("span", { className: "hint", role: "status" });
  const load = el("input", { type: "file", multiple: true, accept: ".csv,.json,.md,.txt", onchange: async (e) => {
    const files = [...e.target.files], done = [];
    for (const f of files) {
      note.textContent = `Читаю ${f.name}…`;
      try { const r = await api(withM("catalogs?name=" + encodeURIComponent(f.name)), "POST", f); done.push(`${r.name}: записей ${r.count}`); }
      catch (err) { done.push(`${f.name}: ${err.message}`); }
    }
    await catalogs();
    $("#catalogs [role=status]").textContent = done.join(". ");
  } });
  const drop = async (c) => {
    if (!confirm(`Удалить справочник «${c.name}»? Робот перестанет в нём искать.`)) return;
    await api(withM("catalogs/" + c.id), "DELETE");
    catalogs();
  };
  const table = list.length && el("div", { className: "scroll" }, el("table", {}, el("tbody", {}, list.map((c) => el("tr", {},
    el("td", {}, el("b", { textContent: c.name }), el("span", { className: "dim", textContent: c.columns.join(", ") })),
    el("td", { className: "num", textContent: "записей: " + c.count.toLocaleString("ru") }),
    el("td", { className: "acts" }, btn("Удалить", () => drop(c), "link")))))));
  const found = el("ul", { className: "found", hidden: true }), ask = el("input", { maxLength: 300, placeholder: "почём пшеница третий класс", onkeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); look(); } } });
  const look = async () => {
    if (!ask.value.trim()) return;
    const r = await api(withM("catalogs/search?q=" + encodeURIComponent(ask.value))), line = ({ catalog, ...rest }) => Object.entries(rest).map(([k, v]) => `${k}: ${show(v)}`).join(", ");
    found.hidden = false;
    found.replaceChildren(...(r.found.length ? r.found.map((x) => el("li", { textContent: line(x) })) : [el("li", { textContent: "Ничего не нашлось. Робот скажет, что уточнит менеджер." })]));
  };
  box.replaceChildren(...[table,
    el("div", { className: "save" }, el("label", { className: "small file" }, "Загрузить справочник", load), note),
    list.length && el("div", { className: "find" }, el("label", {}, "Проверить, что робот найдёт по вопросу", ask), btn("Найти", look)), list.length && found].filter(Boolean));
}

export function initSetup(models, ears, after) {
  form.ear.replaceChildren(el("option", { value: "auto", textContent: "Автоматически" }), ...ears.map((x) => el("option", { value: x.id, textContent: x.name + (x.ready ? "" : " (нужен ключ)") })), el("option", { value: "", textContent: "Только Gemini" }));
  form.model.replaceChildren(...models.map((x) => el("option", { value: x, textContent: x })));
  form.addEventListener("input", (e) => { if (e.target.name) touch(); });
  form.onsubmit = async (e) => {
    e.preventDefault();
    const patch = { ...rows };
    for (const f of form.elements) if (f.name) patch[f.name] = f.type === "checkbox" ? f.checked : f.type === "number" ? Number(f.value) : f.value;
    try { await save(patch); fill(); after(); saved.textContent = "Сохранено"; saved.className = ""; }
    catch (err) { saved.textContent = err.message; saved.className = "err"; }
  };
}

// ---------- оглавление: подсвечен раздел, который сейчас на экране ----------
const toc = $("#toc"), links = [...toc.querySelectorAll("button")];
let here = null, asked = null;      // asked — раздел, к которому едем по нажатию: пока едем, подсветка не мигает
function spy() {
  if ($("#p-setup").hidden) return;
  const line = Math.max(toc.getBoundingClientRect().top + (getComputedStyle(toc).display === "flex" ? toc.offsetHeight + 24 : 120), innerHeight * .3);      // раздел считаем открытым, когда его заголовок в верхней трети экрана
  const end = innerHeight + scrollY >= document.documentElement.scrollHeight - 4;      // до последних разделов страница может не докрутиться
  const tops = links.map((b) => document.getElementById(b.dataset.go).getBoundingClientRect().top);
  if (asked) return light(asked);
  light(end ? links.at(-1) : links[Math.max(0, tops.findLastIndex((t) => t <= line))]);
}
function light(b) {
  if (b === here) return;
  here?.removeAttribute("aria-current");
  b.setAttribute("aria-current", "true");
  here = b;
  toc.style.setProperty("--at", b.offsetTop + "px");
  toc.style.setProperty("--tall", b.offsetHeight + "px");
  toc.scrollTo({ left: b.offsetLeft - toc.clientWidth / 2 + b.offsetWidth / 2, behavior: "smooth" });
}
toc.onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  asked = b;
  light(b);
  document.getElementById(b.dataset.go).scrollIntoView({ behavior: "smooth", block: "start" });
};
for (const type of ["wheel", "touchstart", "keydown", "pointerdown"]) addEventListener(type, (e) => { if (!toc.contains(e.target)) asked = null; }, { passive: true });
addEventListener("scroll", spy, { passive: true });
addEventListener("resize", () => { here = null; spy(); });
export const jump = (id) => requestAnimationFrame(() => { const b = links.find((x) => x.dataset.go === id); asked = b; light(b); document.getElementById(id).scrollIntoView({ block: "start" }); });
export const spot = () => { asked = here = null; for (const b of links) b.removeAttribute("aria-current"); requestAnimationFrame(spy); };
