"""Мелочи, по которым живого собеседника отличают от робота.

Звук комнаты: в трубке живого человека не бывает мёртвой тишины между фразами.
Поддакивание: пока клиент долго рассказывает, робот говорит «угу» тем же голосом.
Фраза ожидания: если чужая система думает дольше секунды, человек слышит, что его не бросили.
"""
import random
import re
from functools import lru_cache

import numpy as np

from . import config, greeting, lexicon, speech
from .audio import OUT_RATE, scaled

ROOMS = {"": "Тишина", "room": "Комната", "office": "Офис"}
LOOP = 12          # секунд в кольце, дальше фон повторяется без шва
QUIET = 0.6        # «угу» тише обычной речи
ANSWER = 0.85      # а отклик перед ответом почти такой же громкий
QUESTION = re.compile(r"\?|^\W*(?:(?:а|ну|да|и|так)\s+)*(?:кто|что|чего|как\w*|поч[её]м|сколько|где|куда|откуда|когда|зачем|почему|чей|можно|можете|вы)\b|\sли\b", re.I)


def phrases(m: dict) -> list:
    """Что записать голосом кампании заранее."""
    return [*(config.NODS if m.get("nods") else []), *([config.WAIT] if config.WAIT and any(a["enabled"] for a in m["actions"]) else []), *filter(None, [config.STALL])]


def recorded(m: dict, voice: dict, text: str) -> bytes:
    """Готовая запись короткой фразы этим голосом. Пусто — записи ещё нет, тогда просто молчим."""
    file = greeting.path({**m, "voice": voice["id"], "greeting": text}) if voice["provider"] == "gemini" else speech.path(voice, lexicon.apply(text, m["say"]))
    if not file.is_file():
        return b""
    pcm = file.read_bytes()      # короткие слова нейросеть произносит то громко, то тихо: приводим к громкости речи
    return greeting.trim(scaled(pcm, speech.gain_for(pcm)))


def nod(m: dict, voice: dict, last: str, heard="") -> tuple:
    """Случайное «угу», но не то же самое, что в прошлый раз: (текст, звук). heard — слова, на которые отзываемся перед ответом."""
    asked = heard and QUESTION.search(heard)
    fit = [t for t in config.NODS if t == "Так."] if asked else config.NODS      # «угу» в ответ на вопрос звучит странно
    ready = [(t, pcm) for t in fit if (asked or t != last) and (pcm := recorded(m, voice, t))]
    text, pcm = random.choice(ready) if ready else ("", b"")
    return text, scaled(pcm, ANSWER if heard else QUIET) if pcm else b""


@lru_cache(maxsize=8)
def room(kind: str, rate: int = OUT_RATE) -> np.ndarray:
    """Кольцо фонового звука. Шум собран из спектра, поэтому конец сходится с началом."""
    n, r = LOOP * rate, np.random.default_rng(7)
    if kind not in ROOMS or not kind:
        return np.zeros(n, np.int16)
    freq = np.fft.rfftfreq(n, 1 / rate)

    def noise(low, high, slope):
        """Ровный шум в полосе частот, громкость 1."""
        shape = np.where((freq > low) & (freq < high), np.maximum(freq, 1) ** -slope, 0)
        a = np.fft.irfft(shape * np.exp(2j * np.pi * r.random(len(freq))), n)
        return a / np.sqrt(np.mean(a * a))
    out = 0.0030 * noise(90, 3400, 0.8)
    if kind == "office":
        t = np.arange(n) / rate
        # далёкие голоса: слов не разобрать, громкость плавает в ритме речи
        for k in range(3):
            swell = 0.5 + 0.5 * np.sin(2 * np.pi * (round((2.7 + k * 0.8) * LOOP) / LOOP) * t + k * 2)
            phrase = np.clip(np.sin(2 * np.pi * (k + 1) / LOOP * t + k) * 3, 0, 1)
            out += 0.0022 * noise(220 + 90 * k, 1500 + 300 * k, 0.6) * swell * phrase
        click = noise(900, min(3800, rate // 2), 0.2)[: rate // 60]      # клавиатура в соседнем ряду
        for start in r.uniform(0.5, LOOP - 2, 4):
            for i in range(r.integers(3, 9)):
                at = int((start + i * r.uniform(0.11, 0.19)) * rate)
                out[at:at + len(click)] += click * np.exp(-np.arange(len(click)) / (rate / 260)) * r.uniform(0.004, 0.009)
    return (out * 32767).clip(-32768, 32767).astype(np.int16)
