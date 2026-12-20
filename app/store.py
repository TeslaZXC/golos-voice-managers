"""Хранилище SQLite: кампании, звонки, карточки, контакты, журнал внешних запросов."""
import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime

from . import config, profile, tempo

LIMITS = {"names_f": 400, "names_m": 400, "company": 120, "greeting": 600, "goal": 2000, "script": 8000,
          "knowledge": 20000, "objections": 8000, "style": 2000, "role": 120}
SCHEMA = """
CREATE TABLE IF NOT EXISTS managers(id TEXT PRIMARY KEY, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY, manager_id TEXT, config TEXT, started REAL,
  ended REAL, reason TEXT, transcript TEXT, metrics TEXT);
CREATE TABLE IF NOT EXISTS results(call_id TEXT PRIMARY KEY, status TEXT, data TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS contacts(id TEXT PRIMARY KEY, manager_id TEXT, phone TEXT, name TEXT, note TEXT,
  tz TEXT, consent TEXT, status TEXT DEFAULT 'queued', attempts INTEGER DEFAULT 0, next_at REAL,
  stage TEXT, action TEXT, refusal TEXT DEFAULT 'active', summary TEXT DEFAULT '', created REAL,
  UNIQUE(manager_id, phone));
CREATE TABLE IF NOT EXISTS stoplist(phone TEXT PRIMARY KEY, reason TEXT, call_id TEXT, added REAL);
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, contact_id TEXT, status TEXT, at REAL);
CREATE TABLE IF NOT EXISTS api_log(id TEXT PRIMARY KEY, call_id TEXT, name TEXT, request TEXT, status TEXT,
  response TEXT, ms INTEGER, key TEXT, at REAL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS spend(id INTEGER PRIMARY KEY, at REAL, kind TEXT, model TEXT, voice TEXT, chars INTEGER,
  rub REAL, exact INTEGER DEFAULT 0, saved REAL DEFAULT 0, call_id TEXT);
CREATE TABLE IF NOT EXISTS gem(id INTEGER PRIMARY KEY, at REAL, kind TEXT, model TEXT, tokens INTEGER, usd REAL, rub REAL, call_id TEXT, ok INTEGER);
CREATE INDEX IF NOT EXISTS gem_call ON gem(call_id);
CREATE TABLE IF NOT EXISTS catalogs(id TEXT PRIMARY KEY, manager_id TEXT, name TEXT, count INTEGER, data TEXT, created REAL);
CREATE INDEX IF NOT EXISTS spend_at ON spend(at);
CREATE INDEX IF NOT EXISTS spend_call ON spend(call_id);
CREATE INDEX IF NOT EXISTS calls_by_manager ON calls(manager_id, started);
"""
_ready: dict = {}      # путь к базе: соединение, которое не закрываем. Иначе каждый запрос был бы последним и заново собирал бы файл базы
_lock = threading.Lock()


# отпечатки прежних скриптов закупки зерна: у кого скрипт не тронут, получит новый, а свои правки остаются как есть
GRAIN = {"script": ("c565a6d02f26b79c", "2a77d22baed3cc4b"), "goal": ("7c50551c7cbaf8d7", "a18a2645c71e1faa"), "knowledge": ("5393923137e990e7", "d381faaebc1359e1"),
         "branches": ("c050151d90b98137", "809a1499ce16cfed"), "columns": ("2ec534ff769d633e", "73c6158ef9ca8356")}
# убранные голоса, которые говорили женским голосом: вместо них тоже станет женский
WOMEN = set("""Leda Aoede Kore Zephyr Achernar Autonoe Callirrhoe Despina Erinome Gacrux Laomedeia Pulcherrima Sulafat Vindemiatrix coral marin nova sage shimmer
bf75c2e80b0e441485eeec20330a75fa 7adab54c80d34cba8c11463ab1502c9a 6d23d3209d6849e0b24ddae6f734afe9 911cdc7841634850ba72d88f5ed8c576
34d923cdf67f41b1b53b52c0d12a8786 a087b73663fa45a1a425634e133f7903 eaa6d52cef3348c9b186df4d9f828449 cde09f575c314ecaa801614c94a738af""".split())


