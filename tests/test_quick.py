"""Быстрое распознавание: робот получает слова человека готовым текстом, расшифровка потом проверяется по записи."""
import asyncio
import json
import time
from datetime import datetime, timezone

import httpx
import pytest

from app import config, extract, profile, spend, store, stt
from app.call import BLUR, CUT, NEARBY, Call, without_echo
from tests import fakes
from tests.conftest import BASE, MARINA, VOICE
from tests.test_app import last_call, put, run
from tests.test_spend import net

API = f"http://{BASE}/api"


@pytest.fixture(autouse=True)
def yandex(monkeypatch):
    monkeypatch.setenv("YANDEX_API_KEY", "SECRET-Y")
    put(ear="auto")


def by_turn(*texts):
    return lambda n: texts[min(n, len(texts)) - 1]


def said(who="user"):
    return [x["text"] for x in last_call()["transcript"] if x["who"] == who]


def test_robot_gets_words_not_sound():
    fakes.YANDEX["text"] = "пятнадцать тонн зерна"
    events, _ = run([(2.5, 3.5)], timeout=7)
    assert fakes.GEMINI["texts"] == ["пятнадцать тонн зерна"] and not fakes.GEMINI["phrases"]      # звук к Gemini не уходил
    assert "приходят тебе текстом" in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]
    assert said() == ["пятнадцать тонн зерна"] and any("тоннах" in x for x in said("bot"))
    m = last_call()["metrics"]
    assert 650 <= m["server_ms"][0] < 900 and len(m["ear_ms"]) == len(fakes.YANDEX["sent"]) == 1
    rows = [dict(r) for r in store._run("SELECT * FROM spend WHERE kind='hear'")]
    assert [(r["kind"], r["model"], r["rub"]) for r in rows] == [("hear", "yandex-stt", 0.16)] and net("yandex")["kinds"]["hear"] == 0.16
    assert net("tunnel")["total"] == 0      # остаток AITUNNEL распознавание Яндекса не трогает


def test_short_answer_is_not_kept_waiting():
    fakes.YANDEX["text"] = "да, удобно"
    run([(2.5, 3.2)], timeout=6)
    assert last_call()["metrics"]["server_ms"][0] < 400


def test_unfinished_phrase_waits_for_its_end():
    """«По пятнадцать рублей за» — ещё не ответ: робот ждёт продолжение, а не перебивает."""
    fakes.YANDEX["text"] = by_turn("по цене пятнадцать тысяч за", "тонну с ндс")
    run([(2.5, 3.3), (4.1, 4.9)], timeout=8)
    assert fakes.GEMINI["texts"] == ["по цене пятнадцать тысяч за тонну с ндс"]
    assert said() == ["по цене пятнадцать тысяч за тонну с ндс"] and fakes.GEMINI["interrupted"] == 0


def test_phrase_continued_while_robot_thinks():
    fakes.GEMINI["slow"] = 2
    fakes.YANDEX["text"] = by_turn("есть пшеница", "и ячмень фуражный")
    run([(2.5, 3.3), (4.3, 5.1)], timeout=10)
    assert fakes.GEMINI["texts"] == ["есть пшеница", "есть пшеница и ячмень фуражный"]      # первый ответ никто не слышал
    assert said() == ["есть пшеница и ячмень фуражный"] and len(said("bot")) == 2


def test_noise_is_not_answered():
    run([(2.5, 2.9)], timeout=5.5)
    assert fakes.YANDEX["sent"] and not fakes.GEMINI["texts"] and not fakes.GEMINI["phrases"] and not said()


def test_long_mumble_is_asked_again():
    run([(2.5, 4.5)], timeout=7)
    assert fakes.GEMINI["texts"] == [BLUR]


