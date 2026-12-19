"""Озвучка отдельной нейросетью: GPT, Яндекс, Fish Audio, Cartesia, Inworld, ElevenLabs.

Каждая фраза оплачивается один раз: запись хранится и дальше звучит из файла. Все голоса приводим
к одной громкости, чтобы робот не кричал и не шептал после смены голоса.
"""
import asyncio
import hashlib
import io
import logging
import re
import time
import wave
from contextlib import aclosing

import httpx
import numpy as np

from . import config, net, services, spend, store
from .audio import OUT_RATE, loudness, scaled
from .links import CallError

log = logging.getLogger("speech")
PIECE = OUT_RATE // 5 * 2      # 200 мс
KEEP = 600                     # записанных фраз на диске, около 100 МБ
SAMPLE = "Здравствуйте! Меня зовут Анна. Скажите, у вас есть сорок тонн пшеницы?"
LEVEL = 0.2                    # с такой громкостью говорят голоса Google
SAMPLE_M = SAMPLE.replace("Анна", "Алексей")
HEAD, TAIL, COMMA = OUT_RATE // 20, OUT_RATE // 5, OUT_RATE // 12      # сколько тишины оставить перед фразой, после неё и после запятой
GAINS: dict = {}               # во сколько раз усилить голос; запоминаем по первой фразе


def path(voice: dict, text: str):
    key = "\n".join((voice["model"], voice["voice"], text.strip()))
    return config.DATA / "tts" / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".pcm")


def keep(file, pcm: bytes):
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_bytes(pcm)
    tmp.replace(file)
    for old in sorted(file.parent.glob("*.pcm"), key=lambda f: f.stat().st_mtime)[:-KEEP]:
        old.unlink(missing_ok=True)


# ---------- текст для чтения вслух ----------
UNITS = {"т": ("тонна", "тонны", "тонн"), "кг": ("килограмм", "килограмма", "килограммов"), "ц": ("центнер", "центнера", "центнеров"), "га": ("гектар", "гектара", "гектаров"),
         "км": ("километр", "километра", "километров"), "₽": ("рубль", "рубля", "рублей"), "руб": ("рубль", "рубля", "рублей"), "%": ("процент", "процента", "процентов")}
PER = {"т": "за тонну", "кг": "за килограмм", "ц": "за центнер", "га": "с гектара", "км": "за километр"}
AMOUNT = re.compile(r"(\d+(?:[.,]\d+)?)\s?(₽|руб|кг|км|га|т|ц|%)(?![а-яёa-z])(?:\.(?=\s*(?-i:[а-яё/,;])))?(?:\s?/\s?(т|кг|ц|га|км)(?![а-яёa-z]))?", re.I)


def spoken(text: str) -> str:
    """Робот пишет «15 200 ₽/т», а произнести надо «15200 рублей за тонну»."""
    def unit(m):
        forms = UNITS[m[2].lower()]
        n = m[1]
        form = forms[1] if "," in n or "." in n else forms[0] if n[-1] == "1" and n[-2:] != "11" else forms[1] if n[-1] in "234" and n[-2:-1] != "1" else forms[2]
        return f"{n} {form}" + (f" {PER[m[3].lower()]}" if m[3] else "")
    text = re.sub(r"[*_#`~]+|[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", text)
    text = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))", "", text)
    text = re.sub(r"№\s?", "номер ", text)
    text = re.sub(r"\bза (т|кг|ц|га|км)\b", lambda m: PER[m[1]].replace("с ", "за "), text)
    return AMOUNT.sub(unit, text).strip()


# ---------- озвучка ----------
def pieces(pcm: bytes, gain=1.0):
    for i in range(0, len(pcm), PIECE):
        yield scaled(pcm[i:i + PIECE], gain)


def gain_for(pcm: bytes) -> float:
    level = loudness(pcm)
    return round(min(3.0, max(0.4, LEVEL / level)), 2) if level > 0.005 else 1.0


async def speak(http: httpx.AsyncClient, voice: dict, text: str, kind="call", call_id="", before=""):
    """Фраза без лишней тишины: сервисы добавляют по краям до секунды, и между фразами робот замирал бы."""
    async with aclosing(voiced(http, voice, text, kind, call_id, before)) as source:
        async for pcm in tight(source, COMMA if text.rstrip().endswith(",") else TAIL):
            yield pcm


async def tight(source, tail):
    """Тишину в начале выбрасываем, а в конце придерживаем: пойдёт дальше, только если за ней снова голос."""
    begun, quiet = False, b""
    async for pcm in source:
        pcm = quiet + pcm
        loud = np.flatnonzero(np.abs(np.frombuffer(pcm, "<i2").astype(np.int32)) > 250)
        if not loud.size:
            quiet = pcm if begun else pcm[-HEAD * 2:]
            continue
        end = (int(loud[-1]) + 1) * 2
        yield pcm[0 if begun else max(0, int(loud[0]) - HEAD) * 2:end]
        begun, quiet = True, pcm[end:]
    if begun and quiet:
        yield quiet[:tail * 2]


