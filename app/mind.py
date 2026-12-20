"""Быстрый собеседник: ответ сочиняет текстовая модель Яндекса, а не Gemini Live.

Когда речь распознаёт Яндекс, а говорит отдельный голос, от Gemini Live нужен только текст. Он думает 0,6–1 с, каждый раз заново
слушает весь разговор и сочиняет звук, которого никто не услышит. Текстовая модель отвечает за 0,1–0,3 с и стоит дешевле.

Для разговора (call.py) это такое же соединение, как с Gemini Live: принимает слова человека, отдаёт текст ответа и вызовы функций
теми же сообщениями. Прошлые реплики берёт из журнала, поэтому помнит ровно то, что прозвучало. Сломалось — соединение закрывается,
и разговор подхватывает Gemini Live.
"""
import asyncio
import json
import logging
import re
import time

import httpx

from . import config, net, spend, store
from .links import CallError

log = logging.getLogger("mind")
URL = "https://ai.api.cloud.yandex.net/v1"
TIMEOUT = httpx.Timeout(4, connect=1.5)
LATE = 0.8       # обычно первое слово приходит за 0,1–0,2 с; молчит дольше — спрашиваем ещё раз по другому соединению
GATHER = 0.2    # первую фразу придерживаем на это время: чаще всего готов уже весь ответ, и озвучить его можно одним запросом
REST, PAUSE = 600, 60       # с: модель отказала или не ответила вовремя — столько её не спрашиваем, отвечает Gemini
TOKENS = 2.7     # знаков в одном токене: для оценки, пока сервис не прислал точное число
BYE = re.compile(r"(?:до свидания|до связи|всего доброго|всего хорошего|хорошего (?:вам )?(?:дня|вечера))[^?]*$", re.I)
SENTENCE = re.compile(r"[.!?…][»\")]*(?:\s|$)")
JUNK = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af*_#`]+")      # разметка и случайные иероглифы вслух не читаются
MACHINE = re.compile(r"автоответчик|голосов\w+ почт", re.I)
_resting: dict = {}      # модель: до какого времени её не спрашиваем
_names: dict = {}        # адрес и ключ: полные имена моделей, у каждого каталога они свои


def pick(m: dict) -> str:
    """Какая модель поведёт разговор. Пусто — Gemini Live."""
    if m.get("mind") == "gemini" or not config.key_for("yandex") or config.env("YANDEX_LLM_URL", URL) == "off":
        return ""
    return next((k for k in config.MINDS if _resting.get(k, 0) < time.monotonic()), "")


def price(model: str, tin: float, tout: float) -> float:
    return (tin * config.MINDS[model]["in"] + tout * config.MINDS[model]["out"]) / 1000


def per_min() -> float:
    """Рублей за минуту разговора: по своим звонкам, а пока их мало, по тарифу и обычным восьми ответам в минуту."""
    r = store._run("SELECT SUM(s.rub) rub, SUM(c.ended-c.started) sec FROM calls c JOIN (SELECT call_id, SUM(rub) rub FROM spend WHERE kind='think'"
                   " GROUP BY call_id) s ON s.call_id=c.id WHERE c.ended IS NOT NULL", one=True)
    return r["rub"] / r["sec"] * 60 if r["sec"] and r["sec"] > 120 else 8 * price(next(iter(config.MINDS)), 2300, 30)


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


def history(lines, skip=None) -> list:
    """Журнал разговора глазами модели. skip — строка, на которую сейчас отвечаем."""
    out, cut = [], False
    for x in lines:
        text = x["text"].strip()
        if x is skip or not text:
            continue
        if x["who"] == "bot":
            out.append({"role": "assistant", "content": text})
            cut = x.get("cut", False)
        else:
            mark = "[Ответ системы] " if x["who"] == "api" else "[Перебил тебя] " if cut else ""
            out.append({"role": "user", "content": mark + text})
            cut = False
    return out


class Clean:
    """Из потока слов убирает то, что нельзя произносить: пометки в скобках, разметку, имя функции вместо её вызова."""

    def __init__(self):
        self.buf, self.call = "", False

    def __call__(self, text, final=False) -> str:
        self.buf += text
        ready, self.buf = (self.buf, "") if final else (self.buf[:(at := max(self.buf.rfind(" "), self.buf.rfind("\n")) + 1)], self.buf[at:])
        for a, b in ("[]", "<>"):
            if ready.count(a) > ready.count(b) and not final:      # скобка ещё не закрылась
                at = ready.rfind(a)
                ready, self.buf = ready[:at], ready[at:] + self.buf
        ready = re.sub(r"\[[^\]]*(?:\]|$)|<[^>]*(?:>|$)", "", ready)
        if self.call or "end_call" in ready:
            self.call, ready = True, "" if self.call else ready.split("end_call")[0]
        return re.sub(r"\s+", " ", JUNK.sub("", ready))


