"""Сервисы живых голосов: говорят в разговоре, ломаются без потери вопроса, подключаются одним ключом."""
import asyncio
import base64
import json

import httpx
import numpy as np
import pytest

from app import config, services, speech, spend, store
from app.audio import loudness
from app.links import CallError
from tests import fakes
from tests.conftest import BASE, VOICE
from tests.test_app import last_call, run
from tests.test_spend import freq, rows

ONE = {"yandex": "yandex:sofia:casual", "cartesia": "cartesia:c-1", "inworld": "inworld:Nikolai"}


@pytest.fixture
def keys(monkeypatch):
    for s in ONE:
        monkeypatch.setenv(config.KEY_NAMES[s], "SECRET-" + s)


def say(voice_id, text="Какой объём в тоннах?", **kw):
    async def go():
        voice = config.VOICE_BY_ID[voice_id]
        async with services.client(voice["provider"]) as http:
            return b"".join([p async for p in speech.speak(http, voice, text, **kw)])
    return asyncio.run(go())


@pytest.mark.parametrize("fails,calls", [(1, 2), (9, 2)])
def test_lost_connection_is_tried_once_more_for_free(keys, fails, calls):
    seen = []

    def answer(request):
        seen.append(request)
        if len(seen) <= fails:
            raise httpx.ConnectError("нет связи")
        pcm = (np.sin(np.arange(24000) / 7) * 9000).astype("<i2").tobytes()
        return httpx.Response(200, text=json.dumps({"result": {"audioChunk": {"data": base64.b64encode(pcm).decode()}}}))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            return b"".join([p async for p in speech.speak(http, config.VOICE_BY_ID[ONE["yandex"]], f"Проверка связи {fails}")])
    if fails == 1:
        assert len(asyncio.run(go())) > 40000
    else:
        with pytest.raises(CallError, match="Нет связи с Яндекс"):
            asyncio.run(go())
        assert not sum(r["rub"] or 0 for r in rows())
    assert len(seen) == calls


def test_each_service_speaks_its_own_way(keys):
    for s in ("cartesia", "inworld"):
        assert asyncio.run(services.fetch(s)) == 1
    for s, voice in ONE.items():
        pcm = say(voice, "Цена 15 200 ₽/т.")
        assert len(pcm) == 48000 and abs(freq(pcm) - 550) < 3, s
    said = {x["service"]: x for x in fakes.VOICES["said"]}
    texts = [x["body"].get("text") or x["body"].get("transcript") for x in said.values()]
    assert texts == ["Цена 15200 рублей за тонну."] * 3
    assert said["yandex"]["body"]["hints"] == [{"voice": "sofia"}, {"role": "casual"}] and said["yandex"]["body"]["model"] == "livetts"
    assert "authorization: Api-Key SECRET-yandex".lower() in said["yandex"]["head"].lower()
    assert said["cartesia"]["body"]["voice"] == {"id": "c-1"} and said["inworld"]["body"]["voiceId"] == "Nikolai"
    assert "SECRET" not in str([dict(r) for r in rows()])
    say(ONE["yandex"], "Цена 15 200 ₽/т.")
    assert len(fakes.VOICES["said"]) == 3      # вторая просьба той же фразы звучит из записи


def test_service_voice_talks_in_a_call(keys):
    events, audio = run([(2.5, 3.2)], timeout=8, query="?voice=" + ONE["yandex"])
    said = [x["body"]["text"] for x in fakes.VOICES["said"] if x["service"] == "yandex"]
    assert said[0].startswith("Здравствуйте!") and "Какой объём в тоннах?" in " ".join(said)
    assert abs(freq(audio) - 550) < 3 and abs(freq(audio[-48000:]) - 550) < 3
    assert last_call()["metrics"]["spent_rub"] == round(sum(r["rub"] for r in rows()), 2) > 0


def test_broken_service_gives_way_to_another(keys):
    """Яндекс отказал: ту же фразу договаривает похожий голос ближайшего подключённого сервиса."""
    asyncio.run(services.fetch("cartesia"))
    run([], timeout=2, query="?voice=" + ONE["yandex"])      # приветствие записано
    fakes.VOICES["fail"]["yandex"] = 429
    events, audio = run([(2.5, 3.2)], timeout=8, query="?voice=" + ONE["yandex"])
    note = next(e for e in events if e["type"] == "voice")
    assert "Яндекс SpeechKit просит подождать" in note["text"] and "Светлана, Cartesia" in note["text"] and note["id"] == "cartesia:c-1"      # женский голос, хотя Inworld ближе
    assert "тоннах" in " ".join(x["body"].get("transcript", "") for x in fakes.VOICES["said"]) and any("тоннах" in e.get("text", "") for e in events if e["type"] == "line")


