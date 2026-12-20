"""Платная озвучка: деньги считаются точно, лимиты не обойти, разговор не обрывается."""
import time

import httpx
import numpy as np
import pytest

from app import config, mind, speech, spend, store, tunnel
from app.call import WRAP
from app.links import CallError
from tests import fakes
from tests.conftest import BASE, VOICE
from tests.test_app import last_call, run

V = config.VOICE_BY_ID[VOICE]
FIRST = ["Понял, пшеница.", "Какой объём в тоннах?"]


def net(name):
    return next((n for n in spend.summary()["nets"] if n["id"] == name), None)


def rows():
    return [dict(r) for r in store._run("SELECT * FROM spend ORDER BY id")]


def freq(audio):
    a = np.frombuffer(audio[:48000], "<i2").astype(float)
    return np.fft.rfftfreq(len(a), 1 / 24000)[np.abs(np.fft.rfft(a)).argmax()]


def said():
    return [x["text"] for x in fakes.ELEVEN]


def test_paid_voice_speaks_and_is_counted():
    events, audio = run([(2.5, 3.2)], timeout=8)
    assert said()[0].startswith("Здравствуйте! Меня зовут Алексей,") and said()[1:3] == FIRST
    assert abs(freq(audio) - 880) < 3 and abs(freq(audio[-48000:]) - 880) < 3
    cost = sum(spend.price(V["model"], len(t)) for t in said())
    assert sum(r["rub"] for r in rows()) == pytest.approx(cost) and cost
    assert [e["rub"] for e in events if e["type"] == "spent"][-1] == pytest.approx(cost, abs=1e-3)
    c = last_call()
    assert c["metrics"]["spent_rub"] == round(cost, 2) and c["config"]["robot_name"] == "Алексей" and "robot_name" not in store.get_manager()


def test_same_phrase_is_paid_once():
    run([(2.5, 3.2)], timeout=7)
    paid, spent = len(said()), sum(r["rub"] for r in rows())
    run([(2.5, 3.2)], timeout=7)
    assert paid == 3 and len(said()) == paid and sum(r["rub"] for r in rows()) == spent
    s = net("eleven")
    assert s["saved"] == pytest.approx(spent) and s["total"] == pytest.approx(spent) and next(m for m in s["models"] if m["id"] == V["model"])["requests"] == 3


def test_call_limit_makes_the_robot_wrap_up(monkeypatch):
    """Разговор дошёл до своего лимита: робот не замолкает на полуслове, а повторяет записанное и прощается."""
    monkeypatch.setenv("YANDEX_API_KEY", "SECRET-Y")
    store.save_manager({"ear": "auto"})
    fakes.YANDEX["text"] = "пшеница есть"
    monkeypatch.setattr(spend, "over", lambda call_id: True)
    run([(2.5, 3.2), (7.0, 7.7)], timeout=11)
    assert fakes.GEMINI["texts"][0].startswith(WRAP) and WRAP not in fakes.GEMINI["texts"][1]      # просим один раз


def test_money_runs_out_in_the_middle(monkeypatch):
    real = spend.blocked
    monkeypatch.setattr(spend, "blocked", lambda call_id="", *a, **k: "Сработал лимит на один разговор: 10 ₽." if call_id and len(said()) > 1 else real(call_id, *a, **k))
    events, _ = run([(2.5, 3.2)], timeout=9)
    assert events[-1]["type"] == "ended" and events[-1]["reason"] == "Разговор дошёл до лимита трат" and len(said()) == 2
    assert not [e for e in events if e["type"] == "voice"]      # другой голос лимит не обходит


def test_started_call_outlives_the_day_limit():
    spend.set_limits({"day": 2, "call": 10})
    store._run("INSERT INTO spend(at,kind,model,voice,chars,rub,call_id) VALUES(?,'call',?,?,9,1.9,'a')", (time.time(), V["model"], VOICE))
    assert "дневной лимит" in spend.blocked() and "дневной лимит" in spend.blocked("a")
    spend.GOING.add("a")
    try:
        assert not spend.blocked("a") and not spend.over("a")
        store._run("UPDATE spend SET rub=10.5")
        assert spend.over("a") and not spend.blocked("a", 1)      # запас на прощание
        store._run("UPDATE spend SET rub=15")
        assert "один разговор" in spend.blocked("a", 1)
    finally:
        spend.GOING.discard("a")


def test_low_balance_turns_off_only_aitunnel(monkeypatch):
    assert mind.able("deepseek-v4-flash")
    spend.set_balance(20.01)
    assert not mind.able("deepseek-v4-flash") and not spend.refuses(V, "t")
    assert "мы не трогаем" in spend.blocked("t", 0.5, "tunnel") and not spend.blocked()


def test_provider_failure_keeps_the_question(monkeypatch):
    monkeypatch.setenv("YANDEX_API_KEY", "SECRET-Y")
    run([], timeout=3)      # приветствие оплачено и записано
    monkeypatch.setenv("ELEVENLABS_API_KEY", "free")
    events, audio = run([(2.5, 3.2)], timeout=8)
    note = [e for e in events if e["type"] == "voice"]
    assert len(note) == 1 and "платном тарифе" in note[0]["text"] and note[0]["id"].startswith("yandex:")
    assert abs(freq(audio) - 880) < 3 and abs(freq(audio[-48000:]) - 550) < 3 and events[-1]["type"] != "error"
    assert "тоннах" in " ".join(x["body"]["text"] for x in fakes.VOICES["said"]) and last_call()["metrics"]["voice_failed"]
    assert sum(r["model"] == V["model"] for r in rows() if r["rub"]) == 1      # за отказ не платим


