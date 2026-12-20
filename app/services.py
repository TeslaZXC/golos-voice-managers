"""Сервисы живых голосов: как их позвать, сколько стоят, какие у них русские голоса.

Чтобы подключить сервис, достаточно вставить его ключ в настройках, раздел «Ключи». Голоса Fish Audio, Яндекса и ElevenLabs
видны сразу, у Cartesia и Inworld список приходит после ключа. Голос из своего аккаунта можно добавить по номеру.
"""
import base64
import json
import math
import re

import httpx

from . import config, gem, lexicon, net, store
from .links import CallError, explain

RATE = 24000
GEMINI_HTTP, YANDEX_STT = "https://generativelanguage.googleapis.com", "https://stt.api.cloud.yandex.net/speech/v1/stt:recognize"


class Refused(CallError):
    """Сервис не принял ключ."""


TIMEOUT = httpx.Timeout(15, connect=3)

# Цена: rub — за миллион знаков, usd — за миллион знаков, unit — (знаков в блоке, рублей за начатый блок).
# slow: звук идёт заметно позже текста, поэтому ответ начинаем с короткого записанного слова
MODELS = {
    **{k: {"service": "tunnel", "name": v["name"], "rub": v["price"], "slow": True} for k, v in config.TUNNEL_MODELS.items()},
    "yandex-livetts": {"service": "yandex", "name": "Яндекс LiveTTS", "unit": (250, 0.25)},
    "yandex-general": {"service": "yandex", "name": "Яндекс, свой голос", "unit": (250, 0.1626)},
    "s3-pro-free": {"service": "fish", "name": "Fish Audio S3 Pro, бесплатный", "usd": 0},
    "s3-pro": {"service": "fish", "name": "Fish Audio S3 Pro", "usd": 30},      # 15 $ за миллион байт, русская буква — два байта
    "sonic-3.6": {"service": "cartesia", "name": "Cartesia Sonic 3.6", "usd": 50},
    "inworld-tts-2": {"service": "inworld", "name": "Inworld TTS 2", "usd": 20},
    "inworld-tts-2-flash": {"service": "inworld", "name": "Inworld TTS 2 Flash", "usd": 15},
    "eleven_v4_turbo": {"service": "eleven", "name": "ElevenLabs V4 Turbo", "usd": 40},
    "eleven_flash_v2_5": {"service": "eleven", "name": "ElevenLabs Flash 2.5", "usd": 40}}

SERVICES = {
    "yandex": {"name": "Яндекс SpeechKit", "url": "https://tts.api.cloud.yandex.net", "env": "YANDEX_TTS_URL",
               "site": "https://aistudio.yandex.ru", "models": [],
               "about": "Серверы в Москве, оплата в рублях, работает без посредников. Новые голоса LiveTTS сделаны для разговора."},
    "fish": {"name": "Fish Audio", "url": "https://api.fish.audio", "env": "FISH_URL",
             "site": "https://fish.audio/app/api-keys", "models": ["s3-pro-free", "s3-pro"],
             "about": "Есть бесплатная модель для проб: хватит одного ключа. Образцы голосов можно слушать уже сейчас."},
    "inworld": {"name": "Inworld", "url": "https://api.inworld.ai", "env": "INWORLD_URL",
                "site": "https://platform.inworld.ai", "models": ["inworld-tts-2", "inworld-tts-2-flash"],
                "about": "Очень быстрый, до 70 минут озвучки без оплаты. Список русских голосов появится после ключа."},
    "cartesia": {"name": "Cartesia", "url": "https://api.cartesia.ai", "env": "CARTESIA_URL",
                 "site": "https://play.cartesia.ai/keys", "models": ["sonic-3.6"],
                 "about": "Сделан для живых разговоров, 20 000 знаков в месяц бесплатно. Список русских голосов появится после ключа."},
    "eleven": {"name": "ElevenLabs", "url": config.ELEVEN_URL, "env": "ELEVENLABS_URL",
               "site": "https://elevenlabs.io/app/settings/api-keys", "models": ["eleven_v4_turbo", "eleven_flash_v2_5"],
               "about": "Самый большой выбор голосов. Из России сервис закрыт: сервер ходит к нему через посредника, но аккаунт могут ограничить."}}
