// Ключи нейросетей: один список на все кампании. Ключ уходит на сервер и обратно на страницу не приходит
import { $, el, btn, api, S } from "./core.js";
import { loadVoices } from "./voices.js";

let open = "";      // у какого сервиса открыто поле

function row(n) {
  const note = el("p", { className: "hint", role: "status", textContent: n.problem, hidden: !n.problem });
  const say = (text, bad) => { note.hidden = !text; note.className = bad ? "hint err" : "hint"; note.textContent = text; };
  if (n.problem) note.classList.add("err");
  const work = async (b, text, job) => {
    const was = b.textContent;
    b.disabled = true;
    b.textContent = text;
    say("");
    try { await job(); } catch (e) { say(e.message, true); }
    b.disabled = false;
    b.textContent = was;
  };
  const show = (id) => { open = id; keys(); $("#s-keys-list input")?.focus(); };
  const state = !n.ready ? n.id === "gemini" ? ["Нужен ключ", "err"] : ["Не подключён", "dim"] : n.problem ? ["Ключ не подошёл", "err"] : ["Подключён", "ok"];
  let form = null;
  if (open === n.id) {
    const box = el("input", { type: "password", maxLength: 300, autocomplete: "off", spellcheck: false, placeholder: "Вставьте ключ" });
    box.setAttribute("aria-label", "Ключ " + n.name);
    const go = el("button", { className: "main", textContent: "Сохранить" });
    form = el("form", { className: "put-key" }, box, go, btn("Отмена", () => show(""), "link"));
    form.onsubmit = (e) => {
      e.preventDefault();
      if (!box.value.trim()) return box.focus();
      work(go, "Проверяю…", async () => {
        const { note: later } = await api(`services/${n.id}/key`, "PUT", { key: box.value });
        open = "";
        await loadVoices();
        keys(n.id, later || "Ключ подошёл");
      });
    };
  }
  const line = el("div", { className: "key" },
    el("div", {}, el("h3", {}, n.name, el("span", { className: state[1], textContent: state[0] })), el("p", {}, n.about + ". ",
      el("a", { href: n.site, target: "_blank", rel: "noopener", textContent: "Где взять ключ" }))),
    open !== n.id && el("div", { className: "save" }, btn(n.ready ? "Заменить" : "Вставить ключ", () => show(n.id)),
      n.ready && btn("Проверить", (e) => work(e.target, "Проверяю…", async () => { await api(`services/${n.id}/check`, "POST"); say("Ключ работает"); }), "link"),
      n.ready && btn("Отключить", (e) => confirm(`Отключить ${n.name}? ${n.id === "gemini" ? "Звонки перестанут работать, пока не вставите новый ключ." : "Ключ сотрётся с сервера."}`)
        && work(e.target, "Отключаю…", async () => { await api(`services/${n.id}/key`, "DELETE"); await loadVoices(); keys(); }), "link")),
    form, note);
  line.dataset.net = n.id;
  return [line, say];
}

export function keys(id, text) {
  $("#s-keys-list").replaceChildren(...S.nets.map((n) => {
    const [line, say] = row(n);
    if (n.id === id) say(text);
    return line;
  }));
}