def test_interrupted_answer_is_not_ordered_further():
    long = "Первая довольно длинная фраза ответа. Вторая фраза. Третья фраза. Четвёртая фраза. Пятая фраза. Шестая фраза. Седьмая фраза."
    old, fakes.ANSWERS[0] = fakes.ANSWERS[0], long
    try:
        run([(2.5, 3.2), (4.6, 5.4)], timeout=7.5)
    finally:
        fakes.ANSWERS[0] = old
    assert "Первая довольно длинная фраза ответа." in said() and "Седьмая фраза." not in said()


def test_limits_hold_under_race_and_pending_price():
    from concurrent.futures import ThreadPoolExecutor
    spend.set_limits({"day": 1.5})
    paid = {"model": "nova-3", "id": "", "provider": "tunnel"}

    def one(_):
        try:
            return spend.reserve("hear", paid, "", "x", 0.6)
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


def test_stand_samples_and_pages(monkeypatch):
    monkeypatch.setenv("YANDEX_API_KEY", "SECRET-Y")
    get, voice = lambda p: httpx.get(f"http://{BASE}{p}"), "yandex:sofia:casual"
    assert get("/api/stand").json() == {"blocked": ""}
    wait = lambda: next(m for m in net("yandex")["models"] if m["id"] == "yandex-livetts")["wait"]
    assert wait() is None and get(f"/audio/stand/{voice}").status_code == 404 and not fakes.VOICES["said"]
    for _ in range(2):
        assert httpx.post(f"http://{BASE}/api/stand/sample", json={"voice": voice}).status_code == 200
    assert len(fakes.VOICES["said"]) == 1 and get(f"/audio/stand/{voice}").content[:4] == b"RIFF"
    assert httpx.post(f"http://{BASE}/api/stand/sample", json={"voice": "gemini:Kore"}).status_code == 404
    assert wait() is not None
    tunnel._asked = -100
    s = get("/api/spend").json()
    n, rub = next(n for n in s["nets"] if n["id"] == "yandex"), pytest.approx(spend.price("yandex-livetts", len(speech.SAMPLE)))
    assert next(n for n in s["nets"] if n["id"] == "tunnel")["balance"]["rub"] == 500
    assert n["today"] == n["month"] == n["days"][-1] == s["limited"] == rub and len(n["days"]) == len(s["span"]) == 14 and s["recent"][0]["voice"] == "София"
    put = lambda b: httpx.put(f"http://{BASE}/api/spend/limits", json=b)
    assert put({"day": 5}).json() == {"day": 5, "call": 10, "keep": 20}
    assert put({"day": -1}).status_code == put({"x": 1}).status_code == put({"day": True}).status_code == 422


def test_retired_voices_cannot_be_chosen_but_stay_in_history():
    for old in ("tunnel:gpt-4o-mini-tts:coral", "gemini:Kore", "fish:bf75c2e80b0e441485eeec20330a75fa"):
        assert httpx.put(f"http://{BASE}/api/manager", json={"voice": old}).status_code == 422
    add = "INSERT INTO spend(at,kind,model,voice,chars,rub) VALUES(?,'call',?,?,9,1)"
    store._run(add, (time.time() - 1, "gpt-4o-mini-tts", "tunnel:gpt-4o-mini-tts:coral"))
    store._run(add, (time.time(), "s3-pro", "fish:x"))
    recent = spend.summary()["recent"]
    assert [(x["model"], x["net"], x["voice"]) for x in recent] == [("Fish Audio S3 Pro", "Fish Audio", "Голос Fish Audio"), ("GPT-4o mini TTS", "AITUNNEL", "Голос GPT")]
    assert net("fish")["total"] == 1 and not net("fish")["ready"] and "Fish Audio" not in spend.summary()["waiting"]
    assert next(m for m in net("tunnel")["models"] if m["id"] == "gpt-4o-mini-tts")["rub"] == 1


def test_old_campaign_gets_a_living_voice():
    was = lambda v: store.living_voice({"voice": v, "title": "Моя"})
    assert was("gemini:Kore") == was("tunnel:gpt-4o-mini-tts:coral") == was("fish:bf75c2e80b0e441485eeec20330a75fa") == {"voice": "yandex:sofia:casual", "title": "Моя"}
    assert was("gemini:Charon")["voice"] == was("tunnel:gpt-4o-mini-tts:cedar")["voice"] == "yandex:denis:casual"
    assert was(VOICE)["voice"] == VOICE and was("yandex:irina:sales")["voice"] == "yandex:irina:sales" and set(config.DEFAULT_VOICE.values()) <= set(config.VOICE_BY_ID)


def test_old_days_do_not_block():
    store._run("INSERT INTO spend(at,kind,model,voice,chars,rub) VALUES(?,?,?,?,?,?)", (time.time() - 2 * 86400, "call", V["model"], VOICE, 9999, 80))
    assert not spend.blocked() and net("eleven")["today"] == 0 and net("eleven")["total"] == 80
