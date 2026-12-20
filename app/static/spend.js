// Страница «Расходы»: каждая подключённая нейросеть отдельно, дни, лимиты
import { $, el, api, when, fail, sec, many, table, th, dots, panel } from "./core.js";

export const rub = (v, d = 2) => v.toLocaleString("ru", { minimumFractionDigits: d, maximumFractionDigits: d }) + " ₽";
const KINDS = { live: "Разговоры", extract: "Разбор и чистовая расшифровка", call: "Голос в разговоре", greeting: "Приветствия", sample: "Образцы голосов", hear: "Распознавание речи", think: "Ответы робота", draft: "Настройка кампаний" };
const num = (text) => el("td", { className: "num", textContent: text });
const day = (iso, opts) => new Date(iso + "T12:00").toLocaleDateString("ru", opts);
const grid = (head, rows) => table(head.map((h) => th(h.replace(/^>/, ""), h[0] === ">" ? "num" : "")), rows);
const more = (title, ...kids) => el("details", { className: "panel glass more" }, el("summary", {}, el("h2", { textContent: title })), ...kids);

function chart(days) {
  const top = Math.max(...days.map((d) => d.rub)), step = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 5000].find((s) => top <= s * 3) || 10000;
  const max = Math.max(step, Math.ceil(top / step) * step), marks = [];
  for (let v = max; v >= 0; v -= step) marks.push(el("i", { style: `bottom:${v / max * 100}%` }, el("span", { textContent: v + " ₽" })));
  const tip = el("p", { className: "tip", hidden: true });
  const bars = days.map((d, i) => {
    const b = el("button", { type: "button", className: "bar-day" },
      el("b", { style: `height:${d.rub / max * 100}%` }), el("span", { textContent: i % 2 === days.length % 2 ? "" : day(d.day, { day: "numeric", month: "short" }) }));
    b.setAttribute("aria-label", `${day(d.day, { day: "numeric", month: "long" })}: ${rub(d.rub)}`);
    b.onpointerenter = b.onfocus = () => {
      tip.hidden = false;
      tip.replaceChildren(el("b", { textContent: rub(d.rub) }), ` ${day(d.day, { day: "numeric", month: "long" })}` + (d.parts.length ? ": " + d.parts.map((p) => `${p.name} ${rub(p.rub)}`).join(", ") : ""));
      tip.style.left = `clamp(170px, ${(i + 0.5) / days.length * 100}%, calc(100% - 170px))`;
    };
    b.onpointerleave = b.onblur = () => { tip.hidden = true; };
    return b;
  });
  return el("div", { className: "chart" }, el("div", { className: "grid" }, marks), el("div", { className: "bars" }, bars), tip);
}

function limits(data) {
  const f = el("form", { className: "limits" },
    [["day", "В день, ₽"], ["call", "На один разговор, ₽"], ["keep", "Не трогать на балансе, ₽"]].map(([k, t]) =>
      el("label", {}, t, el("input", { name: k, type: "number", min: 0, max: 10000, step: "any", value: data.limits[k], required: true }))),
    el("button", { className: "small", textContent: "Сохранить" }));
  const note = el("p", { className: "hint", role: "status", textContent: data.stopped
    ? data.stopped + " Новый звонок сейчас не начнётся, поднимите лимит."
    : `Считаются голоса и распознавание, сегодня ушло ${rub(data.limited)}. Ответы робота лимит не расходуют. Когда лимит на разговор кончится, робот попрощается сам. Дневной лимит не обрывает начатый разговор, но новый не начнётся.` });
  f.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("spend/limits", "PUT", Object.fromEntries(["day", "call", "keep"].map((k) => [k, Number(f[k].value)])));
      await spending();
    } catch (err) { note.className = "err"; note.textContent = err.message; }
  };
  return [f, note];
}

// сколько занято от лимита: число и полоска
const used = (n, top) => el("td", { className: "num" }, n.toLocaleString("ru") + (top ? ` из ${top.toLocaleString("ru")}` : ""),
  top ? el("span", { className: "bar" + (n > top * 0.8 ? " hot" : "") }, el("b", { style: `width:${Math.min(100, n / top * 100)}%` })) : null);
