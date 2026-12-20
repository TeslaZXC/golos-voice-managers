"""Деньги на платную озвучку и распознавание речи: учёт каждого запроса и лимиты.

Порядок один для всех платных запросов: reserve (проверили лимиты, записали оценку) -> запрос ->
settle (записали точную цену из ответа) или cancel (сервис отказал, денег не взял).
Если запрос оборвался на середине, в учёте остаётся оценка: лучше посчитать лишнее, чем недосчитать.
"""
import json
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import config, gem, services, store
from .links import Limit

ZONE = ZoneInfo("Europe/Moscow")
LIMITS = {"day": 50, "call": 10, "keep": 20}   # рублей: в день, на один разговор, неснижаемый остаток на балансе
TITLES = {"day": "дневной лимит", "call": "лимит на один разговор", "keep": "неснижаемый остаток на балансе"}
HEADROOM = 1.5      # начинаем платный ответ, только если денег хватит и на его конец
CHARS_PER_MIN = 450   # столько знаков робот произносит за минуту разговора, когда говорят оба
STRETCH = 1.5      # начатый разговор не рвём на полуслове: дойдя до лимита, робот прощается, и на это есть запас
GOING: set = set()      # номера разговоров, которые идут сейчас
_lock = threading.Lock()


price = services.price


def _get(key, default=None):
    row = store._run("SELECT value FROM settings WHERE key=?", (key,), one=True)
    return json.loads(row["value"]) if row else default


