"""Распознавание речи отдельной нейросетью: точный текст для самого робота, журнала и карточки.

Gemini слышит звук сам, но на коротких русских фразах путает слова и числа. Яндекс успевает раньше ответа,
поэтому робот получает уже его текст. Модели AITUNNEL медленнее: они перепроверяют фразу, пока робот отвечает.
Деньги идут через тот же учёт и лимиты, что и озвучка.
"""
import asyncio
import io
import logging
import math
import re
import time
import wave

import httpx
import numpy as np

from . import config, net, services, spend, tunnel
from .audio import IN_RATE
from .links import CallError

log = logging.getLogger("stt")
TIMEOUT = httpx.Timeout(6, connect=3)
YANDEX = services.YANDEX_STT
QUICK = httpx.Timeout(2.5, connect=1.5)      # человек ждёт ответа: дольше этого слушать будет сам Gemini
LATE = 0.5      # обычно текст готов за 0,25 с; молчит дольше — потерялся пакет, спрашиваем ещё раз по другому соединению
LONGEST = 24 * IN_RATE * 2      # Яндекс принимает до 30 секунд за раз
# так модели «расшифровывают» тишину и шум: этого текста в обучающих роликах было слишком много
GHOST = re.compile(r"субтитр|продолжение следует|спасибо за просмотр|подписывайтесь|dimatorzok|amara\.org|^\W*$", re.I)
# поддакивание: человек слушает, а не перебивает
NOD = re.compile(r"^\W*(?:(?:угу|ага|да|так|ну|м+|мгм|э+|хм+|ясно|понятно|понял|поняла|хорошо|ок|окей|конечно)\W*)+$", re.I)
# на этих словах мысль не заканчивают: человек перевёл дух или подбирает слово
HANGING = re.compile(r"(?:^|\s)(?:и|а|но|или|либо|что|чтобы|если|когда|потому|поэтому|как|где|который|которая|которые|по|за|в|во|на|с|со|из|от|до|у|к|ко|о|об|для|без|под|над|при|"
                     r"около|примерно|приблизительно|где-то|порядка|ну|вот|это|то|цена|цену|объем|объём|короче|значит|допустим|например|еще|ещё|не|ни|э+|м+)\W*$", re.I)
ASKING = re.compile(r"^\W*(?:а\s+)?(?:что|как|где|когда|если|это|то|вот|цена|объем|объём)\W*$", re.I)      # а само по себе такое слово — уже вопрос или ответ
# так заканчивают: «вот», «это всё», «всё верно»
OVER = re.compile(r"(?:^|\W)(?:вот|вс[её]|вот так|больше нет|больше ничего)\W*$", re.I)
# целиком ответ или вежливость: ждать после них нечего
DONE = re.compile(r"^\W*(?:(?:ну|да|ага|угу|нет|не|неа|конечно|хорошо|ладно|верно|правильно|точно|вс[её]|так|ок|окей|договорились|подходит|удобно|неудобно|можно|"
                  r"согласен|согласна|спасибо|пожалуйста|до свидания|до связи|всего доброго|всего хорошего|здравствуйте|добрый день|алл?[её]|слушаю|говорите|давайте)\b\W*)+$", re.I)
QUESTION = re.compile(r"(?:^|[.!?]\s+)(?:а|и|ну|так|подождите|скажите)?\W*(?:кто|что|как|каки\w+|какой|какая|какое|где|куда|откуда|когда|зачем|почему|поч[её]м|сколько|чей|можно ли|есть ли)\b[^.!?]*\?\W*$", re.I)
SEVERAL = re.compile(r"\b(?:как(?:ая|ой|ие|ое|ую|им|ого)|сколько|где|когда|поч[её]м|или)\b", re.I)      # два и больше — робот спросил сразу о нескольких вещах
NUMBER = re.compile(r"(?:\d|(?:^|\s)(?:один|два|три|четыре|пять|шесть|семь|восемь|девять|десять|\w+надцать|\w+дцать|сорок|\w+десят|девяносто|сто|двести|\w+ста|\w+сот))\W*$", re.I)


def wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(IN_RATE)
        w.writeframes(pcm)
    return out.getvalue()


def fast(model: str) -> bool:
    """Успевает ли модель распознать фразу раньше, чем робот начнёт думать над ответом."""
    return bool(model) and bool(config.STT_MODELS[model].get("fast"))


def cost(model: str, seconds: float) -> float:
    m = config.STT_MODELS[model]
    return math.ceil(max(seconds, 0.1) / m["unit"][0]) * m["unit"][1] if "unit" in m else m["price"] * seconds / 60


LONGEST_WAIT = 1.7      # секунд тишины: дольше уже кажется, что робот пропал


