// Карточка разговора: этап, действие, ответы клиента с цитатами и правкой
import { $, el, btn, api, when, view, dots, ACTIONS, REFUSALS } from "./core.js";

const choices = (col) => col.type === "choice" ? col.options : col.type === "bool" ? ["Да", "Нет"] : null;
const INPUTS = { date: "date", datetime: "datetime-local" };

export function card(callId, config, r, changed) {
  const again = btn("Разобрать заново", async () => {
    const cells = [...(r?.items || []).flatMap((i) => Object.values(i.values)), ...Object.values(r?.fields || {})];
    const manual = r?.stage_manual || cells.some((c) => c?.source === "manual");
    if (manual && !confirm("Ваши ручные правки в этой карточке заменятся. Разобрать заново?")) return;
    await api(`calls/${callId}/extract`, "POST");
    changed();
  });
  if (!r) return el("p", { className: "lead" }, "Этот разговор ещё не разобран. ", again);
  if (r.status === "processing") return el("p", { className: "lead", textContent: "Разбираю разговор, это несколько секунд…" });
  if (r.status === "error") return el("div", {}, el("p", { className: "err", textContent: r.error }), again);

  const box = el("div", { className: "card" }), note = el("div", { className: "source" }), problem = el("span", { className: "err" });
  const patch = async (p) => {
    try { problem.textContent = ""; await api("results/" + callId, "PATCH", p); changed(); } catch (e) { problem.textContent = e.message; }
  };

  // значение можно нажать: видно слова клиента, рядом поле для правки
  const open = (c, col, key, picked) => {
    $(".picked", box)?.classList.remove("picked");
    picked.classList.add("picked");
    const list = choices(col);
    const input = list
      ? el("select", {}, ["", ...list].map((o) => el("option", { value: o, textContent: o || "Неизвестно", selected: o === (c?.value ?? "") })))
      : el("input", { value: c?.value ?? "", type: INPUTS[col.type] || "text", inputMode: col.type === "number" ? "decimal" : "text" });
    const from = !c ? "Клиент этого не говорил." : c.source === "manual" ? "Вписано вручную."
      : c.source === "client" ? `Строка ${c.line}: «${c.quote}»` : `Ответ внешней системы ${c.source}, строка ${c.line}.`;
    note.replaceChildren(el("p", { textContent: from }), el("form", { onsubmit: (e) => { e.preventDefault(); patch({ ...key, value: input.value }); } },
      el("label", {}, col.name, input), el("button", { className: "small", textContent: "Исправить" })));
    input.focus();
  };
  const cell = (c, col, key) => {
    const b = el("button", { type: "button", className: "cell" + (c ? "" : " none"), textContent: c ? view(col, c.value) : "не знаем", title: c?.quote ? `«${c.quote}»` : "" });
    b.onclick = () => open(c, col, key, b);
    return b;
  };

  const stage = el("select", { onchange: (e) => patch({ stage: e.target.value }) },
    config.stages.map((s) => el("option", { value: s.key, textContent: s.name, selected: s.key === r.stage })));
  stage.setAttribute("aria-label", "Этап");
  if (!r.stage) stage.prepend(el("option", { textContent: "Не определён", value: "", selected: true, disabled: true }));
  box.append(dots([["Этап", stage], ["Дальше", ACTIONS[r.action] + (r.callback_at ? ", " + when(r.callback_at) : "")],
    r.refusal !== "active" && ["Отказ", REFUSALS[r.refusal].replace("Отказ: ", "")],
    ...(config.fields || []).map((c) => [c.name, cell(r.fields?.[c.key], c, { field: c.key })])].filter(Boolean)));
  if (r.rule) box.append(el("p", { className: "quote", textContent: "Сработало правило: " + r.rule }));
  else if (r.stop_quote || r.stage_quote) box.append(el("p", { className: "quote", textContent: `Этап выбран по словам: «${r.stop_quote || r.stage_quote}»` }));
  if (r.summary) box.append(el("p", { textContent: r.summary }));
  if (r.issues.length) {
    box.append(el("div", { className: "issues" }, el("b", { textContent: "Проверьте" }),
      el("ul", {}, r.issues.map((i) => el("li", { textContent: i }))), btn("Проверено", () => patch({ checked: true }))));
  }
  if (r.items.length) {
    const num = (c) => c.type === "number" ? "num" : "";
    const rows = r.items.map((i) => el("tr", {}, config.columns.map((c) => el("td", { className: num(c) }, cell(i.values[c.key], c, { item_id: i.item_id, key: c.key })))));
    box.append(el("div", { className: "scroll" }, el("table", {},
      el("thead", {}, el("tr", {}, config.columns.map((c) => el("th", { textContent: c.name, className: num(c) })))), el("tbody", {}, rows))));
  }
  box.append(note);
  if (r.items.length || config.fields?.length) box.append(el("p", { className: "hint", textContent: "Нажмите на значение, чтобы увидеть слова клиента или исправить" }));
  box.append(el("div", { className: "save" }, again, problem));
  return box;
}

// Ждёт конца разбора и перерисовывает карточку
export async function liveCard(box, callId) {
  const draw = async () => {
    if (!box.isConnected) return;
    try {
      const c = await api("calls/" + callId);
      box.replaceChildren(card(callId, c.config, c.result, draw));
      if (c.result?.status === "processing" || !c.ended) setTimeout(draw, 1500);
    } catch (e) { box.replaceChildren(el("p", { className: "err", textContent: e.message })); }
  };
  await draw();
}
