// Голоса: подключение сервисов, выбор голоса и переключатель на пробном звонке
import { $, el, btn, api, withM, save, voiceName, panel, dots, sec, S } from "./core.js";
import { rub } from "./spend.js";

const player = $("#player"), form = $("#form");
const engineOf = (id) => id.split(":")[0];
const START = { tunnel: { f: "tunnel:gpt-4o-mini-tts:coral", m: "tunnel:gpt-4o-mini-tts:cedar" }, gemini: { f: "gemini:Kore", m: "gemini:Charon" } };
// порядок показа везде: сначала лучшие по звучанию, потом остальные
const SHORT = { eleven: "ElevenLabs", cartesia: "Cartesia", yandex: "Яндекс", gemini: "Google", tunnel: "GPT", fish: "Fish Audio", inworld: "Inworld" };
const BEST = ["eleven", "cartesia", "yandex"], place = Object.keys(SHORT);
const medal = (p) => BEST.includes(p) && el("em", { className: "best", textContent: "Лучший" });
let paid = {};   // есть ли ключ AITUNNEL и не кончился ли лимит
let sample = null, speaking = null;
export const find = (id) => S.voices.find((v) => v.id === id);

export async function loadVoices() {
  ({ voices: S.voices, keys: S.keys, nets: S.nets, services: S.services } = await api("voices"));
  $("#keys").hidden = S.keys.gemini;
  $("#keys").replaceChildren("Для разговора нужен ключ Gemini. ", el("a", { href: "#setup/keys", textContent: "Вставить ключ" }));
  services();
  list();
}

// ---------- образцы ----------
export function stopSample() { player.pause(); sample = null; mark(); }
player.onended = stopSample;
function mark() {
  document.querySelectorAll("[data-sample]").forEach((b) => {
    const on = b.dataset.sample === sample;
    b.classList.toggle("on", on);
    b.textContent = on ? "Стоп" : b.dataset.label;
  });
}
const toRecord = (v) => v.listen === "own" && !v.has_sample;
const label = (v) => !toRecord(v) ? "Слушать" : v.sample_rub ? "Записать образец за " + rub(v.sample_rub) : "Записать образец";
const source = (v, kind) => v.link || (v.listen === "own" ? "audio/stand/" + encodeURIComponent(v.id) : `audio/voice/${encodeURIComponent(v.id)}/${kind}`);
async function listen(v, kind, b) {
  const key = v.id + "/" + kind;
  if (sample === key) return stopSample();
  if (toRecord(v)) {
    b.disabled = true;
    b.textContent = "Записываю…";
    try { await api("stand/sample", "POST", { voice: v.id }); v.has_sample = true; }
    catch (e) { b.title = e.message; b.textContent = "Не вышло"; return; }
    finally { b.disabled = false; }
    b.dataset.label = label(v);
  }
  sample = key;
  player.src = source(v, kind);
  player.play().catch(() => { if (sample === key) stopSample(); });
  mark();
}
function player_(b, v, kind, text) {
  b.dataset.sample = v.id + "/" + kind;
  b.dataset.label = b.textContent = text;
  b.disabled = toRecord(v) && !v.ready;
  b.onclick = () => listen(v, kind, b);
  return b;
}

// ---------- смена голоса кампании ----------
async function apply(id) {
  await save({ voice: id });
  localStorage[`voice-${engineOf(id)}-${find(id).gender}`] = id;
  now_();
  list();
}
export function now_() { $("#now").textContent = voiceName(S.manager.voice); }