def test_interrupted_robot_knows_it():
    fakes.VOICES["ms"] = 4000
    fakes.YANDEX["text"] = by_turn("пшеница есть", "подождите я не договорил")
    events, _ = run([(4.8, 5.4), (7.7, 8.7)], timeout=13, query="?voice=yandex:sofia:casual")
    assert fakes.GEMINI["texts"] == ["пшеница есть", CUT + " подождите я не договорил"]
    lines = last_call()["transcript"]
    assert [x["who"] for x in lines] == ["bot", "user", "bot", "user", "bot"] and lines[2]["cut"] and not lines[4].get("cut")
    assert len([e for e in events if e["type"] == "interrupted"]) == 1


def test_nod_goes_past_and_no_stops():
    fakes.YANDEX["text"], fakes.VOICES["eleven"] = "угу", 2000
    events, _ = run([(0.2, 0.44)], timeout=3)
    assert len(fakes.YANDEX["sent"]) == 1 and not [e for e in events if e["type"] == "interrupted"] and not fakes.GEMINI["texts"]
    fakes.YANDEX.update(text="нет стойте", sent=[])
    events, _ = run([(0.2, 0.44)], timeout=5)
    assert [e for e in events if e["type"] == "interrupted"] and said() == ["нет стойте"]
    assert len(fakes.YANDEX["sent"]) == 1 and fakes.GEMINI["texts"][-1].endswith("нет стойте")      # второй раз за то же слово не платим


HELLO = "Здравствуйте! Меня зовут Анна, компания «ЗерноТрейд», мы закупаем зерно. Удобно сейчас поговорить?"


@pytest.mark.parametrize("heard,short,left", [
    ("Меня зовут анна компания зернотрейд Здравствуйте", False, ""),      # так и было в живом разговоре 19.12.2026
    ("мы закупаем зерно", False, ""), ("мы закупаем зерно да удобно слушаю вас", False, "да слушаю вас"),
    ("зерно", False, "зерно"), ("зерно", True, ""), ("да", True, "да"), ("есть зерно пятнадцать тонн", True, "есть зерно пятнадцать тонн"), ("", True, "")])
def test_robot_knows_its_own_words(heard, short, left):
    got = without_echo(heard, HELLO, short)
    assert got == left or left == "да слушаю вас" and got == "да удобно слушаю вас"


def test_echo_is_not_the_client():
    """Динамик попал в микрофон: робот не приписывает свои слова клиенту и больше не перебивает сам себя."""
    put(voice=MARINA, greeting=HELLO)      # женский голос, поэтому имя — Анна
    fakes.VOICES["eleven"] = 2000
    fakes.YANDEX["text"] = by_turn("меня зовут анна компания зернотрейд", "мы закупаем зерно")
    events, _ = run([(0.2, 1.0), (2.2, 2.9)], timeout=6)
    assert not fakes.GEMINI["texts"] and not said() and last_call()["metrics"]["echo"] == last_call()["metrics"]["again"] == 1      # прерванный вопрос повторил сам, без модели
    assert len([e for e in events if e["type"] == "interrupted"]) == 1 and len([e for e in events if e["type"] == "echo"]) == 1


def test_answer_after_echo_is_heard():
    put(voice=MARINA, greeting=HELLO)      # женский голос, поэтому имя — Анна
    fakes.VOICES["eleven"] = 2000
    fakes.YANDEX["text"] = by_turn("меня зовут анна компания зернотрейд", "пятнадцать тонн")
    run([(0.2, 1.0), (5.0, 5.9)], timeout=8)
    assert fakes.GEMINI["texts"] == ["пятнадцать тонн"] and said() == ["пятнадцать тонн"]


def far(monkeypatch, *spans, level=0.15):
    """В эти секунды (от начала звонка) звук микрофона впятеро тише: говорит кто-то рядом."""
    import numpy as np
    from app.call import Call
    old = Call.listen

    async def listen(self, pcm):
        t = self.rec.pos / 16000
        if any(a <= t < b for a, b in spans):
            pcm = (np.frombuffer(pcm, "<i2") * level).astype("<i2").tobytes()
        return await old(self, pcm)
    monkeypatch.setattr(Call, "listen", listen)


