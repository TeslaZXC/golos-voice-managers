"""Быстрый собеседник: ответ сочиняет текстовая модель, а не Gemini Live.

Когда речь распознаёт Яндекс, а говорит отдельный голос, от Gemini Live нужен только текст. Он думает 0,6–1 с, каждый раз заново
слушает весь разговор и сочиняет звук, которого никто не услышит. Текстовая модель отвечает за 0,1–0,3 с и стоит дешевле.

Для разговора (call.py) это такое же соединение, как с Gemini Live: принимает слова человека, отдаёт текст ответа и вызовы функций
теми же сообщениями. Прошлые реплики берёт из журнала, поэтому помнит ровно то, что прозвучало.

Память. Модель видит последние реплики, а всё, что человек сказал раньше, хранит памятка (notes.py): так она не переспрашивает
и не читает за деньги весь разговор на каждой реплике. Сломалась — соединение закрывается, и разговор подхватывает следующая.
"""
import asyncio
import json
import logging
import re
import time

import httpx

from . import config, net, notes, spend, store, tunnel
from .links import CallError

log = logging.getLogger("mind")
URL = "https://ai.api.cloud.yandex.net/v1"
TIMEOUT = httpx.Timeout(4, connect=1.5)
LATE = {"yandex": 0.8, "tunnel": 1.1}       # обычно первое слово приходит за 0,1–0,2 с, у AITUNNEL за 0,6–0,8 с; молчит дольше — спрашиваем ещё раз
GATHER = 0.2    # первую фразу придерживаем на это время: чаще всего готов уже весь ответ, и озвучить его можно одним запросом
REST, PAUSE = 600, 60       # с: модель отказала или не ответила вовремя — столько её не спрашиваем
TOKENS = 2.7     # знаков в одном токене: для оценки, пока сервис не прислал точное число
MEMORY = 8      # столько последних реплик видит модель, остальное она знает из памятки
USUAL = (1500, 1100, 50)      # обычный ответ: токенов на входе, из них прочитанных повторно, и на выходе
BYE = re.compile(r"(?:до свидания|до связи|всего доброго|всего хорошего|хорошего (?:вам )?(?:дня|вечера))[^?]*$", re.I)
END = re.compile(r"<\s*конец\b\s*:?\s*([^<>\n]*)", re.I)
SENTENCE = re.compile(r"[.!?…][»\")]*(?:\s|$)")
JUNK = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af*_#`]+")      # разметка и случайные иероглифы вслух не читаются
MACHINE = re.compile(r"автоответчик|голосов\w+ почт", re.I)
AGAIN = "[Ты поставил <конец>, но вслух ничего не сказал. Ответь человеку: сначала слова, и только если прощаешься, <конец>.]"
SINCE = 1797767183      # 20.12.2026 задание сократили вдвое: разговоры до этого стоили дороже и в цену минуты не идут
_resting: dict = {}      # модель: до какого времени её не спрашиваем
_names: dict = {}        # адрес и ключ: полные имена моделей, у каждого каталога они свои


def able(model: str) -> bool:
    """Подключена ли модель и не отказывала ли она только что."""
    service = config.MINDS[model]["service"]
    if not config.key_for(service) or service == "yandex" and config.env("YANDEX_LLM_URL", URL) == "off":
        return False
    return _resting.get(model, 0) < time.monotonic() and not spend.short(0.05, service)


def pick(m: dict) -> str:
    """Какая модель поведёт разговор. Пусто — Gemini Live."""
    return next(filter(able, config.MIND_MODES.get(m.get("mind"), config.MIND_MODES["auto"])), "")


def price(model: str, tin: float, tout: float, cached=0.0) -> float:
    p = config.MINDS[model]
    return ((tin - cached) * p["in"] + cached * p["cached"] + tout * p["out"]) / 1000


def per_min(model="") -> float:
    """Рублей за минуту разговора: по своим звонкам этой модели, а пока их мало, по тарифу и обычным семи ответам в минуту."""
    model = model or config.MIND_MODES["auto"][0]
    r = store._run("SELECT SUM(s.rub) rub, SUM(c.ended-c.started) sec FROM calls c JOIN (SELECT call_id, SUM(rub) rub FROM spend WHERE kind='think' AND model=? AND at>?"
                   " GROUP BY call_id) s ON s.call_id=c.id WHERE c.ended IS NOT NULL", (model, max(SINCE, time.time() - 14 * 86400)), one=True)
    return r["rub"] / r["sec"] * 60 if r["sec"] and r["sec"] > 120 else 7 * price(model, USUAL[0], USUAL[2], USUAL[1])


