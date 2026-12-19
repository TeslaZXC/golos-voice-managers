"""Платная озвучка: деньги считаются точно, лимиты не обойти, разговор не обрывается."""
import time

import httpx
import numpy as np
import pytest

from app import config, speech, spend, store, tunnel
from app.links import CallError
from tests import fakes
from tests.conftest import BASE
from tests.test_app import last_call, run

CORAL = "tunnel:gpt-4o-mini-tts:coral"
V = config.VOICE_BY_ID[CORAL]
FIRST = ["Понял, пшеница.", "Какой объём в тоннах?"]


def net(name):
    return next((n for n in spend.summary()["nets"] if n["id"] == name), None)


def rows():
    return [dict(r) for r in store._run("SELECT * FROM spend ORDER BY id")]


def freq(audio):
    a = np.frombuffer(audio[:48000], "<i2").astype(float)
    return np.fft.rfftfreq(len(a), 1 / 24000)[np.abs(np.fft.rfft(a)).argmax()]


def test_paid_voice_speaks_and_is_counted():
    events, audio = run([(2.5, 3.2)], timeout=8, query="?voice=" + CORAL)
    said = [x["input"] for x in fakes.TUNNEL["said"]]
    assert said[0].startswith("Здравствуйте! Меня зовут Анна,") and said[1:3] == FIRST
    assert {x["voice"] for x in fakes.TUNNEL["said"]} == {"coral"}
    assert abs(freq(audio) - 660) < 3 and abs(freq(audio[-48000:]) - 660) < 3    # звучит он, а не запас Gemini
    cost = sum(map(len, said)) * 0.003
    assert sum(r["rub"] for r in rows()) == pytest.approx(cost) and all(r["exact"] for r in rows())
    assert [e["rub"] for e in events if e["type"] == "spent"][-1] == pytest.approx(cost, abs=1e-3)
    c = last_call()
    assert c["metrics"]["spent_rub"] == round(cost, 2) and c["config"]["robot_name"] == "Анна" and "free_after" not in c["metrics"]
    assert store.get_manager()["voice"] == "gemini:Charon" and "robot_name" not in store.get_manager()   # кампания не изменилась
    assert next(e for e in events if e["type"] == "ready")["name"] == "Анна"      # голос женский, и зовут робота женским именем
    assert "в женском роде" in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]
    assert fakes.GEMINI["setup"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"


def test_same_phrase_is_paid_once():
    run([(2.5, 3.2)], timeout=7, query="?voice=" + CORAL)
    paid, spent = len(fakes.TUNNEL["said"]), sum(r["rub"] for r in rows())
    run([(2.5, 3.2)], timeout=7, query="?voice=" + CORAL)
    assert paid == 3 and len(fakes.TUNNEL["said"]) == paid and sum(r["rub"] for r in rows()) == spent
    s = net("tunnel")
    assert s["saved"] == pytest.approx(spent) and s["total"] == pytest.approx(spent) and next(m for m in s["models"] if m["id"] == V["model"])["requests"] == 3


def test_call_limit_switches_to_free_voice():
    spend.set_limits({"call": 1.6})      # хватает на приветствие, дальше не хватает запаса
    events, audio = run([(2.5, 3.2)], timeout=8, query="?voice=" + CORAL)
    assert len(fakes.TUNNEL["said"]) == 1
    note = next(e["text"] for e in events if e["type"] == "voice")
    assert "лимит на один разговор" in note and "голос Google" in note
    assert abs(freq(audio) - 660) < 3 and abs(freq(audio[-48000:]) - 440) < 3
    assert any("тоннах" in e.get("text", "") for e in events if e["type"] == "line")


def test_low_balance_never_pays():
    spend.set_balance(20.5)
    fakes.TUNNEL["balance"] = 20.5
    events, audio = run([(2.5, 3.2)], timeout=6, query="?voice=" + CORAL)
    assert not fakes.TUNNEL["said"] and not rows() and audio
    assert "мы не трогаем" in next(e["text"] for e in events if e["type"] == "voice")


def test_provider_failure_keeps_the_question():
    run([], timeout=3, query="?voice=" + CORAL)      # приветствие оплачено и записано
    fakes.TUNNEL["fail"] = 402
    before = rows()
    events, audio = run([(2.5, 3.2)], timeout=8, query="?voice=" + CORAL)
    assert "кончились деньги" in next(e["text"] for e in events if e["type"] == "voice")
    assert abs(freq(audio[-48000:]) - 440) < 3 and events[-1]["type"] != "error"
    assert sum(r["rub"] for r in rows()) == sum(r["rub"] for r in before)
    assert sum(e["type"] == "voice" for e in events) == 1


def test_interrupted_answer_is_not_ordered_further():
    long = "Первая довольно длинная фраза ответа. Вторая фраза. Третья фраза. Четвёртая фраза. Пятая фраза."
    old, fakes.ANSWERS[0] = fakes.ANSWERS[0], long
    try:
        run([(2.5, 3.2), (4.6, 5.4)], timeout=7.5, query="?voice=" + CORAL)
    finally:
        fakes.ANSWERS[0] = old
    said = [x["input"] for x in fakes.TUNNEL["said"]]
    assert "Первая довольно длинная фраза ответа." in said and "Пятая фраза." not in said


def test_limits_hold_under_race_and_pending_price():
    from concurrent.futures import ThreadPoolExecutor
    spend.set_limits({"day": 1.5})
    text = "а" * 200      # 0,60 ₽

    def one(_):
        try:
            return spend.reserve("call", V, text, "x")
        except CallError:
            return None
    with ThreadPoolExecutor(8) as pool:
        ids = [x for x in pool.map(one, range(20)) if x]
    assert len(ids) == 2 and sum(r["rub"] for r in rows()) == pytest.approx(1.2)
    spend.settle(ids[0])
    assert spend.summary()["estimated"] == pytest.approx(1.2)
    spend.cancel(ids[0])
    assert sum(r["rub"] for r in rows()) == pytest.approx(0.6)
    assert not spend.blocked(need=0.5) and spend.blocked(need=1)


def test_stand_samples_and_pages():
    get = lambda p: httpx.get(f"http://{BASE}{p}")
    data = get("/api/stand").json()
    assert data == {"ready": True, "blocked": ""}
    wait = lambda: next(m for m in net("tunnel")["models"] if m["id"] == V["model"])["wait"]
    assert wait() is None and get(f"/audio/stand/{CORAL}").status_code == 404 and not fakes.TUNNEL["said"]
    for _ in range(2):
        assert httpx.post(f"http://{BASE}/api/stand/sample", json={"voice": CORAL}).status_code == 200
    assert len(fakes.TUNNEL["said"]) == 1 and get(f"/audio/stand/{CORAL}").content[:4] == b"RIFF"
    assert httpx.post(f"http://{BASE}/api/stand/sample", json={"voice": "gemini:Kore"}).status_code == 404
    assert wait() is not None
    assert set(fakes.TUNNEL["said"].pop()) == {"model", "input", "voice", "response_format"}   # за указания о стиле берут деньги
    tunnel._asked = -100
    s = get("/api/spend").json()
    n, rub = next(n for n in s["nets"] if n["id"] == "tunnel"), pytest.approx(len(speech.SAMPLE) * 0.003)
    assert n["balance"]["rub"] == pytest.approx(500 - len(speech.SAMPLE) * 0.003, abs=1e-3) and n["name"] == "AITUNNEL"
    assert n["today"] == n["month"] == n["days"][-1] == s["limited"] == rub and len(n["days"]) == len(s["span"]) == 14 and s["recent"][0]["voice"] == "Корал"
    put = lambda b: httpx.put(f"http://{BASE}/api/spend/limits", json=b)
    assert put({"day": 5}).json() == {"day": 5, "call": 10, "keep": 20}
    assert put({"day": -1}).status_code == put({"x": 1}).status_code == put({"day": True}).status_code == 422


def test_retired_voice_cannot_be_chosen_but_stays_in_history():
    old = "tunnel:eleven-v4-turbo:gelrownZgbRhxH6LI78J"
    assert httpx.put(f"http://{BASE}/api/manager", json={"voice": old}).status_code == 422
    store._run("INSERT INTO spend(at,kind,model,voice,chars,rub) VALUES(?,'call','eleven-v4-turbo',?,9,1)", (time.time(), old))
    assert spend.summary()["recent"][0]["model"] == "Eleven V4 Turbo" and net("tunnel")["total"] == 1
    assert next(m for m in net("tunnel")["models"] if m["id"] == "eleven-v4-turbo")["rub"] == 1


def test_no_key_is_explained(monkeypatch):
    monkeypatch.setenv("AITUNNEL_API_KEY", "")
    events, _ = run([], timeout=3, query="?voice=" + CORAL)
    assert "ключ AITUNNEL" in next(e["text"] for e in events if e["type"] == "voice") and not rows()
    assert events[-1]["type"] != "error"      # разговор идёт голосом Google
    assert "SECRET" not in str(events)


def test_old_days_do_not_block():
    store._run("INSERT INTO spend(at,kind,model,voice,chars,rub) VALUES(?,?,?,?,?,?)", (time.time() - 2 * 86400, "call", V["model"], CORAL, 9999, 80))
    assert not spend.blocked() and net("tunnel")["today"] == 0 and net("tunnel")["total"] == 80
