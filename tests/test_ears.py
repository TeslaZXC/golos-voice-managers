"""Слух: речь против шума, плавное перебивание, второе распознавание."""
import asyncio
import wave

import numpy as np
import pytest

from app import audio, call, config, spend, store, stt
from app.audio import Vad
from tests import fakes
from tests.test_app import last_call, put, run
from tests.test_spend import net

NET = audio._net      # настоящая нейросеть: в остальных тестах она выключена


def speech():
    with wave.open("tests/speech.wav") as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2")


def frames(a):
    return [a[i:i + 640].astype("<i2").tobytes() for i in range(0, len(a) - 639, 640)]


def feed(a, need, monkeypatch):
    monkeypatch.setattr(audio, "_net", NET)
    v = Vad(300)
    assert v.speech.net is not None, "нейросеть должна загружаться"
    quiet = np.random.default_rng(1).normal(0, 20, 16000)
    out = [v.feed(f, need) for f in frames(np.concatenate([quiet, a, quiet]))]
    return [i for i, x in enumerate(out) if x[0]], [x[3] for x in out if x[3]]


@pytest.mark.parametrize("need", [Vad.IDLE, Vad.PENDING, Vad.OVER])
def test_loud_noise_is_not_speech(need, monkeypatch):
    r, t = np.random.default_rng(2), np.arange(16000) / 16000
    hiss = r.normal(0, 5000, 16000)
    knock = np.concatenate([r.normal(0, 12000, 1600) * np.exp(-np.arange(1600) / 250) if i % 4 == 0 else np.zeros(1600) for i in range(12)])
    hum = 9000 * np.sin(2 * np.pi * 100 * t)
    for name, a in (("шипение", hiss), ("стук", knock), ("гул", hum)):
        assert feed(a, need, monkeypatch) == ([], []), name


@pytest.mark.parametrize("need,by", [(Vad.IDLE, 12), (Vad.OVER, 20)])
def test_real_speech_is_heard_fast(need, by, monkeypatch):
    a = speech()
    first = next(i for i, f in enumerate(frames(a)) if audio.rms(f) > 0.02)
    started, _ = feed(a, need, monkeypatch)
    assert started and started[0] - 25 - first <= by, started


def test_bot_fades_at_a_quiet_place():
    rate = 24000
    a = (np.sin(np.arange(rate) / 10) * 8000)
    a[int(0.1 * rate):int(0.13 * rate)] = 0      # пауза между слогами
    end = audio.soft_end(a, rate)
    assert 0.1 * rate <= len(end) <= 0.135 * rate
    assert np.abs(np.diff(end.astype(int)))[-200:].max() < 900      # щелчка на конце нет
    assert len(audio.soft_end(a[:100], rate)) == 100


def test_nod_over_robot_does_not_stop_it():
    """«Угу» посреди фразы: робот продолжает. «Нет» такой же длины: замолкает."""
    fakes.HEARD["text"] = "Угу."
    fakes.VOICES["eleven"] = 2000
    put(ear="nova-3")
    events, _ = run([(0.2, 0.44)], timeout=3)
    assert fakes.HEARD["sent"] == 1 and not [e for e in events if e["type"] == "interrupted"]
    assert not last_call()["transcript"][0].get("cut")
    fakes.HEARD["text"] = "Нет, стойте."
    events, _ = run([(0.2, 0.44)], timeout=5)
    assert [e for e in events if e["type"] == "interrupted"], events
    said = [x["text"] for x in last_call()["transcript"] if x["who"] == "user"]
    assert said == ["Нет, стойте."]


def test_second_ear_corrects_journal_and_robot():
    fakes.GEMINI["notes"] = []
    fakes.HEARD["text"] = lambda n: ["Пятнадцать тонн зерна.", "Сто рублей."][n - 1]
    put(ear="nova-3")
    run([(4, 5), (10, 11)], timeout=14)
    c = last_call()
    assert [x["text"] for x in c["transcript"] if x["who"] == "user"] == ["Пятнадцать тонн зерна.", "Сто рублей."]
    assert len(fakes.GEMINI["notes"]) == 1 and "Пятнадцать тонн зерна." in fakes.GEMINI["notes"][0]
    assert c["metrics"]["fixed"] == 2 and len(c["metrics"]["ear_ms"]) == 2
    rows = [dict(r) for r in store._run("SELECT * FROM spend")]
    assert [(r["kind"], r["model"], r["rub"], r["exact"]) for r in rows if r["kind"] == "hear"] == [("hear", "nova-3", 0.02, 1)] * 2
    assert net("tunnel")["kinds"]["hear"] == pytest.approx(0.04)


