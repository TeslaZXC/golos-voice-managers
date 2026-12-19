"""Словарь произношения и темп речи."""
import io
import wave

import httpx
import numpy as np
import pytest

from app import config, greeting, lexicon, lively, services, store
from app.audio import OUT_RATE, Stretch
from app.tempo import ASKED, FAST, SLOW, Manner, syllables
from tests import fakes
from tests.conftest import BASE
from tests.test_app import last_call, put, run
from tests.test_services import ONE, keys  # noqa: F401

WORDS = [{"word": "КФХ", "say": "ка-эф-хА"}, {"word": "озим*", "say": "озИм"}, {"word": "озеро", "say": "+озеро"}, {"word": "Новая Елань", "say": "Новая ЕлАнь"}]


# ---------- словарь ----------
def test_words_are_said_as_written_in_the_dictionary():
    say = lambda t, s="yandex": lexicon.for_service(s, lexicon.apply(t, WORDS))      # noqa: E731
    assert say("В КФХ озимая, озимых нет") == "В ка-эф-х+а оз+имая, оз+имых нет"
    assert say("новая  Елань, озеро") == "Новая Ел+ань, +озеро" and say("приозерное КФХЛ") == "приозерное КФХЛ"      # внутри чужого слова не меняем
    assert say("кфх", "cartesia") == say("кфх", "tunnel") == "ка-эф-ха\u0301"
    assert say("кфх", "fish") == say("кфх", "eleven") == say("кфх", "inworld") == "ка-эф-ха"
    assert [lexicon.stressed(w) for w in ("Анна", "ЗерноТрейд", "КФХ", "15 тонн")] == ["Анна", "ЗерноТрейд", "КФХ", "15 тонн"]      # обычные слова не трогаем
    one = [{"word": "а", "say": "б"}, {"word": "б", "say": "в"}]
    assert lexicon.apply("а б", one) == "б в"      # замена не попадает под другую замену


@pytest.mark.parametrize("rows,text", [
    ([{"word": "КФХ", "say": "kfh"}], "русскими буквами"), ([{"word": "а*б", "say": "аб"}], "звёздочка"), ([{"word": "*", "say": "аб"}], "звёздочка"),
    ([{"word": "Ёлка", "say": "ёлка"}, {"word": "елка", "say": "ёлка"}], "дважды"), ([{"word": "", "say": "аб"}], "без названия"), ([{"word": "а", "say": "б"}] * 101, "100")])
def test_bad_dictionary_is_refused(rows, text):
    r = put(say=rows)
    assert r.status_code == 422 and text in r.json()["detail"]


def test_dictionary_changes_the_sound_and_not_the_transcript(keys):      # noqa: F811
    put(say=[{"word": "тоннах", "say": "тОннах"}, {"word": "меня зовут", "say": "менЯ зовУт"}], voice=ONE["yandex"], greeting="Добрый день, меня зовут {имя}.")
    run([(2.5, 3.2)], timeout=8)
    said = [x["body"]["text"] for x in fakes.VOICES["said"] if x["service"] == "yandex"]
    assert any("в т+оннах" in t for t in said) and any("мен+я зов+ут" in t for t in said)
    words = " ".join(x["text"] for x in last_call()["transcript"])
    assert "в тоннах" in words and "меня зовут" in words and "+" not in words and lexicon.MARK not in words
    assert "КАК ПРОИЗНОСИТЬ" not in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]      # текст ему говорит другой голос


def test_google_gets_the_dictionary_as_a_hint():
    old = {**store.get_manager(), "greeting": "Добрый день!"}
    put(say=WORDS)
    run([], timeout=2)
    prompt = fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]
    assert "- КФХ: ка-эф-ха\u0301" in prompt and "- озим…: ози\u0301м" in prompt
    new = {**old, "say": WORDS}
    assert greeting.path(new) == greeting.path(old)      # слов из словаря в приветствии нет: записывать заново не надо
    assert greeting.path({**new, "greeting": "Это КФХ?"}) != greeting.path({**old, "greeting": "Это КФХ?"})
    assert lively.recorded(new, config.voice("gemini:Charon"), "Угу.") == b""


def test_word_can_be_heard_before_saving(keys):      # noqa: F811
    put(voice=ONE["cartesia"]) if httpx.post(f"http://{BASE}/api/services/cartesia/refresh").status_code == 200 else pytest.fail("нет голосов")
    for _ in range(2):
        r = httpx.post(f"http://{BASE}/api/manager/say", json={"word": "КФХ", "say": "ка-эф-хА"}, timeout=20)
        assert r.status_code == 200 and wave.open(io.BytesIO(r.content)).getframerate() == OUT_RATE
    assert [x["body"]["transcript"] for x in fakes.VOICES["said"]] == ["ка-эф-ха\u0301."]      # второй раз звучит запись
    assert store.get_manager()["say"] == []
    assert httpx.post(f"http://{BASE}/api/manager/say", json={"word": "КФХ"}).status_code == 422
    put(voice="gemini:Charon")
    r = httpx.post(f"http://{BASE}/api/manager/say", json={"word": "озим*", "say": "озИм"}, timeout=20)
    assert r.status_code == 200 and "озим." in fakes.SPOKEN      # в это же время записывается приветствие