def lower(schema):
    """Описание функции: у Gemini виды данных пишутся заглавными буквами, здесь строчными."""
    if isinstance(schema, dict):
        return {k: v.lower() if k == "type" and isinstance(v, str) else lower(v) for k, v in schema.items()}
    return [lower(x) for x in schema] if isinstance(schema, list) else schema


def merged(messages) -> list:
    """Подряд от одного собеседника — одно сообщение: иначе модель решит, что ответ пропущен."""
    out = []
    for x in messages:
        if out and x["role"] == out[-1]["role"] and x["role"] in ("user", "assistant") and not (x.get("tool_calls") or out[-1].get("tool_calls")):
            out[-1] = {**x, "content": out[-1]["content"] + "\n" + x["content"]}
        else:
            out.append(x)
    return out


def history(lines, skip=None, marks=()) -> list:
    """Журнал разговора глазами модели. skip — строка, на которую сейчас отвечаем, marks — заметки, с которыми она ответила."""
    out, cut, marks = [], False, dict(marks)
    for x in lines:
        text = x["text"].strip()
        if x is skip or not text:
            continue
        if x["who"] == "bot":
            out.append({"role": "assistant", "content": marks.get(notes.flat(text), "") + text})
            cut = x.get("cut", False)
        else:
            mark = "[Ответ системы] " if x["who"] == "api" else "[Перебил тебя] " if cut else ""
            out.append({"role": "user", "content": mark + text})
            cut = False
    return out


class Clean:
    """Из потока слов убирает то, что нельзя произносить: заметки и пометки в скобках, разметку, имя функции вместо её вызова."""

    def __init__(self):
        self.buf, self.call, self.begun = "", False, False

    def __call__(self, text, final=False) -> str:
        self.buf += text
        ready, self.buf = (self.buf, "") if final else (self.buf[:(at := max(self.buf.rfind(" "), self.buf.rfind("\n"), self.buf.rfind(">")) + 1)], self.buf[at:])
        if not final:      # скобка ещё не закрылась. Заметка кончается и вместе со строкой: иначе забытая скобка проглотила бы весь ответ
            at = max((m.start() for m in re.finditer(r"\[[^\]]*$|<[^<>\n]*$", ready)), default=len(ready))
            ready, self.buf = ready[:at], ready[at:] + self.buf
        ready = re.sub(r"\[[^\]]*(?:\]|$)|<[^<>\n]*(?:>|(?=<)|\n|$)", "", ready)
        if self.call or "end_call" in ready:
            self.call, ready = True, "" if self.call else ready.split("end_call")[0]
        ready = re.sub(r"\s+", " ", JUNK.sub("", ready))
        if not self.begun:      # точки и запятые между заметками вслух не нужны
            ready = ready.lstrip(" .,;:")
            self.begun = bool(ready)
        return ready