def test_spare_voice_is_the_closest_one(keys, monkeypatch):
    for s in ("cartesia", "inworld"):
        asyncio.run(services.fetch(s))
    sofia, denis = config.VOICE_BY_ID[ONE["yandex"]], config.VOICE_BY_ID["yandex:denis:casual"]
    assert services.spare(denis, {"yandex"})["id"] == ONE["inworld"] and services.spare(sofia, {"yandex"})["id"] == ONE["cartesia"]
    assert services.spare(config.VOICE_BY_ID[VOICE], {"eleven"})["provider"] == "yandex" and services.spare(sofia, set(services.SERVICES)) is None


def test_money_rules_for_services(keys):
    spend.set_limits({"call": 0.1, "day": 0.1})
    assert spend.refuses(config.VOICE_BY_ID[ONE["yandex"]], "t")
    assert spend.price("yandex-livetts", 60) == 0.25 and spend.price("yandex-livetts", 251) == 0.5
    spend.set_balance(20.5)      # мало денег на AITUNNEL: Яндекс платит из своего кошелька
    spend.set_limits({"call": 10, "day": 50})
    assert not spend.refuses(config.VOICE_BY_ID[ONE["yandex"]], "t") and spend.blocked("t", 1, "tunnel")


def test_key_opens_voices_by_itself(monkeypatch):
    page = httpx.get(f"http://{BASE}/api/voices").json()
    by = {s["id"]: s for s in page["services"]}
    assert list(by) == list(services.SERVICES) and "fish" not in by and not by["inworld"]["ready"] and by["inworld"]["key"] == "INWORLD_API_KEY" and by["eleven"]["count"] == 59
    assert by["cartesia"]["count"] == 0 and all(not v["ready"] for v in page["voices"] if v["provider"] == "yandex")
    monkeypatch.setenv("CARTESIA_API_KEY", "SECRET-C")
    monkeypatch.setenv("INWORLD_API_KEY", "плохой".encode().hex())
    page = httpx.get(f"http://{BASE}/api/voices").json()
    by = {s["id"]: s for s in page["services"]}
    assert by["cartesia"]["count"] == 1 and by["cartesia"]["ready"] and "не принял ключ" in by["inworld"]["problem"]
    v = next(v for v in page["voices"] if v["id"] == "cartesia:c-1")
    assert v["ready"] and v["name"] == "Светлана" and v["gender"] == "f" and v["listen"] == "own" and v["per_min"] > 2
    asked = fakes.VOICES["lists"]
    httpx.get(f"http://{BASE}/api/voices")
    assert fakes.VOICES["lists"] == asked      # второй раз не спрашиваем
    assert "SECRET" not in str(page)


def test_model_and_own_voice(keys):
    api = f"http://{BASE}/api/services"
    assert httpx.post(api + "/inworld/refresh").json() == {"count": 1} and config.VOICE_BY_ID[ONE["inworld"]]["gender"] == "m"
    assert httpx.put(api + "/inworld", json={"model": "inworld-tts-2-flash"}).status_code == 200
    assert config.VOICE_BY_ID[ONE["inworld"]]["model"] == "inworld-tts-2-flash" and httpx.put(api + "/inworld", json={"model": "x"}).status_code == 422
    assert httpx.put(api + "/fish", json={"model": "s3-pro"}).status_code == 404
    assert httpx.post(api + "/нет/refresh").status_code == 404
    new = httpx.post(api + "/yandex/voices", json={"voice": "zahar", "name": "Захар", "gender": "m"}).json()["id"]
    assert config.VOICE_BY_ID[new]["model"] == "yandex-general" and httpx.post(api + "/yandex/voices", json={"voice": "zahar", "name": "Захар", "gender": "m"}).status_code == 422
    assert httpx.post(api + "/yandex/voices", json={"voice": "а б", "name": "", "gender": "m"}).status_code == 422
    httpx.put(f"http://{BASE}/api/manager", json={"voice": new}).raise_for_status()
    assert httpx.delete(f"{api}/yandex/voices/{new}").status_code == 409
    httpx.put(f"http://{BASE}/api/manager", json={"voice": VOICE}).raise_for_status()
    assert httpx.delete(f"{api}/yandex/voices/{new}").status_code == 200 and new not in config.VOICE_BY_ID


def test_missing_key_is_explained():
    with pytest.raises(CallError, match="нужен ключ Яндекс SpeechKit"):
        say(ONE["yandex"])
    assert httpx.post(f"http://{BASE}/api/services/yandex/refresh").status_code == 409