def test_phrase_gemini_missed_is_kept():
    """Так терялись «пятнадцать тонн»: Gemini промолчал про начало, а потом расшифровал только продолжение."""
    fakes.GEMINI["slow"] = 2.0
    fakes.HEARD["text"] = lambda n: ["Я готов предложить пятнадцать тонн зерна, хорошего, и много.", "Сто рублей."][n - 1]
    put(ear="nova-3")
    run([(3.5, 7.1), (7.8, 8.8)], timeout=14)
    said = [x["text"] for x in last_call()["transcript"] if x["who"] == "user"]
    assert len(said) == 1 and "пятнадцать тонн" in said[0] and said[0].endswith("Сто рублей."), said


def test_without_money_gemini_text_stays():
    spend.set_balance(20.01)      # деньги на AITUNNEL кончились, а голос платит из своего кошелька
    fakes.TUNNEL["balance"] = 20.01
    fakes.HEARD["text"] = "не должно прийти"
    put(ear="nova-3")
    run([(4, 5)], timeout=8)
    assert fakes.HEARD["sent"] == 0
    assert "Реплика клиента 1." in [x["text"] for x in last_call()["transcript"]]


def test_ear_is_checked_and_ghosts_dropped():
    assert put(ear="нет такой").status_code == 422 and put(ear="").status_code == 200
    assert stt.GHOST.search("Субтитры сделал DimaTorzok") and stt.GHOST.search(" . ") and not stt.GHOST.search("Сорок тонн.")
    assert stt.NOD.match("Угу.") and stt.NOD.match("Да, да, понятно") and not stt.NOD.match("Да подождите")
    assert call.differs("100 руб.", "Пятнадцать тонн зерна") and not call.differs("Да, есть зерно.", "да есть зерно")


def test_client_is_heard_over_a_voice_nearby(monkeypatch):
    """Рядом говорят впятеро тише: фразу это не начинает, а громкий голос поверх того же разговора начинает."""
    monkeypatch.setattr(audio, "_net", NET)
    a = speech().astype(np.float32)
    usual = float(np.median([audio.rms(f) for f in frames(a) if audio.rms(f) > 0.02]))
    far = np.concatenate([a, a, a]) * 0.2
    v, quiet = Vad(300), np.zeros(16000)
    out = [v.feed(f, Vad.OVER, 0.45 * usual) for f in frames(np.concatenate([quiet, far, quiet]))]
    assert not any(x[0] for x in out) and any(x[3] for x in out) and v.faint
    both, at = far.copy(), len(a)
    both[at:at + len(a)] += a
    v = Vad(300)
    out = [v.feed(f, Vad.OVER, 0.45 * usual) for f in frames(np.concatenate([quiet, both, quiet]))]
    begin = [i for i, x in enumerate(out) if x[0]]
    first = next(i for i, f in enumerate(frames(a)) if audio.rms(f) > 0.02)
    assert begin and begin[0] - (16000 + at) // 640 - first <= 20      # перебивает так же быстро
    assert len(next(x[1] for x in out if x[0])) <= (v.LEAD + 20) * Vad.FRAME      # чужие слова к фразе не прицепились


def test_voice_nearby_does_not_hold_the_answer(monkeypatch):
    """Клиент договорил, а рядом продолжают: фраза всё равно заканчивается."""
    monkeypatch.setattr(audio, "_net", NET)
    a = speech().astype(np.float32)
    sound = np.concatenate([np.zeros(16000), a, *[a * 0.08] * 3])
    v, usual = Vad(400), float(np.median([audio.rms(f) for f in frames(a) if audio.rms(f) > 0.02]))
    out = [v.feed(f, Vad.IDLE, 0.3 * usual) for f in frames(sound)]
    began, ended = ([i for i, x in enumerate(out) if x[k]] for k in (0, 2))
    assert ended and len(began) == len(ended) and ended[-1] * 640 < 16000 + len(a) + 16000
