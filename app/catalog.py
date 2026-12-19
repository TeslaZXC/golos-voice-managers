"""Справочники кампании: прайсы, каталоги, регламенты. Робот ищет в них прямо во время звонка."""
import csv
import io
import json
import math
import re
import time
import uuid
from collections import Counter
from functools import lru_cache

from . import store

TOOL = "search_catalog"
ROWS, BYTES, PER_CAMPAIGN = 5000, 2_000_000, 10


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251", "replace")


def _csv(text):
    lines = text.splitlines()
    sep = max(";,\t", key=lines[0].count)
    head, *rows = [r for r in csv.reader(io.StringIO(text), delimiter=sep) if any(x.strip() for x in r)]
    head = [h.strip() or f"Столбец {i}" for i, h in enumerate(head, 1)]
    return [{h: v.strip() for h, v in zip(head, r) if v.strip()} for r in rows]


def _json(text):
    data = json.loads(text)
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        data = lists[0] if len(lists) == 1 else [{"Название": k, "Значение": v} for k, v in data.items()]
    if not isinstance(data, list):
        raise ValueError("В JSON нужен список записей")
    flat = lambda v: v if isinstance(v, (str, int, float)) else json.dumps(v, ensure_ascii=False)
    return [{str(k): flat(v) for k, v in x.items() if v is not None} if isinstance(x, dict) else {"Текст": flat(x)} for x in data]


def _prose(text):
    """Текст и Markdown режем на абзацы, к каждому приписываем его заголовок."""
    out, title = [], ""
    for part in re.split(r"\n\s*\n|(?=^#{1,6} )", text, flags=re.M):
        part = part.strip()
        if m := re.match(r"#{1,6} +(.+)", part):
            title, part = m[1].strip(), part[m.end():].strip()
        for i in range(0, len(part), 700):
            out.append({**({"Раздел": title} if title else {}), "Текст": part[i:i + 700]})
    return out


def read(name: str, raw: bytes) -> list:
    if len(raw) > BYTES:
        raise ValueError("Файл больше 2 МБ. Оставьте в нём главное")
    text, kind = _text(raw).replace("\r\n", "\n").strip(), name.lower().rpartition(".")[2]
    if not text or re.search(r"[\x00-\x08]", text):
        raise ValueError("Файл пустой или это не текст. Подойдут CSV, JSON, MD и TXT")
    try:
        rows = {"csv": _csv, "json": _json}.get(kind, _prose)(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"Ошибка в JSON, строка {e.lineno}") from None
    rows = [r for r in rows if r]
    if not rows:
        raise ValueError("В файле не нашлось ни одной записи")
    if len(rows) > ROWS:
        raise ValueError(f"Не больше {ROWS} записей в одном справочнике")
    return rows


def add(mid: str, name: str, raw: bytes) -> dict:
    """Файл с тем же названием заменяет прежний: так обновляют прайс."""
    name = re.sub(r"[\r\n\t]", " ", name).strip()[:100] or "справочник"
    rows = read(name, raw)
    have = {c["name"] for c in listing(mid)}
    if name not in have and len(have) >= PER_CAMPAIGN:
        raise ValueError(f"Не больше {PER_CAMPAIGN} справочников в кампании")
    store._run("DELETE FROM catalogs WHERE manager_id=? AND name=?", (mid, name))
    store._run("INSERT INTO catalogs VALUES(?,?,?,?,?,?)",
               (uuid.uuid4().hex, mid, name, len(rows), json.dumps(rows, ensure_ascii=False), time.time()))
    return {"name": name, "count": len(rows)}


def listing(mid: str) -> list:
    out = []
    for r in store._run("SELECT id,name,count,created FROM catalogs WHERE manager_id=? ORDER BY name", (mid,)):
        out.append({**dict(r), "columns": list(dict.fromkeys(k for row, _ in _rows(r["id"])[:50] for k in row))[:20]})
    return out


def drop(mid: str, cid: str):
    if not store._run("DELETE FROM catalogs WHERE id=? AND manager_id=?", (cid, mid)):
        raise KeyError(cid)


def words(text) -> Counter:
    """Слова без окончаний: «пшеницы» и «пшеница» это одно слово."""
    return Counter(w if w.isdigit() else w[:max(4, len(w) - 2)][:7]
                   for w in re.findall(r"\w+", str(text).lower().replace("ё", "е")) if len(w) > 2 or w.isdigit())


@lru_cache(maxsize=40)     # строки справочника не меняются: новый файл получает новый номер
def _rows(cid: str) -> tuple:
    row = store._run("SELECT data FROM catalogs WHERE id=?", (cid,), one=True)
    return tuple((r, words(" ".join(map(str, r.values())))) for r in json.loads(row["data"])) if row else ()


def search(mid: str, query: str, limit=5) -> dict:
    want = words(query)
    every = [(r["name"], row, bag) for r in store._run("SELECT id,name FROM catalogs WHERE manager_id=?", (mid,))
             for row, bag in _rows(r["id"])]
    seen = {w: sum(w in bag for _, _, bag in every) for w in want}
    scored = [(sum(math.log(1 + len(every) / seen[w]) for w in want if w in bag), i) for i, (_, _, bag) in enumerate(every)]
    best = sorted((x for x in scored if x[0]), key=lambda x: (-x[0], x[1]))[:limit]
    return {"found": [{"catalog": every[i][0], **every[i][1]} for _, i in best]}


def tool(mid: str) -> dict | None:
    have = listing(mid)
    if not have:
        return None
    about = "; ".join(f"«{c['name']}» ({', '.join(c['columns'][:8])})" for c in have)
    return {"name": TOOL, "description": f"Поиск в справочниках компании: {about}. Вызывай всякий раз, когда спрашивают о цене, "
            "наличии, условиях или другом, что может там быть. Отвечай только тем, что нашлось.",
            "parameters": {"type": "OBJECT", "properties": {
                "query": {"type": "STRING", "description": "Что искать, несколькими словами"}}, "required": ["query"]}}