def _set(key, value):
    store._run("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))


def limits() -> dict:
    return {**LIMITS, **_get("limits", {})}


def set_limits(patch: dict) -> dict:
    new = limits()
    for key, value in patch.items():
        if key not in LIMITS:
            raise ValueError("Такого лимита нет")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 10000:
            raise ValueError("Лимит должен быть от 0 до 10 000 ₽")
        new[key] = round(value, 2)
    _set("limits", new)
    return new


def balance():
    """Последний известный баланс: {"rub": 499.5, "at": время} или None."""
    return _get("balance")


def set_balance(rub: float):
    _set("balance", {"rub": round(rub, 4), "at": time.time()})


def wait(model: str) -> float | None:
    """Сколько секунд до первого звука ждали эту модель в последний раз."""
    return _get("wait:" + model)


def set_wait(model: str, sec: float):
    _set("wait:" + model, round(sec, 1))


def day_start(now=None) -> float:
    return datetime.fromtimestamp(now or time.time(), ZONE).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _sum(where, *args) -> float:
    return store._run(f"SELECT COALESCE(SUM(rub),0) s FROM spend WHERE {where}", args, one=True)["s"]


def of_call(call_id: str) -> float:
    return round(_sum("call_id=?", call_id), 4) if call_id else 0.0


def today(now=None) -> float:
    """Сколько ушло сегодня на голоса и распознавание. Ответы робота лимит не трогают: замолчать посреди разговора хуже, чем потратить копейки."""
    return _sum("at>=? AND kind<>'think'", day_start(now))


def short(need, service) -> str:
    """Хватит ли денег на балансе. Остаток знаем только у AITUNNEL."""
    top, money = limits(), balance() if service == "tunnel" else None
    if money and money["rub"] - need < top["keep"]:
        return f"На балансе AITUNNEL {money['rub']:.2f} ₽, а {top['keep']:g} ₽ мы не трогаем.".replace(".", ",", 1)
    return ""


def voiced(call_id) -> float:
    return _sum("call_id=? AND kind<>'think'", call_id) if call_id else 0.0


def over(call_id) -> bool:
    """Разговор дошёл до своего лимита: пора прощаться."""
    return voiced(call_id) > limits()["call"]


def blocked(call_id="", need=HEADROOM, service="") -> str:
    """Почему сейчас нельзя потратить ещё need рублей. Пустая строка — можно. Идущий разговор дневной лимит не обрывает."""
    top, going = limits(), call_id in GOING
    if not need:
        return ""
    if not going and today() + need > top["day"]:
        return f"Сработал {TITLES['day']}: {top['day']:g} ₽."
    if voiced(call_id) + need > top["call"] * (STRETCH if going else 1):
        return f"Сработал {TITLES['call']}: {top['call']:g} ₽."
    return short(need, service)


def refuses(voice, call_id="") -> str:
    """Можно ли начинать этим голосом следующий ответ."""
    return blocked(call_id, HEADROOM if price(voice["model"], 1) else 0, voice["provider"])


def _add(kind, voice, chars, rub, saved, call_id) -> int:
    con = store.db()
    try:
        with con:
            return con.execute("INSERT INTO spend(at,kind,model,voice,chars,rub,saved,call_id) VALUES(?,?,?,?,?,?,?,?)",
                               (time.time(), kind, voice["model"], voice["id"], chars, rub, saved, call_id)).lastrowid
    finally:
        con.close()


def reserve(kind, voice, text, call_id="", cost=None) -> int:
    """Единственная дверь к платному запросу: без номера отсюда запрос не уходит."""
    cost = price(voice["model"], len(text)) if cost is None else cost
    ours = voice.get("provider", "tunnel") == "tunnel"
    with _lock:      # два разговора сразу не должны вдвоём проскочить под один лимит
        if why := blocked(call_id, cost, "tunnel" if ours else voice["provider"]):
            raise Limit(why)
        rid = _add(kind, voice, len(text), cost, 0, call_id)
        if ours and (money := balance()):
            _set("balance", {**money, "rub": round(money["rub"] - cost, 4)})
    return rid


def settle(rid, rub=None, left=None):
    """Точная цена и остаток из ответа сервиса. Без них остаётся цена по каталогу."""
    if rub is not None:
        store._run("UPDATE spend SET rub=?, exact=1 WHERE id=?", (rub, rid))
    if left is not None:
        set_balance(left)


def cancel(rid):
    with _lock:
        row = store._run("SELECT rub, model, kind FROM spend WHERE id=?", (rid,), one=True)
        store._run("DELETE FROM spend WHERE id=?", (rid,))
        if row and row["kind"] != "think" and services.owner(row["model"]) == "tunnel" and (money := balance()):
            _set("balance", {**money, "rub": round(money["rub"] + row["rub"], 4)})


def think(model, rub, call_id="") -> int:
    """Ответ текстовой модели: сначала оценка, точное число токенов придёт с концом ответа."""
    return _add("think", {"model": model, "id": ""}, 0, rub, 0, call_id)


def fix(rid, rub):
    store._run("UPDATE spend SET rub=? WHERE id=?", (rub, rid))


def reused(kind, voice, text, call_id=""):
    """Фраза взята из записанных раньше: 0 ₽, но видно, сколько сберегли."""
    _add(kind, voice, len(text), 0, price(voice["model"], len(text)), call_id)


def summary(now=None, days=14) -> dict:
    """Всё для страницы «Расходы»: каждая подключённая нейросеть отдельно, Gemini вместе со всеми."""
    now, google = now or time.time(), gem.summary(now, days)
    date = datetime.fromtimestamp(now, ZONE).date()
    span = [date - timedelta(days=i) for i in reversed(range(days))]

    def net(nid, name, ready):
        return {"id": nid, "name": name, "ready": ready, "today": 0.0, "month": 0.0, "total": 0.0, "saved": 0.0, "kinds": defaultdict(float), "days": defaultdict(float), "models": {}}
    nets = {s: net(s, name, s in config.KEY_NAMES and bool(config.key_for(s))) for s, name in {**services.NAMES, **services.OLD}.items()}
    for models, what in ((services.MODELS, "voice"), (config.STT_MODELS, "hear"), ({k: config.MINDS[k] for k in (config.MIND_MODES["auto"][0], config.MIND_MODES["thrifty"][0])}, "think")):      # у подключённой сети видны и модели, которыми ещё не пользовались
        for k, v in models.items():
            n = nets[services.owner(k)]
            if n["ready"] and (what != "voice" or not services.SERVICES.get(n["id"], {}).get("models") or k == services.model(n["id"])):
                n["models"][k] = {"id": k, "name": v["name"], "what": what, "requests": 0, "chars": 0, "rub": 0.0}
    rows = [dict(r) for r in store._run("SELECT * FROM spend ORDER BY at")]
    for r in rows:
        day, n = datetime.fromtimestamp(r["at"], ZONE).date(), nets[services.owner(r["model"])]
        n["today"] += r["rub"] * (day == date)
        n["month"] += r["rub"] * ((day.year, day.month) == (date.year, date.month))
        n["total"] += r["rub"]
        n["saved"] += r["saved"]
        n["days"][day] += r["rub"]
        n["kinds"][r["kind"]] += r["rub"]
        m = n["models"].setdefault(r["model"], {"id": r["model"], "name": services.title(r["model"]),
                                                "what": r["kind"] if r["kind"] in ("hear", "think") else "voice", "requests": 0, "chars": 0, "rub": 0.0})
        m["requests"] += not r["saved"]
        m["chars"] += 0 if r["saved"] else r["chars"]
        m["rub"] += r["rub"]
    for n in nets.values():
        n["days"] = [n["days"][d] for d in span]
        n["models"] = [{**m, "wait": wait(m["id"]), "price": round(services.per_min(m["id"], CHARS_PER_MIN), 2) if m["id"] in services.MODELS else None,
                        "per": hear_price(m["id"])} for m in sorted(n["models"].values(), key=lambda m: -m["rub"])]
    nets["tunnel"].update(balance=balance(), blocked=blocked())
    first = {"id": "gemini", "name": "Google Gemini", "ready": bool(config.key_for("gemini")), **{k: google[k] for k in ("today", "month", "total", "kinds", "days")}, "saved": 0.0, "models": []}
    return {
        "limits": limits(), "limited": today(now), "stopped": blocked(service=""), "google": google, "span": [d.isoformat() for d in span],
        "nets": [first, *(n for n in nets.values() if n["ready"] or n["total"] or n["saved"])],
        "waiting": [name for s, name in services.NAMES.items() if not nets[s]["ready"] and not nets[s]["total"]],
        "estimated": sum(r["rub"] for r in rows if not r["exact"] and services.owner(r["model"]) == "tunnel"),
        "recent": [{**{k: r[k] for k in ("at", "kind", "chars", "rub", "saved", "exact")}, "net": nets[services.owner(r["model"])]["name"],
                    "voice": config.voice_name(r["voice"]) if r["voice"] else "",
                    "model": services.title(r["model"])} for r in reversed(rows[-30:])]}


def hear_price(model: str) -> str:
    """Цена распознавания для страницы: у Яндекса за фразу, у остальных за минуту речи."""
    m = config.STT_MODELS.get(model)
    if model in config.STREAM:
        size, rub = config.STT_MODELS["yandex-stt"]["unit"]
        return f"{rub:.2f} ₽ за {size} секунд разговора".replace(".", ",")
    if not m:
        return ""
    n, what = (m["unit"][1], "фразу") if "unit" in m else (m["price"], "минуту речи")
    return f"{n:.2f} ₽ за {what}".replace(".", ",")