// ---------- сервисы живых голосов ----------
function ownVoice(s) {
  const problem = el("span", { className: "err", role: "status" });
  const f = el("form", {}, el("div", { className: "two" },
    el("label", {}, "Номер голоса", el("input", { name: "voice", required: true, maxLength: 80, autocomplete: "off" })), el("label", {}, "Как назвать", el("input", { name: "name", required: true, maxLength: 40 }))),
    el("label", {}, "Голос", el("select", { name: "gender" }, el("option", { value: "f", textContent: "Женский" }), el("option", { value: "m", textContent: "Мужской" }))),
    el("p", { className: "hint", textContent: "Копию голоса живого человека можно добавить только с его согласия" }),
    el("div", { className: "save" }, el("button", { className: "small", textContent: "Добавить" }), problem));
  f.onsubmit = async (e) => {
    e.preventDefault();
    try { await api(`services/${s.id}/voices`, "POST", Object.fromEntries(new FormData(f))); await loadVoices(); } catch (err) { problem.textContent = err.message; }
  };
  return el("details", {}, el("summary", { textContent: "Добавить голос из своего аккаунта" }), f);
}
function service(s) {
  const problem = el("p", { className: "err", role: "status", textContent: s.problem });
  const work = async (job) => { problem.textContent = ""; try { await job(); } catch (e) { problem.textContent = e.message; } };
  const model = el("select", { onchange: (e) => work(async () => { await api("services/" + s.id, "PUT", { model: e.target.value }); await loadVoices(); }) },
    s.models.map((m) => el("option", { value: m.id, textContent: m.name.replace(s.name + " ", ""), selected: m.id === s.model })));
  model.setAttribute("aria-label", "Модель");
  return el("article", { className: "svc" + (s.ready ? " on" : "") },
    el("h3", {}, el("b", {}, s.name, medal(s.id)), el("span", { className: s.ready && s.problem ? "err" : "", textContent: s.ready ? s.problem ? "Ключ не подошёл" : "Подключён" : "Нужен ключ" })),
    el("p", { textContent: s.about }),
    dots([["Минута речи робота", s.per_min ? (s.id === "yandex" ? "от " : "≈ ") + rub(s.per_min) : "0 ₽"], s.wait !== null && ["Первый звук через", sec(s.wait * 1000)], s.count > 0 && ["Голосов в списке", s.count],
      s.ready && s.models.length > 1 && ["Модель", model]].filter(Boolean)),
    s.ready && !s.problem ? null : el("p", {}, el("a", { href: "#setup/keys", textContent: "Вставить ключ" })),
    problem,
    s.ready && s.id !== "yandex" && el("div", { className: "save" }, btn("Обновить список голосов", () => work(async () => { await api(`services/${s.id}/refresh`, "POST"); await loadVoices(); }), "link")),
    s.ready && ownVoice(s));
}
function services() {
  $("#services").replaceChildren(...[...S.services].sort((a, b) => place.indexOf(a.id) - place.indexOf(b.id)).map(service));
  const have = ["", ...Object.keys(SHORT).filter((p) => S.voices.some((v) => v.provider === p))];
  $("#sources").replaceChildren(...have.map((p) => {
    const b = el("button", { type: "button", textContent: p ? SHORT[p] : "Все", className: p === filter.provider ? "on" : "" });
    b.dataset.v = p;
    b.setAttribute("aria-pressed", p === filter.provider);
    return b;
  }));
}

