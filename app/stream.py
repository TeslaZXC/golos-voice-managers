"""Потоковое распознавание Яндекса: одно соединение на весь разговор.

Звук уходит, пока человек ещё говорит, поэтому текст готов через 0,1 с после конца фразы, а не через 0,2–0,4 с.
Где кончилась фраза, решаем мы сами: на каждую нашу отметку сервис присылает ровно один итог, даже если была тишина.
Не открылось или оборвалось — фразу распознаёт обычный запрос из stt.py.
"""
import asyncio
import logging
import time
from collections import deque

from . import config, services, spend
from .audio import IN_RATE
from .links import CallError

log = logging.getLogger("stream")
HOST = "stt.api.cloud.yandex.net:443"
METHOD = "/speechkit.stt.v3.Recognizer/RecognizeStreaming"
MODEL = "yandex-stream"
LIFE = 240      # с: соединение Яндекс держит не дольше пяти минут, поэтому новое открываем заранее
BEAT = 3        # раз в столько секунд тишины говорим сервису, что мы на месте


def address() -> str:
    """Пусто — потоковое распознавание выключено."""
    url = config.env("YANDEX_STREAM_URL", HOST)
    return "" if url == "off" else url


class Heard(str):
    """Текст куска речи с числами и знаками препинания. raw — те же слова без обработки: их можно склеивать с соседним куском."""
    raw = ""


def heard(text: str, raw: str) -> Heard:
    out = Heard(text or raw)
    out.raw = raw
    return out


def together(parts) -> str:
    """Фраза из кусков. «Пятнадцать» и «тысяч двести» порознь стали бы «15» и «1200», поэтому куски склеиваем словами."""
    parts = [p for p in parts if p]
    return str(parts[0]) if len(parts) == 1 else " ".join(getattr(p, "raw", "") or p for p in parts)