def test_voice_in_the_background_does_not_stop_the_robot(monkeypatch):
    """Клиент ответил, робот говорит, а рядом кто-то разговаривает: робот договаривает, чужие слова никуда не идут."""
    fakes.YANDEX["text"] = by_turn("пшеница есть", "передай соль")
    far(monkeypatch, (4.0, 5.5))
    events, _ = run([(2.5, 3.2), (4.1, 5.1)], timeout=9)
    m = last_call()["metrics"]
    assert fakes.GEMINI["texts"] == ["пшеница есть"] and said() == ["пшеница есть"] and len(fakes.YANDEX["sent"]) == 1
    assert not [e for e in events if e["type"] == "interrupted"] and m["background"] >= 1 and not any(x.get("cut") for x in last_call()["transcript"])
    assert len([e for e in events if e["type"] == "note" and "Рядом с микрофоном" in e["text"]]) == 1


@pytest.mark.parametrize("text,stops", [("здравствуйте", False), ("подождите я за рулём", True)])
def test_quiet_voice_over_the_greeting_is_checked_by_words(monkeypatch, text, stops):
    """Голоса клиента ещё не слышали: тихую речь сверяем по словам. Своё «здравствуйте» из динамика приветствие не обрывает."""
    put(voice=MARINA, greeting=HELLO)
    fakes.YANDEX["text"] = text
    far(monkeypatch, (0, 2))
    events, _ = run([(0.2, 0.8)], timeout=5)
    assert bool([e for e in events if e["type"] == "interrupted"]) == stops and said() == [text] * stops


def test_quiet_answer_is_marked_for_gemini(monkeypatch):
    """В тишине тихую реплику слышим, но предупреждаем робота, что это мог сказать кто-то другой."""
    fakes.YANDEX["text"] = by_turn("пшеница есть", "где пульт")
    far(monkeypatch, (6.0, 8.0), level=0.28)
    run([(2.5, 3.2), (6.5, 7.2)], timeout=10)
    assert fakes.GEMINI["texts"] == ["пшеница есть", NEARBY + " где пульт"]


@pytest.mark.parametrize("slow,nods,want", [(1.2, True, 1), (1.2, False, 0), (0, True, 0)])
def test_quick_word_before_a_slow_answer(monkeypatch, slow, nods, want):
    from tests.test_lively import record
    monkeypatch.setattr(config, "NODS", ["Ага."])
    record("Ага.")
    put(nods=nods)
    fakes.GEMINI["slow"] = slow
    fakes.YANDEX["text"] = "пшеница есть"
    events, _ = run([(2.5, 3.2)], timeout=8)
    words = [e for e in events if e["type"] == "nod" and e["reply"]]
    m = last_call()["metrics"]
    assert len(words) == want and said() == ["пшеница есть"] and len(said("bot")) == 2 and not m.get("nods")      # сам ответ на месте
    if want:
        soon = (stt.patience("пшеница есть") - 0.3) * 1000 + 100      # сразу после паузы, в которую человек мог продолжить
        assert soon - 50 <= m["ack_ms"][0] <= soon + 250 < m["server_ms"][0], m


def test_rustle_only_delays_the_quick_word(monkeypatch):
    from tests.test_lively import record
    monkeypatch.setattr(config, "NODS", ["Ага."])
    record("Ага.")
    fakes.GEMINI["slow"] = 2
    fakes.YANDEX["text"] = "пшеница есть"
    run([(2.5, 3.2), (3.96, 4.04)], timeout=8)
    m = last_call()["metrics"]
    assert len(m["ack_ms"]) == 1 and m["ack_ms"][0] <= 1100 and said() == ["пшеница есть"], m


def test_no_quick_word_while_client_goes_on(monkeypatch):
    from tests.test_lively import record
    monkeypatch.setattr(config, "NODS", ["Ага."])
    record("Ага.")
    fakes.GEMINI["slow"] = 2
    fakes.YANDEX["text"] = by_turn("есть пшеница", "и ячмень фуражный")
    events, _ = run([(2.5, 3.3), (3.85, 4.7)], timeout=9)
    assert len([e for e in events if e["type"] == "nod"]) == 1 and said() == ["есть пшеница и ячмень фуражный"]


