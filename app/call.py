"""Один разговор: браузер <-> сервер <-> тот, кто сочиняет ответ, и сервис озвучки.

Кто отвечает. Быстрая текстовая модель (mind.py): она думает 0,1–0,3 с и получает памятку о том, что человек уже сказал
(notes.py). Отказала — с того же места отвечает следующая модель, а когда не осталось ни одной, Gemini Live: её текст озвучиваем так же.

Кто говорит. Сервис выбранного голоса. Сломался — остаток фразы и весь разговор дальше ведёт похожий голос другого подключённого сервиса.

Кто слышит слова. Быстрое распознавание (Яндекс) идёт, пока человек говорит (stream.py), и робот получает готовый текст, а не
звук: так он не путает числа. Медленное распознаёт параллельно: ответ его не ждёт, а в журнал, карточку и (со следующей
репликой) в память робота попадает его текст. Без распознавания всё слышит сам Gemini.
"""
import asyncio
import base64
import json
import logging
import re
import time
import uuid
from collections import deque
from contextlib import AsyncExitStack, aclosing
from difflib import SequenceMatcher
from statistics import median

import httpx
import websockets

from . import actions, catalog, config, gem, greeting, lexicon, links, lively, mind, net, notes, services, speech, spend, store, stream, stt
from .audio import IN_RATE, OUT_RATE, Gain, Recorder, Stretch, Vad, rms
from .links import CallError
from .numbers_ru import numbers
from .tempo import Manner

log = logging.getLogger("call")
END_CALL = {"name": "end_call",
            "description": "Завершить звонок. Вызывать только после того, как ты попрощался вслух.",
            "parameters": {"type": "OBJECT", "properties": {
                "reason": {"type": "STRING", "description": "Чем закончился разговор, одной фразой"}}}}
REASONS = {"silence": "Автосброс: в трубке тишина", "robot": "Разговор завершил робот",
           "machine": "Ответил автоответчик", "limit": "Разговор дошёл до предела 15 минут", "user": "Трубку положил человек", "money": "Разговор дошёл до лимита трат", "error": "Ошибка"}


# так говорит автоответчик или сама сеть, а не человек
MACHINE = re.compile(r"автоответчик|голосов\w+ почт|оставьте\s+(?:\w+\s+){0,2}сообщени|после\s+(?:звукового\s+|короткого\s+)?сигнала|"
                     r"абонент\w*\s+(?:\w+\s+)?(?:недоступен|не\s+отвечает|не\s+может)|выключен\s+или\s+(?:\w+\s+)?вне\s+зоны|набранный\s+вами\s+номер", re.I)
CLAUSE = re.compile(r"^(.{5,}?),\s+(?=\S)|^(.{18,}?)\s+(?=(?:или|и|а|но|что|чтобы|если|когда|чем|как)\s)", re.S)
OPENING = re.compile(r"^(.{18,}?),\s+(?=\S)|^(.{18,}?)\s+(?=(?:или|и|а|но|что|чтобы|если|когда|чем|как)\s)", re.S)      # длинное начало ответа
ENDED = re.compile(r"(?:[!?…]|[а-яё]{3}\.)[»\")]*\s*$", re.I)      # фраза точно закончена: «15 т.» сюда не подходит
SENTENCE = re.compile(r"^(.*?[.!?…]+[»\")]*)\s+", re.S)
CUT = "[Тебя перебили, твоя прошлая фраза прозвучала не до конца.]"
RUSHED = "[Ты ответил слишком рано: человек просто сделал паузу. Это продолжение его прошлой фразы. Не извиняйся и ответь на всё вместе.]"
BLUR = "[Собеседник что-то сказал, но слов не разобрать. Коротко переспроси.]"
WRAP = "[Разговор затянулся, пора заканчивать. Коротко повтори, что записано, скажи, что остальное уточнит менеджер, и попрощайся.]"
NOISE = "[Это был посторонний шум, собеседник ничего не сказал. Продолжай.]"
NEARBY = "[Эта реплика прозвучала заметно тише обычного: возможно, говорил не собеседник, а кто-то рядом с ним. Если она не по делу, не отвечай на неё и коротко вернись к своему вопросу.]"
HELLO = re.compile(r"^\W*(?:алл?[её]|вы слышите|меня слышно|слышно меня)\b", re.I)      # на это отвечают словами, а не «угу»
ECHO = "[Это было эхо твоего же голоса, собеседник ничего не сказал, а твоя фраза оборвалась. Коротко повтори последний вопрос.]"


def split_sentences(buf: str, final=False):
    """Отрезает готовые фразы, чтобы озвучивать их, не дожидаясь конца ответа."""
    out = []
    while True:
        m = SENTENCE.match(buf)
        if m:
            out.append(m[1].strip())
            buf = buf[m.end():]
            continue
        if len(buf) > 140 and (cut := buf.rfind(", ", 40)) > 0:
            out.append(buf[:cut + 1].strip())
            buf = buf[cut + 2:]
            continue
        break
    if final and buf.strip():
        out.append(buf.strip())
        buf = ""
    return [s for s in out if re.search(r"\w", s)], buf


def plain_words(text: str) -> list:
    return re.findall(r"\w+", text.lower().replace("ё", "е"))


def without_echo(text: str, spoken: str, short=False) -> str:
    """Убирает из услышанного слова самого робота: динамик мог попасть в микрофон.

    Эхо — это три слова подряд из того, что робот только что говорил. short — хватит и одного: эхо в этом разговоре уже было.
    """
    heard, own = plain_words(text), plain_words(spoken)
    same = SequenceMatcher(None, heard, own, autojunk=False).find_longest_match()
    if same.size < 3 and not (short and heard and same.size == len(heard)):
        return text
    rest = heard[:same.a] + heard[same.a + same.size:]
    return "" if set(rest) <= set(own) else " ".join(rest)


class Turn:
    """Одна фраза человека: что расслышал Gemini и что услышало второе распознавание.

    После короткой паузы человек продолжает ту же мысль: новая фраза цепляется к прошлой
    и пишется с ней в одну строку журнала.
    """

    def __init__(self, prev=None, line=None):
        self.prev, self.next, self._line = prev, None, line
        self.raw, self.text, self.at, self.end, self.void = "", "", 0.0, 0.0, False
        self.gap, self.rushed = 0.0, False      # сколько человек молчал перед этим куском и успел ли робот влезть в паузу
        self.loud, self.far = 0.0, False      # громкость речи и похоже ли, что сказал кто-то рядом
        self.over, self.spoken, self.echo, self.level = False, "", False, 0.0      # заговорили поверх робота, что он тогда говорил, эхо ли это, громкость
        self.parts, self.pcm, self.cut, self.sent = [], b"", False, False      # для быстрого распознавания: куски текста, звук, перебил ли робота, ушло ли в Gemini
        if prev:
            prev.next = self

    @property
    def first(self):
        return self.prev.first if self.prev else self

    @property
    def line(self):
        return self.first._line

    @property
    def chain(self) -> list:
        turn, out = self.first, []
        while turn:
            out.append(turn)
            turn = turn.next
        return out

    @property
    def whole(self) -> str:
        return " ".join(filter(None, (x.text or x.raw.strip() for x in self.chain)))


def differs(a: str, b: str) -> bool:
    """Расслышано по-разному: другие числа или большая часть слов."""
    wa, wb = (set(re.findall(r"\w+", x.lower().replace("ё", "е"))) for x in (a, b))
    return numbers(a) != numbers(b) or len(wa & wb) < 0.6 * max(len(wa), len(wb), 1)