NAMES = {"tunnel": "AITUNNEL", **{k: v["name"] for k, v in SERVICES.items()}}
# Раздел «Ключи» в настройках: для чего нужен каждый ключ и где его взять
KEYS = {"gemini": ("Google Gemini", "Ведёт разговор, заполняет карточку и говорит голосами Google. Без него звонки не работают", "https://aistudio.google.com/apikey"),
        "yandex": (NAMES["yandex"], "Распознаёт речь клиента точнее и быстрее Gemini, говорит голосами LiveTTS", SERVICES["yandex"]["site"]),
        "tunnel": (NAMES["tunnel"], "Голоса GPT и запасные сети распознавания, оплата в рублях", "https://aitunnel.ru"),
        **{s: (NAMES[s], what, SERVICES[s]["site"]) for s, what in (
            ("cartesia", "Живые голоса, 20 000 знаков в месяц бесплатно"), ("fish", "Живые голоса, есть бесплатная модель"),
            ("inworld", "Живые голоса, до 70 минут бесплатно"), ("eleven", "Самый большой выбор голосов, оплата из России затруднена"))}}


def owner(name: str) -> str:
    """Кому платят за эту модель, озвучки или распознавания."""
    if name in config.STT_MODELS:
        return config.STT_MODELS[name].get("service", "tunnel")
    return {**config.MINDS, **config.STREAM, **MODELS}.get(name, {"service": "tunnel"})["service"]


LIVE = [("sofia", "София", "f", ["casual", "support"]), ("vera", "Вера", "f", ["casual", "support"]), ("irina", "Ирина", "f", ["sales", "support"]),
        ("vasily", "Василий", "m", ["sales", "support"]), ("sergey", "Сергей", "m", ["sales", "support"]), ("denis", "Денис", "m", ["casual", "sales"])]
ROLES = {"casual": "разговорный тон", "support": "тон поддержки", "sales": "тон продаж"}
_FISH = "https://platform.r2.fish.audio/tasks/"
# Голоса, которые Fish Audio придумала сама. В общем списке у них много копий известных людей: для звонков это не годится
FISH = [("b871e425b6c0442baa5cf73f6c336bbe", "Артём", "m", "чёткий, уверенный", "2026-08-25/4eab6b3b8a3845fc82191e47f887f9e2"),
        ("2911dfe1c9d54419b24ed8c4a1489355", "Дмитрий", "m", "чёткий, деловой", "2026-08-24/8bca83db75384c7393c6ee01417aaa11"),
        ("de9a2c99fcee4dfbbaec90327eab36d8", "Егор", "m", "спокойный, простой", "2026-10-27/ee98d161d41148509719e428c8783d5c"),
        ("3e18ecf10d624b01a936dcc3308e8dfa", "Алексей", "m", "приветливый, живой", "2026-10-27/f950013bf6634927a394ff48b64bcd2f"),
        ("e2e94a830c6143f3a2ab60e1b0d16aec", "Максим", "m", "ясный, терпеливый", "2026-10-12/854d532a70714048870b5a49e2d0f24f"),
        ("55ece81d65564775ab448bab3b525599", "Игорь", "m", "тёплый, около 45 лет", "2026-10-12/20686e95701a4b39b4a8731bfc996b85"),
        ("4c8bbaafa0be4b6bb2cc81bfa84326ef", "Павел", "m", "низкий, тёплый", "2026-10-27/2e9797e0ecbb4b4aaa6c7c2bf41f6fa5"),
        ("088a0cace47c463ca843112471450105", "Василий", "m", "низкий, за 50", "2026-10-27/0c64d77728f8437cb6efd5a950ecd44a"),
        ("bf75c2e80b0e441485eeec20330a75fa", "Полина", "f", "чёткая, уверенная", "2026-08-25/678c1897b2c14219b79e7f70c48dcdf9"),
        ("7adab54c80d34cba8c11463ab1502c9a", "Мария", "f", "чёткая, деловая", "2026-08-24/d4d33b55612a43e78aa0f960b01c959c"),
        ("6d23d3209d6849e0b24ddae6f734afe9", "Екатерина", "f", "вежливая, голос поддержки", "2026-10-12/f8121f7d180643d6a30ca3543d05bf74"),
        ("911cdc7841634850ba72d88f5ed8c576", "Кира", "f", "мягкая, приветливая", "2026-10-27/0bb502abcf6f45ae81862dc677f2f55d"),
        ("34d923cdf67f41b1b53b52c0d12a8786", "Алёна", "f", "мягкая, спокойная", "2026-10-27/671045e60e27433aab20e4848788d09d"),
        ("a087b73663fa45a1a425634e133f7903", "Татьяна", "f", "энергичная, за 40", "2026-10-27/597073490df14877882c4eaa5cff0e06"),
        ("eaa6d52cef3348c9b186df4d9f828449", "Надежда", "f", "тёплая, за 50", "2026-10-27/2416ddb44cd44d058ac6d26d3fbf3704"),
        ("cde09f575c314ecaa801614c94a738af", "Алина", "f", "яркая, дикторская", "2026-10-12/057734e78de3422fa9064e5b99abd0c3")]


