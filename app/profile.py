"""Настройки кампании, которые собирает пользователь: таблица, воронка, очередь, внешние действия."""
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import lexicon

TYPES = ("text", "person", "number", "choice", "bool", "date", "datetime")
OPS = ("empty", "filled", "eq", "ne", "gt", "lt", "contains")
NEXT = ("complete", "retry", "callback_evening", "schedule_date", "manager_review")
REFUSALS = ("active", "refused_non_target", "refused_do_not_call")
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MASK = "••••••"


def column(key, name, type="text", options=(), hint="", required=False, low=None, high=None):
    """low и high — обычные пределы числа: если назвали другое, робот переспросит."""
    return {"key": key, "name": name, "type": type, "options": list(options), "hint": hint, "required": required, "low": low, "high": high}


def stage(key, name, when, action="complete", refusal="active", items=False):
    return {"key": key, "name": name, "when": when, "action": action, "refusal": refusal, "items": items}


DEFAULT = {
    "title": "Закупка зерна",
    "item_name": "Товар",
    "fields": [column("person", "С кем говорили", "person", hint="Имя и должность, если представились"),
               column("decides", "Решает о продаже", "bool", hint="Сам ли он принимает решение о продаже")],
    "rules": [],
    "branches": [{"when": "Говорит, что решает другой человек", "then": "Спроси, как его зовут и когда ему удобно позвонить"},
                 {"when": "Не знает точное число или цену", "then": "Попроси назвать примерно и скажи, что точное уточнит менеджер"},
                 {"when": "Зерно лежит с прошлого года или дольше", "then": "Спроси, проверяли ли его недавно: влажность, запах, нет ли жучка"},
                 {"when": "Зерно сырое, греется, с гнилью, плесенью, запахом или жучком", "then": "Не отказывай и не торгуйся. Спроси, какая часть партии испорчена и есть ли анализ, и скажи, что условия предложит менеджер"}],
    "say": [],      # словарь произношения: как пишется и как произнести
    "webhook_url": "",
    "webhook_auth": "",
    "columns": [
        column("culture", "Продукция", hint="Название культуры: пшеница, ячмень, кукуруза, подсолнечник, овёс, рожь, горох, соя, рапс", required=True),
        column("volume", "Объём, т", "number", required=True),
        column("price", "Цена, ₽/т", "number", required=True, low=3000, high=100000),
        column("vat", "НДС", "choice", ["Включён", "Без НДС"], "«С НДС» значит «Включён»", True),
        column("quality", "Качество", hint="Класс, влажность, сорность"),
        column("storage", "Хранение", hint="Какого года урожай, сколько уже лежит и где: склад, элеватор, навес, поле"),
        column("condition", "Состояние", "choice", ["Хорошее", "Сырое или греется", "Есть порча"],
               "Порча — гниль, плесень, запах, жучок. «Сухое, чистое, всё нормально» значит «Хорошее»"),
        column("delivery", "Отгрузка", "choice", ["Самовывоз", "Доставка"],
               "«Привезём сами», «доставим» значит «Доставка»; «забирайте сами» значит «Самовывоз»", True),
    ],
    "stages": [
        stage("non_target", "Нецелевой", "Не выращивает и не продаёт сельхозпродукцию", refusal="refused_non_target"),
        stage("no_goods", "Целевой без товара", "Профильное хозяйство, но товара нет и срок продажи неизвестен"),
        stage("later", "Будет продавать позже", "Товар будет позже, назвали срок", "schedule_date"),
        stage("evening", "Перезвонить вечером", "Занят или попросил набрать вечером", "callback_evening"),
        stage("has_goods", "Есть товар — узнаём цены", "Товар есть сейчас, называют условия", items=True),
        stage("stop", "Не звоните", "Попросил больше не звонить", refusal="refused_do_not_call"),
    ],
    "evening_time": "18:30",
    "timezone": "Europe/Moscow",
    "work_from": "09:00",
    "work_to": "20:00",
    "max_attempts": 3,
    "retry_minutes": 60,
    "need_consent": True,
    "actions": [
        {"key": "free_slots", "name": "Свободные дни отгрузки", "enabled": False, "method": "GET", "url": "demo://slots",
         "auth": "", "when": "Человек согласен на самовывоз и хочет выбрать день отгрузки", "params": []},
        {"key": "book_slot", "name": "Записать на отгрузку", "enabled": False, "method": "POST", "url": "demo://book",
         "auth": "", "when": "Человек выбрал день отгрузки из свободных", "params": [
            {"key": "day", "name": "День", "hint": "Дата ГГГГ-ММ-ДД", "required": True}]},
    ],
}


