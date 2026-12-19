"""Внешние REST-запросы из разговора: таймаут 3 с, ключ идемпотентности, честная обработка 409."""
import asyncio
import hashlib
import json
import time
from datetime import date, timedelta
from urllib.parse import quote, urlsplit

import httpx

from . import store

TIMEOUT = 3.0
WAITS = (0, 3, 15)     # паузы перед попытками отправить итог, с
DEMO: dict = {"booked": {}, "done": {}}     # учебная CRM живёт в памяти: demo://slots и demo://book


def declaration(a: dict) -> dict:
    props = {p["key"]: {"type": "STRING", "description": f"{p['name']}. {p['hint']}".strip()} for p in a["params"]}
    d = {"name": a["key"], "description": f"{a['name']}. Когда вызывать: {a['when']}"}
    if props:
        d["parameters"] = {"type": "OBJECT", "properties": props,
                           "required": [p["key"] for p in a["params"] if p["required"]]}
    return d


def demo(host: str, args: dict, key: str):
    free = [str(date.today() + timedelta(days=i)) for i in (1, 2, 3, 5)]
    left = [d for d in free if d not in DEMO["booked"]]
    if host == "slots":
        return 200, {"free_days": left}
    if host == "book":
        if key in DEMO["done"]:
            return 200, DEMO["done"][key]
        day = str(args.get("day", ""))
        if day not in left:
            return 409, {"error": "день занят", "free_days": left}
        DEMO["booked"][day] = True
        DEMO["done"][key] = {"booking_id": "R-" + hashlib.sha256(key.encode()).hexdigest()[:6].upper(), "day": day}
        return 200, DEMO["done"][key]
    if host == "webhook":
        return 200, {"received": True}
    return 404, {"error": "нет такого действия"}


async def deliver(url, auth, call_id, payload, transport=None) -> bool:
    """Итог разговора наружу: три попытки с одним ключом, чтобы получатель не записал его дважды."""
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    key = hashlib.sha256(body.encode()).hexdigest()[:32]
    for wait in WAITS:
        await asyncio.sleep(wait)
        start = time.monotonic()
        try:
            if url.startswith("demo://"):
                status, answer = demo(urlsplit(url).netloc, {}, key)
            else:
                async with asyncio.timeout(10), httpx.AsyncClient(transport=transport, follow_redirects=False) as http:
                    r = await http.post(url, content=body.encode(), headers={"Content-Type": "application/json", "Idempotency-Key": key}
                                        | ({"Authorization": auth} if auth else {}))
                status, answer = r.status_code, {"text": r.text[:500]}
        except (TimeoutError, httpx.HTTPError, httpx.InvalidURL) as e:
            status, answer = "нет связи", {"error": type(e).__name__}
        store.log_api(call_id, "Итог разговора наружу", payload, status, answer, round((time.monotonic() - start) * 1000), key)
        if isinstance(status, int) and status < 500:
            return status < 300
    return False


async def attempt(a: dict, args: dict, call_id: str, transport=None) -> dict:
    """Один запрос: что отправили, чем ответили и за сколько."""
    args = {p["key"]: str(args.get(p["key"], ""))[:500] for p in a["params"]}
    key = hashlib.sha256(json.dumps([call_id, a["key"], args], sort_keys=True).encode()).hexdigest()[:32]
    start, url = time.monotonic(), a["url"]
    missing = [p["name"] for p in a["params"] if p["required"] and not args[p["key"]].strip()]
    try:
        if missing:
            status, body = "нет данных", {"error": "Сначала узнай: " + ", ".join(missing)}
        elif url.startswith("demo://"):
            status, body = demo(urlsplit(url).netloc, args, key)
        else:
            for k, v in args.items():
                url = url.replace("{" + k + "}", quote(v, safe=""))
            headers = {"Idempotency-Key": key} | ({"Authorization": a["auth"]} if a["auth"] else {})
            send = {"params": args} if a["method"] == "GET" else {"json": {**args, "idempotency_key": key}}
            async with asyncio.timeout(TIMEOUT), httpx.AsyncClient(transport=transport, follow_redirects=False) as http:
                r = await http.request(a["method"], url, headers=headers, **send)
            status = r.status_code
            try:
                body = r.json()
            except ValueError:
                body = {"text": r.text[:1000]}
    except (TimeoutError, httpx.TimeoutException):
        status, body = "таймаут", {"error": "Система не ответила за 3 секунды"}
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        status, body = "нет связи", {"error": type(e).__name__}
    ms = round((time.monotonic() - start) * 1000)
    return {"ok": isinstance(status, int) and 200 <= status < 300, "status": status, "answer": body, "ms": ms, "args": args, "key": key}


async def run(a: dict, args: dict, call_id: str, transport=None) -> dict:
    """Выполняет действие и возвращает ответ для модели вместе с номером записи в журнале."""
    r = await attempt(a, args, call_id, transport)
    ok, status, body = r["ok"], r["status"], r["answer"]
    rid = store.log_api(call_id, a["name"], r["args"], status, body, r["ms"], r["key"])
    reply = {"ok": ok, "tool_call_id": rid, "answer": body if len(json.dumps(body)) < 6000 else str(body)[:6000]}
    if status == 409:
        reply["what_to_do"] = "Это уже занято. Предложи свежие варианты из ответа и согласуй замену."
    elif not ok:
        reply["what_to_do"] = "Операция НЕ выполнена. Не говори, что она выполнена. Скажи, что уточнит менеджер."
    return reply