def entry(service, voice, name, gender, note, **more) -> dict:
    return {"id": f"{service}:{voice}", "provider": service, "voice": voice, "name": name, "gender": gender, "note": note,
            "top": False, "sample": "", "phone": "", "foreign_sample": False, "link": "", **more}


BUILT = {
    "yandex": [entry("yandex", f"{v}:{role}", name, g, ROLES[role], model="yandex-livetts", top=True) for v, name, g, roles in LIVE for role in roles],
    "fish": [entry("fish", v, name, g, note, link=_FISH + at + ".mp3") for v, name, g, note, at in FISH],
    "eleven": [v for v in config.VOICES if v["provider"] == "eleven"], "cartesia": [], "inworld": []}


# ---------- что выбрано и что подключено ----------
def model(service) -> str:
    """Какой моделью говорит сервис. У Яндекса модель зависит от голоса."""
    have = SERVICES[service]["models"]
    chosen = store.setting("model:" + service)
    return chosen if chosen in have else have[0] if have else ""


def load():
    """Собирает голоса всех сервисов в общий список. Зовём при запуске и после любых перемен."""
    for service in SERVICES:
        for old in [k for k, v in config.VOICE_BY_ID.items() if v["provider"] == service]:
            del config.VOICE_BY_ID[old]
        for v in [*BUILT[service], *(store.setting("voices:" + service) or []), *(store.setting("own:" + service) or [])]:
            config.VOICE_BY_ID[v["id"]] = {"link": "", **v, "model": v.get("model") if service == "yandex" else model(service)}


def choose(service, name):
    if name not in SERVICES[service]["models"]:
        raise ValueError("Такой модели у сервиса нет")
    store.set_setting("model:" + service, name)
    load()


def add(service, data: dict) -> str:
    """Голос из своего аккаунта: номер даёт сам сервис."""
    voice, name = (str(data.get(k) or "").strip() for k in ("voice", "name"))
    if not re.fullmatch(r"[\w.:-]{2,80}", voice) or not 0 < len(name) <= 40 or data.get("gender") not in ("m", "f"):
        raise ValueError("Нужны номер голоса, название и пол")
    new = entry(service, voice, name, data["gender"], "свой голос", own=True, **({"model": "yandex-livetts" if any(voice.startswith(x[0] + ":") for x in LIVE) else "yandex-general"} if service == "yandex" else {}))
    if new["id"] in config.VOICE_BY_ID:
        raise ValueError("Этот голос уже есть в списке")
    store.set_setting("own:" + service, [*(store.setting("own:" + service) or []), new])
    load()
    return new["id"]


def remove(service, voice_id):
    store.set_setting("own:" + service, [v for v in store.setting("own:" + service) or [] if v["id"] != voice_id])
    load()


def base(service) -> str:
    if service == "tunnel":
        return config.env("AITUNNEL_URL", config.TUNNEL_URL)
    return config.env(SERVICES[service]["env"], SERVICES[service]["url"])


def client(service) -> httpx.AsyncClient:
    """Соединение живёт весь разговор: новая фраза не тратит четверть секунды на знакомство с сервером."""
    return net.client(TIMEOUT, config.env("ELEVENLABS_PROXY") or net.routes()[0] if service == "eleven" else "")


# ---------- цена ----------
def price(name: str, chars: int) -> float:
    m = MODELS[name]
    if "unit" in m:
        return math.ceil(max(chars, 1) / m["unit"][0]) * m["unit"][1]
    return chars * (m["rub"] if "rub" in m else m["usd"] * gem.rate()) / 1_000_000


def per_min(name: str, chars: int, phrase=60) -> float:
    """Минута разговора: робот говорит фразами знаков по шестьдесят, и у Яндекса цена зависит от их числа."""
    return price(name, phrase) * chars / phrase


