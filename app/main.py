"""Веб-сервер: API, страницы и канал разговора."""
import asyncio
import csv
import hashlib
import io
import json
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import actions, auth, catalog, config, dialer, draft, extract, gem, greeting, lexicon, live, lively, mind, profile, services, sheet, sim, speech, spend, store, stt, tunnel
from .call import Call
from .links import CallError

log = logging.getLogger("app")
jobs: set = set()


def background(coro):
    job = asyncio.create_task(coro)
    jobs.add(job)
    job.add_done_callback(jobs.discard)


async def prepare(m: dict):
    """Приветствие от каждого имени и короткие фразы голосом кампании записываем до звонка."""
    hello, names = m["greeting"], config.names(m, config.voice(m["voice"])["gender"])
    for i, name in enumerate(names if config.NAME in hello else names[:1]):
        await greeting.prepare({**m, "greeting": hello.replace(config.NAME, name)}, [] if i else lively.phrases(m))


@asynccontextmanager
async def lifespan(_):
    store.recover()
    services.load()
    for cid in store.unfinished():      # сервер перезапустили посреди разбора
        background(extract.process(cid))
    for x in store.list_managers():
        background(prepare(store.get_manager(x["id"])))
    background(gem.refresh())
    background(dialer.loop())
    yield


app = FastAPI(lifespan=lifespan, title="Голосовые менеджеры", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", *config.env("APP_HOSTS").split()])
app.add_middleware(auth.Gate)
MAX_CALLS = 3
live_calls: set = set()


def same_origin(conn) -> bool:
    """Чужой сайт в соседней вкладке не должен управлять локальным приложением."""
    origin = conn.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == conn.headers.get("host")


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.method not in ("GET", "HEAD") and not same_origin(request):
        return JSONResponse({"detail": "Чужой источник запроса"}, 403)
    response = await call_next(request)
    if not request.url.path.startswith("/audio/"):
        # файл с версией в адресе не меняется никогда, картинки меняются редко, остальное браузер переспрашивает
        own = request.url.path.endswith((".js", ".css")) and request.query_params.get("v") == version()
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if own else "public, max-age=604800" if request.url.path.endswith(".webp") else "no-cache"
    return response


STATIC = config.ROOT / "app" / "static"


def version() -> str:
    """Отпечаток файлов страницы. Любой файл поменялся — поменялись адреса всех, и старые копии в браузерах не мешают."""
    files = sorted(STATIC.glob("*.*"))
    return hashlib.sha256(repr([(f.name, f.stat().st_size, f.stat().st_mtime_ns) for f in files]).encode()).hexdigest()[:10]


@app.get("/")
def page():
    """Страница с версиями в адресах. Скрипты браузер получает сразу все, а не узнаёт о них по цепочке."""
    v = version()
    names = [f.name for f in sorted(STATIC.glob("*.js")) if f.name != "mic.js"]
    head = f'<script type="importmap">{json.dumps({"imports": {"./" + n: f"./{n}?v={v}" for n in names}})}</script>\n'
    head += "".join(f'<link rel="modulepreload" href="{n}?v={v}">\n' for n in names)
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace('href="style.css"', f'href="style.css?v={v}"').replace('src="app.js"', f'src="app.js?v={v}"').replace("</head>", head + "</head>", 1)
    return Response(html, media_type="text/html; charset=utf-8")


asked: dict = {}      # когда и чем кончилась последняя попытка узнать голоса аккаунта


async def look_up(service):
    """Ключ только что вставили: один раз сами спрашиваем, какие голоса он открывает."""
    last = asked.get(service)
    if last and time.monotonic() - last[0] < 60:
        return
    asked[service] = (time.monotonic(), "")
    try:
        await services.fetch(service)
    except CallError as e:
        asked[service] = (time.monotonic(), str(e))


def voice_card(v, ready, talk) -> dict:
    """Голос для страницы: чем его послушать и сколько стоит минута. talk — цена самого разговора, озвучка сверх того."""
    card = {k: v[k] for k in ("id", "provider", "name", "gender", "note", "top")}
    card.update(foreign_sample=bool(v.get("foreign_sample")), ready=ready["gemini"] and ready[v["provider"]], has_phone=bool(v["phone"]), own=bool(v.get("own")), per_min=talk, listen="clean", link=v.get("link", ""))
    if v["provider"] != "gemini":
        card.update(per_min=talk + services.per_min(v["model"], spend.CHARS_PER_MIN), model=services.MODELS[v["model"]]["name"])
        if not v["sample"] and not card["link"]:
            card.update(listen="own", has_sample=speech.sample_file(v).is_file(), sample_rub=spend.price(v["model"], len(speech.sample_text(v))))
    return card


@app.get("/api/voices")
async def voices():
    ready, talk = {p: bool(config.key_for(p)) for p in config.KEY_NAMES}, gem.per_min()
    quick = mind.per_min() if mind.pick({}) else talk      # отдельному голосу отвечает быстрая текстовая модель
    await asyncio.gather(*(look_up(s) for s in services.SERVICES if s != "yandex" and ready[s] and store.setting("voices:" + s) is None))
    out = [voice_card(v, ready, talk if v["provider"] == "gemini" else quick) for v in config.VOICE_BY_ID.values()]
    return {"keys": ready, "nets": [{"id": k, "name": name, "about": about, "site": site, "ready": ready[k], "problem": asked.get(k, (0, ""))[1] if ready[k] else ""} for k, (name, about, site) in services.KEYS.items()],
            "voices": out, "services": [
        {"id": s, **{k: x[k] for k in ("name", "site", "about")}, "key": config.KEY_NAMES[s], "ready": ready[s], "model": services.model(s),
         "models": [{"id": i, "name": services.MODELS[i]["name"]} for i in x["models"]], "problem": asked.get(s, (0, ""))[1] if ready[s] else "",
         "per_min": min(services.per_min(i, spend.CHARS_PER_MIN) for i in ([services.model(s)] if x["models"] else {v["model"] for v in config.VOICE_BY_ID.values() if v["provider"] == s})),
         "wait": next((w for i, v in services.MODELS.items() if v["service"] == s and (w := spend.wait(i)) is not None), None),
         "count": sum(v["provider"] == s for v in out)} for s, x in services.SERVICES.items()]}


def service_or_404(sid: str) -> str:
    if sid not in services.SERVICES:
        raise HTTPException(404, "Нет такого сервиса")
    return sid


@app.put("/api/services/{sid}")
async def service_model(sid: str, request: Request):
    services.choose(service_or_404(sid), str((await body_of(request)).get("model")))
    return {}


def key_or_404(sid: str) -> str:
    if sid not in config.KEY_NAMES:
        raise HTTPException(404, "Нет такого сервиса")
    return sid


def key_changed(sid: str):
    """Новый ключ сразу в деле: приветствия и короткие фразы записываем, не дожидаясь звонка."""
    asked.pop(sid, None)
    if config.key_for(sid):
        if sid == "tunnel":
            background(tunnel.refresh(now=True))
        for x in store.list_managers() if sid == "gemini" else ():
            background(prepare(store.get_manager(x["id"])))


@app.put("/api/services/{sid}/key")
async def put_key(sid: str, request: Request):
    """Ключ из настроек. Проверяем его запросом, за который не берут денег, и обратно никогда не отдаём."""
    key = str((await body_of(request)).get("key") or "").strip()
    old = config.site_keys().get(key_or_404(sid))
    if not re.fullmatch(r"[\x21-\x7e]{8,300}", key):
        raise HTTPException(422, "Это не похоже на ключ: в нём латинские буквы и цифры без пробелов")
    config.set_site_key(sid, key)
    try:
        count, note = await services.check(sid), ""
    except services.Refused as e:
        config.set_site_key(sid, old)
        raise HTTPException(409, f"{services.KEYS[sid][0]} не принял этот ключ. Скопируйте его ещё раз целиком.") from e
    except CallError as e:      # сервис сейчас не отвечает: ключ оставляем, список голосов спросим позже
        count, note = 0, str(e)
    key_changed(sid)
    if note and sid in services.SERVICES:
        asked[sid] = (time.monotonic(), note)
    return {"count": count, "note": note}


@app.post("/api/services/{sid}/check")
async def check_key(sid: str):
    """Кнопка «Проверить»: работает ли ключ, который уже вставлен."""
    if not config.key_for(key_or_404(sid)):
        raise HTTPException(409, "Сначала вставьте ключ")
    try:
        await services.check(sid)
    except CallError as e:
        raise HTTPException(409, str(e)) from None
    asked.pop(sid, None)
    return {}


@app.delete("/api/services/{sid}/key")
def drop_key(sid: str):
    config.set_site_key(key_or_404(sid), "")
    asked.pop(sid, None)
    return {}


@app.post("/api/services/{sid}/refresh")
async def service_refresh(sid: str):
    """Заново спрашивает список голосов у сервиса."""
    if not config.key_for(service_or_404(sid)):
        raise HTTPException(409, "Сначала вставьте ключ")
    try:
        count = await services.fetch(sid)
    except CallError as e:
        raise HTTPException(409, str(e)) from None
    asked.pop(sid, None)
    return {"count": count}


@app.post("/api/services/{sid}/voices")
async def add_voice(sid: str, request: Request):
    return {"id": services.add(service_or_404(sid), await body_of(request))}


@app.delete("/api/services/{sid}/voices/{vid}")
def drop_voice(sid: str, vid: str):
    if any(m["voice"] == vid for m in map(store.get_manager, [x["id"] for x in store.list_managers()])):
        raise HTTPException(409, "Этим голосом говорит кампания. Сначала выберите ей другой")
    services.remove(service_or_404(sid), vid)
    return {}


@app.get("/audio/room/{kind}/{rate}")
def room_sound(kind: str, rate: int):
    """Фон комнаты для разговора в браузере."""
    if not kind or kind not in lively.ROOMS or rate != speech.OUT_RATE:
        raise HTTPException(404, "Нет такого фона")
    return Response(speech.wav(lively.room(kind, rate).tobytes(), rate), media_type="audio/wav", headers={"Cache-Control": "max-age=86400"})


@app.get("/audio/voice/{voice_id}/{kind}")
def voice_sample(voice_id: str, kind: str):
    voice = config.VOICE_BY_ID.get(voice_id)
    name = voice and {"clean": voice["sample"], "phone": voice["phone"]}.get(kind)
    if not name or not (path := config.ROOT / name).is_file():
        raise HTTPException(404, "Нет такой записи")
    return FileResponse(path, media_type="audio/mpeg")


# ---------- платные голоса и расходы ----------
@app.get("/api/stand")
def stand():
    """Можно ли сейчас говорить голосами AITUNNEL и что им мешает."""
    return {"ready": bool(config.key_for("tunnel")), "blocked": spend.blocked()}


def stand_voice(voice_id: str) -> dict:
    voice = config.VOICE_BY_ID.get(voice_id)
    if not voice or voice["provider"] == "gemini":
        raise HTTPException(404, "Нет такого голоса")
    return voice


sampling = asyncio.Lock()


@app.post("/api/stand/sample")
async def make_sample(request: Request):
    voice = stand_voice(str((await body_of(request)).get("voice")))
    try:
        async with sampling:      # два нажатия подряд не должны оплатить один образец дважды
            await speech.sample(voice)
    except CallError as e:
        raise HTTPException(409, str(e)) from None
    return {}


@app.get("/audio/stand/{voice_id}")
def stand_audio(voice_id: str):
    """Только уже оплаченная запись: открыть ссылку ничего не стоит."""
    if not (file := speech.sample_file(stand_voice(voice_id))).is_file():
        raise HTTPException(404, "Образец ещё не записан")
    pcm = file.read_bytes()
    return Response(speech.wav(speech.scaled(pcm, speech.gain_for(pcm))), media_type="audio/wav")


@app.get("/api/spend")
async def spending():
    await asyncio.gather(tunnel.refresh(), gem.refresh())
    return spend.summary()


@app.put("/api/spend/limits")
async def put_limits(request: Request):
    return spend.set_limits(await body_of(request))


def manager_or_404(m: str) -> dict:
    try:
        return store.get_manager(m)
    except KeyError:
        raise HTTPException(404, "Нет такой кампании") from None


async def body_of(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(422, "Неверный формат") from None
    if not isinstance(data, dict):
        raise HTTPException(422, "Неверный формат")
    return data


@app.exception_handler(ValueError)
async def bad_value(_, e):
    return JSONResponse({"detail": str(e)}, 422)


@app.exception_handler(KeyError)
async def not_found(_, e):
    return JSONResponse({"detail": "Не нашлось: возможно, уже удалено"}, 404)


# ---------- кампании ----------
@app.get("/api/managers")
def managers():
    return store.list_managers()


@app.post("/api/managers")
async def new_manager(request: Request, m: str = "default"):
    manager_or_404(m)
    return {"id": store.copy_manager(m, (await body_of(request)).get("title", ""))}


@app.post("/api/managers/draft")
async def manager_from_words(request: Request, m: str = "default"):
    """Кампания по описанию словами. Голос, паузу и расписание берём у открытой кампании."""
    made = await draft.build(str((await body_of(request)).get("text") or ""), manager_or_404(m))
    background(prepare(store.get_manager(made["id"])))
    background(draft.rehearse_quietly(made["id"]))
    return made


@app.get("/api/managers/file")
def manager_file(m: str = "default"):
    """Настройки и справочники кампании одним файлом, без ключей."""
    manager_or_404(m)
    return JSONResponse(store.pack_manager(m), headers={"Content-Disposition": 'attachment; filename="campaign.json"'})


@app.post("/api/managers/file")
async def manager_from_file(request: Request):
    return store.unpack_manager(await body_of(request))


@app.delete("/api/managers/{mid}")
def drop_manager(mid: str):
    manager_or_404(mid)
    store.delete_manager(mid)
    return {}


@app.get("/api/manager")
def get_manager(m: str = "default"):
    manager = manager_or_404(m)
    return {"manager": profile.public(manager), "models": config.MODELS, "best_ear": config.ear({"ear": "auto"}),
            "ears": [{"id": k, "name": v["name"], "note": v["note"], "fast": stt.fast(k), "price": spend.hear_price(k), "ready": bool(config.key_for(services.owner(k)))} for k, v in config.STT_MODELS.items()]}


@app.put("/api/manager")
async def put_manager(request: Request, m: str = "default"):
    manager_or_404(m)
    saved = store.save_manager(await body_of(request), m)
    background(prepare(saved))
    return {"manager": profile.public(saved)}


@app.post("/api/manager/action")
async def try_action(request: Request, m: str = "default"):
    """Кнопка «Проверить запрос»: отправляет внешний запрос так же, как робот в разговоре."""
    data = await body_of(request)
    if not isinstance(data.get("action"), dict) or not isinstance(data.get("args") or [], list):
        raise HTTPException(422, "Неверный формат")
    a = profile.check("actions", [data["action"]], manager_or_404(m)["actions"])[0]
    return await actions.attempt(a, {p["key"]: v for p, v in zip(a["params"], data.get("args") or [])}, "проба " + uuid.uuid4().hex)


@app.post("/api/manager/say")
async def try_word(request: Request, m: str = "default"):
    """Кнопка «Послушать» в словаре произношения: слово голосом кампании. Записанное раньше второй раз не оплачиваем."""
    man, data = manager_or_404(m), await body_of(request)
    row = profile.check("say", [{k: str(data.get(k) or "") for k in ("word", "say")}], [])[0]
    voice, text = config.voice(man["voice"]), row["word"].rstrip("*") + "."
    try:
        async with sampling:
            if voice["provider"] == "gemini":
                pcm = b"".join([p async for p in greeting.stream({**man, "say": [row], "greeting": text}, how=greeting.ASIDE)])
            else:
                async with services.client(voice["provider"]) as http:
                    pcm = b"".join([p async for p in speech.speak(http, voice, lexicon.apply(text, [row]), "sample")])
    except (CallError, TimeoutError) as e:
        raise HTTPException(409, str(e) or "Голос не ответил, попробуйте ещё раз.") from None
    return Response(speech.wav(speech.scaled(pcm, speech.gain_for(pcm))), media_type="audio/wav")


# ---------- звонки и карточки ----------
@app.get("/api/calls")
def calls(m: str = "default", q: str = ""):
    """Разговоры кампании. q ищет по тому, что сказали оба, по контакту и итогу: все слова запроса должны найтись."""
    people = {c["id"]: c for c in store.list_contacts(m)}
    results = {r["call_id"]: r for r in store.list_results(m)}
    want, out = extract.norm(q[:200]).split(), []
    for c in store.list_calls(m, 1000):
        who, r, hit = people.get(c["contact_id"]) or {}, results.get(c["id"]) or {}, ""
        if want:
            text = extract.norm(" ".join([who.get("name", ""), who.get("phone", ""), r.get("stage_name", ""), r.get("summary", ""), *(x["text"] for x in c["transcript"])]))
            if not all(w in text for w in want):
                continue
            hit = max((x["text"] for x in c["transcript"]), key=lambda t: sum(w in extract.norm(t) for w in want), default="")      # реплика, в которой больше всего искомых слов
            hit = hit if any(w in extract.norm(hit) for w in want) else ""
        out.append({"hit": hit, **{k: c[k] for k in ("id", "started", "ended", "reason", "metrics", "has_audio")}, "contact": who.get("name") or who.get("phone", ""), "phone": who.get("phone", ""),
                    "stage": r.get("stage") or "", "stage_name": r.get("stage_name", ""), "status": r.get("status", ""), "action": r.get("action", ""), "callback_at": r.get("callback_at"), "refusal": r.get("refusal", "active"), "summary": r.get("summary", ""),
                    "voice": c["config"]["voice"], "voice_name": config.VOICE_BY_ID.get(c["config"]["voice"], {}).get("name", "—"), "robot": c["config"].get("robot_name", "")})
    return out


@app.get("/api/calls/{cid}")
def call(cid: str):
    if not (c := store.get_call(cid)):
        raise HTTPException(404, "Нет такого звонка")
    who = store.get_contact(c["contact_id"]) if c.get("contact_id") else None
    return {**c, "contact": who["name"] or who["phone"] if who else ""}


@app.delete("/api/calls/{cid}")
def drop_call(cid: str):
    if not re.fullmatch(r"[0-9a-f]{32}", cid):
        raise HTTPException(404, "Нет такого звонка")
    store.delete_call(cid)
    return {}


@app.post("/api/calls/{cid}/extract")
async def extract_again(cid: str):
    if not store.get_call(cid):
        raise HTTPException(404, "Нет такого звонка")
    store.save_result(cid, "processing", {})
    background(extract.process(cid))
    return {}


@app.get("/api/results")
def results(m: str = "default"):
    return store.list_results(m)


@app.patch("/api/results/{cid}")
async def edit_result(cid: str, request: Request):
    return store.edit_result(cid, await body_of(request))


def safe_cell(v) -> str:
    """Excel выполняет ячейки, которые начинаются с этих знаков, поэтому гасим их."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") and not re.fullmatch(r"[+-]?\d[\d.,]*", v) else v


@app.post("/api/export.{kind}")
async def export_picked(kind: str, request: Request, m: str = "default"):
    """Только то, что выбрано фильтрами на странице."""
    ids = (await body_of(request)).get("ids")
    if not isinstance(ids, list):
        raise HTTPException(422, "Неверный формат")
    return export(kind, m, ids={str(x) for x in ids})


@app.get("/api/export.{kind}")
def export_all(kind: str, m: str = "default", only: str = ""):
    return export(kind, m, only)


def export(kind, m, only="", ids=None):
    man = manager_or_404(m)
    rows = [r for r in store.list_results(m) if r["status"] == "done" and not r["sim"]      # выдуманное наружу не отдаём
            and (only != "refusals" or r["refusal"] != "active") and (ids is None or r["call_id"] in ids)]
    name = "refusals" if only == "refusals" else "results"
    if kind == "json":
        return JSONResponse(rows, headers={"Content-Disposition": f'attachment; filename="{name}.json"'})
    if kind != "csv":
        raise HTTPException(404, "Есть только csv и json")
    out, tz = io.StringIO(), profile.tz_of(man["timezone"])
    w = csv.writer(out, delimiter=";")
    day = lambda t: datetime.fromtimestamp(t, tz).strftime("%d.%m.%Y %H:%M") if t else ""
    plain = lambda cells, c: (cells.get(c["key"]) or {}).get("value")
    w.writerow(["Дата", "Контакт", "Телефон", *[c["name"] for c in man["columns"] + man["fields"]], "Этап", "Следующее действие",
                "Перезвонить", "Отказ", "Проверить", "Итог", "ID позиции", "ID звонка"])
    for r in rows:
        who = r["contact"] or {"name": "Разговор из браузера", "phone": ""}
        for item in r["items"] or [{"item_id": "", "values": {}}]:
            values = [plain(item["values"], c) for c in man["columns"]] + [plain(r.get("fields") or {}, c) for c in man["fields"]]
            w.writerow(map(safe_cell, [day(r["started"]), who["name"], who["phone"], *values, r["stage_name"], r["action"],
                                       day(r["callback_at"]), r["refusal"], "; ".join(r["issues"]), r["summary"],
                                       item["item_id"], r["call_id"]]))
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


# ---------- контакты и очередь ----------
HEADERS = {"phone": ("телефон", "номер", "phone", "тел"), "name": ("предприятие", "название", "компания", "имя", "name", "контакт", "фио"),
           "tz": ("часовой пояс", "пояс", "timezone", "tz"), "consent": ("согласие", "consent"), "note": ("заметка", "примечание", "комментарий", "note")}


def read_table(raw: bytes) -> list:
    """Книга Excel или CSV: сам находит кодировку, разделитель и нужные столбцы."""
    rows = [r or [""] for r in sheet.rows(raw)]
    head = [h.strip().lower() for h in rows[0]]
    where = {f: next((i for i, h in enumerate(head) if h.startswith(names)), None) for f, names in HEADERS.items()}
    if where["phone"] is None:
        if store.normalize_phone(rows[0][0]):      # таблица без заголовка: телефон, название
            where, rows = {"phone": 0, "name": 1}, [[], *rows]
        else:
            raise ValueError("Не нашёл столбец «Телефон» в первой строке")
    if len(rows) > 20001:
        raise ValueError("Не больше 20 000 строк за раз")
    start = 1 if rows[0] else 0
    return [(n + start, {f: r[i] for f, i in where.items() if i is not None and i < len(r)})
            for n, r in enumerate(rows[1:], 1) if any(x.strip() for x in r)]


@app.get("/api/contacts")
def contacts(m: str = "default"):
    manager_or_404(m)
    return store.list_contacts(m)


@app.post("/api/contacts")
async def add_contacts(request: Request, m: str = "default"):
    manager_or_404(m)
    if request.headers.get("content-type", "").startswith("text/csv"):
        rows = read_table(await request.body())
    else:
        rows = [(1, {k: str(v) for k, v in (await body_of(request)).items()})]
    return store.add_contacts(m, rows)


@app.get("/api/contacts/next")
def next_contact(m: str = "default"):
    manager_or_404(m)
    return {"contact": store.next_contact(m)}


@app.get("/api/contacts/{contact_id}/history")
def contact_history(contact_id: str):
    return store.history(contact_id, 50, sim=True)


# ---------- справочники ----------
@app.get("/api/catalogs")
def catalogs(m: str = "default"):
    manager_or_404(m)
    return catalog.listing(m)


@app.post("/api/catalogs")
async def add_catalog(request: Request, name: str, m: str = "default"):
    manager_or_404(m)
    return catalog.add(m, name, await request.body())


@app.get("/api/catalogs/search")
def search_catalogs(q: str, m: str = "default"):
    """То же, что найдёт робот во время звонка."""
    return catalog.search(m, q[:300])


@app.delete("/api/catalogs/{cid}")
def drop_catalog(cid: str, m: str = "default"):
    catalog.drop(m, cid)
    return {}


# ---------- обзвон на стенде ----------
@app.get("/api/dialer")
def dialer_state(m: str = "default"):
    manager_or_404(m)
    people = store.list_contacts(m)
    return {**dialer.state(m), "total": len(people), "now": len(sim.waiting(m)), "pretended": len(sim.seen(m)),
            "waiting": sum(bool(c["next_at"]) and c["refusal"] == "active" for c in people),
            "done": sum(c["refusal"] == "active" and bool(c["stage"]) for c in people),
            "refused": sum(c["refusal"] != "active" for c in people), "scenes": sim.kind(m),
            "calls": [call_now(c) for c in dialer.shown(m)]}


@app.post("/api/dialer")
async def dialer_switch(request: Request, m: str = "default"):
    manager_or_404(m)
    data = await body_of(request)
    return dialer.switch(m, data.get("on") is True, together=data.get("together"))


@app.post("/api/dialer/scenes")
async def new_scenes(m: str = "default"):
    """Разговоры для стенда под эту кампанию. Придумывает Gemini, это стоит копейки."""
    manager_or_404(m)
    return await draft.rehearse(m)


@app.post("/api/dialer/calls/{pid}/hangup")
async def dialer_hangup(pid: str):
    live.hang_up(pid)
    return {}


def call_now(c) -> dict:
    """Звонок для страницы: что происходит, последняя реплика, а в конце этап и итог."""
    r = store.get_result(c["call_id"]) if c["state"] == "ended" and c["call_id"] else None
    return {**{k: c[k] for k in ("id", "phone", "name", "state", "reason", "call_id", "contact_id", "answered", "sim")}, "said": c["lines"][-1] if c["lines"] else None,
            "sec": round((c.get("finished") or time.time()) - c["answered"]) if c["answered"] else 0,
            "stage": r["stage_name"] if r and r["status"] == "done" else "", "summary": (r or {}).get("summary", "")}


@app.get("/api/dialer/live")
def dialer_live(m: str = "default"):
    """Для уведомлений: звонки этой кампании, которые идут или только что закончились."""
    manager_or_404(m)
    return {"on": dialer.state(m)["on"], "calls": [call_now(c) for c in dialer.shown(m) if c["state"] != "ended" or time.time() - c["finished"] < 30]}


@app.delete("/api/dialer/sim")
async def drop_sim(m: str = "default"):
    """Убирает имитацию: её звонки, карточки и учебные номера."""
    manager_or_404(m)
    dialer.switch(m, False)
    sim.clear(m)
    return {}


@app.delete("/api/contacts/{contact_id}")
def drop_contact(contact_id: str):
    store.delete_contact(contact_id)
    return {}


@app.post("/api/contacts/{contact_id}/event")
async def call_event(contact_id: str, request: Request):
    data = await body_of(request)
    if not data.get("event_id"):
        raise HTTPException(422, "Нужен event_id")
    return store.call_event(data["event_id"], contact_id, data.get("status"))


@app.get("/audio/call/{cid}")
def call_audio(cid: str):
    path = config.DATA / "audio" / f"{cid}.wav"
    if not re.fullmatch(r"[0-9a-f]{32}", cid) or not path.is_file():
        raise HTTPException(404, "Нет записи")
    return FileResponse(path, media_type="audio/wav")


@app.websocket("/ws/call")
async def ws_call(ws: WebSocket, m: str = "default", contact: str = "", voice: str = ""):
    if not same_origin(ws):
        await ws.close(1008)
        return
    await ws.accept()
    talk = None
    try:
        manager, who = store.get_manager(m), store.get_contact(contact) if contact else None
        if len(live_calls) >= MAX_CALLS:
            raise CallError("Сейчас идут другие разговоры. Попробуйте через пару минут.")
        if contact and (not who or who["manager_id"] != m):
            raise CallError("Этого контакта уже нет в списке.")
        if who and (why := store.forbidden(who, manager, browser=True)):
            raise CallError(f"Звонить нельзя. {why}.")
        if voice:
            if voice not in config.VOICE_BY_ID:
                raise CallError("Такого тестового голоса нет. Обновите страницу.")
            background(tunnel.refresh())
        live_calls.add(ws)
        talk = Call(ws, config.dress(manager, voice, contact), m, who)
        await talk.run()
    except CallError as e:
        await tell(ws, str(e))
    except KeyError:
        await tell(ws, "Кампания не найдена. Обновите страницу.")
    except (WebSocketDisconnect, RuntimeError):
        log.info("браузер отключился")
    except Exception as e:  # ключ не должен попасть ни в лог, ни в браузер
        log.error("сбой звонка: %s", type(e).__name__)
        await tell(ws, "Внутренняя ошибка звонка: " + type(e).__name__)
    finally:
        live_calls.discard(ws)
        if talk and talk.cid:
            background(extract.process(talk.cid))
    try:
        await ws.close()
    except (RuntimeError, WebSocketDisconnect):
        pass


async def tell(ws, text):
    try:
        await ws.send_text(json.dumps({"type": "error", "text": text}, ensure_ascii=False))
    except (RuntimeError, WebSocketDisconnect):
        pass


app.mount("/", StaticFiles(directory=STATIC, html=True))
