"""Живость разговора: фон, «угу», фраза ожидания, тихий микрофон, паузы, автоответчик."""
import asyncio
import base64
import wave

import httpx
import numpy as np
import pytest

from app import actions, call, config, greeting, lively, stt, store
from app.audio import IN_RATE, Gain, Recorder, rms
from tests import fakes
from tests.conftest import BASE
from tests.test_app import last_call, put, run

BEEP = fakes.tone(300, freq=880)      # вместо записанного «угу»


def record(*texts, voice="gemini:Charon"):
    m = store.get_manager()
    for text in texts:
        file = greeting.path({**m, "voice": voice, "greeting": text})
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(BEEP)


def test_room_is_quiet_and_seamless():
    for kind in ("room", "office"):
        a = lively.room(kind, 8000).astype(float) / 32768
        assert 0.002 < np.sqrt(np.mean(a * a)) < 0.006 and np.abs(a).max() < 0.06, kind
        joint = np.abs(np.diff(np.concatenate([a[-200:], a[:200]]))).max()
        assert joint < 0.03, kind      # щелчка на стыке нет
    assert not lively.room("").any()
    r = httpx.get(f"http://{BASE}/audio/room/office/24000")
    assert r.status_code == 200 and r.content[:4] == b"RIFF" and len(r.content) == 44 + 2 * 24000 * lively.LOOP
    assert httpx.get(f"http://{BASE}/audio/room/x/24000").status_code == 404 and httpx.get(f"http://{BASE}/audio/room/room/8000").status_code == 404
    assert put(room="бар").status_code == 422 and put(nods="да").status_code == 422 and put(room="office", nods=False).status_code == 200


def test_nod_while_client_talks_long(monkeypatch):
    monkeypatch.setattr(config, "NODS", ["Угу.", "Ага."])
    put(pause_ms=400)
    record("Угу.", "Ага.")
    plan = [(2.5, 8.0), (8.24, 10.0)]      # рассказ с коротким вдохом
    events, audio = run(plan, timeout=13)
    nods = [e for e in events if e["type"] == "nod"]
    assert len(nods) == 1
    start = next(e["at"] for e in events if e["type"] == "ready")
    assert 8.0 <= nods[0]["at"] - start <= 8.6
    assert base64.b64decode(nods[0]["pcm"])
    c = last_call()
    assert c["metrics"]["nods"] == 1 and not any("гу" in x["text"] for x in c["transcript"] if x["who"] == "bot")
    assert len([x for x in c["transcript"] if x["who"] == "user"]) == 1      # фраза человека не разорвалась
    with wave.open(str(config.DATA / "audio" / f"{c['id']}.wav")) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2)
    part = a[int(8.05 * IN_RATE):int(8.7 * IN_RATE), 1]
    assert np.abs(part).max() > 2000      # в записи «угу» слышно


def test_no_nod_when_switched_off_or_short(monkeypatch):
    monkeypatch.setattr(config, "NODS", ["Угу."])
    record("Угу.")
    put(pause_ms=400, nods=False)
    events, _ = run([(2.5, 8.0), (8.24, 9.0)], timeout=10)
    assert not [e for e in events if e["type"] == "nod"]
    put(nods=True)
    events, _ = run([(2.5, 4.0), (4.24, 5.0)], timeout=7)
    assert not [e for e in events if e["type"] == "nod"]


def working():
    return [{**a, "enabled": True} for a in config.DEFAULT_MANAGER["actions"]]


def test_phrases_are_recorded_once(monkeypatch):
    monkeypatch.setattr(config, "NODS", ["Угу."])
    monkeypatch.setattr(config, "WAIT", "Секунду.")
    fakes.SPOKEN.clear()
    m = {**config.DEFAULT_MANAGER, "actions": working(), "voice": "gemini:Puck", "greeting": "Добрый день, это проверка записи."}
    assert lively.phrases(m) == ["Угу.", "Секунду."] and lively.phrases({**m, "nods": False, "actions": []}) == []
    asyncio.run(greeting.prepare(m, lively.phrases(m)))
    assert set(fakes.SPOKEN) == {m["greeting"], "Угу.", "Секунду."}
    said = len(fakes.SPOKEN)
    asyncio.run(greeting.prepare(m, lively.phrases(m)))
    voice = config.voice("gemini:Puck")
    assert len(fakes.SPOKEN) == said and lively.recorded(m, voice, "Угу.") and lively.nod(m, voice, "")[0] == "Угу." and lively.nod(m, voice, "Угу.") == ("", b"")