def newer_script(old: dict) -> dict:
    """Кампания с нетронутым скриптом зерна получает нынешний: он короче и не переспрашивает."""
    def same(key):
        return key in old and hashlib.sha256(json.dumps(old[key], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16] in GRAIN[key]
    return {**old, **{k: config.DEFAULT_MANAGER[k] for k in GRAIN if same(k)}} if same("script") else old


def living_voice(old: dict) -> dict:
    """Голосов Google, GPT и Fish Audio больше нет: кампания говорит голосом Яндекса того же пола."""
    service, _, voice = str(old.get("voice", "")).partition(":")
    return {**old, "voice": config.DEFAULT_VOICE["f" if voice.split(":")[-1] in WOMEN else "m"]} if service in config.RETIRED_VOICES else old


def renamed(old: dict) -> dict:
    """Кампания со старым единственным именем: оно уходит в список по полу, а в приветствии остаётся место для имени."""
    name, out = str(old.pop("robot_name", "") or "").strip(), {**old, "ear": old.get("ear") or "auto"}
    if not name:
        return out
    key = "names_f" if name[-1] in "ая" and name.lower() not in ("никита", "илья", "данила", "кузьма", "фома", "лука", "савва") else "names_m"
    have = [n.strip() for n in config.DEFAULT_MANAGER[key].split(",")]
    out[key] = ", ".join([name, *(n for n in have if n != name)])
    if old.get("greeting"):
        out["greeting"] = re.sub(rf"\b{re.escape(name)}\b", config.NAME, old["greeting"])
    return out


def connect(path):
    con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def db():
    path = config.DATA / "app.db"
    config.DATA.mkdir(parents=True, exist_ok=True)
    with _lock:
        if path not in _ready:
            con = connect(path)
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
            if "contact_id" not in [r["name"] for r in con.execute("PRAGMA table_info(calls)")]:
                con.execute("ALTER TABLE calls ADD COLUMN contact_id TEXT")
                con.commit()
            if con.execute("PRAGMA user_version").fetchone()[0] < 1:   # раньше робот ждал 700 мс, теперь хватает 300
                for r in con.execute("SELECT id, config FROM managers").fetchall():
                    old = json.loads(r["config"])
                    if old.get("pause_ms") == 700:
                        con.execute("UPDATE managers SET config=? WHERE id=?", (json.dumps({**old, "pause_ms": 300}, ensure_ascii=False), r["id"]))
                con.execute("PRAGMA user_version=1")
                con.commit()
            if con.execute("PRAGMA user_version").fetchone()[0] < 2:   # имя робота теперь выбирается под голос, а речь слушает лучшее из подключённых распознаваний
                for r in con.execute("SELECT id, config FROM managers").fetchall():
                    con.execute("UPDATE managers SET config=? WHERE id=?", (json.dumps(renamed(json.loads(r["config"])), ensure_ascii=False), r["id"]))
                con.execute("PRAGMA user_version=2")
                con.commit()
            if con.execute("PRAGMA user_version").fetchone()[0] < 3:   # у цены появились обычные пределы: странное число робот переспросит
                price = next(c for c in config.DEFAULT_MANAGER["columns"] if c["key"] == "price")
                for r in con.execute("SELECT id, config FROM managers").fetchall():
                    old = json.loads(r["config"])
                    for c in old.get("columns", []):
                        if (c["key"], c["name"], c["type"]) == (price["key"], price["name"], "number") and "low" not in c:
                            c.update(low=price["low"], high=price["high"])
                    con.execute("UPDATE managers SET config=? WHERE id=?", (json.dumps(old, ensure_ascii=False), r["id"]))
                con.execute("PRAGMA user_version=3")
                con.commit()
            if con.execute("PRAGMA user_version").fetchone()[0] < 4:   # «С кем говорили» стало именем человека: другие слова туда не попадают
                for r in con.execute("SELECT id, config FROM managers").fetchall():
                    old = json.loads(r["config"])
                    for c in old.get("fields", []):
                        if (c["key"], c["name"], c["type"]) == ("person", "С кем говорили", "text"):
                            c["type"] = "person"
                    con.execute("UPDATE managers SET config=? WHERE id=?", (json.dumps(old, ensure_ascii=False), r["id"]))
                con.execute("PRAGMA user_version=4")
                con.commit()
            if con.execute("PRAGMA user_version").fetchone()[0] < 6:   # скрипт зерна стал короче, а голоса Google, GPT и Fish Audio убраны
                for r in con.execute("SELECT id, config FROM managers").fetchall():
                    con.execute("UPDATE managers SET config=? WHERE id=?", (json.dumps(living_voice(newer_script(json.loads(r["config"]))), ensure_ascii=False), r["id"]))
                con.execute("DELETE FROM settings WHERE key IN ('model:fish', 'voices:fish', 'own:fish')")
                con.execute("PRAGMA user_version=6")
                con.commit()
            _ready[path] = con
    return connect(path)


def _run(sql, args=(), one=False):
    con = db()
    try:
        with con:
            cur = con.execute(sql, args)
            rows = cur.fetchall()
            if sql.lstrip()[:6].upper() in ("UPDATE", "DELETE", "INSERT"):
                return cur.rowcount
        return (rows[0] if rows else None) if one else rows
    finally:
        con.close()


# ---------- настройки программы ----------
def setting(key, default=None):
    row = _run("SELECT value FROM settings WHERE key=?", (key,), one=True)
    return json.loads(row["value"]) if row else default


def set_setting(key, value):
    if value is None:
        _run("DELETE FROM settings WHERE key=?", (key,))
    else:
        _run("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value, ensure_ascii=False)))


def settings_like(prefix) -> list:
    return [r["key"][len(prefix):] for r in _run("SELECT key FROM settings WHERE substr(key,1,?)=?", (len(prefix), prefix))]


# ---------- кампании ----------
def get_manager(mid="default") -> dict:
    row = _run("SELECT config FROM managers WHERE id=?", (mid,), one=True)
    if not row and mid != "default":
        raise KeyError(mid)
    kept = json.loads(row["config"]) if row else {}
    return {k: kept.get(k, v) for k, v in config.DEFAULT_MANAGER.items()}      # настройки, которых больше нет, остаются только в базе


def list_managers() -> list:
    ids = ["default"] + [r["id"] for r in _run("SELECT id FROM managers WHERE id<>'default' ORDER BY rowid")]
    return [{"id": i, **{k: m[k] for k in ("title", "company")}, "on": bool((setting("dialer:" + i) or {}).get("on"))} for i in ids for m in [get_manager(i)]]


def check(patch: dict, old: dict) -> dict:
    """Проверяет присланные поля. Бросает ValueError с понятным текстом."""
    out = {}
    for key, value in patch.items():
        if key in profile.DEFAULT:
            value = profile.check(key, value, old[key])
        elif key not in config.DEFAULT_MANAGER:
            raise ValueError(f"Неизвестное поле: {key}")
        elif key in LIMITS:
            if not isinstance(value, str) or len(value) > LIMITS[key]:
                raise ValueError(f"Поле «{key}» слишком длинное или не текст")
            if key in ("company", "greeting") and not value.strip():
                raise ValueError("Компания и первая фраза не могут быть пустыми")
            if key in ("names_f", "names_m"):
                once = {}
                for n in filter(None, (" ".join(x.split()) for x in re.split(r"[,;\n]", value))):
                    once.setdefault(n.lower(), n)
                value = ", ".join(once.values())
                if not value or any(len(n) > 40 or not re.fullmatch(r"[^\W\d_][\w .-]*", n) for n in value.split(", ")):
                    raise ValueError("Имена " + ("женского" if key == "names_f" else "мужского") + " голоса: хотя бы одно, через запятую, без лишних знаков")
        elif key == "voice" and value not in config.VOICE_BY_ID:
            raise ValueError("Такого голоса нет в списке")
        elif key == "model" and value not in config.MODELS:
            raise ValueError("Такой модели нет в списке")
        elif key == "ear" and value not in ("", "auto") and value not in config.STT_MODELS:
            raise ValueError("Такого распознавания нет в списке")
        elif key == "mind" and value not in config.MIND_MODES:
            raise ValueError("Такого собеседника нет в списке")
        elif key == "room" and value not in ("", "room", "office"):
            raise ValueError("Такого фона нет в списке")
        elif key == "tempo" and value not in tempo.MODES:
            raise ValueError("Такого темпа нет в списке")
        elif key == "nods" and not isinstance(value, bool):
            raise ValueError("Ожидалось да или нет")
        elif key in ("pause_ms", "silence_hangup_s"):
            low, high = (100, 1500) if key == "pause_ms" else (7, 60)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"Значение должно быть от {low} до {high}")
        out[key] = value
    return out


def save_manager(patch: dict, mid="default") -> dict:
    old = get_manager(mid)
    merged = {**old, **check(patch, old)}
    names = "|".join(re.escape(n) for g in "fm" for n in config.names(merged, g))      # имя, вписанное в приветствие словом, не подошло бы другому голосу
    merged["greeting"] = re.sub(rf"((?i:\b(?:зовут|это|я)\s+))(?:{names})\b", lambda x: x[1] + config.NAME, merged["greeting"])
    profile.check_links(merged)
    _run("INSERT INTO managers VALUES(?,?) ON CONFLICT(id) DO UPDATE SET config=excluded.config",
         (mid, json.dumps(merged, ensure_ascii=False)))
    return merged


def new_manager(m: dict) -> str:
    new = uuid.uuid4().hex[:12]
    _run("INSERT INTO managers VALUES(?,?)", (new, json.dumps(m, ensure_ascii=False)))
    return new


def copy_manager(mid, title) -> str:
    new = new_manager({**get_manager(mid), "title": profile.check("title", title, "")})
    set_setting("scenes:" + new, setting("scenes:" + mid))
    for r in _run("SELECT * FROM catalogs WHERE manager_id=?", (mid,)):
        _run("INSERT INTO catalogs VALUES(?,?,?,?,?,?)", (uuid.uuid4().hex, new, r["name"], r["count"], r["data"], time.time()))
    return new


FILE = "golos-campaign"      # по этой пометке узнаём свой файл


def pack_manager(mid) -> dict:
    """Кампания целиком для файла: настройки и справочники. Ключей внешних систем, контактов и разговоров в нём нет."""
    m = get_manager(mid)
    return {"file": FILE, "version": 1, "manager": {**m, "webhook_auth": "", "actions": [{**a, "auth": ""} for a in m["actions"]]},
            "catalogs": [{"name": r["name"], "rows": json.loads(r["data"])} for r in _run("SELECT name, data FROM catalogs WHERE manager_id=? ORDER BY name", (mid,))]}


def unpack_manager(data: dict) -> dict:
    """Новая кампания из файла. Внешние адреса приходят выключенными: чужой файл не должен сам начать отправлять разговоры."""
    if data.get("file") != FILE or not isinstance(data.get("manager"), dict):
        raise ValueError("Это не файл кампании")
    patch, notes = {k: v for k, v in living_voice(data["manager"]).items() if k in config.DEFAULT_MANAGER}, []
    for key, what in (("voice", "Такого голоса здесь нет, стоит обычный"), ("model", "Такой модели Gemini здесь нет, стоит обычная"), ("ear", "Такого распознавания здесь нет, оно выберется само")):
        try:
            check({k: v for k, v in patch.items() if k == key}, config.DEFAULT_MANAGER)
        except (ValueError, TypeError):
            patch.pop(key)
            notes.append(what)
    m = {**config.DEFAULT_MANAGER, **check(patch, config.DEFAULT_MANAGER)}
    real = [a for a in m["actions"] if a["enabled"] and not a["url"].startswith("demo://")]
    for a in real:
        a["enabled"] = False
    if real:
        notes.append("Внешние системы выключены: проверьте адреса, впишите ключи и включите")
    if m["webhook_url"] and not m["webhook_url"].startswith("demo://"):
        notes.append(f"Итоги разговоров отправлялись на {m['webhook_url']}. Если адрес ваш, впишите его снова")
        m["webhook_url"] = ""
    profile.check_links(m)
    books = data.get("catalogs") or []
    if not isinstance(books, list) or len(books) > 10:
        raise ValueError("Не больше 10 справочников в кампании")
    ready = {}
    for b in books:
        rows = b.get("rows") if isinstance(b, dict) else None
        if not isinstance(rows, list) or not 0 < len(rows) <= 5000 or not all(isinstance(r, dict) and all(isinstance(v, (str, int, float)) for v in r.values()) for r in rows):
            raise ValueError("Справочник в файле испорчен")
        ready[re.sub(r"[\r\n\t]", " ", str(b.get("name") or "")).strip()[:100] or "справочник"] = rows
    new = new_manager(m)
    for name, rows in ready.items():
        _run("INSERT INTO catalogs VALUES(?,?,?,?,?,?)", (uuid.uuid4().hex, new, name, len(rows), json.dumps(rows, ensure_ascii=False), time.time()))
    return {"id": new, "notes": notes}


def delete_manager(mid):
    if mid == "default":
        raise ValueError("Первую кампанию удалить нельзя")
    _run("DELETE FROM managers WHERE id=?", (mid,))
    _run("DELETE FROM contacts WHERE manager_id=?", (mid,))
    _run("DELETE FROM catalogs WHERE manager_id=?", (mid,))
    set_setting("dialer:" + mid, None)
    set_setting("sim:" + mid, None)
    set_setting("scenes:" + mid, None)


# ---------- звонки ----------
def start_call(manager: dict, mid="default", contact_id=None, cid=None) -> str:
    cid = cid or uuid.uuid4().hex
    _run("INSERT INTO calls(id,manager_id,config,started,transcript,metrics,contact_id) VALUES(?,?,?,?,'[]','{}',?)",
         (cid, mid, json.dumps(profile.public(manager), ensure_ascii=False), time.time(), contact_id))
    if contact_id:
        _run("UPDATE contacts SET status='answered', attempts=attempts+1, next_at=NULL WHERE id=?", (contact_id,))
    return cid


def checkpoint(cid, transcript):
    """Текст сохраняем по ходу разговора: перезапуск сервера не должен его потерять."""
    _run("UPDATE calls SET transcript=? WHERE id=?", (json.dumps(transcript, ensure_ascii=False), cid))


def recover():
    """После перезапуска: оборванные звонки закрываем, а тех, кому не дозвонились, возвращаем в очередь."""
    for r in _run("SELECT id, transcript FROM calls WHERE ended IS NULL"):
        finish_call(r["id"], "Прервано перезапуском сервера", json.loads(r["transcript"] or "[]"), {})
    _run("UPDATE contacts SET status='queued', next_at=? WHERE status IN ('dialing','ringing')", (time.time(),))


def history(contact_id, limit=3, sim=False) -> list:
    """Прошлые разговоры с человеком, свежие сверху. Об имитациях робот не знает, страница показывает и их."""
    out = []
    for r in _run("SELECT id, started, ended, reason FROM calls WHERE contact_id=? AND ended IS NOT NULL"
                  " AND (? OR json_extract(metrics,'$.sim') IS NULL) ORDER BY started DESC LIMIT ?", (contact_id, sim, limit)):
        res = get_result(r["id"]) or {}
        out.append({**dict(r), "stage": res.get("stage_name", ""), "summary": res.get("summary", "")})
    return out


def requeue(contact_id, minutes=0):
    """Не позвонили по нашей вине: попытку не считаем."""
    _run("UPDATE contacts SET status='queued', next_at=? WHERE id=?", (time.time() + minutes * 60, contact_id))


def finish_call(cid, reason, transcript, metrics):
    _run("UPDATE calls SET ended=?, reason=?, transcript=?, metrics=? WHERE id=?",
         (time.time(), reason, json.dumps(transcript, ensure_ascii=False), json.dumps(metrics), cid))
    save_result(cid, "processing", {})


def _call(row) -> dict:
    d = dict(row)
    for k in ("config", "transcript", "metrics"):
        d[k] = json.loads(d[k] or "null")
    d["has_audio"] = (config.DATA / "audio" / f"{d['id']}.wav").exists()
    return d


def list_calls(mid="default", limit=200) -> list:
    return [_call(r) for r in _run("SELECT * FROM calls WHERE manager_id=? ORDER BY started DESC LIMIT ?", (mid, limit))]


def get_call(cid):
    row = _run("SELECT * FROM calls WHERE id=?", (cid,), one=True)
    if not row:
        return None
    d = _call(row)
    d["result"] = get_result(cid)
    d["api_log"] = [{**dict(r), "request": json.loads(r["request"]), "response": json.loads(r["response"])}
                    for r in _run("SELECT * FROM api_log WHERE call_id=? ORDER BY at", (cid,))]
    return d


def delete_call(cid):
    """Удаляет разговор целиком: запись, текст и карточку."""
    for table, key in (("calls", "id"), ("results", "call_id"), ("api_log", "call_id")):
        _run(f"DELETE FROM {table} WHERE {key}=?", (cid,))
    (config.DATA / "audio" / f"{cid}.wav").unlink(missing_ok=True)


# ---------- карточки ----------
def save_result(cid, status, data):
    _run("INSERT INTO results VALUES(?,?,?,?) ON CONFLICT(call_id) DO UPDATE SET status=excluded.status,"
         " data=excluded.data, updated=excluded.updated",
         (cid, status, json.dumps(data, ensure_ascii=False), time.time()))


def get_result(cid):
    row = _run("SELECT * FROM results WHERE call_id=?", (cid,), one=True)
    return {"status": row["status"], **json.loads(row["data"])} if row else None


def unfinished() -> list:
    return [r["call_id"] for r in _run("SELECT r.call_id FROM results r JOIN calls c ON c.id=r.call_id"
                                       " WHERE r.status='processing' AND c.ended IS NOT NULL")]


def list_results(mid="default") -> list:
    out = []
    for c in list_calls(mid, 1000):
        r = get_result(c["id"])
        if not r:
            continue
        contact = get_contact(c["contact_id"]) if c["contact_id"] else None
        out.append({"call_id": c["id"], "started": c["started"], "columns": c["config"].get("columns", []), "has_audio": c["has_audio"],
                    "sim": bool((c["metrics"] or {}).get("sim")),
                    "contact": contact and {k: contact[k] for k in ("id", "name", "phone")}, **r})
    return out


def edit_result(cid, patch) -> dict:
    """Ручная правка: одно поле одной позиции либо этап. Остальное не меняется."""
    call, r = get_call(cid), get_result(cid)
    if not call or not r or r["status"] != "done":
        raise KeyError(cid)
    m = call["config"]
    if "item_id" in patch:
        item = next((x for x in r["items"] if x["item_id"] == patch["item_id"]), None)
        col = next((c for c in m["columns"] if c["key"] == patch.get("key")), None)
        if not item or not col:
            raise KeyError("item")
        value = patch.get("value")
        item["values"][col["key"]] = None if value in ("", None) else {
            "value": profile.typed(col, value), "line": None, "quote": "", "source": "manual"}
    elif "field" in patch:
        col = next((c for c in m.get("fields", []) if c["key"] == patch["field"]), None)
        if not col:
            raise KeyError("field")
        value = patch.get("value")
        r.setdefault("fields", {})[col["key"]] = None if value in ("", None) else {
            "value": profile.typed(col, value), "line": None, "quote": "", "source": "manual"}
    elif "stage" in patch:
        s = next((s for s in m["stages"] if s["key"] == patch["stage"]), None)
        if not s:
            raise ValueError("Такого этапа нет")
        r.update(stage=s["key"], stage_name=s["name"], refusal=s["refusal"], action=s["action"],
                 stage_quote="", stage_manual=True)
        if s["action"] not in ("callback_evening", "schedule_date"):
            r["callback_at"] = None
        elif not r.get("callback_at"):
            now = datetime.now(profile.tz_of(m["timezone"]))
            evening = profile.at_local(now.date(), m["evening_time"], now.tzinfo).timestamp()
            r["callback_at"] = evening if evening > now.timestamp() else evening + 86400
    elif "callback" in patch:
        try:
            when = datetime.fromisoformat(str(patch["callback"]))
        except ValueError:
            raise ValueError("Неверная дата") from None
        r["callback_at"] = when.replace(tzinfo=when.tzinfo or profile.tz_of(m["timezone"])).timestamp()
        if r["action"] not in ("callback_evening", "schedule_date"):
            r["action"] = "schedule_date"
    elif patch.get("checked") is True:
        r.update(issues=[], action="complete" if r["action"] == "manager_review" else r["action"])
    else:
        raise ValueError("Нечего менять")
    status = r.pop("status")
    save_result(cid, status, r)
    if "item_id" not in patch and "field" not in patch:
        apply_to_contact(call, r, {**config.DEFAULT_MANAGER, **m})
    return get_result(cid)


# ---------- контакты и очередь ----------
def normalize_phone(text) -> str | None:
    text = str(text or "").strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if text.startswith("+") or text.startswith("00"):
        digits = digits[2:] if text.startswith("00") else digits
        ok = 8 <= len(digits) <= 15 and digits[0] != "0" and (digits[0] != "7" or len(digits) == 11)
        return "+" + digits if ok else None
    if len(digits) == 11 and digits[0] in "78":
        return "+7" + digits[1:]
    if len(digits) == 10 and digits[0] in "3489":
        return "+7" + digits
    return None


def add_contacts(mid, rows) -> dict:
    added, doubles, bad = 0, 0, []
    for n, row in rows:
        phone = normalize_phone(row.get("phone"))
        if not phone:
            bad.append({"line": n, "why": "не похоже на номер"})
            continue
        try:
            tz = (row.get("tz") or "").strip()[:60]
            if tz:
                profile.tz_of(tz)
        except ValueError as e:
            bad.append({"line": n, "why": str(e)})
            continue
        stop = _run("SELECT 1 FROM stoplist WHERE phone=?", (phone,), one=True)
        new = _run("INSERT OR IGNORE INTO contacts(id,manager_id,phone,name,note,tz,consent,next_at,refusal,created)"
                   " VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (uuid.uuid4().hex, mid, phone, (row.get("name") or "").strip()[:200], (row.get("note") or "").strip()[:500],
                    tz, (row.get("consent") or "").strip()[:200], None if stop else time.time(),
                    "refused_do_not_call" if stop else "active", time.time()))
        added += new
        doubles += 1 - new
    return {"added": added, "doubles": doubles, "bad": bad}


