"""Словарь произношения кампании: ударения, названия, сокращения. Меняет только звук, в расшифровке слова остаются как есть.

Ударную гласную человек пишет большой буквой (озИмая) или ставит перед ней плюс (+озеро). Внутри программы это всегда знак
ударения после гласной, а каждый сервис получает ударение так, как понимает. Проверено 19.12.2026 на словах «замок» и «мука»:
Яндекс слушается плюса, Cartesia и GPT — знака, Google — подсказки в задании. Fish Audio ударения не слушается, а плюс читает
вслух; ElevenLabs и Inworld живым ключом не проверены. Им отдаём слово без пометок, зато написать его можно по звучанию.
"""
import re
from functools import lru_cache

MARK = "\u0301"
VOWELS = "аеёиоуыэюяАЕЁИОУЫЭЮЯ"
BY_PLUS, BY_MARK = ("yandex",), ("cartesia", "tunnel")


def stressed(text: str) -> str:
    """Ударение в одном виде, как бы человек его ни написал."""
    text = re.sub(rf"\+([{VOWELS}])", rf"\1{MARK}", text)

    def word(m):
        w = m[0]
        big = [i for i in range(1, len(w)) if w[i] in VOWELS and w[i].isupper()]
        if MARK in w or len(big) != 1 or not any(c.islower() for c in w) or sum(c.isupper() for c in w[1:]) > 1:
            return w
        return w[:big[0]] + w[big[0]].lower() + MARK + w[big[0] + 1:]
    return re.sub(rf"[^\W\d_{MARK}]+(?:{MARK}[^\W\d_]*)*", word, text)


def plain(text: str) -> str:
    return text.replace(MARK, "")


def for_service(service: str, text: str) -> str:
    """Ударения в том виде, который понимает сервис."""
    if service in BY_MARK or MARK not in text:
        return text
    return re.sub(rf"(.){MARK}", r"+\1", text) if service in BY_PLUS else plain(text)


def key(word: str) -> str:
    return " ".join(word.lower().replace("ё", "е").split())


@lru_cache(maxsize=32)
def _rules(rows: tuple):
    """Одно выражение на весь словарь: за один проход, чтобы замена не попала под другую замену. Длинные слова раньше."""
    rows = sorted(rows, key=lambda r: -len(r[0]))
    parts = []
    for word, _ in rows:
        body = r"\s+".join(re.sub("[её]", "[её]", re.escape(w)) for w in word.lower().rstrip("*").split())
        parts.append(rf"({body})" + (r"([^\W\d_]*)" if word.endswith("*") else "()"))
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.I), [stressed(say) for _, say in rows]


def apply(text: str, rows: list) -> str:
    """Текст, каким его надо произнести. Звёздочка в конце слова означает любое окончание, оно остаётся своим."""
    if not rows:
        return text
    find, says = _rules(tuple((r["word"], r["say"]) for r in rows))

    def one(m):
        i = (m.lastindex - 1) // 2
        return says[i] + m[2 * i + 2]
    return find.sub(one, text)


def guide(rows: list, text: str | None = None) -> str:
    """Подсказка для голоса Google: он читает сам, и подменить ему слово нельзя. text — только слова из этой фразы."""
    rows = [r for r in rows if text is None or apply(text, [r]) != text]
    if not rows:
        return ""
    return ("\nКАК ПРОИЗНОСИТЬ\nСлева слово, справа его звучание, знак \u0301 стоит после ударной гласной. Так и произноси, а смысл не меняется.\n" +
            "\n".join(f"- {r['word'].rstrip('*') + ('…' if r['word'].endswith('*') else '')}: {stressed(r['say'])}" for r in rows) + "\n")