# ---------- темп ----------
def speech(hz=140, sec=3):
    t = np.arange(OUT_RATE * sec) / OUT_RATE
    return (sum(np.sin(2 * np.pi * hz * k * t) / k for k in range(1, 8)) * (0.35 + 0.3 * np.sin(2 * np.pi * 5 * t)) * 6000).astype("<i2").tobytes()


def stretched(pcm, speed, size=9600):
    s = Stretch()
    return b"".join(s(pcm[i:i + size], speed) for i in range(0, len(pcm), size)) + s.flush()


@pytest.mark.parametrize("speed", [0.78, 0.86, 1.12])
def test_tempo_changes_length_and_keeps_the_pitch(speed):
    pcm = speech()
    out = stretched(pcm, speed)
    assert abs(len(out) / len(pcm) * speed - 1) < 0.01 and out == stretched(pcm, speed, 960)      # не зависит от того, какими кусками пришёл звук
    y = np.frombuffer(out, "<i2").astype(float)
    tone, hz = np.abs(np.fft.rfft(y * np.hanning(len(y)))), np.fft.rfftfreq(len(y), 1 / OUT_RATE)
    near = (hz > 100) & (hz < 180)
    assert abs(hz[near][tone[near].argmax()] - 140) < 1
    was = np.abs(np.diff(np.frombuffer(pcm, "<i2").astype(int))).max()
    assert np.abs(np.diff(y)).max() < 1.15 * was      # щелчков на стыках нет


def test_normal_tempo_does_not_touch_the_sound():
    pcm, s = speech(), Stretch()
    assert s(pcm, 1.0) == pcm and s.flush() == b""
    short = pcm[:600]
    assert s(short, 0.86) == b"" and s.flush() == short      # короче одного куска: отдаём как есть


def spoken(text, rate):
    """Речь с нужной скоростью: столько слогов в секунду звучащего голоса."""
    return text, fakes.tone(round(syllables(text) / rate * 1000), 16000, 300)


def test_robot_follows_the_pace_little_by_little():
    long, slow, fast = "пшеница есть, тонн четыреста, третий класс", Manner(), Manner()
    speeds = [slow.listen(*spoken(long, 4.5)) and slow.speed or slow.speed for _ in range(5)]
    assert speeds == sorted(speeds, reverse=True) and max(a - b for a, b in zip([1.0, *speeds], speeds)) <= 0.061 and speeds[-1] == SLOW
    told = [bool(fast.listen(*spoken(long, 10))) for _ in range(5)]
    assert fast.speed == FAST and sum(told) == 1      # на стенде говорим об этом один раз
    same = Manner()
    for _ in range(4):
        same.listen(*spoken(long, 7.2))
        same.listen("да", bytes(6400))
    assert same.speed == 1.0
    off = Manner("normal")
    for _ in range(4):
        off.listen(*spoken(long, 4))
    assert off.speed == 1.0 and off.rate == 4.0


def test_request_to_speak_slower_works_in_any_mode():
    for mode in ("auto", "normal", "fast"):
        m = Manner(mode)
        assert "медленнее" in m.listen("ой, помедленнее, пожалуйста", b"") and m.speed == ASKED
        m.listen("говорите медленнее", b"")
        assert m.speed == 0.78
        for _ in range(5):
            m.listen(*spoken("пшеница есть, тонн четыреста, третий класс", 10))
        assert m.speed == 0.78      # о чём попросили, сам не отменяет
        m.listen("теперь говорите быстрее", b"")
        assert m.speed == 1.0
    for text in ("цена растёт медленнее, чем в прошлом году", "хотим побыстрее продать", "быстро не получится"):
        m = Manner()
        assert m.listen(text, b"") == "" and m.speed == 1.0


@pytest.mark.parametrize("voice", ["gemini:Charon", ONE["yandex"]])
def test_slower_answer_in_a_call(monkeypatch, voice):
    monkeypatch.setenv("YANDEX_API_KEY", "SECRET-Y")
    put(voice=voice, ear="auto")
    size = []
    for text in ("пшеница есть", "помедленнее пожалуйста"):
        fakes.YANDEX["text"] = text
        events, audio = run([(2.5, 3.2)], timeout=8)
        size.append(len(audio))
        told = [e for e in events if e["type"] == "note"]
    m = last_call()["metrics"]
    answer = {"gemini:Charon": 2.0}.get(voice, 1.0 * 2)      # столько секунд длится ответ имитации
    longer = (size[1] - size[0]) / 2 / OUT_RATE
    assert m["tempo"] == ASKED and abs(longer - answer * (1 / ASKED - 1)) < 0.12, (longer, m)
    assert len(told) == 1 and told[0]["calm"]


def test_tempo_is_a_campaign_setting():
    assert store.get_manager()["tempo"] == "normal" and config.DEFAULT_MANAGER["tempo"] == "auto"
    assert put(tempo="slow").status_code == 200 and put(tempo="turbo").status_code == 422


def test_syllables_of_spoken_numbers():
    assert [syllables(t) for t in ("15 200", "пятнадцать тысяч двести", "40 тонн", "21", "0")] == [8, 7, 3, 4, 1]
    assert services.request(config.VOICE_BY_ID[ONE["yandex"]], "за\u0301мок")[2]["text"] == "з+амок"