def get_contact(contact_id):
    row = _run("SELECT * FROM contacts WHERE id=?", (contact_id,), one=True)
    return dict(row) if row else None


def stopped(phone) -> bool:
    return bool(_run("SELECT 1 FROM stoplist WHERE phone=?", (phone,), one=True))


def forbidden(c, m, browser=False) -> str:
    """Запреты, которые нельзя обойти даже ручным звонком. В браузере звонка на номер нет, там учебный контакт можно сыграть самому."""
    if c["refusal"] != "active":
        return "Отказ: не звоним"
    if _run("SELECT 1 FROM stoplist WHERE phone=?", (c["phone"],), one=True):
        return "Номер в стоп-листе"
    if c["id"].startswith("sim-"):
        return "" if browser else "Учебный номер: настоящего звонка не будет"
    if m["need_consent"] and not c["consent"]:
        return "Нет согласия на звонок"
    return ""


def blocked(c, m, now) -> str:
    """Почему контакту сейчас нельзя звонить. Пустая строка — можно."""
    if why := forbidden(c, m):
        return why
    if c["next_at"] is None:
        return "Звонок не запланирован"
    local = datetime.fromtimestamp(now, profile.tz_of(c["tz"] or m["timezone"]))
    # на перезвон в оговорённое время рабочее окно не распространяется: человек сам его назвал
    agreed = c["action"] in ("callback_evening", "schedule_date")
    if c["next_at"] > now:
        return "Ждёт своего времени"
    if not agreed and not m["work_from"] <= local.strftime("%H:%M") < m["work_to"]:
        return f"У абонента {local:%H:%M}, вне рабочих часов"
    return ""