# ---------- запросы ----------
def request(v: dict, text: str, before="") -> tuple:
    """Адрес, заголовки и тело запроса на озвучку."""
    service, key = v["provider"], config.key_for(v["provider"])
    text = lexicon.for_service(service, text)
    if service == "tunnel":
        return (base(service) + "/audio/speech", {"Authorization": "Bearer " + key},
                {"model": v["model"], "input": text, "voice": v["voice"], "response_format": "pcm"})
    url = base(service)
    if service == "yandex":
        voice, _, role = v["voice"].partition(":")
        folder = config.env("YANDEX_FOLDER_ID")
        return (url + "/tts/v3/utteranceSynthesis", {"Authorization": "Api-Key " + key} | ({"x-folder-id": folder} if folder else {}),
                {"text": text, "hints": [{"voice": voice}, *([{"role": role}] if role else [])], "loudnessNormalizationType": "LUFS", "unsafeMode": True,
                 "outputAudioSpec": {"rawAudio": {"audioEncoding": "LINEAR16_PCM", "sampleRateHertz": str(RATE)}},
                 **({"model": "livetts"} if v["model"] == "yandex-livetts" else {})})
    if service == "fish":
        return (url + "/v1/tts", {"Authorization": "Bearer " + key, "model": v["model"]},
                {"text": text, "reference_id": v["voice"], "format": "pcm", "sample_rate": RATE, "latency": "low", "language": "ru"})
    if service == "cartesia":
        return (url + "/tts/sse", {"Authorization": "Bearer " + key, "Cartesia-Version": "2026-08-14"},
                {"model_id": v["model"], "transcript": text, "voice": {"id": v["voice"]}, "language": "ru",
                 "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": RATE}})
    if service == "inworld":
        return (url + "/tts/v1/voice:stream", {"Authorization": "Basic " + key},
                {"text": text, "voiceId": v["voice"], "modelId": v["model"], "language": "ru-RU", "audioConfig": {"audioEncoding": "PCM", "sampleRateHertz": RATE}})
    return (f"{url}/v1/text-to-speech/{v['voice']}/stream?output_format=pcm_{RATE}", {"xi-api-key": key},
            {"text": text, "model_id": v["model"], "language_code": "ru", **({"previous_text": before[-300:]} if before else {})})


def piece(obj: dict) -> bytes:
    """Звук из одного сообщения: у каждого сервиса он лежит в своём месте."""
    obj = obj.get("result") or obj
    if obj.get("error") or obj.get("type") == "error":
        raise CallError("Сервис голоса прервал озвучку.")
    data = (obj.get("audioChunk") or {}).get("data") or obj.get("audioContent") or (obj.get("data") if obj.get("type") == "chunk" else "")
    return base64.b64decode(data) if data else b""


async def sound(service, response):
    """Куски звука из ответа: либо сам звук, либо поток сообщений JSON, по одному или вперемешку с «data:»."""
    if service in ("tunnel", "fish", "eleven"):
        async for chunk in response.aiter_bytes():
            yield chunk
        return
    buf, read = "", json.JSONDecoder()
    async for text in response.aiter_text():
        buf += text
        while True:
            buf = re.sub(r"^(?:\s|,|\[|\]|(?:event|id|retry):[^\n]*\n|:[^\n]*\n|data:)+", "", buf)
            if not buf.startswith("{") or "}" not in buf:
                break
            try:
                obj, end = read.raw_decode(buf)
            except ValueError:      # сообщение пришло не целиком
                break
            buf = buf[end:]
            if pcm := piece(obj):
                yield pcm


def error(service: str, code: int, detail="") -> str:
    name, detail = NAMES[service], detail.lower()
    if "quota" in detail or code == 402 and service != "eleven":
        return {"tunnel": "На балансе AITUNNEL или в бюджете ключа кончились деньги.",
                "fish": "На балансе Fish Audio пусто. Выберите в «Голосах» бесплатную модель или пополните счёт."}.get(service, f"У {name} кончился лимит или деньги.")
    if code == 402 or "paid_plan" in detail or "subscription" in detail:
        return f"Этот голос {name} через API работает только на платном тарифе."
    if code == 401:
        return f"{name} не принял ключ. " + "Вставьте его заново в настройках, раздел «Ключи»."
    if code == 403:
        return {"yandex": "Яндекс не пустил ключ: сервисному аккаунту нужна роль ai.speechkit-tts.user.",
                "tunnel": "Ключу AITUNNEL не разрешена эта модель."}.get(service, f"{name} отказал ключу в доступе.")
    if code == 404 or "voice_not_found" in detail:
        return f"{name} не нашёл этот голос или модель."
    if code == 429:
        return f"{name} просит подождать: слишком много запросов."
    return f"{name} вернул ошибку {code}."


