"""Темп речи робота: подстраивается под собеседника и слушается просьбы говорить медленнее.

Скорость человека меряем в слогах за секунду самой речи, без пауз: задумался — это ещё не значит, что говорит медленно.
Готовый звук растягивает audio.Stretch, поэтому темп одинаково работает с любым голосом и ничего не стоит.
"""
import re

import numpy as np

from .audio import IN_RATE
from .numbers_ru import HUNDREDS, TENS, UNITS

MODES = {"auto": "Под собеседника", "slow": "Медленнее", "normal": "Обычный", "fast": "Быстрее"}
FIXED = {"slow": 0.88, "normal": 1.0, "fast": 1.12}
SLOW, FAST = 0.86, 1.1      # дальше растянутый звук уже слышно
ASKED = 0.84      # попросили говорить медленнее
SLOWER = re.compile(r"помедленн|медленн\w+\s+(?:говори|повтори|пожалуйста|можно)|(?:говори\w*|повтори\w*|можно|чуть|немного)\s+(?:\w+\s+)?медленн|"
                    r"(?:слишком|очень|так)\s+быстро\s+(?:вы\s+)?(?:говори|тарато)|быстро\s+(?:вы\s+)?говорите|не\s+(?:так|надо\s+так)\s+быстро|не\s+тарато|не\s+успеваю\s+(?:за\s+вами|записа|поня)", re.I)
QUICKER = re.compile(r"говори\w*\s+(?:\w+\s+)?(?:по)?быстре|давай\w*\s+(?:по)?быстре\w*\W*$", re.I)
_WORDS = {v: w for table in (UNITS, TENS, HUNDREDS) for w, v in reversed(table.items())}


def _vowels(text: str) -> int:
    return len(re.findall(r"[аеёиоуыэюя]", text.lower()))


def _number(n: int) -> int:
    """Слогов в числе, сказанном вслух: 15 200 — «пятнадцать тысяч двести»."""
    out = 0
    for scale, word in ((10**6, "миллион"), (1000, "тысяча")):
        if n >= scale:
            out += (_number(n // scale) if n // scale > 1 else 0) + _vowels(word)
            n %= scale
    for step in (100, 20, 1):
        if n >= step and (v := n // step * step if step == 100 else n // 10 * 10 if step == 20 else n):
            out += _vowels(_WORDS[v])
            n -= v
    return out


def syllables(text: str) -> int:
    text = re.sub(r"(?<=\d)[ \u00a0](?=\d{3}(?!\d))", "", text)
    return _vowels(text) + sum(_number(min(int(d), 10**9 - 1)) or 1 for d in re.findall(r"\d+", text))


def voiced(pcm: bytes) -> float:
    """Сколько секунд в этом звуке говорят, без пауз."""
    a, n = np.frombuffer(pcm[:len(pcm) // 2 * 2], "<i2").astype(np.float32), IN_RATE // 50
    if len(a) < n:
        return 0.0
    r = np.sqrt((a[:len(a) // n * n].reshape(-1, n) ** 2).mean(1))
    return float((r >= 0.1 * np.percentile(r, 95)).sum()) / 50


class Manner:
    """Темп робота в одном разговоре. speed — во сколько раз быстрее обычного он сейчас говорит."""
    NORMAL = 7.0      # слогов в секунду чистой речи: середина по настоящим разговорам на стенде, неторопливые говорили около 5
    SHORT, ENOUGH = 6, 16      # по «да, есть» темп не поймёшь; судим, когда набралось столько слогов
    SOFT, STEP = 0.5, 0.06      # повторяем за человеком вполсилы и меняемся понемногу, чтобы он этого не замечал

    def __init__(self, mode="auto"):
        self.mode, self.speed = mode, FIXED.get(mode, 1.0)
        self.heard, self.rate, self.told = [], None, False

    def listen(self, text: str, pcm: bytes) -> str:
        """Очередная фраза собеседника. Возвращает, что сказать на стенде, если темп заметно сменился."""
        if SLOWER.search(text):
            self.speed, self.mode = max(0.78, min(ASKED, self.speed - self.STEP)), "asked"      # попросили ещё раз — ещё медленнее
            return "Собеседник просит говорить медленнее, робот сбавил темп."
        if QUICKER.search(text):
            self.speed, self.mode = FAST if self.speed >= 1 else 1.0, "asked"
            return "Собеседник просит говорить быстрее, робот ускорился."
        count, sec = syllables(text), voiced(pcm)
        if count < self.SHORT or sec < 0.5:
            return ""
        self.heard = [*self.heard, (count, sec)][-5:]
        total = sum(n for n, _ in self.heard)
        self.rate = round(total / sum(s for _, s in self.heard), 1)
        if self.mode != "auto" or total < self.ENOUGH:
            return ""
        aim = min(FAST, max(SLOW, 1 + self.SOFT * (self.rate / self.NORMAL - 1)))
        aim = 1.0 if abs(aim - 1) < 0.04 else aim
        self.speed = round(self.speed + min(self.STEP, max(-self.STEP, aim - self.speed)), 3)
        if self.told or abs(self.speed - 1) < 0.05:
            return ""
        self.told = True
        return "Собеседник говорит " + ("неторопливо, робот тоже сбавил темп." if self.speed < 1 else "быстро, робот тоже ускорился.")
