// Пробный звонок: одна кнопка, вызов, разговор и итог
import { $, el, btn, api, withM, sec, p90, tel, mmss, lineNode, icon, S } from "./core.js";
import { Talk } from "./talk.js";
import { liveCard } from "./card.js";
import { rub } from "./spend.js";
import { ears, engine, heard, lively, loadStand, stopSample } from "./voices.js";
import { orb } from "./orb.js";

const box = $("#handset"), CALLING = 1200;      // меньше этого вызов не длится, иначе гудок обрывается на полуслове
const HANDSET = "M5 4h3l2 5-2.4 1.6a11 11 0 0 0 5.8 5.8L15 14l5 2v3a2 2 0 0 1-2.2 2A16 16 0 0 1 3 6.2 2 2 0 0 1 5 4z";
const state = (text, bad) => { $("#state").textContent = text; $("#state").classList.toggle("err", !!bad); };
const screen = (name) => { box.dataset.screen = name; };
const face = (name) => { $("#face").replaceChildren(name ? name[0] : icon(HANDSET)); };
const draw = orb($("#rays"));
let started = 0, seen = {}, robot = "Робот";

// таймер и лучи вокруг лица, пока идёт разговор
function live() {
  const t = S.talk;
  draw(t?.ready ? t : null);
  if (!t) return;
  if (started) {
    $("#timer").textContent = mmss((performance.now() - started) / 1000);
    $("#turn").textContent = t.muted ? "Микрофон выключен" : t.playing ? "Говорит робот" : "Робот слушает";
  }
  requestAnimationFrame(live);
}
function meters() {
  const { latency_ms: a, reply_ms: r, barge_ms: b } = seen;
  $("#m-last").textContent = a.length ? sec(a.at(-1)) : "—";
  $("#m-reply").textContent = r.length ? sec(r.at(-1)) : "—";
  $("#m-p90").textContent = a.length ? sec(p90(a)) : "—";
  $("#m-barge").textContent = b.length ? sec(b.at(-1)) : "—";
}

export function caller() {
  if (S.talk) return;
  loadStand().then(() => { ears(); lively(); });
  const c = S.contact;
  $("#target").replaceChildren(...(c ? ["Контакт из очереди: ", el("b", { textContent: c.name || tel(c.phone) }), c.name ? " " + tel(c.phone) : "", btn("Без контакта", () => { S.contact = null; caller(); }, "link")]
    : ["Вы клиент, робот звонит вам. Отвечайте голосом, как в обычном разговоре."]));
  if (box.dataset.screen === "idle" || c) idle();
}
function idle() {
  screen("idle");
  face();
  state("");
  $("#who-name").textContent = $("#timer").textContent = $("#turn").textContent = "";
  $("#call").textContent = "Начать разговор";
}

const micError = (e) => e.name === "NotAllowedError" ? "Браузер не дал микрофон. Разрешите его в настройках страницы"
  : e.name === "NotFoundError" ? "Микрофон не найден" : "Не удалось включить звук: " + e.message;
function stopRing(t) {
  try { t.ringOff?.(); } catch { /* звук уже закрыт */ }
  t.ringOff = null;
}
function reset() {
  stopSample();
  seen = { latency_ms: [], reply_ms: [], barge_ms: [] };
  meters();
  $("#lines").replaceChildren();
  $("#script").hidden = $("#after").hidden = $("#voice-note").hidden = true;
  $("#m-rub").textContent = rub(0);
  started = 0;
}