# ---------- проверка ключа ----------
async def check(service) -> int:
    """Работает ли ключ. Спрашиваем то, за что не берут денег. Возвращает, сколько голосов он открыл."""
    if service in ("cartesia", "fish", "inworld", "eleven"):
        return await fetch(service)
    key, proxy = config.key_for(service), net.routes()[0] or None if service == "gemini" else None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=8), proxy=proxy) as http:
            if service == "gemini":
                r = await http.get(config.env("GEMINI_HTTP_URL", GEMINI_HTTP) + "/v1beta/models", params={"pageSize": 1}, headers={"x-goog-api-key": key})
            elif service == "tunnel":
                r = await http.get(base(service) + "/aitunnel/balance", headers={"Authorization": "Bearer " + key})
            else:      # звука в запросе нет: верный ключ Яндекс узнаёт, а распознавать и брать деньги не за что
                r = await http.post(config.env("YANDEX_STT_URL", YANDEX_STT), params={"lang": "ru-RU", "format": "lpcm", "sampleRateHertz": 16000}, headers={"Authorization": "Api-Key " + key})
    except httpx.HTTPError:
        raise CallError(f"Нет связи с {KEYS[service][0]}. Ключ проверится при первом звонке.") from None
    detail = r.text[:400].lower()
    if service == "gemini" and "location" in detail:
        raise CallError(explain(detail))
    if r.status_code in (401, 403) or service == "gemini" and r.status_code == 400:
        if service == "yandex" and r.status_code == 403:
            raise CallError("Ключ принят, но сервисному аккаунту нужна роль ai.speechkit-stt.user.")
        raise Refused(f"{KEYS[service][0]} не принял ключ.")
    if r.status_code == 429 or r.status_code >= 500:
        raise CallError(f"{KEYS[service][0]} сейчас перегружен, проверьте ключ через минуту.")
    return 0


# ---------- голоса из аккаунта ----------
def _gender(text) -> str:
    t = str(text or "").lower()
    return "f" if t.startswith("f") else "m" if t.startswith("m") else ""


async def fetch(service) -> int:
    """Спрашивает у сервиса русские голоса этого ключа. Денег за это не берут."""
    key, url = config.key_for(service), base(service)
    ask = {"cartesia": ("/voices", {"language": "ru", "limit": 100}, {"Authorization": "Bearer " + key, "Cartesia-Version": "2026-08-14"}),
           "inworld": ("/voices/v1/voices", {"filter": 'lang_code = "ru"', "pageSize": 200}, {"Authorization": "Basic " + key}),
           "fish": ("/model", {"self": "true", "page_size": 100}, {"Authorization": "Bearer " + key}),
           "eleven": ("/v1/voices", {}, {"xi-api-key": key})}.get(service)
    if not ask or not key:
        return 0
    try:
        async with client(service) as http:
            r = await http.get(url + ask[0], params=ask[1], headers=ask[2])
    except httpx.HTTPError:
        raise CallError(f"Нет связи с {NAMES[service]}.") from None
    if r.status_code != 200:
        raise (Refused if r.status_code in (400, 401, 403) else CallError)(error(service, r.status_code, r.text[:300]))
    try:
        data, out = r.json(), []
        for x in data.get("data") or data.get("voices") or data.get("items") or []:
            if service == "eleven" and x.get("category") == "premade" or service == "fish" and x.get("state") != "trained":
                continue
            tags = {str(t).lower() for t in x.get("tags") or []}
            gender = _gender(x.get("gender") or (x.get("labels") or {}).get("gender") or ("female" if "female" in tags else "male" if "male" in tags else "")) or "f"
            voice = x.get("id") or x.get("voiceId") or x.get("voice_id") or x.get("_id")
            name = str(x.get("displayName") or x.get("name") or x.get("title") or voice)[:40]
            note = str(x.get("tagline") or x.get("description") or "")[:80] or "без описания"
            if voice and f"{service}:{voice}" not in {v["id"] for v in BUILT[service]}:
                out.append(entry(service, str(voice), name, gender, note))
    except (ValueError, AttributeError, TypeError):
        raise CallError(f"{NAMES[service]} прислал непонятный список голосов.") from None
    store.set_setting("voices:" + service, out)
    load()
    return len(out)