def list_contacts(mid, now=None) -> list:
    m, now = get_manager(mid), now or time.time()
    rows = [dict(r) for r in _run("SELECT * FROM contacts WHERE manager_id=? ORDER BY next_at IS NULL, next_at, created", (mid,))]
    for c in rows:
        c["blocked"] = blocked(c, m, now)
    return rows


def next_contact(mid, now=None, skip=()):
    return next((c for c in list_contacts(mid, now) if not c["blocked"] and c["id"] not in skip), None)


def delete_contact(contact_id):
    _run("DELETE FROM contacts WHERE id=?", (contact_id,))


def call_event(event_id, contact_id, status, now=None) -> dict:
    """Событие телефонии. Повтор с тем же event_id ничего не меняет."""
    if status not in ("queued", "dialing", "ringing", "answered", "busy", "no_answer", "rejected", "failed"):
        raise ValueError("Неизвестный статус")
    c, now = get_contact(contact_id), now or time.time()
    if not c:
        raise KeyError(contact_id)
    if not _run("INSERT OR IGNORE INTO events VALUES(?,?,?,?)", (str(event_id)[:100], contact_id, status, now)):
        return {"repeated": True, "contact": c}
    if status in ("busy", "no_answer", "rejected", "failed"):
        m = get_manager(c["manager_id"])
        attempts = c["attempts"] + 1
        again = now + m["retry_minutes"] * 60 if attempts < m["max_attempts"] else None
        _run("UPDATE contacts SET status=?, attempts=?, next_at=?, action=? WHERE id=?",
             (status, attempts, again, "retry" if again else "manager_review", contact_id))
    else:
        _run("UPDATE contacts SET status=? WHERE id=?", (status, contact_id))
    return {"repeated": False, "contact": get_contact(contact_id)}


