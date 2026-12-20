"""Быстрая текстовая модель вместо Gemini Live и потоковое распознавание: скорость, цена и что бывает, когда они ломаются."""
import asyncio
import json
import time

import pytest

from app import config, mind, notes, spend, store, stream, stt
from tests import fakes
from tests.conftest import VOICE
from tests.test_app import last_call, put, run
from tests.test_quick import by_turn, said
from tests.test_spend import freq
from tests.test_tz import swap_talk

SOFIA = "yandex:sofia:casual"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("YANDEX_API_KEY", "SECRET-Y")
    monkeypatch.setenv("YANDEX_LLM_URL", "http://127.0.0.1:8973/llm")
    put(ear="auto", voice=SOFIA, nods=False)


@pytest.fixture
def flow(monkeypatch):
    monkeypatch.setenv("YANDEX_STREAM_URL", "127.0.0.1:8974")


def spoken():
    return [x["body"]["text"] for x in fakes.VOICES["said"] if x["service"] == "yandex"]


def talk_of(n=-1):
    """Что модель получила вместе с последним вопросом, без задания."""
    return [(x["role"], x["content"]) for x in fakes.MIND["asked"][n]["messages"][1:]]


# ---------- разговор ----------
def test_text_model_answers_and_gemini_stays_out():
    fakes.YANDEX["text"] = by_turn("пшеница есть", "сорок тонн")
    _, audio = run([(2.5, 3.2), (6.2, 7.0)], timeout=10)
    assert not fakes.GEMINI["models"] and len(fakes.MIND["asked"]) == 2
    body = fakes.MIND["asked"][0]
    assert body["model"] == "gpt://folder/qwen3.6-35b-a3b/latest" and body["reasoning_effort"] == "none" and "Сначала заметки" in body["messages"][0]["content"] and "tools" not in body      # о конце разговора модель пишет в ответе: так задание короче
    greeting = store.get_manager()["greeting"].replace("{имя}", last_call()["config"]["robot_name"])
    assert talk_of() == [("assistant", greeting), ("user", "пшеница есть"), ("assistant", "Понял, пшеница. Какой объём в тоннах?"), ("user", "сорок тонн")]
    assert said() == ["пшеница есть", "сорок тонн"] and said("bot")[1:] == ["Понял, пшеница. Какой объём в тоннах?", "Записал, сорок тонн. По какой цене?"]
    assert spoken()[1:] == ["Понял, пшеница. Какой объём в тоннах?", "Записал, сорок тонн. По какой цене?"]      # ответ целиком: Яндекс берёт деньги за запрос
    m = last_call()["metrics"]
    assert m["mind"] == "qwen3.6-35b-a3b" and max(m["think_ms"]) < 400 and abs(freq(audio[-48000:]) - 550) < 3


def test_every_answer_is_paid_and_seen_in_spending():
    fakes.YANDEX["text"] = "пшеница есть"
    run([(2.5, 3.2)], timeout=6)
    rows = [dict(r) for r in store._run("SELECT * FROM spend WHERE kind='think'")]
    assert len(rows) == 1 and rows[0]["rub"] == pytest.approx((2000 * 0.2 + 20 * 0.3) / 1000)      # точное число токенов пришло с ответом
    yandex = next(n for n in spend.summary()["nets"] if n["id"] == "yandex")
    assert yandex["kinds"]["think"] == rows[0]["rub"] and {"think", "voice", "hear"} <= {x["what"] for x in yandex["models"]}
    assert spend.summary()["limited"] == pytest.approx(yandex["today"] - rows[0]["rub"]) and spend.of_call(last_call()["id"]) > rows[0]["rub"]
    for _ in range(40):      # ответы не съедают лимит на голос: без них разговор повёл бы Gemini, а он дороже
        spend.think("qwen3.6-35b-a3b", 2, "x")
    assert not spend.blocked("x", 1, "yandex")


def test_repeated_reading_is_cheaper():
    """Начало задания у всех реплик одинаковое, и Яндекс читает его со скидкой: это видно в цене."""
    fakes.YANDEX["text"], fakes.MIND["cached"] = "пшеница есть", 1500
    run([(2.5, 3.2)], timeout=6)
    assert store._run("SELECT rub FROM spend WHERE kind='think'", one=True)["rub"] == pytest.approx((500 * 0.2 + 1500 * 0.05 + 20 * 0.3) / 1000)