class Mind:
    close_reason, close_code = "", None

    def __init__(self, model, prompt, lines, tools, call_id="", memo=None, name=""):
        """prompt и lines — функции: задание меняется вместе с голосом, а журнал растёт. memo — памятка разговора, name — как зовут робота."""
        self.model, self.prompt, self.lines, self.call_id = model, prompt, lines, call_id
        self.way = self.service = config.MINDS[model]["service"]
        self.tools = [{"type": "function", "function": lower({"parameters": {"type": "object", "properties": {}}, **t})} for t in tools if t["name"] != "end_call"]      # о конце разговора модель пишет прямо в ответе: так задание короче
        self.memo, self.name, self.marks = memo, name, {}
        self.out, self.job, self.closed = asyncio.Queue(), None, False
        self.past, self.now, self.wait = [], [], set()      # разговор до этой реплики; сама реплика и ответы функций на неё; чьих ответов ждём
        self.full, self.warming = "", None
        self.http = net.client(TIMEOUT)

    @property
    def url(self) -> str:
        return config.env("YANDEX_LLM_URL", URL) if self.service == "yandex" else tunnel.base()

    async def open(self):
        """Узнаёт полное имя модели. Заодно открываются соединения, и первый ответ их не ждёт."""
        if self.service != "yandex":
            self.full, self.warming = self.model, asyncio.ensure_future(self.warm())
            return
        key = (self.url, config.key_for("yandex"))
        try:
            if key not in _names:
                r = await self.http.get(self.url + "/models", headers=self.headers(), timeout=4)
                if r.status_code != 200:
                    raise CallError(f"модели Яндекса ответили {r.status_code}")
                _names[key] = [x["id"] for x in r.json()["data"]]
            else:
                self.warming = asyncio.ensure_future(self.warm())
            self.full = next((x for x in _names[key] if f"/{self.model}/" in x + "/"), "")
            if not self.full:
                raise CallError("этой модели нет в каталоге")
        except (httpx.HTTPError, ValueError, KeyError, TypeError, CallError) as e:
            self.rest(e)
            await self.close()
            raise CallError(f"{self.model}: {e or type(e).__name__}") from None

    def rest(self, why):
        _resting[self.model] = time.monotonic() + (PAUSE if isinstance(why, httpx.HTTPError) else REST)

    def headers(self) -> dict:
        return {"Authorization": "Api-Key " + config.key_for("yandex")} if self.service == "yandex" else tunnel.auth()

    async def warm(self):
        await net.warm(self.http, self.url + "/models", headers=self.headers())

    # ---------- то, чего разговор ждёт от соединения ----------
    async def close(self):
        if not self.closed:
            self.closed = True
            self.out.put_nowait(None)
            for job in (self.job, self.warming):
                if job:
                    job.cancel()
            await self.http.aclose()

    def __aiter__(self):
        return self

    async def __anext__(self):
        if (msg := await self.out.get()) is None:
            raise StopAsyncIteration
        return msg

    def emit(self, **msg):
        self.out.put_nowait(json.dumps(msg, ensure_ascii=False))

    def say(self, **content):
        self.emit(serverContent=content)

    async def send(self, raw: str):
        msg = json.loads(raw)
        if text := msg.get("realtimeInput", {}).get("text"):
            if self.job and not self.job.done():      # человек добавил что-то, пока ответ сочинялся
                self.job.cancel()
                self.say(interrupted=True)
                self.say(turnComplete=True)
            memo = self.memo.brief() if self.memo else ""      # один раз на реплику: о странном числе просим переспросить тоже однажды
            self.past, self.now, self.wait = self.recent(*self.lines()), [{"role": "user", "content": f"{text}\n{memo}".strip()}], set()
            self.job = asyncio.create_task(self.answer())
        for r in msg.get("toolResponse", {}).get("functionResponses", []):
            await self.told(r)

    def recent(self, lines, skip=None) -> list:
        return history(lines, skip, self.marks)[-MEMORY if self.memo is not None else 0:]

    async def told(self, r):
        """Функция ответила. SILENT — просто запомнить, иначе рассказать об этом человеку."""
        text = json.dumps(r["response"], ensure_ascii=False)
        ours = r["id"] in self.wait
        self.wait.discard(r["id"])
        if ours:
            self.now.append({"role": "tool", "tool_call_id": r["id"], "content": text})
        if r["scheduling"] == "SILENT" or self.wait:
            return
        if self.job and not self.job.done():
            await asyncio.wait({self.job})
        if not ours:      # пока чужая система думала, разговор ушёл вперёд
            self.past, self.now = self.recent(self.lines()[0]), [{"role": "user", "content": f"[Пришёл ответ «{r['name']}» на прошлый вопрос: {text}. Коротко расскажи о нём собеседнику.]"}]
        self.job = asyncio.create_task(self.answer())

    # ---------- ответ ----------
    async def ask(self):
        """Запрос до первого слова: (ответ, строки, первое сообщение, номер в учёте)."""
        messages = [{"role": "system", "content": self.prompt()}, *merged([*self.past, *self.now])]
        size = sum(len(x["content"] or "") for x in messages) + 300 * len(self.tools)
        rid = spend.think(self.model, price(self.model, size / TOKENS, USUAL[2]), self.call_id)
        body = {"model": self.full, "messages": messages, "stream": True, "stream_options": {"include_usage": True},
                "temperature": 0, "max_tokens": 400, "reasoning_effort": "none", **({"tools": self.tools} if self.tools else {})}
        try:
            r = await self.http.send(self.http.build_request("POST", self.url + "/chat/completions", headers=self.headers(), json=body), stream=True)
        except httpx.ConnectError:
            spend.cancel(rid)
            raise
        try:
            if r.status_code != 200:
                spend.cancel(rid)
                raise CallError(f"{r.status_code}: {(await r.aread()).decode('utf-8', 'replace')[:200]}")
            parts = self.parts(r)
            return r, parts, await anext(parts, None), rid
        except BaseException:
            await r.aclose()
            raise

    async def parts(self, r):
        async for line in r.aiter_lines():
            if line.startswith("data:") and "[DONE]" not in line:
                got = json.loads(line[5:])
                if got.get("error"):
                    raise CallError(str(got["error"])[:200])
                delta = ((got.get("choices") or [{}])[0] or {}).get("delta") or {}
                if delta.get("content") or delta.get("tool_calls") or got.get("usage"):
                    yield delta, got.get("usage")

    async def answer(self):
        said, raw, calls = "", "", {}
        try:
            asked = time.monotonic()
            r, parts, first, rid = await net.race([self.ask, self.ask], LATE[self.service], drop=lambda x: x[0].aclose())
            spend.set_wait(self.model, time.monotonic() - asked)
            clean, held, ready = Clean(), "", None      # ready — когда закончилась первая фраза
            try:
                step = first
                while step:
                    delta, usage = step
                    if usage:
                        self.paid(rid, usage)
                    for x in delta.get("tool_calls") or []:
                        one, f = calls.setdefault(x.get("index", 0), {"id": "", "name": "", "args": ""}), x.get("function") or {}
                        one["id"] = x.get("id") or one["id"]
                        one["name"] += f.get("name") or ""
                        one["args"] += f.get("arguments") or ""
                    raw += delta.get("content") or ""
                    held += clean(delta.get("content") or "")
                    if not ready and SENTENCE.search(held):
                        ready = time.monotonic()
                    if ready and held.strip() and time.monotonic() - ready > GATHER:
                        said, held = said + (held := self.own(held)), self.word(held)
                    step = await anext(parts, None)
            except httpx.HTTPError:
                if not said + held:
                    raise      # ничего не сказано: пусть ответит Gemini
            finally:
                await r.aclose()
            held = self.own(held + clean("", True))
            self.remember(raw, said + held)
            end = END.search(raw)
            if end and not (said + held).strip() and not calls and not MACHINE.search(end[1]) and AGAIN not in self.now[-1]["content"]:
                self.now[-1] = {**self.now[-1], "content": self.now[-1]["content"] + "\n" + AGAIN}
                return await self.answer()
            self.finish(said, held, calls, clean.call, end)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("%s не ответила: %s", self.model, e or type(e).__name__)
            self.rest(e)
            self.job = None
            await self.close()

    def paid(self, rid, usage):
        """Точная цена ответа: AITUNNEL присылает её сам, у Яндекса считаем по токенам."""
        if usage.get("cost_rub") is not None:
            return spend.settle(rid, usage["cost_rub"], usage.get("balance"))
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        spend.fix(rid, price(self.model, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), cached))

    def remember(self, raw, spoken):
        """Заметки уходят в памятку и остаются в прошлых ответах: по ним модель видит, как отвечать дальше."""
        marks = "".join(x[0] for x in notes.NOTE.finditer(raw) if not END.match(x[0]))
        if self.memo is not None and marks:
            self.memo.take(marks)
        if self.memo is not None:
            self.memo.told(spoken.strip())
        if marks:
            self.marks[notes.flat(spoken)] = marks + "\n"

    def own(self, text) -> str:
        """Своё имя робот иногда принимает за имя собеседника: «Спасибо, Ольга!»"""
        if not self.name or any(x["who"] == "user" and self.name.lower() in x["text"].lower() for x in self.lines()[0]):
            return text
        return re.sub(rf"(?<=[а-яё]), {re.escape(self.name)}(?=[.!?,])", "", text)

    def word(self, text) -> str:
        self.say(outputTranscription={"text": text})
        return ""

    def finish(self, said, held, calls, spelled, ending=None):
        """Остаток ответа и вызовы функций. Прощание без пометки о конце и конец без прощания исправляем сами."""
        whole, want = (said + held).strip(), []
        for i, x in calls.items():
            try:
                args = json.loads(x["args"] or "{}")
            except ValueError:
                args = {}
            want.append({"id": x["id"] or f"call_{i}", "name": x["name"], "args": args if isinstance(args, dict) else {}})
        if ending and whole.endswith("?"):      # спросил и ждёт ответа: трубку класть рано
            ending = None
        end = next((x for x in want if x["name"] == "end_call"), None)
        if not end and (ending or spelled or BYE.search(whole)):
            end = {"id": "bye", "name": "end_call", "args": {"reason": (ending[1].strip(" .") if ending else "") or "Попрощались"}}
            want.append(end)
        if end and not whole and not MACHINE.search(str(end["args"].get("reason", ""))):
            held = "Спасибо за разговор, до свидания!"
        if not whole and not want:
            held = "Повторите, пожалуйста, плохо слышно."
        if held.strip():
            self.word(held)
        if calls:
            self.now.append({"role": "assistant", "content": whole, "tool_calls": [
                {"id": x["id"], "type": "function", "function": {"name": x["name"], "arguments": json.dumps(x["args"], ensure_ascii=False)}} for x in want]})
        if want:
            self.wait = {x["id"] for x in want if calls}
            self.emit(toolCall={"functionCalls": want})
        self.say(generationComplete=True)
        self.say(turnComplete=True)
