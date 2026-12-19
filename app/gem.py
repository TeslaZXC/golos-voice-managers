"""Учёт Gemini: сколько токенов ушло, сколько это стоит по тарифу Google и далеко ли до лимитов.

Остаток лимитов Google по ключу не отдаёт, поэтому считаем сами по отчётам, которые приходят с каждым ответом.
"""
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import config, store

log = logging.getLogger("gem")
CBR = "https://www.cbr.ru/scripts/XML_daily.asp"
PACIFIC = ZoneInfo("America/Los_Angeles")      # суточные лимиты Google обнуляются в полночь по этому времени
ZONE = ZoneInfo("Europe/Moscow")
RATE = 80.0      # рублей за доллар, пока ЦБ не ответил
# долларов за миллион токенов: звук и текст на входе, звук и текст на выходе
LIVE = {"audio_in": 3.0, "in": 0.75, "audio_out": 12.0, "out": 4.5}
FLASH = {"in": 0.75, "out": 3.75}
LITE = "gemini-3.5-flash-lite"
PRICES = {"gemini-4-live": LIVE, "gemini-live-1": LIVE, config.FAST_MODEL: LIVE, LITE: {"in": 0.3, "out": 2.5},
          "gemini-3.8-flash": FLASH, "gemini-3.7-flash": FLASH}      # цены 3.7 на странице Google нет, берём как у 3.8
DEARER = datetime(2027, 1, 1, tzinfo=PACIFIC).timestamp()      # с этого дня Flash вдвое дороже
NAMES = {"gemini-4-live": "Gemini 4 Live", "gemini-live-1": "Gemini Live 1", config.FAST_MODEL: "Gemini 3.8 Live", LITE: "Gemini 3.5 Flash-Lite",
         "gemini-3.8-flash": "Gemini 3.8 Flash", "gemini-3.7-flash": "Gemini 3.7 Flash"}
# то, что Google публикует: токенов в минуту и разговоров в день. Остального на его странице нет
LIMITS = {"gemini-4-live": {"tpm": 65000}, "gemini-live-1": {"tpm": 65000, "rpd": 20}}
MINUTE = 0.054      # долларов за минуту: замер живого разговора. Дороже голого звука, потому что на каждой реплике Gemini перечитывает весь разговор
_asked = -1000.0


def rate() -> float:
    return (store.setting("usd") or {}).get("rub", RATE)


async def refresh():
    """Курс доллара ЦБ, раз в полдня."""
    global _asked
    old, url = store.setting("usd") or {}, config.env("CBR_URL", CBR)
    if url == "off" or time.time() - old.get("at", 0) < 43200 or time.monotonic() - _asked < 600:
        return
    _asked = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=6) as http:
            text = (await http.get(url)).content.decode("cp1251", "replace")
        got = re.search(r"<CharCode>USD</CharCode>.*?<VunitRate>([\d,]+)", text, re.S)
        store.set_setting("usd", {"rub": float(got[1].replace(",", ".")), "at": time.time()})
    except (httpx.HTTPError, TypeError, ValueError):
        log.warning("курс ЦБ не получен")


def cost(model: str, usage: dict, now=None) -> float:
    """Доллары за один отчёт usageMetadata. Что Google не назвал звуком, считаем текстом."""
    p = PRICES.get(model, LIVE)
    k = 2 if p is FLASH and (now or time.time()) >= DEARER else 1

    def sound(key):
        return sum(d.get("tokenCount", 0) for d in usage.get(key) or [] if d.get("modality") == "AUDIO")
    tin = usage.get("promptTokenCount", 0) + usage.get("toolUsePromptTokenCount", 0)
    tout = usage.get("responseTokenCount", usage.get("candidatesTokenCount", 0)) + usage.get("thoughtsTokenCount", 0)
    ain, aout = min(tin, sound("promptTokensDetails")), min(tout, sound("responseTokensDetails"))
    return k * (ain * p.get("audio_in", p["in"]) + (tin - ain) * p["in"] + aout * p.get("audio_out", p["out"]) + (tout - aout) * p["out"]) / 1e6


def record(kind: str, model: str, usage: dict | None, call_id=""):
    usd = cost(model, usage or {})
    store._run("INSERT INTO gem(at,kind,model,tokens,usd,rub,call_id,ok) VALUES(?,?,?,?,?,?,?,1)",
               (time.time(), kind, model, (usage or {}).get("totalTokenCount", 0), usd, usd * rate(), call_id))


def refused(kind: str, model: str):
    """Google ответил, что лимит кончился."""
    store._run("INSERT INTO gem(at,kind,model,tokens,usd,rub,call_id,ok) VALUES(?,?,?,0,0,0,'',0)", (time.time(), kind, model))


def of_call(call_id: str) -> float:
    return round(store._run("SELECT COALESCE(SUM(rub),0) s FROM gem WHERE call_id=?", (call_id,), one=True)["s"], 4) if call_id else 0.0


def per_min() -> float:
    """Рублей за минуту разговора: по своим звонкам, а пока их мало, по тарифу."""
    r = store._run("SELECT SUM(g.rub) rub, SUM(c.ended-c.started) sec FROM calls c JOIN (SELECT call_id, SUM(rub) rub FROM gem WHERE kind='live'"
                   " GROUP BY call_id) g ON g.call_id=c.id WHERE c.ended IS NOT NULL", one=True)
    return r["rub"] / r["sec"] * 60 if r["sec"] and r["sec"] > 120 else MINUTE * rate()


def summary(now=None, days=14) -> dict:
    now = now or time.time()
    today = datetime.fromtimestamp(now, ZONE).date()
    midnight = datetime.fromtimestamp(now, PACIFIC).replace(hour=0, minute=0, second=0, microsecond=0)
    by_day, kinds, month, total = defaultdict(float), defaultdict(float), 0.0, 0.0
    models = {m: {"id": m, "name": NAMES[m], "tokens": 0, "rub": 0.0, "refused": 0} for m in PRICES}
    asked, minutes = defaultdict(set), defaultdict(lambda: defaultdict(int))
    for r in store._run("SELECT * FROM gem ORDER BY at"):
        day = datetime.fromtimestamp(r["at"], ZONE).date()
        by_day[day] += r["rub"]
        kinds[r["kind"]] += r["rub"]
        total += r["rub"]
        month += r["rub"] * ((day.year, day.month) == (today.year, today.month))
        if (m := models.get(r["model"])) and r["at"] >= midnight.timestamp():
            m["refused"] += not r["ok"]
            m["rub"] += r["rub"]
            m["tokens"] += r["tokens"]
            minutes[r["model"]][int(r["at"] // 60)] += r["tokens"]
            if r["ok"]:      # у живого разговора запрос один — соединение, а не каждая реплика
                asked[r["model"]].add(r["call_id"] if r["kind"] == "live" else r["id"])
    span = [today - timedelta(days=i) for i in reversed(range(days))]
    return {"today": by_day[today], "month": month, "total": total, "kinds": dict(kinds), "per_min": per_min(), "rate": rate(),
            "models": [{**m, "requests": len(asked[k]), "peak": max(minutes[k].values(), default=0), "limits": LIMITS.get(k, {})}
                       for k, m in models.items() if asked[k] or m["refused"] or k in (config.MODELS[0], LITE)],
            "reset_at": (midnight + timedelta(days=1)).timestamp(), "days": [by_day[d] for d in span]}