function google(g) {
  return more("Лимиты Google на сегодня",
    grid(["Модель", ">Запросов", ">Токенов", ">Токенов за самую занятую минуту", ">Отказов из-за лимита", ">Стоимость"], g.models.map((m) => el("tr", {},
      el("td", {}, el("b", { textContent: m.name })), used(m.requests, m.limits.rpd), num(m.tokens.toLocaleString("ru")), used(m.peak, m.limits.tpm),
      el("td", { className: "num" + (m.refused ? " err" : ""), textContent: m.refused }), num(rub(m.rub))))),
    el("p", { className: "hint" }, `Суточные счётчики обнулятся ${when(g.reset_at)}. Google не сообщает остаток программам, поэтому здесь наш подсчёт. Точные лимиты ключа: `,
      el("a", { href: "https://aistudio.google.com/rate-limit", target: "_blank", rel: "noopener", textContent: "Google AI Studio" })));
}

// карточка одной нейросети: сколько ушло, на что, какие модели работали
function net(n, d) {
  const g = n.id === "gemini" ? d.google : null, kinds = Object.entries(n.kinds).filter((x) => x[1] >= 0.005).sort((a, b) => b[1] - a[1]);
  const state = !n.ready ? ["Отключена", ""] : n.blocked || (d.stopped && !g) ? ["Лимит исчерпан", "err"] : ["Подключена", "ok"];
  const models = g ? [] : n.models.map((m) => el("li", {}, el("b", { textContent: m.name }), el("span", { textContent: rub(m.rub) }),
    el("small", { textContent: [{ hear: "распознаёт речь", think: "сочиняет ответы" }[m.what] || "озвучивает", m.requests ? many(m.requests, "запрос", "запроса", "запросов") : "ещё не работала", m.per || (m.price && "минута около " + rub(m.price)), m.wait !== null && "ответ через " + sec(m.wait * 1000)].filter(Boolean).join(", ") })));
  return el("article", { className: "net glass" },
    el("header", {}, el("h2", { textContent: n.name }), el("span", { className: "net-state " + state[1], textContent: state[0] })),
    el("p", { className: "sum" }, el("b", { textContent: rub(n.today) }), el("span", { textContent: "сегодня" })),
    dots([["В этом месяце", rub(n.month)], ["За всё время", rub(n.total)], n.balance && ["Осталось на балансе", rub(n.balance.rub), "Обновлено " + when(n.balance.at)], n.saved >= 0.005 && ["Сберегли на готовых фразах", rub(n.saved)],
      g && ["Минута разговора", "≈ " + rub(g.per_min)]].filter(Boolean)),
    kinds.length > 0 && el("div", { className: "split" }, kinds.map(([k, v]) => el("div", {}, el("span", { textContent: KINDS[k] || k }), el("b", { textContent: rub(v) }), el("i", {}, el("u", { style: `width:${v / n.total * 100}%` }))))),
    models.length > 0 && el("ul", {}, models),
    g && el("p", { className: "hint", textContent: `Считаем по тарифу Google и курсу ЦБ: 1 $ = ${rub(g.rate)}` }));
}

export async function spending() {
  const box = $("#money");
  let d;
  try { d = await api("spend"); } catch (e) { return fail(box, e); }
  const all = (k) => d.nets.reduce((s, n) => s + n[k], 0);
  const days = d.span.map((iso, i) => { const parts = d.nets.filter((n) => n.days[i] >= 0.005).map((n) => ({ name: n.name, rub: n.days[i] })); return { day: iso, rub: d.nets.reduce((s, n) => s + n.days[i], 0), parts }; });
  box.replaceChildren(
    panel(el("dl", { className: "totals" }, [["Сегодня", "today"], ["В этом месяце", "month"], ["За всё время", "total"]].map(([t, k]) => el("div", {}, el("dt", { textContent: t }), el("dd", { textContent: rub(all(k)) })))), chart(days)),
    el("div", { className: "nets" }, d.nets.map((n) => net(n, d))),
    panel(el("h2", { textContent: "Лимиты платных голосов и распознавания" }), ...limits(d)),
    google(d.google),
    more("Последние запросы",
      d.recent.length ? grid(["Когда", "Нейросеть", "Модель", "Что", ">Цена"], d.recent.map((r) => el("tr", {},
        el("td", { textContent: when(r.at) }), el("td", { textContent: r.net }), el("td", {}, [r.model, r.voice].filter(Boolean).join(", ")), el("td", { textContent: KINDS[r.kind] || r.kind }),
        num(r.saved ? "0 ₽, повтор" : (r.exact ? "" : "≈ ") + rub(r.rub)))))
        : el("p", { className: "empty", textContent: "Платных запросов ещё не было" }),
      el("p", { className: "hint", textContent: "Знак ≈ значит, что сервис не присылает точную цену и она посчитана по тарифу" })),
    el("p", { className: "hint plain" }, d.waiting.length ? `Ещё не подключены: ${d.waiting.join(", ")}. ` : "", el("a", { href: "#voices", textContent: "Подключить нейросеть" })));
}
