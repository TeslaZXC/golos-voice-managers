import asyncio
import json
import re
import time
import wave

import httpx
import numpy as np
import pytest
import websockets

from app import call, config, greeting, main, speech, store
from app.audio import Recorder, Vad
from tests import fakes

from tests.conftest import BASE

EGOR = "eleven:qJBO8ZmKp4te7NTtYgzz"


def put(**patch):
    return httpx.put(f"http://{BASE}/api/manager", json=patch)


LOUD, QUIET = fakes.tone(40, 16000, 300), bytes(1280)


async def talk(plan, timeout=25, stop=None, query=""):
    """plan: список (секунда, секунда) громкой речи. Возвращает события, звук и время."""
    events, audio, t0 = [], bytearray(), time.monotonic()
    async with websockets.connect(f"ws://{BASE}/ws/call{query}", origin=f"http://{BASE}") as ws:
        ready = asyncio.Event()

        async def mic():
            await ready.wait()
            start, i = time.monotonic(), 0
            while True:
                t = i * 0.04
                await ws.send(LOUD if any(a <= t < b for a, b in plan) else QUIET)
                for kind, at in (stop or []):
                    if abs(at - t) < 0.02:
                        await ws.send(json.dumps({"type": kind}))
                i += 1
                await asyncio.sleep(max(0, start + i * 0.04 - time.monotonic()))
        task = asyncio.create_task(mic())
        try:
            async with asyncio.timeout(timeout):
                async for m in ws:
                    if isinstance(m, bytes):
                        audio += m
                    else:
                        events.append({**json.loads(m), "at": time.monotonic() - t0})
                        ready.set() if events[-1]["type"] == "ready" else None
        except (TimeoutError, websockets.ConnectionClosed):
            pass
        task.cancel()
    return events, bytes(audio)


def run(*a, **k):
    return asyncio.run(talk(*a, **k))


def last_call():
    """Последний звонок, когда он записан целиком: после отбоя сервер ещё закрывает соединения."""
    end = time.monotonic() + 10
    time.sleep(0.3)
    while not store.list_calls()[0]["ended"] and time.monotonic() < end:
        time.sleep(0.05)
    return store.list_calls()[0]


def test_catalog_matches_files():
    data = httpx.get(f"http://{BASE}/api/voices").json()
    assert sum(v["provider"] == "gemini" for v in data["voices"]) == 30
    assert sum(v["provider"] == "eleven" for v in data["voices"]) == 59      # и голос из своего аккаунта
    assert len({v["id"] for v in data["voices"]}) == len(data["voices"]) == 100 + 12 + 16      # Яндекс и Fish Audio видны до ключа
    assert [v["name"] for v in data["voices"] if v["provider"] == "tunnel"] == ["Корал", "Марин", "Нова", "Кедр", "Оникс", "Сейдж", "Шиммер", "Эш", "Верс", "Эхо", "Баллад"]
    for v in data["voices"]:
        if v["listen"] == "own":      # образец записывается по кнопке, он стоит денег
            assert v["has_sample"] is False and v["sample_rub"] > 0 and v["provider"] in ("tunnel", "yandex", "eleven")
            continue
        if v["link"]:
            assert v["provider"] == "fish" and v["link"].startswith("https://platform.r2.fish.audio/")
            continue
        for kind in ["clean"] + ["phone"] * v["has_phone"]:
            r = httpx.get(f"http://{BASE}/audio/voice/{v['id']}/{kind}")
            assert r.status_code == 200 and len(r.content) > 5000, v["name"]


def test_apply_voice_reaches_gemini():
    assert put(voice="gemini:Leda").json()["manager"]["voice"] == "gemini:Leda"
    events, audio = run([], timeout=2)
    speech = fakes.GEMINI["setup"]["generationConfig"]["speechConfig"]
    assert speech["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Leda"
    assert "в женском роде" in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]
    assert speech["languageCode"] == "ru-RU" and audio and not fakes.ELEVEN