class Mind:
    way, close_reason, close_code = "yandex", "", None

    def __init__(self, model, prompt, lines, tools, call_id=""):
        """prompt и lines — функции: задание меняется вместе с голосом, а журнал растёт."""
        self.model, self.prompt, self.lines, self.call_id = model, prompt, lines, call_id
        self.tools = [{"type": "function", "function": lower({"parameters": {"type": "object", "properties": {}}, **t})} for t in tools]
        self.out, self.job, self.closed = asyncio.Queue(), None, False
        self.past, self.now, self.wait = [], [], set()      # разговор до этой реплики; сама реплика и ответы функций на неё; чьих ответов ждём
        self.full, self.url, self.warming = "", config.env("YANDEX_LLM_URL", URL), None
        self.http = net.client(TIMEOUT)

    async def open(self):
        """Узнаёт полное имя модели. Заодно открываются соединения, и первый ответ их не ждёт."""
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
        return {"Authorization": "Api-Key " + config.key_for("yandex")}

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
            self.past, self.now, self.wait = history(*self.lines()), [{"role": "user", "content": text}], set()
            self.job = asyncio.create_task(self.answer())
        for r in msg.get("toolResponse", {}).get("functionResponses", []):
            await self.told(r)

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
            self.past, self.now = history(self.lines()[0]), [{"role": "user", "content": f"[Пришёл ответ «{r['name']}» на прошлый вопрос: {text}. Коротко расскажи о нём собеседнику.]"}]
        self.job = asyncio.create_task(self.answer())

    # ---------- ответ ----------
    async def ask(self):
        """Запрос до первого слова: (ответ, строки, первое сообщение, номер в учёте)."""
        messages = [{"role": "system", "content": self.prompt()}, *merged([*self.past, *self.now])]
        size = sum(len(x["content"] or "") for x in messages) + 300 * len(self.tools)
        rid = spend.think(self.model, price(self.model, size / TOKENS, 30), self.call_id)
        body = {"model": self.full, "messages": messages, "tools": self.tools, "stream": True, "stream_options": {"include_usage": True},
                "temperature": 0.3, "max_tokens": 220, "reasoning_effort": "none"}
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
        said, calls = "", {}
        try:
            asked = time.monotonic()
            r, parts, first, rid = await net.race([self.ask, self.ask], LATE, drop=lambda x: x[0].aclose())
            spend.set_wait(self.model, time.monotonic() - asked)
            clean, held, ready = Clean(), "", None      # ready — когда закончилась первая фраза
            try:
                step = first
                while step:
                    delta, usage = step
                    if usage:
                        spend.fix(rid, price(self.model, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)))
                    for x in delta.get("tool_calls") or []:
                        one, f = calls.setdefault(x.get("index", 0), {"id": "", "name": "", "args": ""}), x.get("function") or {}
                        one["id"] = x.get("id") or one["id"]
                        one["name"] += f.get("name") or ""
                        one["args"] += f.get("arguments") or ""
                    held += clean(delta.get("content") or "")
                    if not ready and SENTENCE.search(held):
                        ready = time.monotonic()
                    if ready and held.strip() and time.monotonic() - ready > GATHER:
                        said, held = said + held, self.word(held)
                    step = await anext(parts, None)
            except httpx.HTTPError:
                if not said + held:
                    raise      # ничего не сказано: пусть ответит Gemini
            finally:
                await r.aclose()
            held += clean("", True)
            self.finish(said, held, calls, clean.call)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("%s не ответила: %s", self.model, e or type(e).__name__)
            self.rest(e)
            self.job = None
            await self.close()

    def word(self, text) -> str:
        self.say(outputTranscription={"text": text})
        return ""

    def finish(self, said, held, calls, spelled):
        """Остаток ответа и вызовы функций. Прощание без end_call и end_call без прощания исправляем сами."""
        whole, want = (said + held).strip(), []
        for i, x in calls.items():
            try:
                args = json.loads(x["args"] or "{}")
            except ValueError:
                args = {}
            want.append({"id": x["id"] or f"call_{i}", "name": x["name"], "args": args if isinstance(args, dict) else {}})
        end = next((x for x in want if x["name"] == "end_call"), None)
        if not end and (spelled or BYE.search(whole)):
            end = {"id": "bye", "name": "end_call", "args": {"reason": "Попрощались"}}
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
