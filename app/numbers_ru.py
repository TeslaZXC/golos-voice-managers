"""Числа в русской речи: «15 500», «пятнадцать пятьсот», «сорок», «12,5»."""
import re

UNITS = dict(zip("ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать "
                 "четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split(), range(20)))
UNITS |= {"одна": 1, "одну": 1, "две": 2, "полторы": 1.5, "полтора": 1.5}
TENS = dict(zip("двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split(), range(20, 100, 10)))
HUNDREDS = dict(zip("сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот".split(), range(100, 1000, 100)))
SCALES = {"тысяч": 1000, "тысяча": 1000, "тысячи": 1000, "тысячу": 1000, "тыс": 1000, "т.р": 1000,
          "миллион": 10**6, "миллиона": 10**6, "миллионов": 10**6, "млн": 10**6}
TOKEN = re.compile(r"\d+(?:[.,]\d+)?|[а-яё]+(?:\.р)?")


def _words(text: str):
    text = text.lower().replace("ё", "е").replace("\u00a0", " ")
    text = re.sub(r"(?<=\d)[ .](?=\d{3}(?!\d))", "", text)      # 15 500 и 15.500 -> 15500
    return TOKEN.findall(text)


def numbers(text: str) -> set:
    """Все числа, которые человек мог иметь в виду. Разговорное «пятнадцать пятьсот» даёт и 15500."""
    found, group = set(), []          # group: подряд идущие числовые слова

    def close():
        if not group:
            return
        total = part = 0
        last = None
        pieces = []
        for kind, v in group:
            if kind == "scale":
                total += (part or 1) * v
                part, last = 0, None
            elif kind == "digit" or (last is not None and v >= last):
                if part:
                    pieces.append(total + part)
                    total = 0
                part, last = v, (v if kind != "digit" else 0)
            else:
                part, last = part + v, v
        pieces.append(total + part)
        found.update(pieces)
        for a, b in zip(pieces, pieces[1:]):
            if 1 <= a < 1000 and 100 <= b < 1000 and b % 50 == 0:
                found.add(a * 1000 + b)
        group.clear()

    for w in _words(text):
        if w[0].isdigit():
            group.append(("digit", float(w.replace(",", "."))))
        elif w in HUNDREDS:
            group.append(("hundred", HUNDREDS[w]))
        elif w in TENS:
            group.append(("ten", TENS[w]))
        elif w in UNITS:
            group.append(("unit", UNITS[w]))
        elif w in SCALES:
            group.append(("scale", SCALES[w]))
        else:
            close()
    close()
    return {float(x) for x in found}


def parse(value) -> float | None:
    """Одно число из значения модели: «15 000 руб» -> 15000."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    got = numbers(str(value or ""))
    return max(got) if got else None