def test_settings_apply_without_restart():
    put(names_m="Марк", company="Ромашка {x}", greeting="Добрый день!")
    events, _ = run([], timeout=2)
    prompt = fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]
    assert "Ты — Марк," in prompt and "Ромашка {x}" in prompt
    assert events[-1]["text"].startswith("Добрый день!") if events[-1]["type"] == "line" else True


@pytest.mark.parametrize("patch", [{"voice": "gemini:Nobody"}, {"pause_ms": 1}, {"pause_ms": "500"}, {"greeting": " "}, {"hack": 1}, {"goal": "x" * 2001}])
def test_bad_settings_rejected(patch):
    before = store.get_manager()
    assert put(**patch).status_code == 422
    assert store.get_manager() == before


def test_eleven_voice_speaks_by_sentences():
    put(voice=EGOR)
    events, audio = run([(0.5, 1)], timeout=4)
    said, hello = [x["text"] for x in fakes.ELEVEN], config.dress(store.get_manager())["greeting"]
    assert hello in said and [x for x in said if x != hello][:2] == ["Понял, пшеница.", "Какой объём в тоннах?"]   # приветствие могли записать и заранее
    assert "qJBO8ZmKp4te7NTtYgzz/stream?output_format=pcm_24000" in fakes.ELEVEN[0]["path"]
    a = np.frombuffer(audio, "<i2").astype(float)
    peak = np.fft.rfftfreq(24000, 1 / 24000)[np.abs(np.fft.rfft(a[:24000])).argmax()]
    assert abs(peak - 880) < 3   # слышен ElevenLabs, а не звук Gemini (440 Гц)
    assert len(a) % 28800 == 0 and len(a) >= 3 * 28800
    assert all("previous_text" in x for x in fakes.ELEVEN if x["text"] != hello)   # продолжает тем же тоном, что и приветствие
    assert not fakes.TUNNEL["said"] and last_call()["metrics"]["spent_rub"] > 0      # чужие деньги тоже посчитаны


def test_full_call_ends_by_robot_and_is_saved():
    events, _ = run([(3, 4), (7, 8), (11, 12)])
    assert events[-1] == {**events[-1], "type": "ended", "reason": call.REASONS["robot"]}
    c = last_call()
    who = [x["who"] for x in c["transcript"]]
    assert who == ["bot", "user"] * 3 + ["bot"] and c["metrics"]["robot_reason"] == "всё собрано"
    with wave.open(str(config.DATA / "audio" / f"{c['id']}.wav")) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2)
        assert w.getframerate() == 16000
    assert np.abs(a[:, 0]).max() > 5000 and np.abs(a[:, 1]).max() > 5000


@pytest.mark.parametrize("voice", ["gemini:Puck", EGOR])
def test_greeting_is_recorded_once(voice, monkeypatch):
    full = "Здравствуйте, это закупки."
    put(voice=voice, greeting=full)
    monkeypatch.setitem(fakes.GEMINI, "lost", 2)    # Gemini не дослал конец текста, звук целый
    file = greeting.path(store.get_manager()) if voice != EGOR else speech.path(config.voice(EGOR), full)
    file.unlink(missing_ok=True)
    for _ in range(2):
        fakes.ELEVEN.clear()
        events, _ = run([], timeout=3)
        assert last_call()["transcript"][0]["text"] == full and events[0]["type"] == "ready"
    assert file.is_file() and not fakes.ELEVEN     # второй раз звучит запись
    assert "Не здоровайся" in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]


