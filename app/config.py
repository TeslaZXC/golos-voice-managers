"""Пути, ключи и настройки по умолчанию."""
import hashlib
import json
import os
import random
from datetime import datetime
from pathlib import Path

from . import profile

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("APP_DATA", ROOT / "data"))
VOICES = json.loads((Path(__file__).parent / "voices.json").read_text(encoding="utf-8"))
VOICE_BY_ID = {v["id"]: v for v in VOICES}

GEMINI_WS = ("wss://generativelanguage.googleapis.com/ws/"
             "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
ELEVEN_URL = "https://api.elevenlabs.io"
TUNNEL_URL = "https://api.aitunnel.ru/v1"

KEY_NAMES = {"gemini": "GEMINI_API_KEY", "tunnel": "AITUNNEL_API_KEY", "yandex": "YANDEX_API_KEY", "inworld": "INWORLD_API_KEY",
             "cartesia": "CARTESIA_API_KEY", "eleven": "ELEVENLABS_API_KEY"}
MODELS = ["gemini-4-live", "gemini-live-1"]  # первая отвечает быстрее и точнее слышит цифры
# Она же отдаёт текст ответа со скоростью речи, и отдельный голос ждал бы каждое слово. Эта присылает весь текст за полсекунды (замер 19.12.2026)
FAST_MODEL = "gemini-3.8-live"

# Голоса Google, GPT и Fish Audio убраны 20.12.2026, но в старых звонках и расходах их имена остаются: модель — (название, кому платили)
RETIRED = {"qwen-audio-3.1-tts-plus": ("Qwen Audio 3.1 TTS Plus", "tunnel"), "eleven-v4-turbo": ("Eleven V4 Turbo", "tunnel"), "gpt-4o-mini-tts": ("GPT-4o mini TTS", "tunnel"),
           "s3-pro": ("Fish Audio S3 Pro", "fish"), "s3-pro-free": ("Fish Audio S3 Pro, бесплатный", "fish")}
RETIRED_VOICES = {"gemini": "голос Google", "tunnel": "голос GPT", "fish": "голос Fish Audio"}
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
# Текстовые модели, которые ведут разговор вместо Gemini Live. Цена: рублей за 1000 токенов на входе, повторно прочитанных (cached) и на выходе.
# Замер 20.12.2026 на словах настоящих клиентов, до первой фразы вместе с заметками: Qwen 0,2–0,3 с, DeepSeek 0,9 с, зато он дешевле вдесятеро.
# Цены Qwen 4 у Яндекса не нашли, считаем как у 3.6. AITUNNEL точную цену присылает с каждым ответом
MINDS = {"qwen3.6-35b-a3b": {"name": "Qwen 3.6 35B", "service": "yandex", "in": 0.2, "cached": 0.05, "out": 0.3},
         "qwen4-35b-a3b": {"name": "Qwen 4 35B", "service": "yandex", "in": 0.2, "cached": 0.05, "out": 0.3},
         "deepseek-v4-flash": {"name": "DeepSeek V4 Flash", "service": "tunnel", "in": 0.011, "cached": 0.003, "out": 0.022}}
MIND_MODES = {"auto": ["qwen3.6-35b-a3b", "qwen4-35b-a3b"], "thrifty": ["deepseek-v4-flash", "qwen3.6-35b-a3b", "qwen4-35b-a3b"], "gemini": []}      # по порядку: отказала первая — берём следующую
BEST_EARS = ("yandex-stt", "nova-3")      # из чего выбираем сами, по порядку: что подключено, то и слушает
# Чем поддакивать, пока клиент долго рассказывает, и что сказать, если чужая система долго думает. Записываем заранее голосом кампании
NODS = ["Угу.", "Ага.", "Так.", "Ясно."]
WAIT = "Секунду, уточню информацию."
STALL = "Так, секундочку."      # связь с Gemini зависла: робот не молчит
DEFAULT_VOICE = {"f": "yandex:sofia:casual", "m": "yandex:denis:casual"}


def voice(vid: str) -> dict:
    """Голос по номеру. Если его убрали из списка, говорит обычный."""
    return VOICE_BY_ID.get(vid) or VOICE_BY_ID[DEFAULT_VOICE["f"]]


def voice_name(vid: str) -> str:
    """Имя голоса для журнала: у старых звонков голоса может уже не быть."""
    service, _, name = vid.partition(":")
    if vid in VOICE_BY_ID:
        return VOICE_BY_ID[vid]["name"]
    was = RETIRED_VOICES.get(service, "—")
    return f"{name}, {was}" if service == "gemini" else was[:1].upper() + was[1:]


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
    "voice": DEFAULT_VOICE["f"],
    "model": MODELS[0],
    "greeting": "Здравствуйте! Меня зовут {имя}, компания «ЗерноТрейд», мы закупаем зерно. "
                "Удобно сейчас пару минут поговорить?",
    "goal": "Узнать, есть ли у хозяйства зерно на продажу и на каких условиях.",
    "script": "1. Узнай, есть ли сейчас зерно на продажу. Зерном не занимаются — извинись и попрощайся. Товара нет — спроси, когда будет и можно ли тогда перезвонить.\n"
              "2. Спроси, какие культуры есть, сколько тонн и почём, с НДС или без.\n"
              "3. Спроси о самом зерне: какой класс, какого года урожай, где лежит, сухое ли, нет ли гнили, запаха или жучка.\n"
              "4. Спроси, самовывоз или доставка.\n"
              "5. Один раз коротко повтори итог и спроси, верно ли. Подтвердили — попрощайся.",
    "knowledge": "Закупаем пшеницу, ячмень, овёс, кукурузу, подсолнечник.\n"
                 "Цены называют в тысячах: «пятнадцать» и «пятнадцать двести» — это 15 000 и 15 200 ₽ за тонну.\n"
                 "Точную цену закупки после расчёта назовёт менеджер. Сам её не называй.",
    "objections": "«Цена низкая» — спроси, какая цена была бы интересна, и запиши её.\n"
                  "«Откуда у вас мой номер?» — честно скажи, что уточнит менеджер, и предложи больше не звонить.\n"
                  "«Нет времени» — предложи перезвонить и спроси, когда удобно.",
    "style": "Спокойно и по-деловому, но по-человечески. Короткие фразы, разговорные слова, без канцелярита.",
    "pause_ms": 300,
    "silence_hangup_s": 10,
    "mind": "auto",       # кто сочиняет ответ: auto — самая быстрая модель, thrifty — самая дешёвая, gemini — всегда Gemini Live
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
- Если ответил автоответчик, голосовая почта или робот, ничего не говори и сразу вызови end_call с причиной «автоответчик».
- Когда разговор закончен или собеседник попрощался, коротко попрощайся и в том же ответе вызови функцию end_call. Без этого вызова трубка не повесится."""


BY_SOUND = ("- В квадратных скобках приходят служебные пометки: точная расшифровка прошлой реплики, что тебя перебили или что слов было не разобрать. Вслух их не упоминай. "
            "Расшифровке верь больше, чем слуху, и молча поправь то, что записал.")
BY_TEXT = ("- В квадратных скобках приходят служебные пометки, вслух их не упоминай.\n- Слова собеседника приходят тебе текстом после распознавания речи: без знаков препинания и иногда с похожим по звуку словом не к месту. "
           "Такое слово сравни на слух с тем, что тебе нужно узнать: «без азс» и «без мтс» — это «без НДС», «есть але» — «есть овёс», «трицетон» — «триста тонн». "
           "Понимай по смыслу разговора и ничего не говори об ошибках в тексте. Если без этого слова непонятно, о чём речь, переспроси коротко.")
# Быстрая модель читает задание заново на каждую реплику и берёт за это деньги, поэтому её задание короткое, а сказанное раньше
# хранит памятка (notes.py). Постоянное стоит в начале, без минут: одинаковое начало сервис читает быстрее
BRIEF = """Ты — {robot_name}, {role} компании «{company}», говоришь по телефону. Сегодня {day}. Ты уже поздоровался и представился.
Цель: {goal}

ПЛАН
{script}
{forks}
ЧТО УЗНАТЬ О КАЖДОЙ ПОЗИЦИИ ({item_name})
{collect}
{person}{contact}{tools}
ЧТО ТЫ ЗНАЕШЬ
{knowledge}

ВОЗРАЖЕНИЯ
{objections}

КАК ОТВЕЧАТЬ
Сначала заметки: всё новое из его слов, в угловых скобках. Он их не слышит. О каждой позиции отдельно: <Рожь: {sample}>. Сразу обо всём — <Все: …>. Не знает — «не знает». Нового нет — <>. Чего он не говорил, не пиши.
Потом вслух: одна-две короткие разговорные фразы без списков и один вопрос.

ПРАВИЛА
- В памятке — что уже известно и что осталось. Спрашивай только оставшееся. Сказанное не переспрашивай, даже другими словами. Узнал всё — повтори итог.
- Спрашивай сразу обо всех позициях и близкое вместе: «Какой класс и какого года рожь и горох?» Общий ответ («всё сухое») относится ко всем позициям.
- Его слова распознаны автоматически, бывают созвучные: «без азс» — «без НДС», «трицетон» — «триста тонн», «есть але» — «есть овёс», «сам волос» — «самовывоз». Понимай по смыслу и молчи об этом. Непонятно — коротко переспроси.{odd}
- Отзывайся каждый раз по-другому, повторяй только новые цифры. Сердится — извинись и говори короче.
- {style} О себе говори в {gender}. {robot_name} — это ты, не он.
- Не выдумывай: чего не знаешь, уточнит менеджер. Спросят, робот ли ты, — честно: да, голосовой помощник.
- Просят не звонить — извинись, пообещай не звонить и попрощайся.
- Прощаясь, допиши <конец: договорились>, иначе трубка не повесится. Пока ждёшь ответа, этого не пиши. Автоответчик или другой робот — только <конец: автоответчик>."""


def plain(n) -> str:
    return f"{n:,}".replace(",", " ").replace(".", ",")


def usual(col) -> str:
    """Обычные пределы числа словами: «от 3 000 до 100 000»."""
    return " ".join(f"{word} {plain(col[k])}" for word, k in (("от", "low"), ("до", "high")) if col.get(k) is not None) if col["type"] == "number" else ""


ODD = ("\n- Если названное число выходит за обычные пределы, ты, скорее всего, ослышался или речь о других единицах. Один раз переспроси, назвав число и единицы: "
       "«Сто рублей за тонну, верно?» Подтвердят — принимай как есть.")


ODD_BRIEF = " Число вне обычных пределов один раз переспроси вместе с единицами: «Пятьсот рублей за тонну, верно?»"


def system_prompt(m: dict, contact: dict | None = None, history=(), catalogs=False, by_text=False, brief=False) -> str:
    """Задание. brief — короткое, для быстрой текстовой модели, иначе подробное, для Gemini Live. by_text — слова собеседника придут текстом, а не звуком."""
    def ask(columns, optional):
        return "\n".join(f"- {c['name']}" + (f": {', '.join(c['options'])}" if c["options"] else "") +
                         (f" (обычно {usual(c)})" if usual(c) else "") + (f". {c['hint']}" if c["hint"] and c["type"] == "text" else "") + ("" if c["required"] or not optional else f" ({optional})") for c in columns)
    collect = ask(m["columns"], "" if brief else "спроси один раз, не настаивай")
    fields = m.get("fields") or []
    person = f"\nЧТО УЗНАТЬ ОДИН РАЗ ЗА РАЗГОВОР\n{ask(fields, 'если скажут')}\n" if fields else ""
    if brief:      # необязательного о человеке не спрашиваем: скажет сам — попадёт в карточку из расшифровки
        must = [c for c in fields if c["required"]]
        person = f"\nЧТО УЗНАТЬ О САМОМ ЧЕЛОВЕКЕ (заметка <Разговор: …>)\n{ask(must, '')}\n" if must else ""
    kinds = {c["type"]: f"{c['name'].split(',')[0]}={c['options'][0] if c['options'] else '40'}" for c in reversed(m["columns"][1:]) if c["type"] in ("number", "choice")}
    sample = "; ".join(kinds[k] for k in ("number", "choice") if k in kinds) or "…"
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
        tools = (f"\nВНЕШНИЕ СИСТЕМЫ\nПеред вызовом любой функции{'' if brief else ', кроме end_call,'} скажи: «Секунду, уточню информацию». "
                 "Говори, что запись или заявка оформлена, только если функция вернула ok и номер. Номер назови вслух.\n")
    if catalogs:
        tools += ("\nСПРАВОЧНИКИ\nНа вопросы о ценах, наличии и условиях сначала вызови search_catalog и отвечай только тем, что нашлось. "
                  "Не нашлось — скажи, что уточнит менеджер.\n")
    forks = "".join((f"- {b['when']} — {b['then'][:1].lower() + b['then'][1:]}.\n" if brief else f"- Если так: {b['when']}. Тогда: {b['then']}.\n") for b in m.get("branches", []))
    who, now = voice(m["voice"]), datetime.now(profile.tz_of(m["timezone"]))

    class Safe(dict):
        def __missing__(self, key):
            return ""
    gender = "мужском роде: «понял», «записал»" if who["gender"] == "m" else "женском роде: «поняла», «записала»"
    return (BRIEF if brief else RULES).format_map(Safe(
        {k: str(v).strip() or "—" for k, v in m.items()}, gender=gender, role=m.get("role", "").strip() or DEFAULT_MANAGER["role"], forks="\nРАЗВИЛКИ\n" + forks if forks else "",
        today=now.strftime("%d.%m.%Y, %H:%M"), day=now.strftime("%d.%m.%Y"), sample=sample, collect=collect, person=person, contact=about, tools=tools, heard=BY_TEXT if by_text else BY_SOUND,
        odd=(ODD_BRIEF if brief else ODD) if any(usual(c) for c in m["columns"] + m.get("fields", [])) else ""))