def test_question_gets_a_fitting_word(monkeypatch):
    from app import lively
    from tests.test_lively import record
    monkeypatch.setattr(config, "NODS", ["Угу.", "Так."])
    record("Угу.", "Так.")
    m, v = store.get_manager(), config.voice(VOICE)
    for q in ("а почём берёте", "сколько платите", "вы откуда", "есть ли самовывоз"):
        assert {lively.nod(m, v, "Так.", q)[0] for _ in range(8)} == {"Так."}, q
    assert {lively.nod(m, v, "", "есть пшеница")[0] for _ in range(40)} == {"Угу.", "Так."}


def test_stalled_link_is_not_silence(monkeypatch):
    from tests.test_lively import record
    monkeypatch.setattr(config, "STALL", "Так, секундочку.")
    record(config.STALL)
    fakes.GEMINI["slow"] = 4.5
    fakes.YANDEX["text"] = "пшеница есть"
    run([(2.5, 3.2)], timeout=11)
    assert said("bot")[1] == config.STALL and len(said("bot")) == 3 and said() == ["пшеница есть"]      # сначала просьба подождать, потом сам ответ


def test_broken_recognition_leaves_gemini_to_listen():
    fakes.YANDEX["fail"] = 500
    events, _ = run([(2.5, 3.5), (7, 8), (11.5, 12.5)], timeout=16)
    assert len(fakes.GEMINI["phrases"]) == 3 and min(fakes.GEMINI["phrases"]) > 25000 and len(fakes.YANDEX["sent"]) == 2
    assert [e["text"] for e in events if e["type"] == "note"] and said()[:3] == [f"Реплика клиента {i}." for i in (1, 2, 3)]
    assert last_call()["metrics"]["ear_failed"] == 2 and not store._run("SELECT 1 FROM spend WHERE kind='hear'")


def test_slow_recognition_does_not_hang_the_call():
    fakes.YANDEX.update(text="поздно", wait=4)
    run([(2.5, 3.5)], timeout=9)
    assert len(fakes.GEMINI["phrases"]) == 1 and said() == ["Реплика клиента 1."]


def test_long_story_is_recognised_on_the_way():
    fakes.YANDEX["text"] = by_turn("мы хозяйство небольшое сеем в основном ячмень", "а в этом году и пшеницу")
    run([(2.5, 7.0), (7.24, 8.6)], timeout=11)
    assert len(fakes.YANDEX["sent"]) == 2 and fakes.YANDEX["sent"][1] < 2.2, fakes.YANDEX["sent"]      # в конце ждали только последний кусок
    assert fakes.GEMINI["texts"] == ["мы хозяйство небольшое сеем в основном ячмень а в этом году и пшеницу"]


def test_hanging_up_mid_phrase_keeps_the_words():
    fakes.YANDEX["text"] = "сорок тонн"
    run([(2.5, 9)], timeout=8, stop=[("hangup", 4)])
    assert said() == ["сорок тонн"] and not fakes.GEMINI["texts"]


def test_name_follows_the_voice():
    from tests.test_tz import swap_talk
    put(names_f="Мария", names_m="Олег", greeting="Здравствуйте! Меня зовут {имя}.")
    fakes.YANDEX["text"] = "да слушаю"
    events, _ = run([], timeout=2.5, query="?voice=" + MARINA)
    assert events[0]["name"] == "Мария" and said("bot") == ["Здравствуйте! Меня зовут Мария."] and last_call()["config"]["robot_name"] == "Мария"
    assert "Ты — Мария," in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]
    events, _, _ = asyncio.run(swap_talk("", MARINA))      # голос сменили посреди разговора
    assert [e["name"] for e in events if e["type"] == "name"] == ["Мария"]
    assert "зовут тебя Мария" in fakes.GEMINI["texts"][0] and "в женском роде" in fakes.GEMINI["texts"][0]