def tz_of(text):
    """Часовой пояс из таблицы: Asia/Omsk, Москва, МСК+3, UTC+7, +5."""
    text = (text or "").strip()
    if "/" in text:
        try:
            return ZoneInfo(text)
        except Exception:
            raise ValueError(f"Не знаю часовой пояс «{text}»") from None
    low = text.lower().replace(" ", "").replace("−", "-")
    if low in ("москва", "мск", "msk"):
        return timezone(timedelta(hours=3))
    if m := re.fullmatch(r"(мск|msk|utc|gmt)?([+-]?\d{1,2})", low):
        hours = int(m[2]) + (3 if m[1] in ("мск", "msk") else 0)
        if -12 <= hours <= 14:
            return timezone(timedelta(hours=hours))
    raise ValueError(f"Не знаю часовой пояс «{text}»")


def _text(d, key, limit, need=False):
    v = d.get(key, "")
    if not isinstance(v, str) or len(v) > limit:
        raise ValueError(f"Слишком длинный текст в поле «{key}»")
    if need and not v.strip():
        raise ValueError("Есть строка без названия")
    return v.strip()


def _key(d, used):
    key = d.get("key") or ""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key if isinstance(key, str) else ""):
        key = "f" + uuid.uuid4().hex[:8]
    if key in used:
        raise ValueError("Две строки с одинаковым ключом")
    used.add(key)
    return key


LATIN = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", "a b v g d e e zh z i y k l m n o p r s t u f h ts ch sh sch  y  e yu ya".split(" ")))


def _param(p, used):
    """Имя параметра в запросе. Если его не вписали, делаем из названия: «День визита» → den_vizita."""
    key = _text(p, "key", 60)
    if key and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}", key):
        raise ValueError(f"Имя в запросе «{key}»: нужны латинские буквы, цифры и _, первой буква")
    if not key:
        name = re.sub(r"[^a-z0-9]+", "_", "".join(LATIN.get(ch, ch) for ch in str(p.get("name") or "").lower())).strip("_")[:28].strip("_")
        base = name if name[:1].isalpha() else "p_" + name if name else "p"
        key = next(k for k in (base, *(f"{base}_{i}" for i in range(2, 99))) if k not in used)
    if key in used:
        raise ValueError(f"Два параметра с именем «{key}»")
    used.add(key)
    return key


def _list(value, limit, name):
    if not isinstance(value, list) or len(value) > limit or not all(isinstance(x, dict) for x in value):
        raise ValueError(f"{name}: не больше {limit} строк")
    return value