@pytest.mark.parametrize("voice", ["gemini:Puck", EGOR])
def test_barge_in_cuts_robot(voice):
    put(voice=voice)
    events, audio = run([(0.1, 1.1)], timeout=6)
    c = last_call()
    assert c["transcript"][0]["cut"] is True     # перебили прямо на приветствии
    fakes.GEMINI["interrupted"] = 0
    events, audio = run([(2.4, 2.8), (4.4, 5.4)], timeout=10)
    c = last_call()
    assert [x["who"] for x in c["transcript"]] == ["bot", "user", "bot", "user", "bot"], c["transcript"]
    assert c["transcript"][2]["cut"] is True and not c["transcript"][0].get("cut")
    assert fakes.GEMINI["interrupted"] == 1 and "interrupted" in [e["type"] for e in events]
    with wave.open(str(config.DATA / "audio" / f"{c['id']}.wav")) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2)
    assert np.abs(a[int(16000 * 5.0):int(16000 * 5.6), 1]).max() == 0


@pytest.mark.parametrize("slow", [0.5, 2.0])
def test_phrase_continued_after_pause_is_not_lost(slow):
    """Человек продолжил раньше, чем Gemini разобрал начало."""
    fakes.GEMINI["slow"] = slow
    events, _ = run([(4, 5), (5.9, 6.9)], timeout=12)
    first, second = fakes.GEMINI["phrases"][:2]
    said = [x["text"] for x in last_call()["transcript"] if x["who"] == "user"]
    if slow < 1:     # ответ успел зазвучать: человек его перебил, это две реплики
        assert second < first * 1.2 and said[:2] == ["Реплика клиента 1.", "Реплика клиента 2."]
    else:            # ответ ещё не звучал: фраза ушла заново целиком, в тексте одна строка
        assert second > first * 1.5 and said == ["Реплика клиента 2."], said


def test_knock_does_not_make_robot_deaf():
    fakes.GEMINI["deaf"] = 1
    run([(4, 4.3), (5.4, 6.4)], timeout=10)     # продолжили сразу после стука
    assert len(fakes.GEMINI["phrases"]) == 2
    assert [x["who"] for x in last_call()["transcript"]] == ["bot", "user", "bot"]


def test_knock_then_silence_hangs_up():
    put(silence_hangup_s=7)
    fakes.GEMINI["deaf"] = 1
    events, _ = run([(4, 4.3)])
    assert events[-1]["reason"] == call.REASONS["silence"]


def test_slow_gemini_is_not_taken_for_silence():
    put(silence_hangup_s=7)
    fakes.GEMINI["slow"] = 9
    events, _ = run([(4, 5)], timeout=19)
    assert not [e for e in events if e["type"] == "ended"]
    assert last_call()["transcript"][-1]["who"] == "bot"   # ответ дождались


def test_silence_hangs_up():
    put(silence_hangup_s=7)
    t = time.monotonic()
    events, _ = run([])
    took = time.monotonic() - t
    assert events[-1]["reason"] == call.REASONS["silence"] and 7 < took < 12, (took, [(e["type"], round(e["at"], 1)) for e in events])


@pytest.mark.parametrize("env,voice,text", [
    ({"GEMINI_API_KEY": ""}, "gemini:Puck", "Нет ключа Gemini"),
    ({"GEMINI_API_KEY": "bad"}, "gemini:Puck", "не принял ключ"),
    ({"GEMINI_API_KEY": "far"}, "gemini:Puck", "страны"),
    ({"GEMINI_WS_URL": "ws://127.0.0.1:1"}, "gemini:Puck", "Нет связи")])
def test_errors_are_clear(monkeypatch, env, voice, text):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    put(voice=voice)
    events, _ = run([], timeout=8)
    assert events[-1]["type"] == "error" and text in events[-1]["text"]


@pytest.mark.parametrize("key,text", [("", "нужен ключ ElevenLabs"), ("free", "платном тарифе")])
def test_voice_trouble_does_not_break_the_call(monkeypatch, key, text):
    monkeypatch.setenv("ELEVENLABS_API_KEY", key)
    put(voice=EGOR)
    events, audio = run([], timeout=4)
    note = next(e["text"] for e in events if e["type"] == "voice")
    assert text in note and "голос Google" in note and audio and events[-1]["type"] != "error"