$("#call").onclick = async () => {
  if (S.talk) return;
  reset();
  const t = S.talk = new Talk(onTalk);
  t.contact = S.contact;
  $("#headset").disabled = true;
  engine();
  face();
  screen("ring");
  $("#who-name").textContent = S.manager.company || "Вызов";
  $("#timer").textContent = "Идёт вызов";
  $("#turn").textContent = "";
  state("");
  requestAnimationFrame(live);
  try { await t.prepare({ headset: $("#headset").checked, room: S.manager.room }); }
  catch (e) { t.fail = micError(e); return t.stop(); }
  if (t.over) return;
  t.ringOff = t.ring();
  await new Promise((go) => setTimeout(go, CALLING));
  if (!t.over) t.dial(withM("ws/call" + (t.contact ? "?contact=" + encodeURIComponent(t.contact.id) : "")));
};
$("#hang").onclick = () => { const t = S.talk; if (t) { t.byUser = true; t.stop(); } };
$("#mute").onclick = () => {
  const t = S.talk;
  if (!t) return;
  t.muted = !t.muted;
  $("#mute").setAttribute("aria-pressed", String(t.muted));
};

function named(name) {
  robot = name || robot;
  $("#who-name").textContent = robot;
  face(robot);
}
function onTalk(m) {
  const t = S.talk;
  if (m.type === "ready") { stopRing(t); named(m.name); screen("talk"); state(""); $("#meters").hidden = false; started = performance.now(); }
  if (m.type === "name") named(m.name);
  if (m.type === "call") t.callId = m.call_id;
  if (m.type === "line") {
    const list = $("#lines"), low = list.scrollHeight - list.scrollTop - list.clientHeight < 80;   // листают назад: не мешаем
    const id = "l" + m.id, old = document.getElementById(id), node = lineNode(m, robot);
    node.id = id;
    if (old) old.replaceWith(node);
    else list.insertBefore(node, m.before ? document.getElementById("l" + m.before) : null);
    $("#script").hidden = false;
    if (low) list.scrollTop = list.scrollHeight;
  }
  if (m.type === "spent") $("#m-rub").textContent = rub(m.rub);
  if (m.type === "voice" || m.type === "note") { $("#voice-note").hidden = false; $("#voice-note").textContent = m.text; $("#voice-note").classList.toggle("calm", !!m.calm); if (m.type === "voice") heard("gemini"); }
  if (m.type === "echo") { $("#voice-note").hidden = false; $("#voice-note").textContent = m.text; $("#voice-note").classList.remove("calm"); $("#headset").checked = false; localStorage.headset = "0"; }
  if (m.type === "metric") { seen[m.name]?.push(m.value); meters(); }
  if (m.type === "mic") state(m.ok ? "" : "Микрофон перестал передавать звук. Проверьте, не занят ли он другой программой", !m.ok);
  if (m.type === "slow") state("Связь с нейросетью пропадает, ответ задержится", true);
  if (m.type === "link_ok") state("");
  if (m.type === "ended") t.finish = m.reason;
  if (m.type === "error") t.fail = m.text;
  if (m.type === "closed") over(t);
}
function over(t) {
  stopRing(t);
  S.talk = S.contact = null;
  $("#headset").disabled = false;
  $("#mute").setAttribute("aria-pressed", "false");
  heard(null);
  if (t.query && !t.ready && !t.fail && !t.byUser) t.fail = "Соединиться не удалось. Обновите страницу и попробуйте ещё раз";
  if (t.ready && !t.fail && !t.finish && !t.byUser) t.fail = "Связь с сервером прервалась. Разговор сохранён в журнале";
  if (!t.ready && !t.fail) { caller(); return idle(); }      // отменили до ответа: говорить не о чем
  $("#who-name").textContent = t.ready ? "Разговор окончен" : "Не получилось";
  $("#timer").textContent = t.ready ? mmss((performance.now() - started) / 1000) : "";
  $("#turn").textContent = "";
  $("#call").textContent = t.ready ? "Ещё разговор" : "Попробовать ещё раз";
  started = 0;
  state(t.fail || (t.byUser ? "" : t.finish) || "", !!t.fail);
  screen("end");
  caller();
  if (t.callId) { $("#after").hidden = false; liveCard($("#outcome"), t.callId); }
}

$("#headset").checked = localStorage.headset === "1";
$("#headset").onchange = (e) => { localStorage.headset = e.target.checked ? "1" : "0"; };