def test_thrifty_mode_asks_the_cheapest_model():
    put(mind="thrifty")
    fakes.YANDEX["text"] = "пшеница есть"
    run([(2.5, 3.2)], timeout=7)
    r = store._run("SELECT * FROM spend WHERE kind='think'", one=True)
    assert fakes.MIND["asked"][0]["model"] == "deepseek-v4-flash" and r["rub"] == 0.015 and r["exact"] and last_call()["metrics"]["mind"] == "deepseek-v4-flash"
    assert spend.balance()["rub"] == 499.985 and len(said("bot")) == 2
    fakes.MIND.update(asked=[], fail=500)      # дешёвая отказала: отвечают модели Яндекса, а потом Gemini
    run([(2.5, 3.2)], timeout=8)
    assert [x["model"].split("/")[-2] if "/" in x["model"] else x["model"] for x in fakes.MIND["asked"]][-1].startswith("qwen") and len(said("bot")) == 2


def test_notes_are_kept_and_not_spoken():
    """Сказал всё одной фразой: робот записал это себе, вслух заметки не звучат, а в следующий вопрос уходит памятка."""
    fakes.YANDEX["text"] = by_turn("овёс третий класс триста тонн по двенадцать тысяч с ндс", "самовывоз")
    fakes.MIND["answers"] = ["<Овёс: Объём=300; Цена=12000; НДС=Включён; Класс=3> Записал. Вывезете сами или доставить?", "<Овёс: Отгрузка=Самовывоз> Понял. Где лежит?"]
    run([(2.5, 3.2), (6.2, 7.0)], timeout=10)
    assert said("bot")[1:] == ["Записал. Вывезете сами или доставить?", "Понял. Где лежит?"] and not any("<" in x for x in spoken())
    first, second = talk_of(0)[-1][1], talk_of(1)[-1][1]
    assert "Памятка" not in first and second.startswith("самовывоз\n[Памятка. Известно: Овёс — Объём 300") and "третий" not in second.split("Осталось узнать")[1] and "Объём" not in second.split("Осталось узнать")[1]
    assert talk_of(1)[-2][1].startswith("<Овёс: Объём=300")      # свои заметки модель видит и дальше пишет так же


def test_long_talk_costs_the_same():
    """Модель получает последние реплики, а не весь разговор: старое хранит памятка."""
    lines = [{"who": ("bot", "user")[i % 2], "text": f"реплика {i}"} for i in range(40)]
    m = mind.Mind("qwen3.6-35b-a3b", lambda: "Ты робот", lambda: (lines, None), [], memo=notes.Notes(config.DEFAULT_MANAGER))
    assert [x["content"] for x in m.recent(lines)] == [f"реплика {i}" for i in range(32, 40)]


def test_goodbye_hangs_up_by_itself():
    fakes.YANDEX["text"] = "да всё верно"
    fakes.MIND["answers"] = ["Спасибо, менеджер вам позвонит. До свидания!"]      # попрощалась, а трубку положить забыла
    events, _ = run([(2.5, 3.2)], timeout=12)
    assert events[-1]["type"] == "ended" and last_call()["reason"] == "Разговор завершил робот" and said("bot")[-1].endswith("До свидания!")


def test_hanging_up_without_goodbye_is_not_polite():
    fakes.YANDEX["text"] = "до свидания"
    fakes.MIND["answers"] = ["<конец: всё собрано>"]
    run([(2.5, 3.2)], timeout=12)
    assert len(fakes.MIND["asked"]) == 2 and mind.AGAIN in talk_of()[-1][1]      # просим сказать хоть что-то
    assert said("bot")[-1] == "Спасибо за разговор, до свидания!" and last_call()["metrics"]["robot_reason"] == "всё собрано"


def test_question_does_not_hang_up():
    """Модель поставила «конец» вместе с вопросом: ждём ответа, трубку не кладём."""
    fakes.YANDEX["text"] = by_turn("всё сказал", "да верно")
    fakes.MIND["answers"] = ["Итак, овёс, триста тонн. Всё верно? <конец: договорились>", "Спасибо, до свидания! <конец: договорились>"]
    events, _ = run([(2.5, 3.2), (7.5, 8.2)], timeout=14)
    assert said() == ["всё сказал", "да верно"] and events[-1]["type"] == "ended" and last_call()["metrics"]["robot_reason"] == "договорились"


def test_answering_machine_gets_no_words():
    fakes.YANDEX["text"] = "здравствуйте вы позвонили в компанию"
    fakes.MIND["answers"] = ["<конец: автоответчик>"]
    run([(2.5, 3.2)], timeout=10)
    assert len(said("bot")) == 1 and last_call()["metrics"]["robot_reason"] == "автоответчик" and len(fakes.MIND["asked"]) == 1


