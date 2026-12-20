"""Имитация обзвона и учёт Gemini."""
import time
from datetime import datetime, timezone

import httpx
import pytest

from app import config, gem, live, sim, store
from tests import fakes
from tests.conftest import BASE
from tests.test_app import last_call, run

API = f"http://{BASE}/api"


def wait(check, sec=30):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if got := check():
            return got
        time.sleep(0.05)
    raise AssertionError("не дождались")


@pytest.fixture
def camp(monkeypatch):
    monkeypatch.setattr(sim, "SPEED", 0.01)
    mid = store.copy_manager("default", "Имитация")
    yield mid
    httpx.delete(f"{API}/dialer/sim?m={mid}")
    store.delete_manager(mid)
    live.CALLS.clear()


def state(camp):
    return httpx.get(f"{API}/dialer?m={camp}").json()


def finish(camp):
    assert httpx.post(f"{API}/dialer?m={camp}", json={"on": True}).json()["on"]
    return wait(lambda: (s := state(camp)) and not s["on"] and s)


def test_empty_queue_gets_training_numbers_and_every_outcome(camp):
    fakes.EXTRACT.update(prompts=[])
    s = finish(camp)
    assert "звонков: 10" in s["note"] and s["pretended"] == 10
    results = httpx.get(f"{API}/results?m={camp}").json()
    assert sorted(r["stage"] for r in results) == sorted(["has_goods"] * 4 + ["evening", "later", "non_target", "stop"])
    assert all(r["sim"] and r["status"] == "done" for r in results)
    goods = [r for r in results if r["stage"] == "has_goods"]
    assert sorted(r["items"][0]["values"]["volume"]["value"] for r in goods) == [40, 60, 80, 400]
    two = next(r for r in goods if len(r["items"]) == 2)      # исправили цену пшеницы, ячмень не тронут
    assert [i["values"]["price"]["value"] for i in two["items"]] == [15000, 12500] and two["action"] == "complete"
    lost = next(r for r in goods if r["items"][0]["values"]["price"] is None)
    assert [next(r for r in goods if r["items"][0]["values"]["volume"]["value"] == n)["items"][0]["values"]["condition"]["value"] for n in (400, 80)] == ["Хорошее", "Есть порча"]
    assert lost["action"] == "manager_review" and any("уточнили дважды" in i for i in lost["issues"])
    assert not any("не совпадает" in i or "нет в словах" in i for r in results for i in r["issues"])      # разговоры проходят ту же проверку
    people = httpx.get(f"{API}/contacts?m={camp}").json()
    assert {"no_answer", "busy", "answered"} == {c["status"] for c in people} and all(c["phone"].startswith("+7000") for c in people)
    assert not fakes.EXTRACT["prompts"] and not store._run("SELECT 1 FROM spend") and not store._run("SELECT 1 FROM gem")      # ни рубля, ни токена
    assert not store._run("SELECT 1 FROM stoplist WHERE phone LIKE '+7000%'")
    live = httpx.get(f"{API}/dialer/live?m={camp}").json()
    assert not live["on"] and {"Не звоните", "Нецелевой"} <= {c["stage"] for c in live["calls"]} and len(live["calls"]) == 10
    # наружу выдуманное не уходит, убирается без следа
    assert httpx.get(f"{API}/export.json?m={camp}").json() == []
    httpx.delete(f"{API}/dialer/sim?m={camp}")
    assert not httpx.get(f"{API}/contacts?m={camp}").json() and not httpx.get(f"{API}/calls?m={camp}").json() and state(camp)["pretended"] == 0


def test_several_numbers_ring_at_once(camp, monkeypatch):
    monkeypatch.setattr(sim, "SPEED", 0.5)
    assert httpx.post(f"{API}/dialer?m={camp}", json={"on": True, "together": 4}).json()["together"] == 4
    most = wait(lambda: (n := sum(c["state"] != "ended" for c in state(camp)["calls"])) >= 4 and n, 10)
    for _ in range(20):
        most = max(most, sum(c["state"] != "ended" for c in state(camp)["calls"]))
        time.sleep(0.05)
    assert most == 4      # ровно столько, сколько попросили
    ids = [c["contact_id"] for c in live.CALLS.values()]
    assert len(ids) == len(set(ids))      # одному и тому же дважды не звоним
    assert httpx.post(f"{API}/dialer?m={camp}", json={"on": True, "together": 99}).status_code == 422


def test_restart_continues_the_imitation(camp):
    """Сервер упал посреди звонков: после запуска доигрываем прерванных и никого не повторяем."""
    sim.prepare(camp)
    people = store.list_contacts(camp)
    old = {k: people[0][k] for k in sim.KEPT}
    store.set_setting("sim:" + camp, {people[0]["id"]: {**old, "scene": 0, "at": 1, "done": False}, people[1]["id"]: {**old, "scene": 1, "at": 1, "done": True}})
    assert people[0]["id"] in [c["id"] for c in sim.waiting(camp)] and people[1]["id"] not in [c["id"] for c in sim.waiting(camp)]
    assert finish(camp)["pretended"] == 10
    assert len(httpx.get(f"{API}/calls?m={camp}").json()) == 8