def test_key_from_the_page(tmp_path):
    api = f"http://{BASE}/api/services"
    assert httpx.put(api + "/cartesia/key", json={"key": "с пробелом и кириллицей"}).status_code == 422
    r = httpx.put(api + "/cartesia/key", json={"key": "wrong-key-1"})
    assert r.status_code == 409 and "не принял" in r.json()["detail"] and not config.key_for("cartesia")
    assert httpx.put(api + "/cartesia/key", json={"key": " SECRET-PAGE \n"}).json() == {"count": 1, "note": ""} and config.key_for("cartesia") == "SECRET-PAGE"
    page = httpx.get(f"http://{BASE}/api/voices")
    s = next(s for s in page.json()["services"] if s["id"] == "cartesia")
    assert s["ready"] and "SECRET" not in page.text
    assert len(say("cartesia:c-1")) == 48000
    r = httpx.put(api + "/cartesia/key", json={"key": "wrong-key-2"})
    assert r.status_code == 409 and config.key_for("cartesia") == "SECRET-PAGE"      # неверный новый ключ не ломает рабочий
    assert httpx.delete(api + "/cartesia/key").status_code == 200 and not config.key_for("cartesia")
    assert httpx.put(api + "/нет/key", json={"key": "SECRET-12345"}).status_code == 404


@pytest.mark.parametrize("net,good", [("gemini", "SECRET-G2"), ("tunnel", "SECRET-T2"), ("yandex", "SECRET-Y2")])
def test_every_key_lives_in_settings(monkeypatch, net, good):
    """Ключ вставляют на сайте: он проверяется бесплатно, важнее строки из .env и отключается совсем."""
    api, card = f"http://{BASE}/api/services/{net}", lambda: next(x for x in httpx.get(f"http://{BASE}/api/voices").json()["nets"] if x["id"] == net)
    monkeypatch.setenv(config.KEY_NAMES[net], "SECRET-OLD")
    spent = len(store._run("SELECT * FROM spend"))
    r = httpx.put(api + "/key", json={"key": "wrong-key-1"})
    assert r.status_code == 409 and "не принял" in r.json()["detail"] and config.key_for(net) == "SECRET-OLD"
    assert httpx.put(api + "/key", json={"key": good}).json() == {"count": 0, "note": ""} and config.key_for(net) == good
    assert httpx.post(api + "/check").status_code == 200 and card()["ready"] and "SECRET" not in str(card())
    assert httpx.delete(api + "/key").status_code == 200 and config.key_for(net) == "" and not card()["ready"]      # строка из .env сама не возвращается
    assert httpx.post(api + "/check").status_code == 409 and len(store._run("SELECT * FROM spend")) == spent


def test_removed_yandex_voices():
    page = httpx.get(f"http://{BASE}/api/voices").json()
    mine = [v for v in page["voices"] if v["provider"] == "yandex"]
    assert len(mine) == 12 and {v["model"] for v in mine} == {"Яндекс LiveTTS"}
    assert [x["id"] for x in page["nets"]] == ["gemini", "yandex", "tunnel", "cartesia", "inworld", "eleven"] and set(config.KEY_NAMES) == {x["id"] for x in page["nets"]}


@pytest.mark.parametrize("code,service,words", [(401, "inworld", "раздел «Ключи»"), (401, "tunnel", "раздел «Ключи»"), (402, "inworld", "кончился лимит или деньги"), (403, "yandex", "ai.speechkit-tts.user"),
                                                (500, "cartesia", "ошибку 500"), (404, "inworld", "не нашёл")])
def test_errors_in_plain_words(code, service, words):
    assert words in services.error(service, code)


@pytest.mark.parametrize("text,want", [
    ("Цена 15 200 ₽/т.", "Цена 15200 рублей за тонну."), ("Берём 40 т, дальше видно", "Берём 40 тонн, дальше видно"),
    ("21 т и 22 т.", "21 тонна и 22 тонны."), ("Влажность 12,5%. Дальше?", "Влажность 12,5 процента. Дальше?"),
    ("**Хорошо!** 😊 Заявка №7", "Хорошо!  Заявка номер 7"), ("Объём 40 т. в месяц", "Объём 40 тонн в месяц"), ("Позвоню в 15:30, 2026 год", "Позвоню в 15:30, 2026 год")])
def test_text_is_read_like_a_person(text, want):
    assert " ".join(speech.spoken(text).split()) == " ".join(want.split())


def test_voices_are_equally_loud(keys):
    quiet = say(ONE["yandex"], "Первая фраза.")
    assert speech.GAINS[ONE["yandex"]] != 1
    second = say(ONE["yandex"], "Вторая фраза.")
    assert abs(loudness(second) - speech.LEVEL) < 0.03 and loudness(quiet) != loudness(second)
    again = say(ONE["yandex"], "Первая фраза.")
    assert abs(loudness(again) - speech.LEVEL) < 0.03 and np.abs(np.frombuffer(again, "<i2").astype(int)).max() < 32767


def test_stream_survives_any_cut(keys):
    """Сообщения приходят кусками по 7001 байту, а звук остаётся целым."""
    want = say(ONE["yandex"], "Раз.")
    for s in ("cartesia", "inworld"):
        asyncio.run(services.fetch(s))
        assert len(say(ONE[s], "Раз.")) == len(want) == 48000