def slow_action(monkeypatch, seconds):
    async def run_(a, args, cid, transport=None):
        await asyncio.sleep(seconds)
        return {"ok": True, "tool_call_id": "r1", "answer": {"free_days": ["завтра"]}}
    monkeypatch.setattr(actions, "run", run_)
    key = store.save_manager({"actions": working()})["actions"][0]["key"]
    monkeypatch.setitem(fakes.GEMINI, "ask", {"id": "7", "name": key, "args": {}})
    monkeypatch.setitem(fakes.GEMINI, "mute", True)


@pytest.mark.parametrize("seconds,said", [(2.5, True), (0.3, False)])
def test_waiting_phrase(monkeypatch, seconds, said):
    """Чужая система думает дольше секунды, а модель молчит: человек слышит готовую фразу."""
    monkeypatch.setattr(config, "WAIT", "Секунду, уточню информацию.")
    record(config.WAIT)
    slow_action(monkeypatch, seconds)
    events, _ = run([(2.5, 3.2)], timeout=8)
    lines = [e["text"] for e in events if e["type"] == "line" and e["who"] == "bot"]
    assert (config.WAIT in lines) is said


@pytest.mark.parametrize("level", [0.01, 0.02, 0.2])
def test_quiet_microphone_is_raised(level):
    gain, t = Gain(), np.arange(640) / IN_RATE
    frame = (np.sin(2 * np.pi * 300 * t) * level * 1.414 * 32767).astype("<i2").tobytes()
    out = [rms(gain(frame)) for _ in range(20)][-1]
    assert out == pytest.approx(level if level > Gain.GOAL else min(Gain.GOAL, level * Gain.MOST), rel=0.06)
    silent = bytes(1280)
    assert gain(silent) == silent


def test_pause_follows_the_speaker():
    talk = call.Call(None, store.get_manager())
    first = talk.vad.pause
    for _ in range(5):
        talk.pace(True)
    assert talk.vad.pause == call.Call.SLOWEST * IN_RATE // 1000
    for _ in range(20):
        talk.pace(False)
    assert talk.vad.pause == first


@pytest.mark.parametrize("text,yes", [
    ("Абонент временно недоступен, перезвоните позже", True), ("Оставьте, пожалуйста, сообщение после сигнала", True), ("Оставьте сообщение после сигнала", True),
    ("Аппарат абонента выключен или находится вне зоны действия сети", True), ("Вас приветствует голосовая почта", True), ("Здравствуйте, вы позвонили, говорите после короткого сигнала", True),
    ("Да, слушаю, КФХ Рассвет", False), ("Отправьте мне сообщение в мессенджер", False), ("Я сейчас не могу, перезвоните", False)])
def test_answering_machine_phrases(text, yes):
    assert bool(call.MACHINE.search(text)) is yes


def test_answering_machine_is_dropped(monkeypatch):
    fakes.HEARD["text"] = "Абонент не отвечает, оставьте сообщение после сигнала"
    put(ear="grok-stt-2.0")
    events, _ = run([(2.5, 3.2)], timeout=10)
    ended = next(e for e in events if e["type"] == "ended")
    assert ended["reason"] == "Ответил автоответчик" and ended["at"] < 7
    c = last_call()
    for _ in range(30):
        if (r := store.get_result(c["id"])) and r["status"] == "done":
            break
        c = last_call()
    assert r["action"] == "retry" and r["issues"] == ["Ответил автоответчик"] and not fakes.EXTRACT["prompts"]


def test_recognition_knows_campaign_words():
    words = stt.vocabulary(store.get_manager())
    assert "ЗерноТрейд" in words and "НДС" in words and len(words) <= 501


def test_aside_does_not_move_robot_clock():
    rec = Recorder()
    rec.add_client(bytes(3200))
    rec.add_aside(BEEP)
    assert not rec.bot_playing and rec.bot_end == 0