def test_keys_never_leave_server():
    run([], timeout=1)
    cid = last_call()["id"]
    for url in ("/api/voices", "/api/manager", "/api/calls", f"/api/calls/{cid}", "/", "/app.js"):
        assert "SECRET" not in httpx.get(f"http://{BASE}{url}").text
    for url in ("/.env", "/../.env", "/%2e%2e/%2e%2e/.env", "/audio/call/..%2f..%2f.env"):
        assert httpx.get(f"http://{BASE}{url}").status_code == 404


def test_page_files_are_cached_by_version():
    """Скрипты и стили с версией в адресе браузер больше не переспрашивает, а страница всегда свежая."""
    page = httpx.get(f"http://{BASE}/")
    v = main.version()
    assert page.headers["cache-control"] == "no-cache" and f'src="app.js?v={v}"' in page.text and f'href="style.css?v={v}"' in page.text
    made = json.loads(page.text.split('<script type="importmap">')[1].split("</script>")[0])["imports"]
    for name in {m for f in main.STATIC.glob("*.js") for m in re.findall(r'from "(\./[\w-]+\.js)"', f.read_text(encoding="utf-8"))}:
        assert made[name] == f"{name}?v={v}"      # иначе один модуль загрузится дважды, старый и новый
    for url, want in ((made["./core.js"], "immutable"), ("/core.js", "no-cache"), ("/core.js?v=old", "no-cache"), ("/scene-phone.webp", "max-age=604800")):
        r = httpx.get(f"http://{BASE}/{url.lstrip('./')}")
        assert r.status_code == 200 and want in r.headers["cache-control"]