def test_robot_does_not_call_the_person_by_its_own_name():
    fakes.YANDEX["text"] = "пшеница есть"
    put(names_f="Ольга")
    fakes.MIND["answers"] = ["Спасибо, Ольга! Сколько тонн?"]
    run([(2.5, 3.2)], timeout=6)
    assert said("bot")[-1] == "Спасибо! Сколько тонн?"


def test_noise_repeats_the_question_without_the_model():
    """Стук оборвал робота: он повторяет последний вопрос сам, а не говорит «не расслышала» и не платит за ответ."""
    fakes.VOICES["ms"] = 2500
    fakes.YANDEX["text"] = by_turn("пшеница есть", "")
    run([(2.5, 3.2), (4.4, 4.9)], timeout=10)
    assert len(fakes.MIND["asked"]) == 1 and said() == ["пшеница есть"] and last_call()["metrics"]["again"] == 1
    assert said("bot")[1:] == ["Понял, пшеница. Какой объём в тоннах?", "Понял, пшеница. Какой объём в тоннах?"] or said("bot")[-1] == "Какой объём в тоннах?"


def test_answer_waits_for_the_end_of_thought_but_is_ready():
    """«Объём сорок» — похоже, не всё: звук ждёт, а модель уже подумала. Договорил — отвечаем на всю фразу, первый ответ никто не слышал."""
    fakes.YANDEX["text"] = by_turn("объём сорок")
    run([(2.5, 3.3)], timeout=6)
    alone = last_call()["metrics"]["server_ms"][0]
    assert 880 <= alone <= 1200 and len(fakes.MIND["asked"]) == 1, alone
    fakes.MIND["asked"].clear()
    fakes.YANDEX.update(text=by_turn("объём сорок", "пять тонн"), sent=[])
    run([(2.5, 3.3), (3.96, 4.7)], timeout=8)
    assert said() == ["объём сорок пять тонн"] and talk_of()[-1] == ("user", "объём сорок пять тонн") and len(said("bot")) == 2


def test_person_goes_on_before_the_answer_sounds():
    """Ответ готов и ждёт озвучки, а человек продолжил: поверх него робот не говорит."""
    fakes.VOICES["wait"] = lambda n: 0 if n < 2 else 0.8
    fakes.YANDEX["text"] = by_turn("есть пшеница", "и ячмень")
    run([(2.5, 3.2), (3.9, 4.6)], timeout=9)
    assert said() == ["есть пшеница и ячмень"] and len(said("bot")) == 2
    assert [x[1] for x in talk_of() if x[0] == "user"] == ["есть пшеница и ячмень"] and not last_call()["transcript"][0].get("cut")


def test_interrupted_answer_is_remembered():
    fakes.VOICES["ms"] = 4000
    fakes.YANDEX["text"] = by_turn("пшеница есть", "подождите")
    run([(4.0, 4.6), (6.8, 7.8)], timeout=12)
    assert last_call()["transcript"][2]["cut"] and talk_of()[-1][1].endswith("подождите") and "перебили" in talk_of()[-1][1]
    log = [{"who": "bot", "text": "Какая цена?", "cut": True}, {"who": "user", "text": "стойте"}, {"who": "api", "text": "Справочник: 15 000"}, {"who": "user", "text": " "}]
    assert mind.history(log) == [{"role": "assistant", "content": "Какая цена?"}, {"role": "user", "content": "[Перебил тебя] стойте"},
                                 {"role": "user", "content": "[Ответ системы] Справочник: 15 000"}]
    assert len(mind.merged(mind.history(log))) == 2


def test_external_system_answers_through_the_model():
    act = {"key": "free_slots", "name": "Свободные дни", "enabled": True, "method": "GET", "url": "demo://slots", "auth": "", "when": "Нужен день", "params": []}
    put(actions=[act])
    fakes.YANDEX["text"] = "когда приедете"
    fakes.MIND["answers"] = [("Секунду, уточню информацию.", "free_slots", {}), "Есть завтра и послезавтра. Что удобнее?"]
    run([(2.5, 3.2)], timeout=8)
    last = fakes.MIND["asked"][-1]["messages"]
    assert [x["role"] for x in last[-3:]] == ["user", "assistant", "tool"] and last[-2]["tool_calls"][0]["function"]["name"] == "free_slots" and "free_days" in last[-1]["content"]
    assert "Что удобнее?" in " ".join(said("bot")) and any(x["who"] == "api" for x in last_call()["transcript"])
    put(actions=[])


