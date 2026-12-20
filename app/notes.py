"""Память разговора: что человек уже сказал и что осталось узнать.

Перед каждым ответом модель пишет в угловых скобках, что нового услышала: «<Овёс: Объём=300; НДС=Включён>». Вслух это не
звучит. Программа складывает заметки по позициям и вместе со следующей репликой показывает модели готовый список: вот это
уже известно, вот это ещё спроси. Поэтому рассказ одной фразой не приходится повторять, а в модель можно отправлять только
последние реплики, а не весь разговор.
"""
import re

from . import config
from .numbers_ru import parse

NOTE = re.compile(r"<([^<>\n]*)>?")      # заметка кончается и вместе со строкой
PART = re.compile(r"[;\n]|,\s*(?=[^,;=:]{2,30}=)")
NAMED = re.compile(r"^([^=:]{1,60}):(.*)$", re.S)
SERVICE = re.compile(r"^(?:конец|памятка|статус|итог|(?:что )?осталось)\b", re.I)
EVERY = re.compile(r"^(?:все|всё|оба|обе|общее|каждая|каждый)\b", re.I)
EMPTY = re.compile(r"^(?:|нет данных|неизвестно|не указан\w*|не назван\w*|уточнить|[-—?]+)$", re.I)
GONE = re.compile(r"^(?:убрать|удалить|нет в наличии|не продаёт|не продает)$", re.I)
CHECK = re.compile(r"\b(?:верно|правильно|вс[её] так|подтверждаете)\b[^.!?]*\?\W*$", re.I)      # «…Всё верно?»
SUM = re.compile(r"\b(?:итог\w*|итак|подытож\w*)\b", re.I)
TALK = "Разговор"      # под этим именем записывают то, что узнают один раз за разговор


def flat(text) -> str:
    return re.sub(r"[^\w]+", " ", str(text).lower().replace("ё", "е")).strip()


def short(column: dict) -> str:
    """«Объём, т» — просто «Объём»."""
    return column["name"].split(",")[0].strip()


def alike(a: str, b: str) -> bool:
    """Одно ли это слово: «Объём» и «Объём, т», «ячменя» и «Ячмень»."""
    a, b = flat(a), flat(b)
    if not a or not b:
        return False
    size = min(len(a), len(b))
    return a.startswith(b) or b.startswith(a) or size > 4 and a[:max(4, size - 2)] == b[:max(4, size - 2)]