LOST = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError)      # запрос до сервиса не дошёл


async def opened(http, url, headers, body, again=True):
    """Ответ сервиса. Если не соединились, пробуем ещё раз: запрос не ушёл, платить не за что."""
    request = http.build_request("POST", url, headers=headers, json=body)
    try:
        return await http.send(request, stream=True)
    except LOST as e:
        if not again:
            raise
        log.warning("нет соединения (%s), пробуем ещё раз", type(e).__name__)
        await asyncio.sleep(0.2)
    return await http.send(request, stream=True)


def late(model: str) -> float:
    """Сколько ждать первый звук, прежде чем попросить ещё раз: вдвое дольше обычного для этой модели."""
    return min(1.5, max(0.7, 2 * (spend.wait(model) or 0)))


async def voiced(http: httpx.AsyncClient, voice: dict, text: str, kind, call_id, before):
    """Куски PCM 24 кГц. В живом разговоре опоздавшую фразу просим второй раз: она стоит копейки, а молчание робота — клиента."""
    text, file, service = text.strip(), path(voice, text), voice["provider"]
    if file.is_file():
        pcm = file.read_bytes()
        file.touch()      # нужные фразы не вытесняются
        spend.reused(kind, voice, text, call_id)
        for part in pieces(pcm, gain_for(pcm)):
            yield part
        return
    if not config.key_for(service):
        raise CallError(f"Для этого голоса нужен ключ {services.NAMES[service]}. Вставьте его в настройках, раздел «Ключи».")
    whole, asked = bytearray(), time.monotonic()
    url, headers, body = services.request(voice, spoken(text), before)
    gain, rest = GAINS.get(voice["id"]) or store.setting("gain:" + voice["id"]) or 1.0, b""
    # медленные голоса дорогие, и ждать их — обычное дело. Остальным вторую попытку даёт net.race: и после сбоя, и вдогонку
    hurry = kind == "call" and not services.MODELS[voice["model"]].get("slow")

    async def ask():
        """Запрос до первого звука: (ответ, номер в учёте, остальной звук, первый кусок)."""
        rid = spend.reserve(kind, voice, text, call_id)
        try:
            r = await opened(http, url, headers, body, again=not hurry)
        except LOST:
            spend.cancel(rid)      # запрос не дошёл, платить не за что
            raise
        if r.status_code != 200:
            spend.cancel(rid)
            return r, rid, None, b""
        sound = services.sound(service, r)
        try:
            return r, rid, sound, await anext(sound, b"")
        except BaseException:
            await r.aclose()
            raise
    try:
        r, rid, sound, chunk = await net.race([ask, ask] if hurry else [ask], late(voice["model"]), drop=lambda x: x[0].aclose())
        async with aclosing(r):
            if r.status_code != 200:
                detail = (await r.aread()).decode("utf-8", "replace")[:300]
                log.warning("%s %s: %s", service, r.status_code, detail)
                raise CallError(services.error(service, r.status_code, detail))
            if service == "tunnel":
                spend.settle(rid, number(r.headers, "cost-rub"), number(r.headers, "balance"))
            while chunk:
                if not whole and not rest and chunk[:4] == b"RIFF":      # звук с заголовком WAV: играть нужно только сам звук
                    chunk = chunk[chunk.find(b"data") + 8:]
                chunk = rest + chunk
                cut = len(chunk) // 2 * 2
                rest = chunk[cut:]
                if cut:
                    if not whole:
                        spend.set_wait(voice["model"], time.monotonic() - asked)
                    whole += chunk[:cut]
                    yield scaled(chunk[:cut], gain)
                chunk = await anext(sound, b"")
    except LOST:
        raise CallError(f"Нет связи с {services.NAMES[service]}.") from None
    except httpx.HTTPError:
        raise CallError(f"{services.NAMES[service]} оборвал озвучку.") from None
    if len(whole) < OUT_RATE // 5:
        raise CallError(f"{services.NAMES[service]} прислал пустую озвучку.")
    keep(file, bytes(whole))
    if voice["id"] not in GAINS:
        GAINS[voice["id"]] = gain_for(bytes(whole))
        store.set_setting("gain:" + voice["id"], GAINS[voice["id"]])


def number(headers, name):
    try:
        return float(headers[name])
    except (KeyError, ValueError):
        return None


def wav(pcm: bytes, rate=OUT_RATE) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def sample_text(voice: dict) -> str:
    return SAMPLE if voice["gender"] == "f" or voice["provider"] == "tunnel" else SAMPLE_M


def sample_file(voice: dict):
    return path(voice, sample_text(voice))


async def sample(voice: dict):
    """Записывает образец голоса. Платный только первый раз."""
    if not sample_file(voice).is_file():
        async with services.client(voice["provider"]) as http:
            async for _ in speak(http, voice, sample_text(voice), "sample"):
                pass