def test_one_person_always_hears_one_name():
    m = {**config.DEFAULT_MANAGER, "voice": MARINA}
    assert len({config.dress(m, "", "contact-7")["robot_name"] for _ in range(20)}) == 1
    many = {config.dress(m, "", str(i))["robot_name"] for i in range(60)}
    assert many == {"Анна", "Мария", "Елена", "Ольга", "Дарья"}
    man = config.dress(m, VOICE, "contact-7")
    assert man["robot_name"] in m["names_m"] and man["robot_name"] in man["greeting"] and "{" not in man["greeting"]


def test_names_are_checked():
    for bad in ("", " , ", "Анна, 123", "Анна; Ольга" + "я" * 300):
        assert put(names_f=bad).status_code == 422, bad
    m = put(names_f=" Анна,анна ,Ольга", greeting="Добрый день! Меня зовут Анна.").json()["manager"]
    assert m["names_f"] == "Анна, Ольга" and m["greeting"] == "Добрый день! Меня зовут {имя}."


def test_old_campaign_gets_a_list_of_names():
    new = store.renamed({"robot_name": "Виктория", "greeting": "Это Виктория, ЗерноТрейд.", "ear": ""})
    assert new["names_f"].startswith("Виктория, Анна") and new["greeting"] == "Это {имя}, ЗерноТрейд." and new["ear"] == "auto" and "robot_name" not in new
    assert store.renamed({"robot_name": "Никита"})["names_m"].startswith("Никита, ") and "names_f" not in store.renamed({"robot_name": "Никита"})


@pytest.mark.parametrize("text,sec", [
    ("пятнадцать рублей за", 1.7), ("ну у нас примерно", 1.7), ("потому что", 1.7), ("объем сорок", 1.2), ("сорок", 1.0), ("сорок тонн", 1.0),
    ("Настя, короче, у нас есть овес.", 1.0), ("да у нас есть", 1.0), ("цена пятнадцать тысяч за тонну", 1.0), ("хранится в сухом помещении, вот.", 0.8),
    ("да", 0), ("Ну да, всё верно.", 0), ("Добрый день, да, удобно.", 0), ("что", 0), ("а как", 0), ("А сколько вы платите за тонну?", 0), ("Хорошо. А доставка ваша или как?", 0.8), ("", 0)])
def test_where_a_thought_ends(text, sec):
    assert stt.patience(text) == sec


def test_patience_knows_the_question_and_the_person():
    much = "Какие культуры есть, сколько тонн и по какой цене, с НДС или без?"
    assert stt.patience("у нас есть овёс", much) == stt.patience("объём сорок", much) == 1.6 and stt.patience("у нас есть овёс", "Какой год урожая?") == 1.0
    assert stt.patience("у нас есть овёс", "", 0.9) == 1.2 and stt.patience("у нас есть овёс", "", 1.9) == 1.7      # привык молчать подолгу: ждём, но не бесконечно
    assert stt.patience("ну да", much, 0.5) == 0.8 and stt.patience("да", much, 1.5) == 1.3 and stt.patience("Сколько платите?", much, 1.5) == 0
    assert stt.patience("Ну да,") == stt.patience("есть овёс,") == 1.7      # запятая: распознавание само ждёт продолжения


def test_long_pause_does_not_bring_the_robot_in():
    """«У нас есть овёс… (секунда) …восемь тонн»: робот молчит, пока человек подбирает слова, и отвечает на всё сразу."""
    fakes.YANDEX["text"] = by_turn("у нас есть овёс", "восемь тонн получается")
    run([(2.5, 3.5), (4.4, 5.4)], timeout=9)
    assert said() == ["у нас есть овёс восемь тонн получается"] and len(said("bot")) == 2
    call = last_call()
    assert not call["transcript"][2].get("cut") and 0.7 <= call["metrics"]["habits"][0] <= 1.1, call["metrics"]


