"""Пути, ключи и настройки по умолчанию."""
import hashlib
import json
import os
import random
from datetime import datetime
from pathlib import Path

from . import lexicon, profile

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("APP_DATA", ROOT / "data"))
VOICES = json.loads((Path(__file__).parent / "voices.json").read_text(encoding="utf-8"))
VOICE_BY_ID = {v["id"]: v for v in VOICES}

GEMINI_WS = ("wss://generativelanguage.googleapis.com/ws/"
             "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
ELEVEN_URL = "https://api.elevenlabs.io"
TUNNEL_URL = "https://api.aitunnel.ru/v1"

KEY_NAMES = {"gemini": "GEMINI_API_KEY", "tunnel": "AITUNNEL_API_KEY", "yandex": "YANDEX_API_KEY", "fish": "FISH_API_KEY", "inworld": "INWORLD_API_KEY",
             "cartesia": "CARTESIA_API_KEY", "eleven": "ELEVENLABS_API_KEY"}
MODELS = ["gemini-4-live", "gemini-live-1"]  # первая отвечает быстрее и точнее слышит цифры
# Она же отдаёт текст ответа со скоростью речи, и отдельный голос ждал бы каждое слово. Эта присылает весь текст за полсекунды (замер 19.12.2026)
FAST_MODEL = "gemini-3.8-live"

# Голоса AITUNNEL. Цена в рублях за миллион знаков. Остальные модели каталога, которые знают русский (Qwen, Eleven, Gemini TTS, Grok,
# HeyGen, MAI, Drama), готовят фразу 6–12 с и для разговора не годятся. gpt-audio-mini быстрая, но вместо чтения отвечает от себя
# Указания о стиле (instructions) не шлём: AITUNNEL берёт за их знаки столько же, сколько за текст, и короткая фраза дорожает в разы
TUNNEL_MODELS = {"gpt-4o-mini-tts": {"name": "GPT-4o mini TTS", "price": 3000}}
RETIRED = {"qwen-audio-3.1-tts-plus": "Qwen Audio 3.1 TTS Plus", "eleven-v4-turbo": "Eleven V4 Turbo"}   # убраны, но в старых расходах есть
STAND_VOICES = [
    {"id": f"tunnel:{model}:{voice}", "provider": "tunnel", "model": model, "voice": voice, "name": name, "gender": "m" if voice in ("cedar", "onyx", "ash", "echo", "verse", "ballad") else "f",
     "note": note, "top": False, "sample": "", "phone": "", "foreign_sample": False}
    for model, voice, name, note in [
        ("gpt-4o-mini-tts", "coral", "Корал", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "marin", "Марин", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "nova", "Нова", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "cedar", "Кедр", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "onyx", "Оникс", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "sage", "Сейдж", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "shimmer", "Шиммер", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "ash", "Эш", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "verse", "Верс", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "echo", "Эхо", "возможен лёгкий акцент"),
        ("gpt-4o-mini-tts", "ballad", "Баллад", "возможен лёгкий акцент")]]
# Распознавание речи. Цена: price — рублей за минуту звука, unit — (секунд в блоке, рублей за начатый блок).
# fast: текст готов за 0,1–0,4 с, поэтому робот отвечает уже на него. Остальные лишь перепроверяют Gemini, порядок — по проверке на записях звонков
STT_MODELS = {
    "yandex-stt": {"name": "Яндекс SpeechKit", "service": "yandex", "unit": (15, 0.16), "fast": True, "note": "слышит русские слова и числа точнее всех, робот отвечает уже на его текст"},
    "nova-3": {"name": "Deepgram Nova 3", "price": 1.04, "note": "точно слышит короткие фразы, шум не выдумывает"},
    "gpt-transcribe": {"name": "GPT Transcribe", "price": 0.9, "note": "хорошо слышит длинные фразы"},
    "grok-stt-2.0": {"name": "Grok STT 2", "price": 0.34, "note": "почти так же точно и втрое дешевле"},
    "scribe-v2": {"name": "ElevenLabs Scribe 2", "price": 0.74, "note": "подробный, иногда путает редкие слова"},
    "whisper-large-v3-turbo": {"name": "Whisper Turbo", "price": 0.04, "note": "самый дешёвый, на шуме может придумать слово"},
    "qwen-audio-3.1-asr-flash": {"name": "Qwen Audio 3.1", "price": 0.2, "prompt": True, "note": "дешёвый, отвечает за 2–3 секунды"}}
STREAM = {"yandex-stream": {"name": "Яндекс SpeechKit, поток", "service": "yandex"}}      # то же распознавание одним соединением на весь разговор
# Текстовые модели, которые ведут разговор вместо Gemini Live. Цена: рублей за 1000 токенов на входе и на выходе. По порядку: отказала первая — берём следующую.
# Замер 20.12.2026 на настоящем скрипте: первое слово через 0,1 с против 0,6–1 с у Gemini Live. Qwen 3.6 точнее понимает искажённые слова («трицетон» — триста тонн)
# и сама кладёт трубку. Цены Qwen 4 у Яндекса не нашли, считаем как у 3.6
MINDS = {"qwen3.6-35b-a3b": {"name": "Qwen 3.6 35B", "service": "yandex", "in": 0.2, "out": 0.3},
         "qwen4-35b-a3b": {"name": "Qwen 4 35B", "service": "yandex", "in": 0.2, "out": 0.3}}
BEST_EARS = ("yandex-stt", "nova-3")      # из чего выбираем сами, по порядку: что подключено, то и слушает
GPT = "gpt-4o-mini-tts"      # единственная модель AITUNNEL, которая успевает за живым разговором
# Короткие слова, с которых начинается ответ платного голоса. Они записаны заранее и звучат сразу, пока готовится остальное
ACKS = {"f": ["Хорошо.", "Поняла.", "Так.", "Ага.", "Да.", "Отлично."], "m": ["Хорошо.", "Понял.", "Так.", "Ага.", "Да.", "Отлично."]}
# Чем поддакивать, пока клиент долго рассказывает, и что сказать, если чужая система долго думает. Записываем заранее голосом кампании
NODS = ["Угу.", "Ага.", "Так.", "Ясно."]
WAIT = "Секунду, уточню информацию."
STALL = "Так, секундочку."      # связь с Gemini зависла: робот не молчит
VOICE_BY_ID.update({v["id"]: v for v in STAND_VOICES})
FREE_VOICE = {"f": "gemini:Kore", "m": "gemini:Charon"}   # на них разговор переходит, если деньги кончились


def voice(vid: str) -> dict:
    """Голос по номеру. Если его убрали из списка, говорит голос Google."""
    return VOICE_BY_ID.get(vid) or VOICE_BY_ID[FREE_VOICE["m"]]


def env(name: str, default: str = "") -> str:
    """Читает .env при каждом обращении: вставленный ключ работает без перезапуска."""
    if name in os.environ:
        return os.environ[name].strip()
    path = Path(os.environ.get("APP_ENV_FILE", ROOT / ".env"))
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return default
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() == name:
            return value.strip().strip("\"'") or default
    return default


def site_keys() -> dict:
    """Ключи из раздела «Ключи» в настройках. Пустая строка — ключ отключили, строку из .env тогда не берём."""
    try:
        return json.loads((DATA / "keys.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def set_site_key(provider: str, key: str | None):
    """Пустой ключ отключает сервис, None возвращает всё к строке из .env. Файл читает только сама программа."""
    keys = {k: v for k, v in {**site_keys(), provider: key}.items() if v is not None}
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = DATA / "keys.tmp"
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump(keys, f)
    tmp.replace(DATA / "keys.json")


def key_for(provider: str) -> str:
    """Вставленный на сайте ключ новее записанного в .env."""
    keys = site_keys()
    return keys[provider] if provider in keys else env(KEY_NAMES[provider])


def ear(m: dict) -> str:
    """Кто распознаёт речь в этом разговоре. Пусто — сам Gemini."""
    ready = [k for k, v in STT_MODELS.items() if key_for(v.get("service", "tunnel"))]
    want = m.get("ear") or ""
    return next((k for k in BEST_EARS if k in ready), "") if want == "auto" else want if want in ready else ""


NAME = "{имя}"      # в приветствии и плане это место занимает имя робота


def names(m: dict, gender: str) -> list:
    return [n.strip() for n in m["names_" + gender].split(",") if n.strip()]


def dress(m: dict, voice_id="", who="") -> dict:
    """Кампания, готовая к разговору: имя робота из списка под пол голоса. С одним и тем же человеком (who) имя всегда одно."""
    chosen = voice_id or m["voice"]
    have = names(m, voice(chosen)["gender"])
    name = have[int(hashlib.sha256(who.encode()).hexdigest(), 16) % len(have)] if who else random.choice(have)
    return {**m, "voice": chosen, "robot_name": name, **{k: m[k].replace(NAME, name) for k in ("greeting", "goal", "script", "knowledge", "objections", "style")}}


DEFAULT_MANAGER = {
    **profile.DEFAULT,
    "names_f": "Анна, Мария, Елена, Ольга, Дарья",      # имя робота выбирается само: список — по полу голоса
    "names_m": "Алексей, Дмитрий, Сергей, Андрей, Михаил",
    "company": "ЗерноТрейд",
    "role": "телефонный менеджер",
    "voice": "gemini:Charon",
    "model": MODELS[0],
    "greeting": "Здравствуйте! Меня зовут {имя}, компания «ЗерноТрейд», мы закупаем зерно. "
                "Удобно сейчас пару минут поговорить?",
    "goal": "Узнать, есть ли у хозяйства товар на продажу, и собрать по каждой культуре условия для "
            "коммерческого предложения: объём, цена, НДС, качество, хранение и состояние зерна, доставка или самовывоз.",
    "script": "1. Узнай, занимается ли хозяйство выращиванием или продажей зерна. Если нет, извинись и попрощайся.\n"
              "2. Спроси, есть ли сейчас товар на продажу.\n"
              "3. Если товара нет, спроси, когда планируют продавать и можно ли тогда перезвонить.\n"
              "4. Если товар есть, по каждой культуре узнай: культуру, объём в тоннах, цену за тонну, с НДС или без.\n"
              "5. Расспроси о самом зерне, по одному вопросу и своими словами. Какой класс? Этого ли года урожай, сколько уже лежит и где хранится? "
              "В каком оно состоянии: сухое ли, не греется ли, нет ли гнили, плесени, запаха или жучка? Что уже сказали сами, не переспрашивай.\n"
              "6. Узнай, самовывоз или доставка.\n"
              "7. Если говорят «перезвоните вечером», уточни удобное время.\n"
              "8. Коротко повтори всё, что записал, и дождись подтверждения. Только потом прощайся.",
    "knowledge": "Закупаем пшеницу, ячмень, кукурузу, подсолнечник.\n"
                 "Цены в разговоре называют в тысячах: «пятнадцать» и «пятнадцать двести» значит 15 000 и 15 200 ₽ за тонну.\n"
                 "Точную цену закупки называет менеджер после расчёта. Сам цену закупки не называй.",
    "objections": "«Цена низкая» — спроси, какая цена была бы интересна, и запиши её.\n"
                  "«Откуда у вас мой номер?» — честно скажи, что уточнит менеджер, и предложи больше не звонить.\n"
                  "«Нет времени» — предложи перезвонить и спроси, когда удобно.",
    "style": "Спокойно и по-деловому, но по-человечески. Короткие фразы, разговорные слова, без канцелярита.",
    "pause_ms": 300,
    "silence_hangup_s": 10,
    "mind": "auto",       # кто сочиняет ответ: auto — быстрая текстовая модель, если она подключена, gemini — всегда Gemini Live
    "ear": "auto",        # распознавание речи: auto — лучшее из подключённых, пусто — только Gemini
    "room": "room",       # что слышно в трубке, когда все молчат
    "tempo": "auto",      # темп речи: auto — подстраивается под собеседника, дальше tempo.MODES
    "nods": True,         # «угу», пока клиент долго рассказывает и пока робот придумывает ответ
}

RULES = """Ты — {robot_name}, {role} компании «{company}». Идёт живой телефонный разговор на русском языке. Сегодня {today}.

НАЧАЛО РАЗГОВОРА
Человек снял трубку, и ты только что произнёс: «{greeting}» Не здоровайся и не представляйся второй раз, сразу отвечай на его слова.

ЦЕЛЬ ЗВОНКА
{goal}

ПЛАН РАЗГОВОРА
{script}
{forks}
ЧТО НУЖНО УЗНАТЬ ПО КАЖДОЙ ПОЗИЦИИ ({item_name})
{collect}

ЧТО ТЫ ЗНАЕШЬ
{knowledge}
{person}{contact}{tools}
ОТВЕТЫ НА ВОЗРАЖЕНИЯ
{objections}

МАНЕРА РЕЧИ
{style}
{sounds}
ЖИВАЯ РЕЧЬ
- Сначала в двух-трёх словах отзовись на то, что услышал, потом спрашивай. Каждый раз по-другому: не начинай два ответа подряд одинаково и не хвали каждую реплику.
- Подстраивайся под собеседника. Торопится — говори короче. Рассказывает — не торопи и цепляйся за детали. Ответил сразу на несколько вопросов — не задавай их снова.
- Просят говорить медленнее или не успевают за тобой — коротко извинись и скажи последнюю мысль ещё раз, проще. Темп речи сменится сам.
- Повторяй за человеком только цифры и договорённости, а не всю фразу.
- Цены и количество называй так, как говорят вслух: «пятнадцать двести за тонну», «сорок тонн».

ПРАВИЛА, КОТОРЫЕ НЕЛЬЗЯ НАРУШАТЬ
- Говори одну-две короткие фразы за раз и задавай один вопрос за раз. Без списков и без разметки.
- Говори о себе в {gender}. Имя {robot_name} — твоё, собеседника так не называй.
- Если тебя перебили, сразу переключись на то, что сказал человек. Не начинай фразу заново.
- Не выдумывай. Если чего-то не знаешь, скажи, что уточнит менеджер.
{heard}
- Числа, цены и имена переспроси, если расслышал неуверенно. После двух неудачных попыток скажи, что уточнит менеджер, и иди дальше.
- Если человек исправил одну позицию, остальные не меняй.{odd}
- На вопрос, робот ли ты, отвечай честно: да, голосовой помощник компании.
- Если просят больше не звонить, извинись, пообещай не звонить и попрощайся.
- Произноси только слова для собеседника. Действия, звуки и ремарки вслух не описывай. Не объявляй, что звонок завершён.
- Если ответил автоответчик, голосовая почта или робот, ничего не говори и сразу вызови end_call с причиной «автоответчик».{acks}
- Когда разговор закончен или собеседник попрощался, коротко попрощайся и в том же ответе вызови функцию end_call. Без этого вызова трубка не повесится."""


BY_SOUND = ("- В квадратных скобках приходят служебные пометки: точная расшифровка прошлой реплики, что тебя перебили или что слов было не разобрать. Вслух их не упоминай. "
            "Расшифровке верь больше, чем слуху, и молча поправь то, что записал.")
# Робот получает не звук, а распознанный текст: в нём бывает мало знаков препинания и попадаются созвучные слова
BY_TEXT = ("- В квадратных скобках приходят служебные пометки, вслух их не упоминай.\n- Слова собеседника приходят тебе текстом после распознавания речи: без знаков препинания и иногда с похожим по звуку словом не к месту. "
           "Такое слово сравни на слух с тем, что тебе нужно узнать: «без азс» и «без мтс» — это «без НДС», «есть але» — «есть овёс», «трицетон» — «триста тонн». "
           "Понимай по смыслу разговора и ничего не говори об ошибках в тексте. Если без этого слова непонятно, о чём речь, переспроси коротко.")


def plain(n) -> str:
    return f"{n:,}".replace(",", " ").replace(".", ",")


def usual(col) -> str:
    """Обычные пределы числа словами: «от 3 000 до 100 000»."""
    return " ".join(f"{word} {plain(col[k])}" for word, k in (("от", "low"), ("до", "high")) if col.get(k) is not None) if col["type"] == "number" else ""


ODD = ("\n- Если названное число выходит за обычные пределы, ты, скорее всего, ослышался или речь о других единицах. Один раз переспроси, назвав число и единицы: "
       "«Сто рублей за тонну, верно?» Подтвердят — принимай как есть.")


def system_prompt(m: dict, contact: dict | None = None, history=(), catalogs=False, by_text=False) -> str:
    def ask(columns, optional):
        return "\n".join(f"- {c['name']}" + (f": {', '.join(c['options'])}" if c["options"] else "") +
                         (f" (обычно {usual(c)})" if usual(c) else "") + (f". {c['hint']}" if c["hint"] and c["type"] == "text" else "") + ("" if c["required"] else f" ({optional})") for c in columns)
    collect = ask(m["columns"], "спроси один раз, не настаивай")
    person = f"\nЧТО УЗНАТЬ ОДИН РАЗ ЗА РАЗГОВОР\n{ask(m['fields'], 'если скажут')}\n" if m.get("fields") else ""
    about = ""
    if contact:
        about = f"\nКОМУ ЗВОНИШЬ\n{contact['name'] or 'Имя неизвестно'}. {contact['note']}\n"
        for h in history:
            about += f"Говорили {datetime.fromtimestamp(h['started'], profile.tz_of(m['timezone'])):%d.%m.%Y}: {h['stage']}. {h['summary'] or h['reason']}\n"
        if contact["summary"] and not history:
            about += f"Прошлый разговор: {contact['summary']}\n"
        if history:
            about += "Вы уже разговаривали: не спрашивай заново то, что известно, а уточни, не изменилось ли.\n"
    tools = ""
    if any(a["enabled"] for a in m["actions"]):
        tools = ("\nВНЕШНИЕ СИСТЕМЫ\nПеред вызовом любой функции, кроме end_call, скажи: «Секунду, уточню информацию». "
                 "Говори, что запись или заявка оформлена, только если функция вернула ok и номер. Номер назови вслух.\n")
    if catalogs:
        tools += ("\nСПРАВОЧНИКИ\nНа вопросы о ценах, наличии и условиях сначала вызови search_catalog и отвечай только тем, что нашлось. "
                  "Не нашлось — скажи, что уточнит менеджер.\n")
    forks = "".join(f"- Если так: {b['when']}. Тогда: {b['then']}.\n" for b in m.get("branches", []))
    who = voice(m["voice"])
    short = ACKS[who["gender"]] if who["provider"] == "tunnel" else []
    acks = ("\n- Каждый ответ, кроме прощания, начинай с одного короткого слова отдельным предложением, строго одного из этих: "
            f"{' '.join(short)} Выбирай по смыслу и не повторяй подряд одно и то же. "
            "Сразу за ним одна короткая фраза, обычно не длиннее семи слов: собеседник ждёт, пока её озвучат.") if short else ""
    class Safe(dict):
        def __missing__(self, key):
            return ""
    gender = "мужском роде: «понял», «записал»" if who["gender"] == "m" else "женском роде: «поняла», «записала»"
    return RULES.format_map(Safe({k: str(v).strip() or "—" for k, v in m.items()}, gender=gender, role=m.get("role", "").strip() or DEFAULT_MANAGER["role"], forks="\nРАЗВИЛКИ\n" + forks if forks else "",
                                today=datetime.now(profile.tz_of(m["timezone"])).strftime("%d.%m.%Y, %H:%M"),
                                collect=collect, sounds=lexicon.guide(m["say"]) if who["provider"] == "gemini" and m.get("say") else "", person=person, contact=about, tools=tools, acks=acks, heard=BY_TEXT if by_text else BY_SOUND,
                                odd=ODD if any(usual(c) for c in m["columns"] + m.get("fields", [])) else ""))