// ---------- страница «Голоса» ----------
const filter = { provider: "", gender: "", text: "" };
function row(v) {
  const picked = v.id === S.manager.voice, locked = !v.ready;
  const use = btn(picked ? "Выбран" : locked ? "Нужен ключ" : "Выбрать", async () => {
    use.disabled = true;
    try { await apply(v.id); } catch (e) { use.textContent = "Не вышло"; use.title = e.message; use.disabled = false; }
  }, "small use");
  use.disabled = picked || locked;
  const play = player_(btn("", null), v, "clean", toRecord(v) ? "Записать" : "Слушать");
  play.setAttribute("aria-label", (toRecord(v) ? "Записать образец: " : "Слушать: ") + v.name);
  const note = (v.gender === "m" ? "Мужской" : "Женский") + (v.note === "без описания" ? "" : ", " + v.note) + (v.foreign_sample ? ". Образец не на русском" : "");
  const drop = v.own && btn("Убрать", async () => {
    try { await api(`services/${v.provider}/voices/${encodeURIComponent(v.id)}`, "DELETE"); await loadVoices(); } catch (e) { alert(e.message); }
  }, "link drop");
  return el("div", { className: "row" + (picked ? " sel" : "") }, play, el("p", {}, el("b", { textContent: v.name }), el("span", { textContent: note }), drop), use);
}
const perMin = (p) => { const of = S.voices.filter((v) => v.provider === p).map((v) => v.per_min); return of.length ? "Около " + rub(Math.min(...of), 1) + " за минуту разговора" : ""; };
// подпись над голосами сервиса: цена вместе с ответами робота и чего не хватает
const hint = (p) => {
  const key = (S.services.find((s) => s.id === p) || {}).key;
  if (p !== "tunnel" && key && !S.keys[p]) return S.voices.some((v) => v.provider === p && v.listen === "clean") ? "Послушать можно уже сейчас, для разговора нужен ключ" : "Нужен ключ " + SHORT[p];
  if (p === "gemini") return perMin(p) + ". Озвучка уже в этой цене";
  if (p === "tunnel") return S.keys.tunnel ? `${perMin(p)}. Образец записывается один раз за ${rub(S.voices.find((v) => v.provider === p)?.sample_rub || 0)}` : "Нужен ключ AITUNNEL";
  return perMin(p);
};
const opened = new Set();
export function list() {
  const q = filter.text.toLowerCase();
  const shown = S.voices.filter((v) => (!filter.provider || v.provider === filter.provider) && (!filter.gender || v.gender === filter.gender) && (v.name + " " + v.note).toLowerCase().includes(q));
  const of = (p) => shown.filter((v) => v.provider === p);
  // длинный список показываем не весь: сначала несколько голосов и выбранный, остальные по кнопке
  const few = innerWidth < 700 ? 4 : 8, whole = (title) => q || filter.provider || opened.has(title);
  const group = (title, p, part, badge = medal(p)) => {
    if (!part.length) return false;
    const some = whole(title) || part.length <= few + 2 ? part : part.filter((v, i) => i < few || v.id === S.manager.voice);
    return panel(el("h2", {}, title, badge, el("small", { textContent: hint(p) })), el("div", { className: "rows" }, some.map(row)),
      some.length < part.length && btn(`Показать все ${part.length}`, () => { opened.add(title); list(); }, "small all"));
  };
  const tier = (title, note, groups) => groups.some(Boolean) ? [el("h2", { className: "tier" }, title, el("small", { textContent: note })), ...groups.filter(Boolean)] : [];
  // у ElevenLabs полсотни голосов сверх отобранных: они в самом низу, чтобы не заслонять Cartesia и Яндекс
  $("#list").replaceChildren(
    ...tier("Лучшие голоса", "Звучат живее остальных, начните с них", BEST.map((p) => group(SHORT[p], p, of(p).filter((v) => p !== "eleven" || v.top || v.own)))),
    ...tier("Остальные голоса", "Тоже подходят для разговора", [...place.filter((p) => !BEST.includes(p)).map((p) => group(SHORT[p], p, of(p))),
      group("ElevenLabs, ещё голоса", "eleven", of("eleven").filter((v) => !v.top && !v.own), null)]));
  if (!shown.length) $("#list").append(el("p", { className: "empty", textContent: "Таких голосов нет, измените фильтр" }));
  mark();
}
document.querySelectorAll(".filters .seg").forEach((seg) => seg.onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  seg.querySelectorAll("button").forEach((x) => { x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", x === b); });
  filter[seg.dataset.filter] = b.dataset.v;
  list();
});
$("#search").oninput = (e) => { filter.text = e.target.value; list(); };

// ---------- переключатель на пробном звонке ----------
// меняет голос кампании; GPT и Google видны всегда, остальные после подключения
export async function loadStand() {
  try {
    let m;
    [paid, m] = await Promise.all([api(withM("stand")), api(withM("manager"))]);
    S.ears = m.ears;      // ключ распознавания могли подключить минуту назад
    S.bestEar = m.best_ear;
  } catch { return; }
  engine();
}
const same = (v) => v.gender === "m" ? "мужской" : "женский";
export function engine(problem) {
  const on = engineOf(S.manager.voice), busy = !!S.talk, pick = $("#stand-voice"), play = $("#stand-play"), chosen = find(S.manager.voice);
  $("#engine").replaceChildren(...Object.keys(SHORT).filter((p) => ["tunnel", "gemini", on].includes(p) || S.voices.some((v) => v.provider === p && v.ready)).map((p) => {
    const it = p === (speaking || on), b = el("button", { type: "button", textContent: SHORT[p], className: it ? "on" : "" });
    b.dataset.v = p;
    b.setAttribute("aria-pressed", it);
    return b;
  }));
  pick.replaceChildren(...["f", "m"].map((g) => el("optgroup", { label: g === "f" ? "Женские" : "Мужские" },
    S.voices.filter((v) => v.provider === on && v.gender === g && (v.ready || v.id === S.manager.voice)).map((v) => el("option", { value: v.id, textContent: `${v.name}, ${on === "gemini" || on === "tunnel" ? same(v) : v.note}` })))));
  pick.value = S.manager.voice;
  pick.disabled = busy;
  play.hidden = !chosen || busy;
  if (chosen) player_(play, chosen, "clean", label(chosen));
  mark();
  const cost = chosen?.per_min ? `Минута разговора около ${rub(chosen.per_min, 1)}. ` : "", lack = chosen && !chosen.ready && on !== "gemini";
  const text = problem || (busy ? "Переключить можно прямо во время разговора" : cost + (on === "gemini" ? "Отвечает быстрее всех."
    : lack ? "Ключ не найден, поэтому заговорит Google." : on === "tunnel" ? paid.blocked || "Когда дневной лимит кончится, договорит Google." : "Если сервис не ответит, договорит Google."));
  $("#stand-note").className = problem ? "hint err" : "hint";
  $("#stand-note").textContent = text;
}
async function choose(id) {
  stopSample();
  try { if (id !== S.manager.voice) await apply(id); } catch (e) { return engine(e.message); }
  speaking = null;
  engine();
  if (S.talk?.ready) {
    S.talk.swap(id);
    $("#stand-note").textContent = `${SHORT[engineOf(id)]} заговорит со следующего ответа`;
  }
}
$("#engine").onclick = (e) => {
  const to = e.target.closest("button")?.dataset.v, gender = find(S.manager.voice)?.gender || "f";
  if (!to || to === (speaking || engineOf(S.manager.voice))) return;
  if (to === "tunnel" && !paid.ready) return engine("Для голосов GPT вставьте ключ AITUNNEL в настройках");
  const kept = localStorage[`voice-${to}-${gender}`], of = S.voices.filter((v) => v.provider === to && v.ready);
  choose(engineOf(S.manager.voice) === to ? S.manager.voice : find(kept) ? kept : START[to]?.[gender] || (of.find((v) => v.gender === gender) || of[0]).id);
};
$("#stand-voice").onchange = (e) => choose(e.target.value);

// ---------- кто распознаёт речь ----------
export const earName = (e) => e.name + (e.ready ? "" : " (нужен ключ)");
export function ears() {
  const pick = $("#ear"), want = S.manager.ear, best = S.ears.find((e) => e.id === S.bestEar), x = want === "auto" ? best : S.ears.find((e) => e.id === want);
  pick.replaceChildren(el("option", { value: "auto", textContent: "Автоматически" }), ...S.ears.map((e) => el("option", { value: e.id, textContent: earName(e) })), el("option", { value: "", textContent: "Только Gemini" }));
  pick.value = want;
  $("#ear-note").className = "hint";
  $("#ear-note").textContent = want === "auto" && !best ? "Точное распознавание не подключено, слушает сам Gemini. Вставьте ключ Яндекса в настройках"
    : !x ? "Короткие фразы и числа Gemini иногда слышит неверно"
    : !x.ready ? `Ключа для «${x.name}» нет, пока слушает сам Gemini`
    : `${want === "auto" ? x.name + ": " : ""}${x.note}. ${x.price}`.replace(/^./, (c) => c.toUpperCase());
}
$("#ear").onchange = async (e) => {
  try { await save({ ear: e.target.value }); form.ear.value = S.manager.ear; ears(); if (S.talk) $("#ear-note").textContent = "Сработает со следующего звонка"; }
  catch (err) { $("#ear-note").className = "hint err"; $("#ear-note").textContent = err.message; }
};
// ---------- живость: фон в трубке и поддакивание ----------
export function lively(problem) {
  $("#room").value = S.manager.room;
  $("#nods").checked = S.manager.nods;
  $("#tempo").value = S.manager.tempo;
  $("#room-note").className = problem ? "hint err" : "hint";
  $("#room-note").textContent = problem || (S.talk ? "Сработает со следующего звонка" : S.manager.room ? "Тихий фон звучит между фразами, как в живой комнате" : "Между фразами будет полная тишина");
}
for (const [id, key] of [["#room", "value"], ["#tempo", "value"], ["#nods", "checked"]]) {
  $(id).onchange = async (e) => {
    const name = id.slice(1);
    try { await save({ [name]: e.target[key] }); form[name][key] = e.target[key]; lively(); } catch (err) { lively(err.message); }
  };
}
// сервер сам перешёл на голос Google либо разговор закончился
export function heard(name) { speaking = name; engine(); }