def test_foreign_sites_blocked():
    assert httpx.put(f"http://{BASE}/api/manager", json={}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert httpx.get(f"http://{BASE}/api/manager", headers={"Host": "evil.example"}).status_code == 400

    async def go():
        async with websockets.connect(f"ws://{BASE}/ws/call", origin="http://evil.example"):
            pass
    with pytest.raises(websockets.InvalidStatus):
        asyncio.run(go())


def test_env_file_is_reread(tmp_path, monkeypatch):
    f = tmp_path / "e"
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setenv("APP_ENV_FILE", str(f))
    assert config.key_for("gemini") == ""
    f.write_text("# x\nGEMINI_API_KEY= abc=1 \n", encoding="utf-8")
    assert config.key_for("gemini") == "abc=1"


def test_sentences():
    assert call.split_sentences("Цена 15.5 тысяч. Верно? Да") == (["Цена 15.5 тысяч.", "Верно?"], "Да")
    assert call.split_sentences("Да", True) == (["Да"], "")
    assert call.split_sentences("... ", True) == ([], "")


def test_recorder_cut():
    r = Recorder()
    r.add_bot(fakes.tone(1000))
    r.add_client(bytes(16000))
    tail = r.cut_bot()      # договаривает не дольше 0,2 с, голос гаснет, а не обрывается
    assert 0.06 <= tail <= 0.2 and r.bot_end == 8000 + round(tail * 16000) and r.bot_playing
    end = np.concatenate([b for _, b in r.bot])[-160:]
    assert np.abs(end[-16:]).max() < 900 and len(r.bot[0][1]) == 8000


def vad_run(frames, pause=500, **k):
    v, marks, sound = Vad(pause), [], 0
    for i, f in enumerate(frames):
        a, pcm, b, _ = v.feed(f, **k)
        sound += len(pcm) // 1280
        marks += [("start", i)] * a + [("end", i)] * b
    return marks, sound


def noise(amp, n, seed=1):
    r = np.random.default_rng(seed)
    return [r.normal(0, amp, 640).astype("<i2").tobytes() for _ in range(n)]


def test_vad_finds_phrase_with_lead_in():
    marks, sound = vad_run([QUIET] * 50 + [LOUD] * 25 + [QUIET] * 30)
    assert marks == [("start", 52), ("end", 87)]
    assert sound == 10 + 35   # 10 кадров запаса до начала, первый слог на месте


def test_vad_hears_quiet_microphone():
    quiet_voice = [(fakes.tone(40, 16000, 300)[:1280] and (np.frombuffer(fakes.tone(40, 16000, 300), "<i2") // 25).astype("<i2").tobytes())] * 25
    marks, _ = vad_run(noise(30, 50) + quiet_voice + noise(30, 30))    # речь около 0,01 при тихом фоне
    assert [m[0] for m in marks] == ["start", "end"]


def test_lost_microphone_ends_call():
    async def go():
        async with websockets.connect(f"ws://{BASE}/ws/call", origin=f"http://{BASE}") as ws:
            async with asyncio.timeout(15):
                async for m in ws:
                    if isinstance(m, str) and json.loads(m)["type"] == "error":
                        return json.loads(m)["text"]
    assert "Микрофон перестал" in asyncio.run(go())


def test_vad_keeps_phrase_over_short_pause():
    marks, _ = vad_run([QUIET] * 20 + [LOUD] * 10 + [QUIET] * 10 + [LOUD] * 10 + [QUIET] * 20)
    assert [m[0] for m in marks] == ["start", "end"]


def test_vad_ignores_clicks_and_steady_noise():
    assert vad_run([QUIET] * 20 + [LOUD] * 2 + [QUIET] * 20)[0] == []
    assert vad_run(noise(200, 500))[0] == []
    marks, _ = vad_run(noise(200, 100) + noise(1500, 25) + noise(200, 40))
    assert [m[0] for m in marks] == ["start", "end"]


def test_vad_recovers_from_loud_constant_noise():
    marks, _ = vad_run(noise(900, 2000))
    assert len(marks) <= 4


def test_cough_does_not_interrupt_robot():
    assert vad_run([QUIET] * 20 + [LOUD] * 7 + [QUIET] * 20, need=Vad.OVER)[0] == []
    assert vad_run([QUIET] * 20 + [LOUD] * 8 + [QUIET] * 20, need=Vad.OVER)[0] != []


def test_password_closes_everything(monkeypatch):
    from app import auth
    auth._fails.clear()
    monkeypatch.setenv("APP_PASSWORD", "верный-пароль")
    cid = last_call()["id"]
    with httpx.Client(base_url=f"http://{BASE}") as c:
        assert "type=\"password\"" in c.get("/").text
        for url in ("/api/voices", "/api/manager", "/api/calls", f"/audio/call/{cid}", "/app.js", "/audio/voice/gemini:Puck/clean"):
            assert c.get(url).status_code == 401, url
        assert c.put("/api/manager", json={}).status_code == 401
        with pytest.raises(websockets.InvalidStatus):
            asyncio.run(talk([], timeout=2))
        c.cookies.set("voice_session", f"{int(time.time()) + 999}.{'0' * 64}")
        assert c.get("/api/voices").status_code == 401
        c.cookies.clear()
        assert c.post("/login", data={"password": "нет"}).status_code == 403
        r = c.post("/login", data={"password": "верный-пароль"})
        assert r.status_code == 303 and "HttpOnly" in r.headers["set-cookie"]
        assert c.get("/api/voices").status_code == 200
        monkeypatch.setenv("APP_PASSWORD", "новый")   # смена пароля выкидывает всех
        assert c.get("/api/voices").status_code == 401


def test_password_guessing_is_limited(monkeypatch):
    from app import auth
    auth._fails.clear()
    monkeypatch.setenv("APP_PASSWORD", "верный-пароль")
    codes = [httpx.post(f"http://{BASE}/login", data={"password": str(i)}).status_code for i in range(10)]
    assert codes == [403] * 8 + [429] * 2
    auth._fails.clear()