def patience(text: str, asked="", habit=0.0) -> float:
    """Сколько секунд тишины выдержать, прежде чем отвечать. Ноль — человек точно договорил.

    asked — прошлые слова робота: на «что есть, сколько и почём» отвечают с остановками. habit — какие паузы этот
    человек уже делал посреди мысли: ждём немного дольше.
    """
    words = len(text.split())
    if not words or ASKING.match(text) or QUESTION.search(text):
        return 0
    if DONE.match(text) and not text.rstrip().endswith(","):
        return min(habit + 0.3, 1.3) if habit else 0      # «ну да… всё верно»: ждём, только если он уже говорил с остановками
    if text.rstrip().endswith("?"):      # вопрос одной интонацией распознавание иногда придумывает
        return 0.8
    if text.rstrip().endswith(",") or HANGING.search(text) and not (words > 4 and OVER.search(text)):      # запятую в конце ставит само распознавание: дальше что-то будет
        return LONGEST_WAIT
    if OVER.search(text):
        base = 0.8
    elif len(SEVERAL.findall(asked)) > 1:
        base = 1.6
    else:
        base = 1.2 if NUMBER.search(text) and words > 1 else 1.0      # «объём сорок» — может быть, «сорок пять»
    return max(base, min(habit + 0.3, LONGEST_WAIT) if habit else 0)


VAT = re.compile(r"\b(без|с|со|включая|плюс)(\s+)(?:азс|мтс|сдс|гдс|мдс|ндэс|эндэс|энд\s?эс)\b", re.I)


def per_min() -> float:
    """Минута разговора у Яндекса: поток оплачивается и пока все молчат."""
    size, rub = config.STT_MODELS["yandex-stt"]["unit"]
    return 60 / size * rub


def mend(text: str, words: str) -> str:
    """«Без мтс» в разговоре о цене — это «без НДС»: так распознавание ошибается чаще всего. words — слова кампании."""
    return VAT.sub(r"\1\2НДС", text) if "НДС" in words else text


def vocabulary(m: dict) -> str:
    """Слова этой кампании: с подсказкой модель реже путает названия и термины."""
    words = [m["item_name"], *(w for c in m["columns"] + m["fields"] for w in (c["name"], *c["options"]))]
    return (f"Телефонный разговор, звонит {m['company']}. Речь идёт о: " + ", ".join(dict.fromkeys(words)))[:500] + "."


def halves(pcm: bytes) -> list:
    """Слишком длинную речь делим в самом тихом месте, чтобы не разрезать слово."""
    out = []
    while len(pcm) > LONGEST:
        step = IN_RATE // 10
        a = np.abs(np.frombuffer(pcm[LONGEST // 2:LONGEST], "<i2").astype(np.int32))
        at = int(np.argmin(a[:len(a) // step * step].reshape(-1, step).mean(1))) * step + step // 2
        cut = LONGEST // 2 + at * 2
        out.append(pcm[:cut])
        pcm = pcm[cut:]
    return [*out, pcm]


async def hear(http: httpx.AsyncClient, model: str, pcm: bytes, call_id="", words="") -> str:
    """Текст фразы. Пустая строка — речи нет."""
    if services.owner(model) == "yandex":
        return " ".join(filter(None, await asyncio.gather(*(one(http, model, x, call_id, words) for x in halves(pcm)))))
    return await one(http, model, pcm, call_id, words)


async def one(http, model, pcm, call_id, words) -> str:
    where, seconds = services.owner(model), len(pcm) / 2 / IN_RATE
    name = services.NAMES[where]
    if not config.key_for(where):
        raise CallError(f"Нет ключа {name}.")
    paid, asked, mine = {"model": model, "id": "", "provider": where}, time.monotonic(), []

    async def ask():
        """Один запрос. Второй, вдогонку опоздавшему, тоже платный: 16 копеек против секунд тишины."""
        mine.append(rid := spend.reserve("hear", paid, "", call_id, cost(model, seconds)))
        try:
            if where == "yandex":
                r = await http.post(config.env("YANDEX_STT_URL", YANDEX), headers={"Authorization": "Api-Key " + config.key_for(where)}, content=pcm, timeout=QUICK,
                                    params={"lang": "ru-RU", "topic": "general", "format": "lpcm", "sampleRateHertz": IN_RATE})
            else:
                form = {"model": model, "language": "ru"} | ({"prompt": words} if words and config.STT_MODELS[model].get("prompt") else {})
                r = await http.post(tunnel.base() + "/audio/transcriptions", headers=tunnel.auth(), data=form,
                                    files={"file": ("phrase.wav", wav(pcm), "audio/wav")}, timeout=TIMEOUT)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            spend.cancel(rid)
            raise
        if r.status_code != 200:
            spend.cancel(rid)
        return r
    try:
        r = await net.race([ask, ask] if where == "yandex" else [ask], LATE)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise CallError(f"Нет связи с {name}.") from None
    except httpx.HTTPError:
        raise CallError(f"{name} не успел распознать фразу.") from None
    if r.status_code != 200:
        log.warning("распознавание %s: %s %s", model, r.status_code, r.text[:200])
        raise CallError("Яндекс не пустил ключ: сервисному аккаунту нужна роль ai.speechkit-stt.user." if where == "yandex" and r.status_code == 403 else services.error(where, r.status_code))
    try:
        data = r.json()
        text, usage = str(data.get("result" if where == "yandex" else "text") or "").strip(), data.get("usage") or {}
        spend.settle(mine[0], usage.get("cost_rub"), usage.get("balance"))
    except (ValueError, AttributeError):
        raise CallError(f"{name} прислал непонятный ответ.") from None
    spend.set_wait(model, time.monotonic() - asked)
    return "" if GHOST.search(text) else text