def test_real_queue_is_restored(camp):
    for i, (name, consent) in enumerate([("Агро", "да"), ("Без согласия", ""), ("Заря", "да"), ("Нива", "да")]):
        httpx.post(f"{API}/contacts?m={camp}", json={"phone": f"+7912000090{i}", "name": name, "consent": consent})
    read = lambda: {c["name"]: {k: c[k] for k in sim.KEPT} for c in store.list_contacts(camp)}
    before = read()
    finish(camp)
    after = read()
    assert after["Агро"]["stage"] == "Есть товар — узнаём цены" and after["Без согласия"] == before["Без согласия"]
    assert len(store.list_contacts(camp)) == 4      # своя очередь есть, учебные номера не нужны
    agro = next(c for c in store.list_contacts(camp) if c["name"] == "Агро")
    assert store.history(agro["id"]) == [] and len(store.history(agro["id"], sim=True)) == 1      # робот о выдуманном разговоре не вспомнит
    httpx.delete(f"{API}/dialer/sim?m={camp}")
    assert read() == before


def test_stop_in_the_middle(camp, monkeypatch):
    monkeypatch.setattr(sim, "SPEED", 1.0)
    httpx.post(f"{API}/dialer?m={camp}", json={"on": True})
    c, other = wait(lambda: len(x := state(camp)["calls"]) > 1 and x)[:2]
    assert c["sim"] and c["name"]
    assert httpx.post(f"{API}/dialer/calls/{other['id']}/hangup").status_code == 200      # один звонок можно сбросить, обзвон идёт дальше
    wait(lambda: live.CALLS[other["id"]]["state"] == "ended")
    assert state(camp)["on"] and httpx.post(f"{API}/dialer/calls/нет/hangup").status_code == 404
    httpx.delete(f"{API}/dialer/sim?m={camp}")
    wait(lambda: live.CALLS[c["id"]]["state"] == "ended")
    s = state(camp)
    assert not s["on"] and s["total"] == 0 and not s["calls"]
    # на учебный номер по-настоящему не позвонить
    sim.prepare(camp)
    first = store.list_contacts(camp)[0]
    assert store.next_contact(camp) is None and "Учебный" in first["blocked"]
    assert not store.forbidden(first, store.get_manager(camp), browser=True)      # а сыграть его в браузере можно


# ---------- цена Gemini ----------
USE = {"promptTokenCount": 1417, "responseTokenCount": 661, "totalTokenCount": 2110, "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 108}],
       "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 282}], "thoughtsTokenCount": 32}


def test_gemini_cost_by_google_prices():
    assert gem.cost("gemini-4-live", USE) == pytest.approx((1417 * 0.75 + 282 * 12 + (661 - 282 + 32) * 4.5) / 1e6)
    text = {"promptTokenCount": 1000, "candidatesTokenCount": 100}
    assert gem.cost("gemini-3.5-flash-lite", text) == pytest.approx((1000 * 0.3 + 100 * 2.5) / 1e6)
    old, new = gem.DEARER - 1, gem.DEARER + 1
    assert gem.cost("gemini-3.8-flash", text, new) == pytest.approx(2 * gem.cost("gemini-3.8-flash", text, old))


def test_call_price_includes_gemini(monkeypatch):
    monkeypatch.setitem(fakes.GEMINI, "usage", USE)
    events, _ = run([(2.5, 3.2)], timeout=6)
    one = gem.cost("gemini-4-live", USE) * gem.rate()
    spent = [e["rub"] for e in events if e["type"] == "spent"]
    assert spent and spent[-1] == pytest.approx(one, abs=1e-3)
    assert last_call()["metrics"]["gemini_rub"] == round(one, 2)
    g = httpx.get(f"{API}/spend").json()["google"]
    live = next(m for m in g["models"] if m["id"] == "gemini-4-live")
    assert g["today"] >= one and live["requests"] >= 1 and live["peak"] >= 2110 and live["limits"]["tpm"] == 65000


def test_day_of_limits_starts_at_pacific_midnight():
    now = datetime(2026, 12, 18, 9, tzinfo=timezone.utc).timestamp()      # час ночи в Калифорнии
    for at in (now - 7200, now - 60):
        store._run("INSERT INTO gem(at,kind,model,tokens,usd,rub,call_id,ok) VALUES(?,'extract','gemini-3.5-flash-lite',10,0,1,'',1)", (at,))
    store._run("INSERT INTO gem(at,kind,model,tokens,usd,rub,call_id,ok) VALUES(?,'extract','gemini-3.5-flash-lite',0,0,0,'',0)", (now - 30,))
    s = gem.summary(now)
    m = next(m for m in s["models"] if m["id"] == "gemini-3.5-flash-lite")
    assert (m["requests"], m["refused"], m["tokens"]) == (1, 1, 10) and s["total"] == 2
    assert datetime.fromtimestamp(s["reset_at"], timezone.utc).hour == 8


def test_only_fast_voices_are_offered():
    voices = httpx.get(f"{API}/voices").json()["voices"]
    assert {v["id"].split(":")[1] for v in voices if v["provider"] == "tunnel"} == {config.GPT}
    google = [v for v in voices if v["provider"] == "gemini"]
    assert len(google) == 30 and all(v["per_min"] > 0 and v["has_phone"] for v in google)
    assert all((config.ROOT / config.VOICE_BY_ID[v["id"]]["sample"]).is_file() for v in google)