def check(key, value, old):
    """Проверяет одно поле профиля и возвращает очищенное значение."""
    used: set = set()
    if key in ("title", "item_name"):
        return _text({key: value}, key, 80, True)
    if key in ("evening_time", "work_from", "work_to"):
        if not isinstance(value, str) or not TIME.match(value):
            raise ValueError("Время нужно в виде 18:30")
        return value
    if key == "timezone":
        tz_of(value if isinstance(value, str) else "")
        return value.strip()
    if key in ("max_attempts", "retry_minutes"):
        low, high = (1, 10) if key == "max_attempts" else (1, 10080)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"Значение должно быть от {low} до {high}")
        return value
    if key == "need_consent":
        if not isinstance(value, bool):
            raise ValueError("Ожидалось да или нет")
        return value
    if key == "webhook_auth":
        return old if value == MASK else _text({key: value}, key, 500)
    if key == "webhook_url":
        url = _text({key: value}, key, 500)
        if url and (urlsplit(url).scheme not in ("https", "demo") or not urlsplit(url).netloc):
            raise ValueError("Адрес для итогов должен начинаться с https://")
        return url
    if key == "branches":
        return [{"when": _text(b, "when", 300, True), "then": _text(b, "then", 500, True)} for b in _list(value, 20, "Развилки")]
    if key == "say":
        out, seen = [], set()
        for r in _list(value, 100, "Словарь произношения"):
            word, say = " ".join(_text(r, "word", 60, True).split()), " ".join(_text(r, "say", 100, True).split())
            if not re.search(r"\w", word) or "*" in word.rstrip("*") or word.endswith("**"):
                raise ValueError(f"Слово «{word}» в словаре: звёздочка бывает только одна, в конце")
            if not re.search(r"[а-яё]", say, re.I):
                raise ValueError(f"Как произнести «{word}», напишите русскими буквами")
            if lexicon.key(word) in seen:
                raise ValueError(f"Слово «{word}» в словаре дважды")
            seen.add(lexicon.key(word))
            out.append({"word": word, "say": say})
        return out
    if key == "rules":
        out = []
        for r in _list(value, 20, "Правила"):
            if r.get("op") not in OPS:
                raise ValueError("В правиле не выбрано условие")
            out.append({"field": _text(r, "field", 40, True), "op": r["op"], "value": _text(r, "value", 100), "stage": _text(r, "stage", 40, True)})
            if r["op"] not in ("empty", "filled") and not out[-1]["value"]:
                raise ValueError("В правиле не указано, с чем сравнивать")
        return out
    if key in ("columns", "fields"):
        out = []
        for c in _list(value, 20, "Столбцы"):
            kind = c.get("type")
            if kind not in TYPES:
                raise ValueError("Неизвестный тип столбца")
            options = c.get("options") or []
            if not isinstance(options, list) or not all(isinstance(o, str) and 0 < len(o.strip()) <= 60 for o in options):
                raise ValueError("Варианты столбца заполнены неверно")
            options = [o.strip() for o in options] if kind == "choice" else []
            if kind == "choice" and not 2 <= len(options) <= 20:
                raise ValueError(f"У столбца «{c.get('name', '')}» нужно от 2 до 20 вариантов")
            low, high = (None if kind != "number" or c.get(k) in (None, "") else typed({"type": "number"}, c[k]) for k in ("low", "high"))
            if low is not None and high is not None and low > high:
                raise ValueError(f"У столбца «{c.get('name', '')}» нижний предел больше верхнего")
            out.append(column(_key(c, used), _text(c, "name", 60, True), kind, options,
                              _text(c, "hint", 300), bool(c.get("required")), low, high))
        if not out and key == "columns":
            raise ValueError("Нужен хотя бы один столбец")
        return out
    if key == "stages":
        out = []
        for s in _list(value, 20, "Этапы"):
            if s.get("action") not in NEXT or s.get("refusal") not in REFUSALS:
                raise ValueError("У этапа не выбрано действие")
            out.append(stage(_key(s, used), _text(s, "name", 60, True), _text(s, "when", 400), s["action"],
                             s["refusal"], bool(s.get("items"))))
        if not out:
            raise ValueError("Нужен хотя бы один этап")
        return out
    if key == "actions":
        before = {a["key"]: a for a in old}
        out = []
        for a in _list(value, 10, "Действия"):
            url, method = _text(a, "url", 500, True), a.get("method")
            parts = urlsplit(url)
            if parts.scheme not in ("https", "demo") or not parts.netloc:
                raise ValueError("Адрес действия должен начинаться с https://")
            if method not in ("GET", "POST", "PUT", "PATCH"):
                raise ValueError("Неизвестный метод запроса")
            k, auth = _key(a, used), _text(a, "auth", 500)
            if auth == MASK:
                auth = before.get(k, {}).get("auth", "")
            params_used: set = set()
            out.append({"key": k, "name": _text(a, "name", 80, True), "enabled": bool(a.get("enabled")),
                        "method": method, "url": url, "auth": auth, "when": _text(a, "when", 400), "params": [
                            {"key": _param(p, params_used), "name": _text(p, "name", 60, True),
                             "hint": _text(p, "hint", 200), "required": bool(p.get("required"))}
                            for p in _list(a.get("params") or [], 15, "Параметры")]})
        return out
    raise ValueError(f"Неизвестное поле: {key}")


def check_links(m: dict):
    """Правила должны ссылаться на то, что есть в кампании."""
    cells, stages = {c["key"] for c in m["columns"] + m["fields"]}, {s["key"] for s in m["stages"]}
    if len(cells) < len(m["columns"]) + len(m["fields"]):
        raise ValueError("У столбца и поля разговора одинаковый ключ")
    for r in m["rules"]:
        if r["field"] not in cells or r["stage"] not in stages:
            raise ValueError("Правило ссылается на удалённый столбец или этап. Поправьте или удалите его")


def typed(col: dict, value):
    """Значение, вписанное человеком, в нужном виде. Бросает ValueError с понятным текстом."""
    text = str(value).strip()
    if col["type"] == "number":
        try:
            n = float(text.replace(" ", "").replace("\u00a0", "").replace(",", "."))
        except ValueError:
            raise ValueError("Здесь нужно число") from None
        if not abs(n) < 1e15:
            raise ValueError("Здесь нужно число")
        return int(n) if n == int(n) else n
    if col["type"] == "date":
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            raise ValueError("Здесь нужна дата") from None
    if col["type"] == "datetime":
        try:
            return datetime.fromisoformat(text).strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            raise ValueError("Здесь нужны дата и время") from None
    if col["type"] in ("choice", "bool"):
        if text not in (col["options"] if col["type"] == "choice" else ("Да", "Нет")):
            raise ValueError("Такого варианта нет")
        return text
    if len(text) > 300:
        raise ValueError("Слишком длинный текст")
    return text


def public(manager: dict) -> dict:
    """Копия настроек без ключей внешних систем."""
    return {**manager, "webhook_auth": MASK if manager.get("webhook_auth") else "", "actions": [{**a, "auth": MASK if a["auth"] else ""} for a in manager["actions"]]}


def at_local(day, time_text, tz) -> datetime:
    h, m = map(int, time_text.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=tz)