def test_robot_that_came_too_early_does_not_apologise():
    """Пауза длиннее ожидания: робот вступил, но сразу уступает, знает, что это продолжение, и дальше ждёт дольше."""
    fakes.VOICES["ms"] = 2500
    fakes.YANDEX["text"] = by_turn("у нас есть овёс", "восемь тонн получается")
    run([(2.5, 3.5), (4.9, 6.2)], timeout=10)
    call = last_call()
    assert "ответил слишком рано" in fakes.GEMINI["texts"][-1] and call["transcript"][2]["cut"], fakes.GEMINI["texts"]
    assert 1.1 <= call["metrics"]["habits"][0] <= 1.7


# ---------- чистовая расшифровка ----------
def test_text_is_proofread_by_the_recording():
    fakes.YANDEX["text"] = "пятнадцать тонн без асс"
    fakes.EXTRACT.update(prompts=[], proofs=[], lines=[{"line": 2, "text": "Пятнадцать тонн, без НДС."}])
    run([(2.5, 3.5)], timeout=7)
    cid = last_call()["id"]
    for _ in range(60):
        if (r := store.get_result(cid)) and r["status"] == "done":
            break
        time.sleep(0.1)
    line = next(x for x in store.get_call(cid)["transcript"] if x["who"] == "user")
    assert (line["text"], line["raw"], line["checked"]) == ("Пятнадцать тонн, без НДС.", "пятнадцать тонн без асс", True)
    proof = fakes.EXTRACT["proofs"][0]
    assert "пятнадцать тонн без асс" in proof[1]["text"] and len(proof[2]["inlineData"]["data"]) > 40000      # звук именно этой реплики
    assert "Пятнадцать тонн, без НДС." in fakes.EXTRACT["prompts"][0]      # карточку собираем уже по чистовику


@pytest.mark.parametrize("old,new,ear,yes", [
    ("пятнадцать тонн", "Пятнадцать тонн.", True, True), ("пятнадцать тонн", "Пятьсот тонн.", True, False), ("15 р за тонну", "15 рублей за тонну", True, True),
    ("пятьсот", "Пятнадцать.", False, True), ("да", "", True, False), ("да", "Субтитры сделал DimaTorzok", True, False),
    ("есть ячмень и немного пшеницы", "Сегодня мы поговорим о погоде", True, False), ("да", "Да, " + "очень " * 30, True, False),
    ("Зеленоводная", "Пшеница продовольственная.", True, False), ("без азс", "Без НДС.", True, True), ("15 р", "15 рублей", True, True), ("готов приложить 15 тонн", "Готов предложить 15 тонн.", True, True)])
def test_numbers_of_recognition_are_not_changed(old, new, ear, yes):
    assert extract.better({"text": old, "ear": ear}, new) is yes


# ---------- странные числа и «да, удобно» ----------
def test_odd_number_is_asked_again_and_reviewed():
    m = {**config.DEFAULT_MANAGER, "robot_name": "Анна"}
    text = config.system_prompt(m)
    assert "Цена, ₽/т (обычно от 3 000 до 100 000)" in text and "выходит за обычные пределы" in text
    free = {**m, "columns": [{**c, "low": None, "high": None} for c in m["columns"]]}
    assert "обычные пределы" not in config.system_prompt(free) and "(обычно" not in config.system_prompt(free)
    say = lambda who, t: {"who": who, "text": t}
    talk = [say("bot", "Удобно говорить?"), say("user", "да удобно"), say("bot", "Что продаёте?"), say("user", "пшеница 15 тонн по 100 рублей")]
    q = {"line": 4, "quote": "пшеница 15 тонн по 100 рублей"}
    data = {"stage": {"key": "has_goods", **q}, "items": [{"values": [{"key": "culture", "value": "Пшеница", **q}, {"key": "price", "value": "100", **q}]}],
            "fields": [{"key": "decides", "value": "Да", "line": 2, "quote": "да удобно"}]}
    r = extract.decide(m, data, talk, datetime(2026, 12, 19, 12, tzinfo=timezone.utc), timezone.utc)
    assert r["items"][0]["values"]["price"]["value"] == 100 and "Цена, ₽/т: 100, а обычно от 3 000 до 100 000" in r["issues"] and r["action"] == "manager_review"
    assert r["fields"]["decides"] is None      # «да, удобно» не значит, что он решает о продаже
    talk[0]["text"] = "Здравствуйте, это вы решаете о продаже?"
    talk[1]["text"] = data["fields"][0]["quote"] = "да я"
    assert extract.decide(m, data, talk, datetime(2026, 12, 19, 12, tzinfo=timezone.utc), timezone.utc)["fields"]["decides"]["value"] == "Да"