def apply_to_contact(call, r, m):
    """Переносит итог разговора в очередь: когда звонить снова и можно ли вообще."""
    c = get_contact(call["contact_id"]) if call.get("contact_id") else None
    if not c:
        return
    next_at = r.get("callback_at")
    attempts = c["attempts"] if r["action"] == "retry" else 0
    if r["action"] == "retry" and attempts < m["max_attempts"]:
        next_at = time.time() + m["retry_minutes"] * 60
    if r["refusal"] != "active":
        next_at = None
    _run("UPDATE contacts SET stage=?, action=?, refusal=?, next_at=?, attempts=?, summary=? WHERE id=?",
         (r["stage_name"], r["action"], r["refusal"], next_at, attempts, r.get("summary", ""), c["id"]))
    if (call.get("metrics") or {}).get("sim"):      # имитация не должна закрывать настоящий номер
        return
    if r["refusal"] == "refused_do_not_call":
        _run("INSERT OR IGNORE INTO stoplist VALUES(?,?,?,?)", (c["phone"], "Попросил не звонить", call["id"], time.time()))
    else:
        _run("DELETE FROM stoplist WHERE phone=? AND call_id=?", (c["phone"], call["id"]))   # менеджер исправил этап


# ---------- внешние запросы ----------
def log_api(call_id, name, request, status, response, ms, key) -> str:
    rid = "t" + uuid.uuid4().hex[:10]
    _run("INSERT INTO api_log VALUES(?,?,?,?,?,?,?,?,?)",
         (rid, call_id, name, json.dumps(request, ensure_ascii=False), str(status),
          json.dumps(response, ensure_ascii=False)[:20000], ms, key, time.time()))
    return rid