class Call:
    LIMIT = 15 * 60   # предел длины разговора, с
    NOTICE = 1.5   # сколько секунд ждать, что Gemini заметит речь; не заметил — это был шум
    HOLD = 12   # сколько секунд ждать расшифровку прошлой фразы
    BREATHER = 2.0   # заговорил снова раньше, чем через столько секунд, — не договорил, а не ответил роботу
    JOIN = 2.5   # пока ответ не зазвучал, столько секунд считаем новую речь продолжением фразы
    SHORT = 3 * IN_RATE * 2   # короткое начало (например, полчисла) пересылаем вместе с продолжением, длинное дополняем
    AHEAD = 3 * IN_RATE   # платную фразу заказываем, когда до конца прошлой осталось столько: перебьют — не заплатим
    LAST_WORDS = 1.0   # короткое «да» в конце вопроса — уже ответ, а посреди фразы — поддакивание
    LONG, BREATH, NOD_EVERY = 5 * IN_RATE, IN_RATE * 4 // 25, 9 * IN_RATE   # «угу»: рассказ длиннее 5 с, вдох 160 мс, не чаще раза в 9 с
    SLOWEST = 650   # до стольких миллисекунд растёт пауза перед ответом, если человек говорит с остановками
    RESPOND = 0.4   # столько после конца фразы ждём ответа, прежде чем отозваться коротким «угу»: человек слышит, что его поняли
    RESPOND_TEXT = 0.8   # а быстрая модель к этому времени обычно уже отвечает, и «угу» только задержало бы ответ
    HEAD_START, SLOW_START = 0.5, 1.1   # ждём, не продолжит ли человек, а модель за столько до конца ожидания уже думает. Дешёвой нужно дольше, и лишний вопрос ей почти ничего не стоит
    QUIET_LINK = 3.0   # столько Gemini не отвечает на фразу — просим секундочку
    STUCK = 0.9   # проверка связи обычно возвращается за 0,2 с; молчит дольше — соединяемся другим путём
    GIVE_UP = 6.0   # связь есть, а ответа столько нет — спрашиваем то же самое в новом соединении
    REVIVES = 3   # столько обрывов за звонок переживаем
    PATIENCE = 1.0   # дольше этого чужая система молчит — робот просит секунду
    ANSWER_PHONE = 30   # столько первых секунд слушаем, не автоответчик ли это
    SURE = 0.9   # действие во внешней системе ждёт, не договорит ли человек
    EARLY = IN_RATE * 4 // 25   # 160 мс тишины: фраза, похоже, кончилась, начинаем распознавать её, не дожидаясь конца паузы
    SEGMENT = 4 * IN_RATE * 2   # в длинном рассказе распознаём куски по ходу дела, чтобы в конце ждать только последний
    BREAK, SPARE = IN_RATE // 5, IN_RATE // 10   # потоку: 200 мс тишины — конец куска; если человек говорит с остановками, ждём дольше, но не до самого конца паузы
    LEAD = 12   # столько кадров до начала речи слышит поток: с разбегом он точнее узнаёт первое слово
    GUESSES = 2   # столько раз за фразу можно начать распознавать зря: это стоит денег
    OVER, NEAR = 0.45, 0.3   # тише этой доли обычного голоса клиента — говорит кто-то рядом: поверх робота и в тишине. Сам клиент на записях не бывал тише 0,5
    STRANGER = 0.06   # пока голос клиента не знаем, речь тише этой поверх робота сверяем по словам
    TRUST = 6 * IN_RATE   # робот молчит дольше 6 с — слушаем любую речь: вдруг клиент отошёл от микрофона
    MUMBLE = 1.2 * IN_RATE * 2   # столько речи без единого слова — не шорох: человека надо переспросить
    NEARLY = 0.8   # шум прервал робота, когда договорить оставалось меньше: вопрос уже прозвучал, повторять нечего

    def __init__(self, client, manager: dict, mid="default", contact: dict | None = None):
        self.client, self.m, self.mid, self.contact = client, manager, mid, contact
        self.cid, self.jobs = None, set()
        self.actions = {a["key"]: a for a in manager.get("actions", []) if a["enabled"]}
        self.voice = config.voice(manager["voice"])
        self.tag = uuid.uuid4().hex
        self.pipes, self.broken = {}, set()      # соединения с сервисами озвучки живут весь разговор; какие сервисы в нём отказали
        self.notes = notes.Notes(manager)      # что человек уже сказал и что осталось узнать
        self.gemini = None      # кто отвечает, он же соединение
        self.tail, self.blurs, self.wrapped, self.broke = 0.0, 0, False, False      # сколько секунд не договорил робот; сколько раз подряд не разобрали слов; просили ли закругляться; кончился ли лимит на разговор
        self.want = None     # голос, на который попросили перейти со следующего ответа
        self.model = manager["model"]      # кто ведёт разговор
        self.next = self.moving = self.stack = None        # соединение с другой моделью готовим заранее
        self.search = catalog.tool(mid)
        self.history = store.history(contact["id"]) if contact else []
        self.rec = Recorder()
        self.manner, self.stretch, self.paced = Manner(manager.get("tempo", "auto")), Stretch(), 0.0      # темп речи; на какую фразу уже подстроились
        self.lines, self.cur = [], {"user": None, "bot": None}
        self.metrics = {"latency_ms": [], "barge_ms": [], "link_ms": [], "server_ms": []}
        self.generating = self.drop = False
        self.voiced, self.pre = True, ''   # зазвучал ли ответ на последнюю фразу и текст до первого звука
        self.again, self.turn = False, Turn()
        self.ear = config.ear(manager)
        self.quick = stt.fast(self.ear)      # отвечаем на готовый текст, а не на звук
        self.brain = mind.pick(manager) if self.quick else ""      # быстрая текстовая модель; пусто — отвечает Gemini Live
        self.habits, self.prompts, self.hold_until = deque(maxlen=4), {}, 0.0      # задания для неё; раньше этого времени ответ не звучит: вдруг человек не договорил
        self.tap = self.tapped = None      # поток распознавания и тот, куда уходит идущая фраза
        self.hearing = self.early = self.spoken = None      # ждём текст фразы; распознавание, начатое на паузе; фраза, которую пришлось отдать звуком
        self.begin = self.guesses = self.misses = self.revived = 0
        self.ear_trouble = ""      # почему не вышло распознать
        self.fresh = self.redo = False      # модель не слышала начала разговора; ответ пропал вместе с соединением
        self.inflight = self.missed = self.stopping = False      # Gemini ещё шлёт ответ; часть ответа выбросили, пока человек говорил; Gemini закрывает перебитый ответ
        self.news = ""      # что сообщить роботу вместе со следующей фразой
        self.called, self.called_text = b"", ""
        self.checks, self.fix = set(), ""      # идущие распознавания и поправка для робота
        self.closing_since = None
        self.last_active = 0
        self.vad, self.gain = Vad(manager["pause_ms"]), Gain()
        self.pause = self.vad.pause
        self.nodded, self.nod_text, self.machine = -self.NOD_EVERY, "", False
        self.words = stt.vocabulary(manager)
        self.phrase, self.heard, self.phrase_end = bytearray(), True, 0.0
        self.held, self.held_ended = None, False
        self.open = self.noticed = self.noise = False
        self.reached = None   # когда Gemini точно получил конец фразы
        self.aside_end, self.sent_at = 0, None      # когда доиграет «угу»; когда фраза ушла в Gemini, для замеров
        self.echoes, self.echo_level = 0, 0.0      # сколько раз робот услышал сам себя и как громко
        self.levels = []      # как громко говорит клиент, по фразам
        self.responded = self.asked_again = 0.0      # на какую фразу уже отозвались; на какую фразу ответа не дождались и спросили ещё раз
        self.born, self.trace = time.monotonic(), [] if config.env("APP_TRACE") else None
        self.buf, self.said = "", ""
        self.tts_queue, self.tts_task = asyncio.Queue(), None
        self.http = self.hello = self.warming = None
        self.heard_mic = time.monotonic()
        self.lock = asyncio.Lock()

    # ---------- отправка в браузер ----------
    async def event(self, type_, **data):
        async with self.lock:
            await self.client.send_text(json.dumps({"type": type_, **data}, ensure_ascii=False))

    async def play(self, pcm: bytes):
        """Звук робота в нужном темпе."""
        while not self.voiced and (self.listening or time.monotonic() < self.hold_until + 0.3 * bool(self.vad.near)):      # человек снова заговорил: ждём, слова это или шорох
            await asyncio.sleep(0.02)
        if not self.voiced and self.paced != self.phrase_end:
            self.paced = self.phrase_end
            self.stretch.reset()
            await self.match_pace()
        if pcm := self.stretch(pcm, self.manner.speed):
            await self.emit(pcm)

    async def played(self):
        """Фраза отдана целиком: досылаем хвостик, который придержал темп."""
        if pcm := self.stretch.flush():
            await self.emit(pcm)

    async def match_pace(self):
        """Ответ вот-вот зазвучит: подстраиваемся под то, как человек только что говорил."""
        turn = self.turn
        if not turn.whole:
            return
        told = self.manner.listen(turn.whole, b"".join(x.pcm for x in turn.chain) or bytes(self.phrase))
        self.metrics["tempo"] = self.manner.speed
        if self.manner.rate:
            self.metrics["pace"] = self.manner.rate
        if told:
            await self.event("note", text=told, calm=True)

    async def emit(self, pcm: bytes):
        if not self.voiced and self.aside_end > self.rec.pos:      # браузер начнёт ответ после «угу», запись тоже
            self.rec.bot_end = max(self.rec.bot_end, self.aside_end)
        self.rec.add_bot(pcm)
        async with self.lock:
            await self.client.send_bytes(pcm)
        if not self.voiced and self.phrase_end:   # сколько ответ шёл на самом сервере, без сети до браузера
            self.metrics["server_ms"].append(round((time.monotonic() - self.phrase_end) * 1000))
        self.voiced = True
        await self.show_pre()

    async def show_pre(self):
        """Текст робота показываем, только когда он зазвучал: неуслышанного ответа как будто не было."""
        if self.pre:
            text, self.pre = self.pre, ""
            await self.add_text("bot", text)

    async def add_text(self, who, text):
        if who == "user":
            return await self.hear_user(text)
        line = self.cur[who]
        if line is None:
            line = {"id": len(self.lines) + 1, "who": who, "text": "", "t": round(self.rec.pos / IN_RATE, 1)}
            self.lines.append(line)
            self.cur[who] = line
        line["text"] += text
        await self.send_line(line)

    async def hear_user(self, text):
        """Расшифровка от Gemini. Пока вторая нейросеть не ответила, показываем её."""
        turn = self.spoken or self.turn
        if not self.quick and turn.line and not turn.raw and (self.open or time.monotonic() - self.phrase_end < 0.12):
            return   # запоздавший хвост прошлой расшифровки, сейчас придёт полная
        turn.raw += text
        self.check_machine(turn.raw)
        if not turn.text:
            await self.write_user(turn)

    def check_machine(self, text):
        """Автоответчик узнаём по его словам сразу, а не ждём, пока он договорит."""
        if self.rec.pos < self.ANSWER_PHONE * IN_RATE and MACHINE.search(text):
            self.machine = True
            self.metrics["robot_reason"] = "автоответчик"

    async def write_user(self, turn):
        if not turn.line:
            first = turn.first
            first._line = {"id": len(self.lines) + 1, "who": "user", "text": "", "t": round(first.at, 1)}
            # расшифровка приходит отдельно и может отстать от ответа робота
            at = next((i for i, x in enumerate(self.lines) if x["who"] == "bot" and x["t"] >= first._line["t"]), len(self.lines))
            self.lines.insert(at, first._line)
        turn.line.update(text=turn.whole, end=round(max(x.end for x in turn.chain), 1), ear=any(x.text for x in turn.chain))      # по времени запись фразы потом найдёт проверка расшифровки
        await self.send_line(turn.line)

    def later(self, coro):
        """Работа рядом с разговором: он её не ждёт, но в конце звонка даёт ей закончиться."""
        job = asyncio.create_task(coro)
        self.checks.add(job)
        job.add_done_callback(self.checks.discard)
        return job

    async def check_text(self, turn, pcm):
        """Вторая нейросеть слушает ту же фразу. Не вышло — остаётся текст Gemini."""
        start = time.monotonic()
        try:
            text = await stt.hear(self.http, self.ear, pcm, self.tag, self.words)
        except CallError as e:
            return self.note("распознавание", str(e))
        self.metrics.setdefault("ear_ms", []).append(round((time.monotonic() - start) * 1000))
        if not text or turn.void:
            return
        turn.text = text
        self.check_machine(text)
        if turn.raw and differs(turn.raw, text):
            self.fix = text
            self.metrics["fixed"] = self.metrics.get("fixed", 0) + 1
        try:
            await self.write_user(turn)
            await self.spent()
        except Exception:      # трубку уже положили: в журнал текст всё равно попадёт
            pass

    async def send_line(self, line):
        at = self.lines.index(line)
        after = self.lines[at + 1]["id"] if at + 1 < len(self.lines) else None
        await self.event("line", id=line["id"], who=line["who"], text=line["text"].strip(),
                         before=after, cut=line.get("cut", False))

    def close_lines(self):
        self.cur = {"user": None, "bot": None}

    # ---------- Gemini: кто ведёт разговор ----------
    def mind(self) -> str:
        """Кто ведёт разговор: быстрая модель, а без неё Gemini, который отдаёт весь текст сразу."""
        return self.brain or config.FAST_MODEL

    @property
    def fast(self) -> bool:
        """Весь текст ответа приходит сразу, а не со скоростью речи."""
        return self.model == config.FAST_MODEL or self.model in config.MINDS

    @property
    def texting(self) -> bool:
        """Отвечает текстовая модель: звука от неё не бывает."""
        return isinstance(self.gemini, mind.Mind)

    def prompt(self) -> str:
        """Задание текстовой модели. Меняется только вместе с голосом: одинаковое начало сервис читает быстрее."""
        key = self.voice["id"], self.m["robot_name"]
        if key not in self.prompts:
            self.prompts[key] = config.system_prompt({**self.m, "voice": key[0]}, self.contact, self.history, bool(self.search), brief=True)
        return self.prompts[key]

    def tools(self) -> list:
        return [END_CALL, *([self.search] if self.search else []), *map(actions.declaration, self.actions.values())]

    async def connect(self, voice, avoid=""):
        """Открывает разговор нужной моделью. Быстрая недоступна — берём следующую. Отдаёт (соединение, модель).

        avoid — путь, на котором связь встала: начинаем с другого.
        """
        for model in dict.fromkeys((self.mind(), *filter(mind.able, config.MIND_MODES.get(self.m.get("mind"), ()) if self.brain else ()), config.FAST_MODEL, config.MODELS[0])):
            try:
                if model in config.MINDS:
                    ws = mind.Mind(model, self.prompt, lambda: (self.lines, self.turn.line), self.tools(), self.tag, self.notes, self.m["robot_name"])
                    self.stack.push_async_callback(ws.close)
                    await ws.open()
                    self.brain = model
                    return ws, model
                ws = await self.stack.enter_async_context(links.gemini(model, avoid))
                await ws.send(json.dumps(self.setup(model, voice), ensure_ascii=False))
                if "setupComplete" not in json.loads(await asyncio.wait_for(ws.recv(), 12)):
                    raise CallError("Gemini ответил не так, как ожидалось.")
                return ws, model
            except (CallError, websockets.ConnectionClosed, TimeoutError) as e:
                if model == config.MODELS[0]:
                    raise
                log.warning("%s недоступна: %s", model, e)

    async def move(self, voice):
        """Соединение скоро закроют: готовим новое, пока говорит прежнее."""
        try:
            self.next = await self.connect(voice)
        except (CallError, websockets.WebSocketException, TimeoutError) as e:
            log.warning("модель разговора не сменилась: %s", type(e).__name__)

    def swap(self):
        """Новая модель берёт разговор между фразами. Что было раньше, ей расскажет первая же реплика."""
        old, (self.gemini, self.model), self.next = self.gemini, self.next, None
        self.generating = self.inflight = self.stopping = False
        self.fresh = True
        self.stretch.reset()
        self.later(old.close())

    def recap(self) -> str:
        """Что рассказать модели вместе со следующей фразой, если она только что взяла разговор."""
        past, self.fresh = self.before() if self.fresh and not self.texting else "", False      # текстовая модель читает сам журнал
        return past

    def before(self) -> str:
        """Пересказ разговора для модели, которая его не слышала."""
        names = {"user": "Собеседник", "bot": "Ты", "api": "Система"}
        talk = " ".join(f"{names[x['who']]}: «{x['text'].strip()}»" + (" (тебя перебили)." if x.get("cut") else ".") for x in self.lines if x["text"].strip() and x is not self.turn.line)
        return " ".join(filter(None, [f"[Разговор до этого места. {talk} Продолжай с него, вслух об этом не упоминай.]" if talk else "", self.notes.brief() if self.notes else ""]))

    def setup(self, model, voice) -> dict:
        return {"setup": {
            "model": "models/" + model,
            "generationConfig": links.voice_setup(voice),
            "systemInstruction": {"parts": [{"text": config.system_prompt({**self.m, "voice": voice["id"]}, self.contact, self.history, bool(self.search), self.quick)}]},
            "inputAudioTranscription": {"languageCodes": ["ru-RU"]}, "outputAudioTranscription": {},
            "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}},
            "contextWindowCompression": {"slidingWindow": {}},
            "tools": [{"functionDeclarations": self.tools()}]}}

    def note(self, *what):
        """Порядок событий для отладки: без звука и без ключей. Включается APP_TRACE=1."""
        if self.trace is not None:
            self.trace.append([round(time.monotonic() - self.born, 2), *what])

    async def send(self, obj):
        kind = next(iter(obj.get("realtimeInput", obj)))
        if kind != "audio":
            self.note(">", kind)
        try:
            await self.gemini.send(json.dumps(obj, ensure_ascii=False))
        except websockets.ConnectionClosed:      # что делать с обрывом, решает from_gemini: он переподключится и повторит фразу
            pass

    async def from_gemini(self):
        while True:
            ws, why = self.gemini, CallError("Gemini завершил сессию.")
            try:
                async for raw in ws:
                    if ws is self.gemini:
                        await self.take(json.loads(raw))
            except websockets.ConnectionClosed as e:
                why = e
            if ws is self.gemini and not await self.revive(ws):
                raise why

    async def revive(self, ws) -> bool:
        """Связь с Gemini оборвалась посреди звонка: соединяемся заново и продолжаем с того же места."""
        if links.final(ws.close_reason, ws.close_code) or self.revived >= self.REVIVES:
            return False
        if isinstance(ws, mind.Mind):      # текстовая модель отказала: отвечает следующая, а если её нет, Gemini
            self.brain = mind.pick(self.m)
        self.revived += 1
        log.warning("соединение закрылось посреди разговора: %s %s", self.model, ws.close_code or "")
        try:
            self.next = self.next or await self.connect(self.voice, ws.way)
        except (CallError, websockets.WebSocketException, TimeoutError):
            return False
        self.metrics["revived"] = self.revived
        self.swap()
        self.redo = True
        return True

    def owed(self) -> bool:
        """Человек договорил, а ответа ещё не слышно."""
        said = self.turn.sent and (self.turn.text or self.spoken is self.turn) if self.quick else len(self.phrase) > 0
        return bool(said) and not (self.voiced or self.pre or self.open)

    async def detour(self, ws, answer):
        """Связь встала. Ждём её и одновременно соединяемся другим путём: кто успел первым, с тем и говорим."""
        spare = asyncio.create_task(self.connect(self.voice, ws.way))
        done, _ = await asyncio.wait({answer, spare}, timeout=self.STUCK, return_when=asyncio.FIRST_COMPLETED)
        if not done:
            await self.event("slow")
        await asyncio.wait({answer, spare}, return_when=asyncio.FIRST_COMPLETED)
        if not answer.done() and not spare.exception():
            # робот на полуслове: старое соединение ещё может дослать остаток, а новое начало бы заново
            while not answer.done() and ws is self.gemini and self.voiced and self.generating:
                await asyncio.wait({answer}, timeout=0.1)
            if not answer.done() and ws is self.gemini and not self.next:
                self.next, self.redo = spare.result(), True
                self.metrics["detours"] = self.metrics.get("detours", 0) + 1
                return await self.event("link_ok")
        spare.add_done_callback(self.unused)      # связь вернулась раньше
        await answer
        await self.event("link_ok")

    def unused(self, spare):
        if not spare.cancelled() and not spare.exception():
            self.later(spare.result()[0].close())

    async def ask_again(self, end):
        """Связь есть, а ответа нет: повторяем вопрос в новом соединении."""
        if self.texting:
            self.gemini.rest(TimeoutError())
            self.brain = mind.pick(self.m)
        try:
            fresh = await self.connect(self.voice, self.gemini.way)
        except (CallError, websockets.WebSocketException, TimeoutError):
            return
        if self.phrase_end == end and self.owed() and not self.next:
            self.next, self.redo = fresh, True
        else:
            self.later(fresh[0].close())

    async def reopen(self):
        """Соединение сменилось, пока человек говорит: новое слышит фразу с самого начала."""
        self.redo = False
        if self.next:
            self.swap()
        sound, self.phrase, self.noticed = bytes(self.phrase), bytearray(), False
        await self.send({"realtimeInput": {"activityStart": {}}})
        if past := self.recap():
            await self.send({"realtimeInput": {"text": past}})
        await self.phrase_audio(sound)

    async def resend(self):
        """Новое соединение берёт разговор. Если человек ждёт ответа, его последнюю фразу повторяем."""
        self.redo, owed = False, self.owed()
        if self.next:
            self.swap()
        self.close_lines()
        if not owed:
            return
        if not self.quick:
            self.heard, pause = False, self.vad.pause
            await self.phrase_start(True)
            self.vad.pause = pause      # человек говорил ровно, это подвела связь
            return await self.phrase_stop()
        for x in self.turn.chain:
            x.sent = False
        if self.turn.text:
            return await self.tell(self.turn)
        self.misses -= 1      # распознавание подвело один раз, а не два
        await self.tell_by_sound(self.turn)

    async def take(self, msg):
        """Одно сообщение от Gemini."""
        self.note("<", *[k for k in msg if k not in ("serverContent", "usageMetadata")],
                  *[f"{k}: {v['text']}" if isinstance(v, dict) and "text" in v else k
                    for k, v in (msg.get("serverContent") or {}).items()],
                  *([msg["voiceActivity"]] if "voiceActivity" in msg else []),
                  "выброшено" if self.drop else "")
        if use := msg.get("usageMetadata"):
            gem.record("live", self.model, use, self.tag)
            await self.spent()
        if calls := msg.get("toolCall", {}).get("functionCalls"):
            self.heard = self.heard or self.quick
            await self.on_tools(calls)
        if (activity := (msg.get("voiceActivity") or {}).get("type")) == "ACTIVITY_START":
            self.noticed = True
        elif activity == "ACTIVITY_END":
            self.heard = True
        if "goAway" in msg and not self.next and (self.moving is None or self.moving.done()):      # Google скоро закроет соединение: новое готовим заранее
            self.moving = asyncio.create_task(self.move(self.voice))
        sc = msg.get("serverContent")
        if not sc:
            return
        if text := (sc.get("inputTranscription") or {}).get("text"):
            self.last_active, self.heard = self.rec.pos, True
            await self.add_text("user", text)
        if sc.get("interrupted"):
            self.inflight, self.stopping = False, True
            if not self.quick or self.rec.bot_playing or self.pre or self.tts_task:      # при готовом тексте мы замолчали раньше, чем об этом узнал Gemini
                await self.stop_bot()
                await self.event("interrupted")
            self.generating, self.drop = False, self.listening
        parts = (sc.get("modelTurn") or {}).get("parts") or []
        text = (sc.get("outputTranscription") or {}).get("text")
        if parts or text:
            self.generating = self.inflight = True
            self.missed = self.missed or self.drop and self.listening
            self.heard = self.heard or self.quick and not self.drop
        text = text and lexicon.plain(text)      # знаки ударения из подсказки в расшифровке не нужны
        if not self.drop:
            if text:
                if self.sent_at:      # сколько думала модель
                    self.metrics.setdefault("think_ms", []).append(round((time.monotonic() - self.sent_at) * 1000))
                    self.sent_at = None
                self.pre += text
                if self.voiced:
                    await self.show_pre()
                self.speak(text)
        if (sc.get("generationComplete") or sc.get("turnComplete")) and not self.drop:
            self.speak("", final=True)
            if self.fast:      # звук Gemini ещё «доигрывает», но его никто не слышит, а весь текст уже у нас
                self.generating = False
        if sc.get("generationComplete"):
            self.inflight = False
            self.drop = self.listening if self.quick else self.drop
        if sc.get("turnComplete"):
            self.generating, self.drop, self.inflight = False, self.listening, False
            self.heard = self.heard or self.quick and not self.stopping
            self.stopping = False
            if self.voiced:
                await self.show_pre()
                self.close_lines()
                store.checkpoint(self.cid, self.lines)
            await self.event("turn_complete")

    async def on_tools(self, calls):
        for c in calls:
            args = c.get("args") or {}
            if c.get("name") == "end_call":
                self.closing_since = time.monotonic()
                self.metrics["robot_reason"] = str(args.get("reason", ""))[:300]
                # SILENT: иначе робот прощается второй раз в ответ на результат функции
                await self.answer_tool(c, {"result": "ok"}, "SILENT")
            elif c.get("name") == catalog.TOOL and self.search:
                start, query = time.monotonic(), str(args.get("query", ""))[:300]
                found = catalog.search(self.mid, query)["found"]
                rid = store.log_api(self.cid, "Справочник", {"query": query}, 200 if found else "не нашлось", {"found": found},
                                    round((time.monotonic() - start) * 1000), "")
                await self.system_line("Справочник", found or "ничего не нашлось", rid)
                await self.answer_tool(c, {"ok": bool(found), "tool_call_id": rid, "found": found}, "WHEN_IDLE")
            elif action := self.actions.get(c.get("name")):
                job = asyncio.create_task(self.external(c, action, args))   # разговор не ждёт чужую систему
                self.jobs.add(job)
                job.add_done_callback(self.jobs.discard)
            else:
                await self.answer_tool(c, {"error": "нет такой функции"}, "WHEN_IDLE")

    async def answer_tool(self, c, result, scheduling):
        await self.send({"toolResponse": {"functionResponses": [
            {"id": c.get("id"), "name": c.get("name"), "response": result, "scheduling": scheduling}]}})

    async def external(self, c, action, args):
        end = self.phrase_end
        await asyncio.sleep(max(0, self.SURE - (time.monotonic() - end)))
        if self.open or self.listening or self.held is not None or self.phrase_end != end:   # человек ещё не договорил
            return await self.answer_tool(c, {"ok": False, "what_to_do": "Человек продолжил говорить. Дослушай и вызови снова, если это ещё нужно."}, "SILENT")
        try:
            job = asyncio.ensure_future(actions.run(action, args, self.cid))
            done, _ = await asyncio.wait({job}, timeout=self.PATIENCE)
            if not done:
                await self.hold_on()
            result = await job
        except Exception as e:
            log.error("действие %s: %s", action["key"], type(e).__name__)
            result = {"ok": False, "answer": {"error": "сбой"}, "what_to_do": "Скажи, что уточнит менеджер."}
        await self.system_line(action["name"], result["answer"], result.get("tool_call_id", ""))
        await self.answer_tool(c, result, "WHEN_IDLE")

    async def hold_on(self, text=None):
        """Чужая система думает, а робот молчит: говорим готовую фразу, чтобы человек не слушал тишину."""
        text = config.WAIT if text is None else text
        if self.voiced or self.generating or self.open or self.pre or self.rec.bot_playing or not text:
            return
        if pcm := lively.recorded(self.m, self.voice, text):
            self.pre = text
            await self.play(pcm)
            await self.played()
            self.close_lines()

    async def system_line(self, name, answer, rid):
        line = {"id": len(self.lines) + 1, "who": "api", "t": round(self.rec.pos / IN_RATE, 1),
                "text": f"{name}: " + (answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)), "tool_call_id": rid}
        self.lines.append(line)
        await self.send_line(line)

    # ---------- озвучка отдельным сервисом ----------
    def pipe(self):
        service = self.voice["provider"]
        if service not in self.pipes:
            self.pipes[service] = services.client(service)
        return self.pipes[service]

    def speak(self, text, final=False):
        ready, self.buf = split_sentences(self.buf + text, final)
        if self.fast:      # остальной текст уже в пути: режем только длинное начало, чтобы ответить раньше
            if ENDED.search(self.buf):
                ready, self.buf = [*ready, self.buf.strip()], ""
            idle, clause = not ready and not self.voiced and not self.tts_task and self.tts_queue.empty(), OPENING
        else:
            idle, clause = not ready and not self.tts_task and self.tts_queue.empty() and self.rec.bot_end - self.rec.pos < 1.3 * IN_RATE, CLAUSE
        if idle and (m := clause.match(self.buf)):      # робот молчит: начинаем с готовой части фразы
            ready, self.buf = [(m[1] or m[2]).strip() + ","], self.buf[m.end():]      # с запятой голос не опускает тон
        for s in self.packed(ready):
            self.tts_queue.put_nowait(s)

    def packed(self, ready) -> list:
        """Яндекс берёт деньги за каждый запрос, короткий он или в 250 знаков: готовые фразы озвучиваем вместе."""
        size, out = services.MODELS[self.voice["model"]].get("unit", (0,))[0], []
        for s in ready:
            if out and len(out[-1]) + len(s) < size:
                out[-1] += " " + s
            else:
                out.append(s)
        return out

    async def tts_worker(self):
        while True:
            text = await self.tts_queue.get()
            self.tts_task = asyncio.create_task(self.tts(text))
            try:
                await self.tts_task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    self.tts_task.cancel()
                    raise
            finally:
                self.tts_task = None

    async def tts(self, text):
        while self.rec.bot_end - self.rec.pos > self.AHEAD:
            await asyncio.sleep(0.05)
        try:
            async with aclosing(speech.speak(self.pipe(), self.voice, lexicon.apply(text, self.m["say"]), "call", self.tag, self.said)) as sound:
                async for pcm in sound:
                    await self.play(pcm)
            await self.played()
        except links.Limit:      # лимит на разговор: другой голос его не обойдёт
            self.broke = True
            return
        except CallError as e:
            rest = [text]
            while not self.tts_queue.empty():
                rest.append(self.tts_queue.get_nowait())
            await self.other_voice(str(e))
            for s in self.packed(rest):
                self.tts_queue.put_nowait(s)
            return
        self.said = (self.said + " " + text)[-400:]
        await self.spent()

    async def warm(self):
        """Готовит озвучку: знакомится с сервером заранее и записывает короткие слова, с которых часто начинается ответ."""
        await net.warm(self.pipe(), services.base(self.voice["provider"]))
        for text in lively.phrases(self.m):
            text = lexicon.apply(text, self.m["say"])
            if not speech.path(self.voice, text).is_file():
                try:
                    async for _ in speech.speak(self.pipe(), self.voice, text, "greeting"):
                        pass
                except CallError:
                    return

    async def keep_warm(self):
        """Знакомство с сервером занимает до пары секунд: пусть проходит, пока соединение не нужно.

        Распознаванию оно понадобится, когда человек договорит, озвучке — когда придёт ответ.
        """
        while True:
            if self.quick and not self.open and not self.listening:
                await net.warm(self.http, config.env("YANDEX_STT_URL", stt.YANDEX))
            if self.texting and not self.generating:
                await self.gemini.warm()
            if not self.tts_task and (not self.warming or self.warming.done()):
                await net.warm(self.pipe(), services.base(self.voice["provider"]))
            await asyncio.sleep(net.IDLE)

    async def change_voice(self):
        """Меняет голос посреди разговора: между ответами, чтобы не ломать фразу."""
        voice, self.want = config.voice(self.want), None
        why = spend.refuses(voice, self.tag) if config.key_for(voice["provider"]) else f"Нет ключа {services.NAMES[voice['provider']]}."
        if why:
            return await self.event("voice", text=why + " Остаёмся на прежнем голосе.", id=self.voice["id"])
        self.broken.discard(voice["provider"])
        await self.take_voice(voice)

    async def take_voice(self, voice):
        old, self.voice = self.voice, voice
        self.warming = asyncio.create_task(self.warm())
        if voice["gender"] != old["gender"]:      # мужским голосом Анна не разговаривает
            self.m = {**self.m, "robot_name": config.dress(self.m, voice["id"], self.contact["id"] if self.contact else "")["robot_name"]}
            self.news = f"[С этой минуты ты говоришь {'мужским' if voice['gender'] == 'm' else 'женским'} голосом, и зовут тебя {self.m['robot_name']}. Говори о себе в {'мужском' if voice['gender'] == 'm' else 'женском'} роде, вслух о замене не упоминай.]"
            if self.texting:
                self.gemini.name = self.m["robot_name"]
            await self.event("name", name=self.m["robot_name"])
        self.metrics.setdefault("voices", []).append(voice["name"])

    async def other_voice(self, why):
        """Сервис голоса отказал: дальше говорит похожий голос другого подключённого сервиса."""
        self.broken.add(self.voice["provider"])
        voice = services.spare(self.voice, self.broken)
        if not voice:
            raise CallError(why + " Других подключённых голосов нет, разговор пришлось закончить.")
        self.metrics["voice_failed"] = why
        self.stretch.reset()
        await self.take_voice(voice)
        await self.event("voice", text=f"{why} Дальше говорит {voice['name']}, {services.NAMES[voice['provider']]}.", id=voice["id"])

    async def spent(self):
        """Цена разговора целиком: ответы, озвучка, распознавание и Gemini."""
        await self.event("spent", rub=round(spend.of_call(self.tag) + gem.of_call(self.tag), 4))

    async def to_live(self):
        """Дальше разговор ведёт Gemini Live: он слышит звук, а не только текст."""
        self.brain = ""
        self.next, self.redo = await self.connect(self.voice), True

    # ---------- перебивание и завершение ----------
    async def stop_bot(self):
        while not self.tts_queue.empty():
            self.tts_queue.get_nowait()
        self.buf = self.pre = ""
        self.stretch.reset()
        if self.tts_task:
            self.tts_task.cancel()
        if self.hello:
            self.hello.cancel()
        speaking = self.generating or (self.hello and not self.hello.done())
        if self.voiced and (self.rec.bot_end - self.rec.pos > 0.3 * IN_RATE or speaking):
            # Gemini мог закончить ответ раньше, чем он доиграл, тогда строка уже закрыта
            line = self.cur["bot"] or next((x for x in reversed(self.lines) if x["who"] == "bot"), None)
            if line and not line.get("cut"):
                line["cut"] = True
                await self.send_line(line)
        tail = self.rec.cut_bot()
        self.close_lines()
        return tail

    async def hush(self):
        """Человек заговорил поверх робота: замолкаем, остаток ответа выбрасываем."""
        self.drop = True
        unsaid = self.tts_task or not self.tts_queue.empty()      # следующая фраза ещё не озвучена
        self.tail = (self.rec.bot_end - self.rec.pos) / IN_RATE + (self.NEARLY if unsaid else 0)
        tail = await self.stop_bot()
        self.metrics["barge_server_ms"] = [*self.metrics.get("barge_server_ms", []), round(Vad.OVER * 40 + tail * 1000)]

    async def listen(self, pcm):
        """Делит звук микрофона на фразы и отдаёт их Gemini.

        Фразу, которая пришла раньше, чем разобрана прошлая, Gemini молча выбрасывает.
        Поэтому продолжение придерживаем, пока не придёт расшифровка начала.

        Пауза короткая, чтобы отвечать быстро. Если человек только перевёл дух и заговорил
        раньше, чем ответ зазвучал, ответ выбрасываем и отдаём фразу заново целиком.
        """
        level = rms(pcm)
        if self.tap:
            self.vad.LEAD = Vad.LEAD if self.rec.bot_playing or self.tap.dead else self.LEAD
        if self.redo and self.held is None and not self.quick and self.open:
            await self.reopen()
        elif self.redo and not self.open and not self.vad.speaking and self.held is None and not self.listening:
            await self.resend()
        if self.echo_level and not self.open and self.rec.pos - self.rec.bot_end < 0.3 * IN_RATE and level < 1.2 * self.echo_level:
            pcm = bytes(len(pcm))      # робот уже слышал себя из динамика: пока он говорит, перебить его можно только громче эха
        waiting = self.generating or not self.voiced and time.monotonic() - self.phrase_end < self.JOIN
        need = Vad.OVER if self.rec.bot_playing else Vad.PENDING if waiting else Vad.IDLE
        (started, sound, ended, aside), text = self.vad.feed(pcm, need, self.gate(waiting)), ""
        loud = self.vad.loud if ended else 0.0
        if ended and not self.quick:
            self.levels.append(loud)
        sound = sound and self.gain(sound)
        if self.quick and self.vad.speaking and self.open and not started:
            self.look_ahead()
        if self.m.get("nods") and self.open and self.held is None and not ended and self.vad.length > self.LONG and self.vad.quiet >= self.BREATH \
                and self.rec.pos - self.nodded > self.NOD_EVERY and not self.rec.bot_playing and not self.generating:
            await self.nod()
        if aside and self.vad.faint:
            await self.on_stranger(aside)
        elif aside:
            started, sound, ended = await self.on_aside(aside)
        elif self.called and not self.vad.speaking:      # короткое слово оказалось не поддакиванием
            started, sound, ended, text = True, self.called, True, self.called_text
        self.called = b""
        if self.quick:
            return await self.follow(started, sound, ended, text, level, loud)
        if started:
            again = not self.voiced and len(self.phrase) > 0 and time.monotonic() - self.phrase_end < self.JOIN
            if self.rec.bot_playing or self.generating:
                await self.hush()
                await self.event("interrupted", after=Vad.OVER * 40)
            self.drop = True
            if again:
                self.closing_since = None
            self.close_lines()
            if self.held is not None:
                self.held_ended = False
            elif not self.heard and time.monotonic() - self.phrase_end < self.HOLD:
                self.held, self.held_ended, self.again = bytearray(), False, again
            else:
                await self.phrase_start(again)
        if sound:
            self.last_active = self.rec.pos
            if self.held is not None:
                self.held += sound
            else:
                await self.phrase_audio(sound)
        if ended and self.held is None:
            await self.phrase_stop()
        elif ended:
            self.held_ended = True
        if not (self.open or self.heard or self.noticed) and self.reached \
                and time.monotonic() - self.reached > self.NOTICE:
            self.heard = self.noise = True
        if self.held is not None and (self.heard or time.monotonic() - self.phrase_end > self.HOLD):
            # начало Gemini не заметил или так и не разобрал: повторяем его вместе с продолжением
            sound, self.held = bytes(self.held), None
            await self.phrase_start(self.again or self.noise or not self.heard)
            await self.phrase_audio(sound)
            if self.held_ended:
                await self.phrase_stop()

    def usual(self) -> float:
        """Обычная громкость клиента. По одной-двум фразам судим осторожно: первое «алло» бывает громким."""
        level = median(self.levels[-7:]) if self.levels else 0.0
        return min(level, 0.12) if len(self.levels) < 3 else level

    def gate(self, waiting) -> float:
        """С какой громкости верим, что говорит сам клиент, а не телевизор или человек рядом."""
        usual = self.usual()
        if self.rec.bot_playing:
            return self.OVER * usual if usual else self.STRANGER if self.ear else 0.0
        return self.NEAR * usual if waiting or self.rec.pos - self.rec.bot_end < self.TRUST else 0.0

    async def on_stranger(self, sound):
        """Тихая речь: робот не замолкает. Клиента ещё не слышали — сверяем слова, вдруг это он и просто говорит тихо."""
        if not self.levels:
            return self.later(self.weigh(sound))
        self.metrics["background"] = self.metrics.get("background", 0) + 1
        if self.metrics["background"] == 1:
            await self.event("note", text="Рядом с микрофоном кто-то говорит, робот на это не отвлекается.")

    async def nod(self, heard=""):
        """«Угу» на вдохе у клиента: не перебивает и очередь говорить не забирает. heard — отклик на эти слова перед ответом."""
        self.nodded = self.rec.pos
        text, pcm = lively.nod(self.m, self.voice, self.nod_text, heard)
        if pcm:
            self.nod_text = text
            self.rec.add_aside(pcm)
            if heard:
                self.aside_end = self.rec.pos + len(pcm) // 2 * IN_RATE // OUT_RATE
                self.metrics.setdefault("ack_ms", []).append(round((time.monotonic() - self.phrase_end) * 1000))
            else:
                self.metrics["nods"] = self.metrics.get("nods", 0) + 1
            await self.event("nod", pcm=base64.b64encode(pcm).decode(), reply=bool(heard))

    async def respond(self, turn):
        """Ответ ещё не готов, а человек уже договорил: коротко отзываемся, чтобы он не слушал тишину."""
        end, wait = self.phrase_end, self.RESPOND_TEXT if self.texting and self.gemini.service == "yandex" else self.RESPOND
        wait = max(wait, self.hold_until - end + 0.1)      # пока ждём, не продолжит ли он, молчим
        await asyncio.sleep(max(0, end + wait - time.monotonic()))
        while self.vad.near and self.phrase_end == end and not (self.open or self.pre or self.voiced) and time.monotonic() - end < wait + self.RESPOND:
            await asyncio.sleep(0.04)      # шорох или начало новой фразы: через мгновение станет ясно
        if turn is self.turn and self.phrase_end == end and self.responded != end and not (self.voiced or self.pre or self.open or self.vad.near or self.rec.bot_playing or self.machine or self.closing_since):
            self.responded = end      # фразу могли повторить новому соединению, а отзываемся на неё один раз
            try:
                await self.nod(turn.whole)
            except Exception:      # трубку уже положили
                pass

    def pace(self, again):
        """Человек говорит с остановками — ждём дольше. Заговорил ровно — снова отвечаем быстро."""
        now, slow = self.vad.pause, max(self.pause, self.SLOWEST * IN_RATE // 1000)
        self.vad.pause = min(slow, round(now * 1.35)) if again else max(self.pause, round(now * 0.9))

    async def on_aside(self, sound):
        """Короткий звук голоса поверх робота. «Угу» не перебивает, а «что?» и «нет» перебивают."""
        if self.rec.bot_end - self.rec.pos < self.LAST_WORDS * IN_RATE:      # робот уже договаривает: это ответ ему
            return True, sound, True
        if self.ear:
            self.later(self.weigh(sound))
        return False, b"", False

    async def weigh(self, sound):
        mark = None
        if self.tap and not self.tap.dead and not self.open:
            self.tap.feed(sound)
            mark = self.tap.mark()
        try:
            text = await self.recognise(sound, mark)
        except CallError:
            return
        if not without_echo(text, self.own_words(), True):      # робот услышал сам себя
            return
        if text and not stt.NOD.match(text) and not self.open and self.held is None and self.rec.bot_playing:
            self.called, self.called_text = sound, text

    # ---------- быстрое распознавание: Gemini получает текст, а не звук ----------
    @property
    def listening(self) -> bool:
        """Человек говорит, или его слова ещё не ушли в Gemini: ответ на прошлые уже не нужен."""
        return self.quick and (self.open or not self.turn.sent and self.hearing is not None and not self.hearing.done())

    async def follow(self, started, sound, ended, text="", level=0.0, loud=0.0):
        if started:
            await self.speech_begins()
        if sound:
            self.last_active = self.rec.pos
            self.phrase += sound
            self.turn.level = max(self.turn.level, level)
            if self.tapped and not text:
                self.tapped.feed(sound)
        if ended:
            self.turn.loud, self.turn.far = loud, bool(loud) and loud < self.OVER * self.usual()
            self.speech_ends(text)

    async def speech_begins(self):
        old, playing = self.turn, self.rec.bot_playing
        late = self.echoes and self.rec.pos - self.rec.bot_end < 1.5 * IN_RATE      # звук до человека идёт с опозданием, и эхо тоже
        spoken = self.own_words() if playing or late else ""
        more = self.rec.bot_end - self.rec.pos > self.LAST_WORDS * IN_RATE or self.tts_task or not self.tts_queue.empty()
        unsent = self.hearing is not None and not self.hearing.done() and not old.sent
        gap = time.monotonic() - self.phrase_end + (self.vad.pause - (Vad.OVER if playing else Vad.PENDING) * 640) / IN_RATE      # сколько человек молчал
        paused = bool(self.phrase) and gap < self.BREATHER
        again = unsent or not self.voiced and len(self.phrase) > 0 and time.monotonic() - self.phrase_end < self.JOIN
        if unsent:      # не договорил: отвечать будем на всё вместе
            self.hearing.cancel()
            self.later(self.fill(old))
        else:
            self.pace(again)
        if playing or self.generating and not self.drop:
            self.missed = not self.voiced
            await self.hush()
            await self.event("interrupted", after=Vad.OVER * 40)
        elif self.voiced and (self.tts_task or not self.tts_queue.empty()):      # робот на полуслове, просто следующий кусок ещё не готов
            await self.stop_bot()
        self.drop = True
        if self.redo:      # ответ пропал вместе с соединением: даже если сейчас был просто шорох, разговор надо продолжить
            self.redo, self.missed = False, self.missed or self.owed()
        if again:
            self.closing_since = None
        self.close_lines()
        self.turn = Turn(old if again else None)
        self.turn.at = old.at if again else self.rec.pos / IN_RATE
        self.turn.over, self.turn.spoken = playing, spoken
        self.turn.gap, self.turn.rushed = gap if paused else 0.0, playing and paused
        self.turn.cut = playing and bool(more) or unsent and old.cut      # заговорили на последнем слове — это ещё не «перебили»
        self.phrase, self.open, self.early, self.begin, self.guesses = bytearray(), True, None, 0, 0
        self.tapped = self.tap if self.tap and not self.tap.dead else None

    def own_words(self) -> str:
        """Что робот говорил только что."""
        return " ".join([*[x["text"] for x in self.lines if x["who"] == "bot"][-2:], self.pre])

    async def drop_echo(self, turn):
        """Если робот услышал сам себя, эти слова клиенту не приписываем."""
        text = without_echo(turn.text, turn.spoken, bool(self.echoes) and turn.over)
        if text == turn.text:
            return
        turn.text = text
        if not turn.echo:
            turn.echo, self.echoes = True, self.echoes + 1
            self.echo_level = max(self.echo_level, turn.level)
            self.metrics["echo"] = self.echoes
            if self.echoes == 1:
                await self.event("echo", text="Робот слышит сам себя из динамика. Наденьте наушники или сделайте звук тише.")

    def look_ahead(self):
        """Пауза ещё не кончилась, а распознавание уже идёт: если человек и правда договорил, текст будет готов сразу."""
        if not self.vad.quiet and self.early:      # это был вдох
            (part, end), self.early = self.early, None
            if self.tapped or end - self.begin >= self.SEGMENT:      # поток отметку уже получил, и следующий кусок начнётся после неё
                self.turn.parts.append(part)
                self.begin = end
                self.later(self.fill(self.turn))
            else:
                self.guesses += 1
        elif self.early:
            return
        elif self.vad.quiet >= max(self.BREAK, self.vad.pause - self.SPARE) if self.tapped else \
                self.vad.quiet >= self.EARLY and (self.guesses < self.GUESSES or len(self.phrase) - self.begin >= self.SEGMENT):
            self.early = self.part(self.phrase[self.begin:]), len(self.phrase)

    def part(self, pcm):
        """Начинает распознавать кусок фразы. Потоку он уже отдан, остаётся отметить конец."""
        return self.later(self.words_of(bytes(pcm), self.tapped.mark() if self.tapped else None))

    async def recognise(self, pcm, mark=None) -> str:
        """Текст звука: от потока, а если он молчит или оборвался — обычным запросом."""
        async def flowing():
            return await mark

        async def whole():
            return await stt.hear(self.http, self.ear, pcm, self.tag, self.words)
        text = await net.race([flowing, whole] if mark else [whole], stt.LATE)
        fixed = stt.mend(text, self.words)
        return stream.heard(fixed, stt.mend(text.raw, self.words)) if isinstance(text, stream.Heard) else fixed

    async def keep_tap(self):
        """Держит поток распознавания открытым весь разговор. Не открывается — фразы распознаются по одной."""
        fails = 0
        while True:
            old = self.tap
            if self.quick and fails < 3 and stream.usable(self.ear):
                try:
                    if old and not old.dead:
                        old.beat()
                    if not old or old.dead or old.old and not self.listening:
                        fresh = stream.Stream(self.tag)
                        self.stack.push_async_callback(fresh.close)
                        await fresh.open()
                        self.tap, fails = fresh, 0
                        if old:
                            self.later(self.let_go(old))
                except CallError as e:
                    fails = 3 if isinstance(e, links.Limit) else fails + 1
                    log.warning("%s", e)
            elif old:
                self.tap = None
                self.later(self.let_go(old))
            await asyncio.sleep(1)

    async def let_go(self, old):
        await asyncio.sleep(1)      # последняя фраза ещё могла ждать от него текст
        await old.close()

    async def words_of(self, pcm, mark=None):
        """Текст куска звука. None — распознать не вышло."""
        start = time.monotonic()
        try:
            text = await self.recognise(pcm, mark)
        except CallError as e:
            log.warning("распознавание: %s", e)
            self.note("распознавание", str(e))
            self.ear_trouble = str(e)
            self.misses += isinstance(e, links.Limit)      # лимит сам не пройдёт, второй раз не спрашиваем
            return None
        self.metrics.setdefault("ear_ms", []).append(round((time.monotonic() - start) * 1000))
        return text

    async def known(self, text):
        return text

    def speech_ends(self, text):
        turn, self.open, self.phrase_end = self.turn, False, time.monotonic()
        turn.pcm, turn.end = bytes(self.phrase), self.rec.pos / IN_RATE
        if text:      # короткое слово распознали ещё поверх робота
            part = self.later(self.known(text))
        else:
            part = self.early[0] if self.early else self.part(turn.pcm[self.begin:])
        turn.parts.append(part)
        self.early = None
        self.hearing = self.later(self.finish(turn))

    async def fill(self, turn) -> bool:
        """Собирает текст фразы из кусков и пишет в журнал. Ложь — какой-то кусок распознать не вышло."""
        texts = [await asyncio.shield(p) for p in list(turn.parts)]
        turn.text = stream.together(texts)
        try:
            if turn.text and turn.spoken:
                await self.drop_echo(turn)
            if turn.text and turn.loud:
                self.levels.append(turn.loud)
                turn.loud = 0.0
            if turn.text and turn.gap:      # это и правда продолжение, а не шорох: запоминаем, какие паузы он делает
                self.habits.append(turn.gap)
                self.metrics.setdefault("habits", []).append(round(turn.gap, 2))
                turn.gap = 0.0
            if turn.text:
                self.check_machine(turn.whole)
                await self.write_user(turn)
        except Exception:      # трубку уже положили: в журнал текст всё равно попадёт
            pass
        return None not in texts

    async def finish(self, turn):
        """Фраза кончилась. Ждём её текст, а если она оборвана на полуслове, то и продолжение, и отдаём всё Gemini."""
        try:
            end = self.phrase_end
            good = [await self.fill(x) for x in turn.chain if not x.sent]
            full = self.patience(turn) if turn.text else 0
            hold = full - (self.SLOW_START if self.texting and self.gemini.service != "yandex" else self.HEAD_START)
            while time.monotonic() - end < hold or self.vad.near and time.monotonic() - end < hold + 0.3:
                await asyncio.sleep(0.02)
            self.hold_until = end + full
            if turn is self.turn and not self.open:
                await (self.tell(turn) if all(good) else self.tell_by_sound(turn))
                await self.spent()
        except websockets.ConnectionClosed:      # связи с Gemini уже нет, об этом скажут без нас
            pass
        except Exception as e:
            self.drop = False      # робот не должен замолчать навсегда
            log.error("фраза не дошла до Gemini: %s", type(e).__name__)

    def patience(self, turn) -> float:
        """Сколько ещё ждать после конца фразы: по смыслу сказанного и по тому, какие паузы этот человек делает."""
        asked = next((x["text"] for x in reversed(self.lines) if x["who"] == "bot"), "")
        return max(0, stt.patience(turn.whole, asked, max(self.habits, default=0)) - self.vad.pause / IN_RATE)

    async def before_answer(self):
        """Между ответами можно сменить голос и решить, не пора ли заканчивать."""
        if self.want:
            await self.change_voice()
        if not self.wrapped and spend.over(self.tag):
            self.wrapped, self.news = True, f"{self.news} {WRAP}".strip()

    async def tell(self, turn):
        """Отдаёт Gemini слова человека. Пока ответ на начало фразы не прозвучал, повторяем её целиком."""
        self.misses, words = 0, turn.whole
        self.blurs = 0 if turn.text else self.blurs
        if not turn.text:
            if turn.prev and words and turn.prev.sent and not self.missed:      # шорох после фразы, ответ на неё уже в пути
                turn.prev.next, self.turn, self.drop = None, turn.prev, False
                return
            if not words:
                if not (turn.cut or len(turn.pcm) > self.MUMBLE and not turn.echo or self.missed):
                    turn.sent, self.drop = True, False
                    return
                mumbled = len(turn.pcm) > self.MUMBLE and not turn.echo
                if not self.missed and (not mumbled or self.blurs):      # робота прервал шум: слов не было, переспрашивать человека не о чем
                    return await self.say_again(turn)
                self.blurs += mumbled
                words = BLUR if mumbled else ECHO if turn.echo else NOISE
        if not self.voiced and (self.pre or self.tts_task or not self.tts_queue.empty()):      # ответ на начало фразы готов, но не прозвучал: он уже не нужен
            await self.stop_bot()
        if self.next:
            self.swap()
        self.redo = False      # связь сменилась, пока человек говорил: фраза и так уходит новой модели, второй раз её не повторяем
        await self.before_answer()
        past = self.recap()
        far = all(x.far for x in turn.chain if x.text)
        notes = [past, self.news, NEARBY if far and words == turn.whole else "", (RUSHED if turn.rushed else CUT) if turn.cut and words not in (BLUR, ECHO) else ""]
        for x in turn.chain:
            x.sent = True
        self.news, self.missed, self.voiced, self.heard = "", False, False, False
        self.drop = self.inflight      # остаток перебитого ответа выбрасываем, пока Gemini его не закроет
        await self.send({"realtimeInput": {"text": " ".join(filter(None, [*notes, words]))}})
        if self.m.get("nods") and turn.text and not far and not HELLO.match(turn.text):
            self.later(self.respond(turn))
        self.sent_at = time.monotonic()

    async def say_again(self, turn):
        """Шум оборвал робота на полуслове. Повторяем последний вопрос сами, без модели. Почти договорил — просто слушаем дальше."""
        turn.sent, self.drop = True, False
        line = next((x["text"].strip() for x in reversed(self.lines) if x["who"] == "bot" and x["text"].strip()), "")
        if not turn.cut or self.tail < self.NEARLY or not line:
            return
        if not speech.path(self.voice, lexicon.apply(line, self.m["say"])).is_file():      # записан весь ответ — повтор бесплатный, иначе хватит последней фразы
            line = (split_sentences(line, True)[0] or [line])[-1]
        self.metrics["again"] = self.metrics.get("again", 0) + 1
        self.close_lines()
        self.voiced, self.pre = False, line
        self.tts_queue.put_nowait(line)

    async def tell_by_sound(self, turn):
        """Распознавание подвело: эту фразу слушает сам Gemini. Два раза подряд — дальше слушает только он."""
        self.misses += 1
        self.metrics["ear_failed"] = self.metrics.get("ear_failed", 0) + 1
        await self.before_answer()
        if self.texting:      # текстовая модель звука не слышит
            await self.to_live()
            self.swap()
        self.redo = False
        sound = b"".join(x.pcm for x in turn.chain if not x.sent)
        for x in turn.chain:
            x.sent = True
        self.spoken, self.phrase, turn.text = turn, bytearray(), ""
        self.missed = self.voiced = self.heard = self.noticed = self.noise = False
        await self.send({"realtimeInput": {"activityStart": {}}})
        if past := self.recap():
            await self.send({"realtimeInput": {"text": past}})
        await self.phrase_audio(sound)
        await self.send({"realtimeInput": {"activityEnd": {}}})
        self.drop = self.inflight
        await self.when_arrived()
        if self.misses > 1:
            self.quick, self.ear = False, ""
            await self.event("note", text=f"{self.ear_trouble or 'Яндекс не отвечает.'} Дальше речь распознаёт Gemini.")

    # ---------- Gemini слушает сам ----------
    async def phrase_start(self, again=False):
        self.redo = False
        self.pace(again)
        self.spoken = None
        if self.next:
            self.swap()
        if past := self.recap():
            self.fix = ""
        before = bytes(self.phrase) if again and (len(self.phrase) < self.SHORT or not self.heard) else b""
        old = self.turn
        if again and before:      # прошлый кусок уходит ещё раз вместе с продолжением: его отдельный текст больше не нужен
            old.void, self.turn = True, Turn(old.prev, None if old.prev else old.line)
        else:
            self.turn = Turn(old if again else None)
        self.turn.at = old.at if again else self.rec.pos / IN_RATE
        self.phrase, self.heard = bytearray(), False
        self.open, self.noticed, self.noise, self.reached = True, False, False, None
        await self.send({"realtimeInput": {"activityStart": {}}})
        for text in filter(None, (past, self.news)):
            await self.send({"realtimeInput": {"text": text}})
        self.news = ""
        if self.fix:      # раньше ответа не успеть, зато дальше робот помнит верно
            await self.send({"realtimeInput": {"text": f"[Точная расшифровка прошлой реплики собеседника: «{self.fix}». Учти её молча.]"}})
            self.fix = ""
        if before:
            await self.phrase_audio(before)

    async def phrase_audio(self, pcm):
        self.phrase += pcm
        for i in range(0, len(pcm), 32000):
            await self.send({"realtimeInput": {"audio": {
                "data": base64.b64encode(pcm[i:i + 32000]).decode(), "mimeType": "audio/pcm;rate=16000"}}})

    async def phrase_stop(self):
        self.phrase_end, self.drop, self.turn.end = time.monotonic(), False, self.rec.pos / IN_RATE
        self.open = self.voiced = False
        await self.send({"realtimeInput": {"activityEnd": {}}})
        if self.ear:
            self.later(self.check_text(self.turn, bytes(self.phrase)))
        await self.before_answer()
        await self.when_arrived()

    async def when_arrived(self):
        try:
            pong, end = await self.gemini.ping(), self.phrase_end
        except websockets.ConnectionClosed:
            return

        def arrived(answer):
            if not answer.cancelled() and not answer.exception() and self.phrase_end == end:
                self.reached = time.monotonic()
        pong.add_done_callback(arrived)

    async def from_client(self):
        while True:
            msg = await self.client.receive()
            self.heard_mic = time.monotonic()
            if msg["type"] == "websocket.disconnect":
                return "user"
            if pcm := msg.get("bytes"):
                if len(pcm) % 2 or len(pcm) > 64000:
                    raise CallError("Микрофон прислал неверный звук.")
                self.rec.add_client(pcm)
                await self.listen(pcm)
            elif msg.get("text"):
                data = json.loads(msg["text"])
                if data.get("type") == "metric" and data.get("name") in ("latency_ms", "barge_ms", "reply_ms"):
                    if isinstance(v := data.get("value"), (int, float)) and 0 <= v < 60000:
                        self.metrics.setdefault(data["name"], []).append(round(v))
                elif data.get("type") == "voice" and data.get("id") in config.VOICE_BY_ID:
                    self.want = data["id"]
                elif data.get("type") == "hangup":
                    return "user"

    async def check_link(self):
        """Меряет связь с Gemini: на плохой связи паузы в разговоре не вина робота."""
        while True:
            start, ws = time.monotonic(), self.gemini
            if self.texting:      # у неё каждый ответ — отдельный запрос, и за связью она следит сама
                await asyncio.sleep(1)
                continue
            try:
                answer = await ws.ping()
                done, _ = await asyncio.wait({answer}, timeout=self.STUCK)
                if done:
                    await answer
                else:
                    await self.detour(ws, answer)
            except websockets.ConnectionClosed:      # разговор уже ведёт другое соединение или вот-вот поведёт
                await asyncio.sleep(0.2)
                continue
            ms = round((time.monotonic() - start) * 1000)
            self.metrics["link_ms"].append(ms)
            self.note("связь", ms, "мс")
            await asyncio.sleep(1)

    async def watchdog(self):
        limit = self.m["silence_hangup_s"] * IN_RATE
        while True:
            await asyncio.sleep(0.2)
            if self.rec.pos > self.LIMIT * IN_RATE:
                return "limit"
            if self.machine:
                return "machine"
            if self.broke and not self.rec.bot_playing:
                return "money"
            if time.monotonic() - self.heard_mic > 8:   # часы звонка идут по звуку микрофона, без него встали бы
                raise CallError("Микрофон перестал присылать звук. Проверьте, не занят ли он другой программой, и позвоните снова.")
            waited = time.monotonic() - self.phrase_end
            if not self.heard and not self.vad.speaking and waited > 20:
                raise CallError("Gemini не отвечает 20 секунд. Похоже, пропала связь: проверьте интернет и VPN.")
            if self.quick and self.turn.sent and not self.heard and not self.jobs and waited > self.QUIET_LINK:
                await self.hold_on(config.STALL)
                if waited > self.GIVE_UP and self.owed() and not self.next and self.asked_again != self.phrase_end:
                    self.asked_again = self.phrase_end
                    self.later(self.ask_again(self.phrase_end))
            busy = bool(self.jobs) or self.listening or not self.hello.done() or not self.heard or self.generating or self.rec.bot_playing or self.tts_task or not self.tts_queue.empty()
            if busy:
                self.last_active = max(self.last_active, min(self.rec.bot_end, self.rec.pos))
            if self.closing_since:
                waited = time.monotonic() - self.closing_since
                if (not busy and waited > 1.5) or waited > 20:
                    return "robot"
            elif not busy and self.rec.pos - max(self.last_active, self.rec.bot_end) > limit:
                return "silence"

    async def greet(self, first, rest):
        self.pre = self.said = self.m["greeting"].strip()
        await self.play(first)
        async for pcm in rest:
            await self.play(pcm)
        await self.played()
        self.close_lines()

    async def first_sound(self):
        """Начало приветствия. Выбранный голос не подключён или отказал — здоровается другой."""
        while True:
            try:
                if not config.key_for(self.voice["provider"]):
                    raise CallError(f"Нет ключа {services.NAMES[self.voice['provider']]}.")
                rest = greeting.stream(self.m, self.tag, self.pipe())
                return await anext(rest, b""), rest
            except links.Limit:
                raise
            except CallError as e:
                hello, name = self.m["greeting"], self.m["robot_name"]
                await self.other_voice(str(e))
                self.m = {**self.m, "voice": self.voice["id"], "greeting": re.sub(rf"\b{re.escape(name)}\b", self.m["robot_name"], hello)}
                self.news = ""

    async def run(self):
        links.check_keys()
        if why := spend.blocked():      # начатый разговор дневной лимит не обрывает, поэтому проверяем его до первого слова
            raise CallError(why + " Поднять лимит можно на странице «Расходы».")
        cid, reason, tasks = None, "error", []
        spend.GOING.add(self.tag)
        try:
            if self.quick and (why := spend.blocked(self.tag, stt.cost(self.ear, 1), services.owner(self.ear))):
                self.quick, self.ear, self.brain = False, "", ""
                await self.event("note", text=why + " Речь распознаёт Gemini.")
            first, rest = await self.first_sound()
            await self.event("ready", name=self.m["robot_name"], voice=self.voice["id"])
            self.hello = asyncio.create_task(self.greet(first, rest))   # звучит, пока соединяемся с Gemini
            async with AsyncExitStack() as self.stack, \
                    net.client(services.TIMEOUT) as self.http:
                self.gemini, self.model = await self.connect(self.voice)
                self.metrics["mind"] = self.model
                cid = self.cid = store.start_call(self.m, self.mid, self.contact and self.contact["id"], self.tag)
                await self.event("call", call_id=cid)
                await self.spent()
                tasks = [asyncio.create_task(f()) for f in
                         (self.from_client, self.from_gemini, self.watchdog, self.tts_worker, self.check_link, self.keep_warm, self.keep_tap)]
                self.warming = asyncio.create_task(self.warm())
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    reason = done.pop().result()
                finally:
                    if self.quick and self.open and len(self.phrase) > IN_RATE:      # трубку положили на полуслове: сказанное всё равно запишем
                        self.turn.pcm, self.turn.end = bytes(self.phrase), self.rec.pos / IN_RATE
                        self.turn.parts.append(self.part(self.turn.pcm[self.begin:]))
                        self.later(self.fill(self.turn))
                    if self.checks:      # последняя фраза тоже должна попасть в карточку верной
                        await asyncio.wait(set(self.checks), timeout=4)
                    rest = [t for t in (*tasks, self.warming, self.moving, *self.jobs, *self.checks) if t]
                    for t in rest:
                        t.cancel()
                    await asyncio.gather(*rest, return_exceptions=True)
        finally:
            spend.GOING.discard(self.tag)
            if self.hello:
                self.hello.cancel()
            for http in self.pipes.values():
                await http.aclose()
            if cid:
                self.rec.save(config.DATA / "audio" / f"{cid}.wav")
                if self.trace:
                    (config.DATA / "trace.txt").write_text(
                        "\n".join(" ".join(map(str, x)) for x in self.trace), encoding="utf-8")
                for line in self.lines:
                    line["text"] = line["text"].strip()
                if rub := spend.of_call(self.tag):
                    self.metrics["spent_rub"] = round(rub, 2)
                if rub := gem.of_call(self.tag):
                    self.metrics["gemini_rub"] = round(rub, 2)
                store.finish_call(cid, REASONS[reason], self.lines, self.metrics)
        if reason != "user":
            await self.event("ended", reason=REASONS[reason])
