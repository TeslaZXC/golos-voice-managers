// Новая кампания: по описанию словами или копией нынешней
import { $, el, btn, api, withM, S } from "./core.js";
import { dirty } from "./setup.js";

const box = $("#new"), words = $("#new-words"), copy = $("#new-copy"), note = $("#new-note");
const EXAMPLES = {
  "Запись к врачу": "Стоматология «Улыбка» обзванивает пациентов, которые не были полгода. Нужно пригласить на осмотр, узнать, что беспокоит, удобный день и время, к какому врачу. Если человек лечится в другом месте, вежливо попрощаться.",
  "Приглашение на семинар": "Учебный центр приглашает бухгалтеров на бесплатный онлайн-семинар об изменениях в налогах. Узнать, придёт ли человек, сколько будет участников от компании, должность каждого и почту для ссылки. Если занят, перезвонить вечером.",
  "Закупка запчастей": "Автосервис ищет поставщиков запчастей. По каждой запчасти узнать название, артикул, цену, есть ли в наличии, срок поставки в днях и с НДС или без. Если звоним не туда, извиниться и попрощаться." };
const say = (text, bad) => { note.textContent = text; note.className = bad ? "hint err" : "hint"; };
const lost = () => dirty && !confirm("Изменения в настройках не сохранены. Перейти без них?");

export function initCreate(choose) {
  $("#copy").onclick = () => {
    if (S.talk) return;
    say("");
    copy.title.value = "";
    $("#new-from").textContent = `Настройки и справочники возьмём из «${S.manager.title}», контакты не копируются`;
    box.showModal();
    words.text.focus();
  };
  $("#new-close").onclick = () => box.close();
  box.onclick = (e) => { if (e.target === box) box.close(); };
  $("#new-examples").append(...Object.entries(EXAMPLES).map(([name, text]) => btn(name, () => { words.text.value = text; words.text.focus(); }, "small")));

  let busy = false;
  const work = async (form, text, job) => {
    if (busy || lost()) return;
    const b = $(".main,.small[type=submit]", form), was = b.textContent;
    busy = b.disabled = true;
    b.textContent = text;
    say("");
    try { await job(); box.close(); location.hash = "#setup"; } catch (e) { say(e.message, true); }
    busy = b.disabled = false;
    b.textContent = was;
  };
  words.onsubmit = (e) => {
    e.preventDefault();
    work(words, "Собираю, обычно до полуминуты…", async () => {
      const made = await api(withM("managers/draft"), "POST", { text: words.text.value });
      await choose(made.id);
      words.reset();
      told(made);
    });
  };
  copy.onsubmit = (e) => {
    e.preventDefault();
    work(copy, "Копирую…", async () => choose((await api(withM("managers"), "POST", { title: copy.title.value })).id));
  };
}

// что проверить человеку: показываем над настройками, пока не закроют
let about = null;
function told(made) {
  about = { id: S.m, ...made };
  drafted();
}
export function drafted() {
  const panel = $("#drafted"), on = about?.id === S.m;
  panel.hidden = !on;
  if (!on) return;
  panel.replaceChildren(el("h2", { textContent: "Кампания собрана, проверьте её" }),
    el("p", { className: "hint", textContent: `Нейросеть заполнила все разделы ниже, их можно править. Это стоило ${made(about.rub)}. Разговоры для стенда сейчас придумываются, через минуту можно пробовать обзвон.` }),
    about.notes.length > 0 && el("ul", {}, about.notes.map((textContent) => el("li", { textContent }))),
    el("div", { className: "save" }, btn("Понятно", () => { about = null; panel.hidden = true; })));
}
const made = (rub) => rub < .1 ? "меньше 10 копеек" : rub.toLocaleString("ru", { maximumFractionDigits: 2, minimumFractionDigits: 2 }) + " ₽";
