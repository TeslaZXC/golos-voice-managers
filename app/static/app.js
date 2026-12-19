// Закладки, кампании, запуск
import { $, el, api, withM, download, S } from "./core.js";
import { initSetup, fill, dirty, catalogs, spot, jump } from "./setup.js";
import { results, journal } from "./board.js";
import { queue } from "./queue.js";
import { spending } from "./spend.js";
import { list, loadVoices, now_, stopSample } from "./voices.js";
import { keys } from "./keys.js";
import "./glass.js";
import { quiet, watch } from "./notify.js";
import { caller } from "./phone.js";

// ---------- закладки ----------
const PAGES = { people: queue, results, journal, setup: (part) => { catalogs(); keys(); spot(); if (part) jump("s-keys"); }, talk: caller, voices: () => {}, spend: spending };
function route() {
  const [name, arg] = location.hash.slice(1).split("/"), page = PAGES[name] ? name : "people";
  document.querySelectorAll("main > section").forEach((s) => { s.hidden = s.id !== "p-" + page; });
  document.querySelectorAll(".dock a").forEach((a) => a.hash === "#" + page ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  scrollTo(0, 0);
  if ($("#sheet").open && !arg) $("#sheet").close();      // ушли кнопкой «Назад» — карточка разговора не остаётся поверх
  PAGES[page](arg);
  stopSample();
}

// робот закончил звонок: открытая страница показывает его сразу
addEventListener("called", () => {
  if ($("#sheet").open) return;
  if (!$("#p-results").hidden) results();
  if (!$("#p-journal").hidden) journal();
});

// ---------- кампании ----------
const form = $("#form");
async function campaigns() {
  S.managers = await api("managers");
  $("#campaign").replaceChildren(...S.managers.map((m) => el("option", { value: m.id, textContent: m.title + (m.on ? " (звонит)" : ""), selected: m.id === S.m })));
  $("#drop").hidden = S.m === "default";
}
addEventListener("calling", campaigns);      // обзвон включился или закончился
async function choose(id) {
  const { manager, models, ears, best_ear } = await api("manager?m=" + encodeURIComponent(id));
  S.m = localStorage.campaign = id;
  S.contact = null;
  S.manager = manager;
  S.ears = ears;
  S.bestEar = best_ear;
  if (!form.model.options.length) initSetup(models, ears, () => { now_(); campaigns(); });
  fill();
  await campaigns();
  now_();
  list();
  route();
  quiet();
  watch();
}
$("#campaign").onchange = (e) => {
  if (S.talk || (dirty && !confirm("Изменения в настройках не сохранены. Перейти без них?"))) { e.target.value = S.m; return; }
  choose(e.target.value);
};
$("#copy").onclick = async () => {
  if (S.talk) return;
  const title = prompt(`Название новой кампании. Настройки и справочники скопируются из «${S.manager.title}», контакты нет.`);
  if (!title?.trim()) return;
  try { await choose((await api(withM("managers"), "POST", { title })).id); location.hash = "#setup"; } catch (e) { alert(e.message); }
};
$("#pack").onclick = async () => {
  const note = $("#pack-note");
  if (dirty) { note.textContent = "Сначала сохраните изменения, иначе в файл они не попадут"; return; }
  try { download(new Blob([JSON.stringify(await api(withM("managers/file")), null, 1)], { type: "application/json" }), `${S.manager.title.replace(/[\\/:*?"<>|]/g, " ")}.json`); note.textContent = "Файл скачан"; }
  catch (e) { note.textContent = e.message; }
};
$("#unpack").onchange = async (e) => {
  const file = e.target.files[0], note = $("#pack-note");
  e.target.value = "";
  if (!file || S.talk) return;
  if (dirty && !confirm("Изменения в настройках не сохранены. Перейти без них?")) return;
  if (file.size > 5e6) { note.textContent = "Файл больше 5 МБ"; return; }
  let data;
  try { data = JSON.parse(await file.text()); } catch { note.textContent = "Это не файл кампании"; return; }
  try {
    const { id, notes } = await api("managers/file", "POST", data);
    await choose(id);
    note.textContent = [`Создана кампания «${S.manager.title}»`, ...notes].join(". ");
  } catch (err) { note.textContent = err.message; }
};
$("#drop").onclick = async () => {
  if (S.talk || !confirm(`Удалить кампанию «${S.manager.title}» вместе с её контактами? Вернуть их будет нельзя.`)) return;
  await api("managers/" + S.m, "DELETE");
  await choose("default");
};

// ---------- запуск ----------
addEventListener("hashchange", route);
addEventListener("click", (e) => { const a = e.target.closest?.("main a, #keys a"); if (a && a.hash.includes("/") && a.hash === location.hash) route(); });      // второй раз на ту же ссылку
addEventListener("focus", () => { if (!S.talk && location.hash === "#voices") loadVoices().catch(() => {}); }); // ключ могли только что вставить
addEventListener("beforeunload", (e) => { if (S.talk || dirty) e.preventDefault(); });
(async () => {
  try {
    await loadVoices();
    try { await choose(S.m); } catch { await choose("default"); }
  } catch (e) { $("#keys").hidden = false; $("#keys").textContent = "Сервер не отвечает: " + e.message; route(); }
})();