class Notes:
    def __init__(self, m: dict):
        self.item, self.columns, self.fields = m["item_name"], m["columns"], m.get("fields") or []
        self.name = self.columns[0] if self.columns else None      # первый столбец называет саму позицию
        self.items, self.common, self.talk, self.more, self.odd, self.summed = {}, {}, {}, {}, set(), 0
        self.asked = {}      # о каких странных числах просили переспросить и сколько раз; summed — о скольких позициях уже повторили итог

    def __bool__(self):
        return bool(self.items or self.common or self.talk or self.more)

    def column(self, key):
        """Столбец по названию, а если такого нет — единственный, в чьей подсказке есть это слово."""
        if same := next((c for c in self.columns if alike(c["name"], key)), None):
            return same
        near = [c for c in self.columns[1:] if c["hint"] and any(alike(w, key) for w in flat(c["hint"]).split() if len(w) > 3)]
        return near[0] if len(near) == 1 else None

    # ---------- заметки модели ----------
    def take(self, text: str):
        """Разбирает заметки из ответа. Непонятное пропускает: хуже от этого не станет, модель помнит и сам разговор."""
        for note in NOTE.findall(text):
            who, pairs = "", []
            for c in self.columns:      # «Цена, ₽/т=15000»: запятая из названия столбца — не граница заметки
                note = note.replace(c["name"] + "=", short(c) + "=")
            for part in (x.strip() for x in PART.split(note)):
                if named := NAMED.match(part):      # «Овёс: …» — дальше об этой позиции, даже если скобку не закрыли
                    if who or pairs:
                        self.put(who, pairs)
                    who, part, pairs = named[1].strip(), named[2].strip(), []
                key, sep, value = part.partition("=")
                if sep and key.strip():
                    pairs.append((key.strip(), value.strip(" .«»\"")))
                elif GONE.match(part):
                    pairs.append(("", part))
                elif part and not who and not pairs:      # «<Овёс>»: позицию назвали, о ней самой пока ничего
                    who = part
            if who or pairs:
                self.put(who, pairs)

    def put(self, who, pairs):
        values, extra, strange = {}, [], False      # extra — уточнения к столбцу: «Урожай=2026» не стирает, что зерно на складе
        if SERVICE.match(who):
            return
        for key, value in pairs:
            if GONE.match(value) and who and not EVERY.match(who):
                self.items.pop(self.same(who), None)
                return
            if EMPTY.match(value):
                continue
            if field := next((f for f in self.fields if alike(f["name"], key)), None):
                self.talk[field["key"]] = value
            elif self.name and alike(self.name["name"], key):
                who = who if who and not EVERY.match(who) and not alike(who, self.item) else value
            elif column := self.column(key):      # «Класс=3» и «Урожай=2026» тоже относятся к своим столбцам
                if alike(column["name"], key):
                    values[column["key"]] = value
                else:
                    extra.append((column["key"], key.lower(), value))
            elif alike(who, TALK) and len(self.more) < 5:
                self.more[key[:30]] = value[:60]
            else:
                strange = True
        if not self.columns or alike(who, TALK) or strange and not values and not extra:
            return

        def learn(have):
            have.update(values)
            for column, key, value in extra:
                parts = [x for x in have.get(column, "").split(", ") if x and not x.startswith(key + " ")]
                have[column] = ", ".join([*parts, value if key in value.lower() else f"{key} {value}"])
        if EVERY.match(who):
            for have in (self.common, *self.items.values()):
                learn(have)
            return
        if not who or alike(who, self.item):      # о какой позиции речь, не сказано: о последней или о той, которую ещё не назвали
            if not values and not extra:
                return
            who = next(reversed(self.items), "")
        key = self.same(who)
        if key and "" in self.items and key not in self.items:      # условия назвали раньше, чем сам товар
            self.items[key] = self.items.pop("")
        learn(self.items.setdefault(key, dict(self.common)))

    def same(self, who: str) -> str:
        """Имя позиции, под которым она уже записана."""
        return next((k for k in self.items if k and alike(k, who)), who[:1].upper() + who[1:60])

    def told(self, spoken: str):
        """Робот повторил записанное и спросил, верно ли: второй раз этого делать не надо."""
        if self.asked and "?" in spoken:      # о странном числе спросили: второй раз не надо
            names = {c["key"]: flat(c["name"])[:3] for c in self.columns}
            self.odd |= {x for x in self.asked if names[x[1]] in flat(spoken) or re.search(r"точно|правильно|верно|не ошиб", spoken, re.I)}
        lack = max(map(len, self.lack().values()), default=9)
        if self.items and CHECK.search(spoken) and (not lack or lack < 2 and SUM.search(spoken)):
            self.summed = len(self.items)

    # ---------- что показать модели ----------
    def lack(self) -> dict:
        """Чего ещё не знаем: по каждой позиции."""
        if not self.items:
            return {self.item: [short(c) for c in self.columns if c["key"] not in self.common]} if self.columns else {}
        return {who or self.item: [short(c) for c in self.columns[1:] if c["key"] not in have] for who, have in self.items.items()}

    def strange(self) -> list:
        """Числа вне обычных пределов: о каждом просим переспросить, пока робот не спросит, но не больше трёх раз."""
        out = []
        for who, have in self.items.items():
            for c in self.columns:
                value = have.get(c["key"])
                n = parse(value) if c["type"] == "number" and value else None
                low, high = c.get("low"), c.get("high")
                if n is None or (low is None or n >= low) and (high is None or n <= high) or (who, c["key"], value) in self.odd:
                    continue
                mark = (who, c["key"], value)
                self.asked[mark] = self.asked.get(mark, 0) + 1
                if self.asked[mark] >= 3:
                    self.odd.add(mark)
                out.append(f"{short(c)}" + (f" ({who})" if who else "") + f" точно {value}? Обычно {config.usual(c)}.")
        return out

    def brief(self) -> str:
        """Памятка к следующей реплике."""
        def line(columns, have):
            return ", ".join(f"{short(c)} {have[c['key']]}" for c in columns if c["key"] in have)
        if not self:
            return ""
        rest = self.columns[1:]
        known = [(who or self.item) + (f" — {told}" if (told := line(rest, have)) else "") for who, have in self.items.items()]
        known += filter(None, [line(self.fields, self.talk), "; ".join(f"{k}: {v}" for k, v in self.more.items())])
        if not self.items and self.common:
            known.append(line(rest, self.common))
        lack = self.lack()
        lists = list(lack.values())
        if lists and all(x == lists[0] for x in lists):      # у всех позиций не хватает одного и того же: и спросить можно разом
            left = ", ".join(lists[0])
        else:
            left = ". ".join(f"{who}: {', '.join(names)}" for who, names in lack.items() if names)
        out = ["Известно: " + ". ".join(known) + "."]
        if strange := self.strange():
            out.append("Странное число. Сейчас спроси только о нём, остальное потом: " + " ".join(strange))
        elif self.summed and self.summed == len(self.items):
            out.append("Итог ты уже повторил. Согласился — сразу попрощайся. Поправил — коротко подтверди поправку и попрощайся.")
        elif self.columns:
            out.append(f"Осталось узнать: {left}." if left else "Узнали всё. Ещё не повторял итог — коротко повтори и спроси, верно ли. Подтвердили — попрощайся.")
        return "[Памятка. " + " ".join(out) + "]"