def test_number_limits_are_checked():
    col = {"name": "Цена", "type": "number", "low": "3 000", "high": "100000"}
    got = profile.check("columns", [col], [])[0]
    assert (got["low"], got["high"]) == (3000, 100000) and profile.check("columns", [{"name": "Имя", "type": "text", "low": 5}], [])[0]["low"] is None
    for bad in ({"low": "5", "high": "1"}, {"low": "много"}):
        with pytest.raises(ValueError):
            profile.check("columns", [{**col, **bad}], [])


# ---------- журнал и выгрузка по фильтрам ----------
def test_journal_search_and_picked_export():
    mid = store.copy_manager("default", "Поиск")
    try:
        ids = []
        for i, text in enumerate(("Пшеница, сорок тонн", "Ячменя нет")):
            ids.append(store.start_call(store.get_manager(mid), mid, None))
            store.finish_call(ids[-1], "Трубку положил человек", [{"id": 1, "who": "user", "text": text, "t": 1}], {})
            store.save_result(ids[-1], "done", {"stage": "has_goods", "stage_name": "Есть товар", "action": "complete", "refusal": "active", "summary": f"Итог {i}", "items": [], "fields": {}, "issues": [], "callback_at": None})
        find = lambda q: [c["id"] for c in httpx.get(f"{API}/calls", params={"m": mid, "q": q}).json()]
        assert find("пшеница СОРОК") == [ids[0]] and find("ячмен") == [ids[1]] and len(find("")) == len(find("есть товар")) == 2 and not find("кукуруза")
        hit = lambda q: httpx.get(f"{API}/calls", params={"m": mid, "q": q}).json()[0]["hit"]
        assert hit("сорок") == "Пшеница, сорок тонн" and hit("товар") == ""      # найденная реплика видна прямо в списке
        c = httpx.get(f"{API}/calls", params={"m": mid}).json()[0]
        assert (c["stage"], c["stage_name"], c["summary"]) == ("has_goods", "Есть товар", "Итог 1") and c["voice"] == VOICE and "transcript" not in c
        picked = httpx.post(f"{API}/export.json?m={mid}", json={"ids": [ids[1]]})
        assert [x["summary"] for x in json.loads(picked.text)] == ["Итог 1"] and len(httpx.get(f"{API}/export.json?m={mid}").json()) == 2
        assert httpx.post(f"{API}/export.csv?m={mid}", json={}).status_code == 422
    finally:
        store.delete_manager(mid)


def test_every_network_has_its_own_account(monkeypatch):
    monkeypatch.setenv("AITUNNEL_API_KEY", "")
    s = spend.summary()
    assert [n["id"] for n in s["nets"]][0] == "gemini" and {"yandex"} <= {n["id"] for n in s["nets"]} and "tunnel" not in {n["id"] for n in s["nets"]}
    ya = net("yandex")
    assert {m["what"] for m in ya["models"]} == {"voice", "hear", "think"} and next(m for m in ya["models"] if m["id"] == "yandex-stt")["per"] == "0,16 ₽ за фразу"
    assert "AITUNNEL" in s["waiting"] and "Cartesia" in s["waiting"]