# ---------- когда модель подводит ----------
def test_broken_model_gives_way_to_gemini():
    fakes.MIND["fail"] = 500
    fakes.YANDEX["text"] = by_turn("пшеница есть", "сорок тонн")
    events, _ = run([(2.5, 3.2), (7, 7.8)], timeout=12)
    asked = [x["model"].split("/")[-2] for x in fakes.MIND["asked"]]
    assert list(dict.fromkeys(asked)) == ["qwen3.6-35b-a3b", "qwen4-35b-a3b"] and len(asked) <= 4      # сначала вторая модель Яндекса, потом Gemini
    assert fakes.GEMINI["models"] == [config.FAST_MODEL]
    assert fakes.GEMINI["texts"][0].startswith("[Разговор до этого места.") and fakes.GEMINI["texts"][0].endswith("пшеница есть") and len(said("bot")) == 3
    assert not [e for e in events if e["type"] == "error"] and not store._run("SELECT 1 FROM spend WHERE kind='think'")      # за отказ не платим
    assert mind.pick({}) == ""      # следующие звонки её пока не спрашивают


def test_slow_model_is_asked_twice():
    fakes.MIND["wait"] = lambda n: 3 if n == 1 else 0
    fakes.YANDEX["text"] = "пшеница есть"
    run([(2.5, 3.2)], timeout=7)
    assert len(fakes.MIND["asked"]) == 2 and not fakes.GEMINI["models"] and 700 < last_call()["metrics"]["think_ms"][0] < 1300


def test_broken_voice_keeps_the_model():
    """Озвучка отказала: говорит другой голос, а отвечает всё та же модель и ничего не забывает."""
    fakes.YANDEX["text"] = by_turn("пшеница есть", "сорок тонн")
    put(greeting="Здравствуйте! Это ЗерноТрейд.")
    run([], timeout=2)      # приветствие записано
    fakes.VOICES["fail"] = {"yandex": 402}
    events, audio = run([(2.5, 3.2), (7, 7.8)], timeout=12)
    assert next(e for e in events if e["type"] == "voice")["id"].startswith("eleven:") and not fakes.GEMINI["models"]
    assert len(fakes.MIND["asked"]) == 2 and len(said("bot")) == 3 and abs(freq(audio[-48000:]) - 880) < 3


def test_lost_recognition_moves_the_talk_to_gemini():
    fakes.YANDEX["fail"] = 500
    run([(2.5, 3.5), (8, 9)], timeout=13)
    assert fakes.GEMINI["models"] == [config.FAST_MODEL] and len(fakes.GEMINI["phrases"]) == 2 and said()[0] == "Реплика клиента 1."


def test_setting_keeps_gemini():
    fakes.YANDEX["text"] = "пшеница есть"
    put(mind="gemini")
    run([(2.5, 3.2)], timeout=5)
    assert fakes.GEMINI["models"][-1] == config.FAST_MODEL and not fakes.MIND["asked"]
    assert put(mind="сам").status_code == 422


def test_voice_change_in_the_middle():
    fakes.YANDEX["text"] = "да слушаю"
    asyncio.run(swap_talk("?voice=" + VOICE, SOFIA))
    assert len(fakes.MIND["asked"]) >= 1 and "О себе говори в женском роде" in fakes.MIND["asked"][0]["messages"][0]["content"] and len(talk_of(0)) >= 2


# ---------- что можно произносить ----------
@pytest.mark.parametrize("parts,want", [
    (["Понял", ", пше", "ница. ", "Какой объём?"], "Понял, пшеница. Какой объём?"), (["[Перебили", " тебя] Да, ", "слушаю."], "Да, слушаю."),
    (["**Хорошо**.\n\n", "Цена?"], "Хорошо. Цена?"), (["Ясно. <tool", "_call> {} </tool_call>"], "Ясно. {} "), (["До свидания! ", "end_call(reason", "='всё')"], "До свидания! "),
    (["Есть 很 пшеница."], "Есть пшеница."),
    (["<Овёс: Объём", "=300; НДС=Включён>\n", "Записала. ", "Цена?"], "Записала. Цена?"), (["<Овёс: Объём=300\nЗаписала.", " Цена?"], "Записала. Цена?"), (["<Овёс: Цена=1><Рожь: Цена=2>. ", "Ясно."], "Ясно."),
    (["До свидания! <конец", ": договорились>"], "До свидания! ")])