class Stream:
    def __init__(self, call_id=""):
        self.call_id, self.born, self.units = call_id, 0.0, 0
        self.out, self.waiting = asyncio.Queue(), deque()
        self.words, self.nice = [], []
        self.dead, self.jobs, self.channel, self.sent = False, [], None, 0.0

    async def open(self):
        """Соединяется и ждёт, пока сервис примет настройки."""
        import grpc      # нужна только здесь и весит немало
        from . import stt_v3_pb2 as p
        self.p = p
        self.pay()
        where = address()
        local = where.startswith(("127.0.0.1", "localhost"))
        options = [("grpc.keepalive_time_ms", 20000), ("grpc.enable_http_proxy", 0)]
        self.channel = grpc.aio.insecure_channel(where, options) if local else grpc.aio.secure_channel(where, grpc.ssl_channel_credentials(), options)
        call = self.channel.stream_stream(METHOD, request_serializer=p.StreamingRequest.SerializeToString, response_deserializer=p.StreamingResponse.FromString)(
            metadata=(("authorization", "Api-Key " + config.key_for("yandex")),))
        self.born = self.sent = time.monotonic()
        ready = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(4):
                await call.write(self.options())
                self.waiting.append(ready)
                await call.write(p.StreamingRequest(chunk=p.AudioChunk(data=bytes(IN_RATE // 5))))      # без звука сервис на отметку не ответит
                await call.write(p.StreamingRequest(eou=p.Eou()))      # первая отметка проверяет ключ и связь
                self.jobs = [asyncio.create_task(self.read(call)), asyncio.create_task(self.write(call))]
                await ready
        except (grpc.RpcError, asyncio.InvalidStateError, TimeoutError, CallError) as e:
            await self.close()
            spend.cancel(self.paid)      # не распознано ни слова
            raise CallError("Потоковое распознавание не открылось: " + (str(e.code()) if isinstance(e, grpc.RpcError) else type(e).__name__)) from None

    def options(self):
        p = self.p
        model = p.RecognitionModelOptions(
            model="general", audio_processing_type=p.RecognitionModelOptions.REAL_TIME,
            audio_format=p.AudioFormatOptions(raw_audio=p.RawAudio(audio_encoding=p.RawAudio.LINEAR16_PCM, sample_rate_hertz=IN_RATE, audio_channel_count=1)),
            text_normalization=p.TextNormalizationOptions(text_normalization=p.TextNormalizationOptions.TEXT_NORMALIZATION_ENABLED, literature_text=True),
            language_restriction=p.LanguageRestrictionOptions(restriction_type=p.LanguageRestrictionOptions.WHITELIST, language_code=["ru-RU"]))
        return p.StreamingRequest(session_options=p.StreamingOptions(
            recognition_model=model, eou_classifier=p.EouClassifierOptions(external_classifier=p.ExternalEouClassifier())))

    # ---------- деньги ----------
    def pay(self):
        """Считаем с запасом: каждые начатые 15 секунд соединения, даже если все молчали."""
        size, price = config.STT_MODELS["yandex-stt"]["unit"]
        if self.born and (time.monotonic() - self.born) / size < self.units:
            return
        self.paid = spend.reserve("hear", {"model": MODEL, "id": "", "provider": "yandex"}, "", self.call_id, price)
        self.units += 1

    # ---------- звук туда, текст обратно ----------
    @property
    def old(self) -> bool:
        return time.monotonic() - self.born > LIFE

    def feed(self, pcm: bytes):
        self.sent = time.monotonic()
        for i in range(0, len(pcm), 6400):
            self.out.put_nowait(self.p.StreamingRequest(chunk=self.p.AudioChunk(data=pcm[i:i + 6400])))

    def mark(self) -> asyncio.Future:
        """Конец фразы. Будущий текст всего, что услышано с прошлой отметки."""
        done = asyncio.get_running_loop().create_future()
        if self.dead:
            done.set_exception(CallError("Потоковое распознавание оборвалось."))
            done.exception()
        else:
            self.waiting.append(done)
            self.out.put_nowait(self.p.StreamingRequest(eou=self.p.Eou()))
            self.sent = time.monotonic()
        return done

    def beat(self):
        """Раз в секунду: платим за время и в тишине подаём голос, чтобы соединение не закрыли."""
        self.pay()
        if time.monotonic() - self.sent > BEAT:
            self.sent = time.monotonic()
            self.out.put_nowait(self.p.StreamingRequest(silence_chunk=self.p.SilenceChunk(duration_ms=100)))

    async def write(self, call):
        try:
            while not self.dead:
                await call.write(await self.out.get())
        except asyncio.CancelledError:
            raise
        except Exception as e:      # обрыв: о нём же скажет и чтение
            self.lost(type(e).__name__)

    async def read(self, call):
        try:
            async for r in call:
                kind = r.WhichOneof("Event")
                if kind == "final":
                    self.words += [a.text for a in r.final.alternatives[:1]]
                elif kind == "final_refinement":
                    self.nice += [a.text for a in r.final_refinement.normalized_text.alternatives[:1]]
                elif kind == "eou_update":
                    raw, nice = (" ".join(filter(None, x)).strip() for x in (self.words, self.nice))
                    self.words, self.nice = [], []
                    if self.waiting and not (done := self.waiting.popleft()).done():
                        done.set_result(heard(nice, raw))
            self.lost("закрыто сервисом")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.lost(f"{e.code()}" if hasattr(e, "code") else type(e).__name__)

    def lost(self, why):
        if not self.dead:
            log.warning("потоковое распознавание: %s", why)
        self.dead = True
        while self.waiting:
            if not (done := self.waiting.popleft()).done():
                done.set_exception(CallError("Потоковое распознавание оборвалось."))
                done.exception()      # ждать могли уже перестать

    async def close(self):
        self.dead = True
        for job in self.jobs:
            job.cancel()
        self.lost("")
        if self.channel:
            await self.channel.close()


def usable(model: str) -> bool:
    return bool(model) and services.owner(model) == "yandex" and bool(address())