def test_only_words_are_spoken(parts, want):
    clean = mind.Clean()
    assert "".join([clean(p) for p in parts] + [clean("", True)]).replace("  ", " ") == want.replace("  ", " ")


# ---------- потоковое распознавание ----------
def test_stream_hears_the_whole_call(flow):
    fakes.STREAM["text"] = by_turn("пшеница есть", "сорок тонн")
    run([(2.5, 3.4), (6.2, 7.0)], timeout=10)
    assert fakes.STREAM["opened"] == 1 and not fakes.YANDEX["sent"] and said() == ["Пшеница есть.", "Сорок тонн."]
    m = last_call()["metrics"]
    assert max(m["ear_ms"]) < 150 and m["server_ms"][0] < 800, m
    rows = [dict(r) for r in store._run("SELECT * FROM spend WHERE kind='hear'")]
    assert {r["model"] for r in rows} == {"yandex-stream"} and sum(r["rub"] for r in rows) == pytest.approx(0.16)      # десять секунд разговора — одна ступень


def test_stream_pieces_are_joined_by_words(flow):
    """Человек перевёл дух посреди числа: «15» и «1200» порознь были бы ошибкой."""
    fakes.STREAM["text"] = by_turn(("пятнадцать", "15."), ("тысяч двести", "1200."))
    run([(2.5, 3.3), (3.56, 4.4)], timeout=8)
    assert said() == ["пятнадцать тысяч двести"] and len(fakes.STREAM["heard"]) == 2 and talk_of()[-1][1] == "пятнадцать тысяч двести"


@pytest.mark.parametrize("trouble", [{"down": True}, {"deaf": True}, {"cut": 1}])
def test_broken_stream_falls_back_to_requests(flow, trouble):
    fakes.STREAM.update(text="поток", **trouble)
    fakes.YANDEX["text"] = "пшеница есть"
    run([(4.5, 5.3)], timeout=8)
    assert said() == ["пшеница есть"] and len(fakes.YANDEX["sent"]) == 1 and len(said("bot")) == 2


def test_stream_is_renewed_before_it_is_too_old(flow, monkeypatch):
    monkeypatch.setattr(stream, "LIFE", 2)
    fakes.STREAM["text"] = by_turn("пшеница есть", "сорок тонн")
    run([(2.0, 2.8), (6.5, 7.3)], timeout=10)
    assert fakes.STREAM["opened"] >= 3 and not fakes.YANDEX["sent"] and said() == ["Пшеница есть.", "Сорок тонн."]


def test_nod_over_the_robot_goes_through_the_stream(flow):
    fakes.STREAM["text"] = "угу"
    events, _ = run([(2.2, 2.44)], timeout=5)
    assert not fakes.YANDEX["sent"] and len(fakes.STREAM["heard"]) == 1 and not [e for e in events if e["type"] == "interrupted"]


@pytest.mark.parametrize("text,want", [("по пятнадцать без мтс", "по пятнадцать без НДС"), ("С азс.", "С НДС."), ("без НДС", "без НДС"), ("заправляемся на азс", "заправляемся на азс")])
def test_vat_is_not_a_phone_company(text, want):
    assert stt.mend(text, stt.vocabulary(config.DEFAULT_MANAGER)) == want and stt.mend(text, "Запись к врачу") == text


def test_price_of_a_minute_follows_the_model(monkeypatch):
    import httpx
    from tests.conftest import BASE
    def price():
        return {v["id"]: v["per_min"] for v in httpx.get(f"http://{BASE}/api/voices").json()["voices"]}[SOFIA]
    quick = price()
    put(mind="thrifty")
    cheap = price()
    put(mind="gemini")
    assert 2 < cheap < quick < price()


def test_time_is_measured():      # страховка от случайных ожиданий в самом адаптере
    async def go():
        m = mind.Mind("qwen3.6-35b-a3b", lambda: "Ты робот", lambda: ([], None), [])
        await m.open()
        start = time.monotonic()
        await m.send(json.dumps({"realtimeInput": {"text": "привет"}}))
        got = []
        async for raw in m:
            got.append(json.loads(raw))
            if "turnComplete" in got[-1].get("serverContent", {}):
                break
        await m.close()
        return got, time.monotonic() - start
    got, sec = asyncio.run(go())
    assert sec < 0.5 and "".join(x["serverContent"]["outputTranscription"]["text"] for x in got if "outputTranscription" in x.get("serverContent", {})) == fakes.ANSWERS[0]
