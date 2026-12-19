"""Пункты ТЗ: справочники, правила, поля разговора, история, итоги наружу, смена голоса."""
import asyncio
import json
import time

import httpx
import pytest
import websockets

from app import actions, catalog, config, extract, profile, store
from app.call import Call
from tests import fakes
from tests.conftest import BASE
from tests.test_app import LOUD, QUIET, last_call, run
from tests.test_rules import API, BARLEY, M, WHEAT, answer, camp, contacts, decide, item  # noqa: F401
from tests.test_spend import freq

CORAL = "tunnel:gpt-4o-mini-tts:coral"
PRICE = "Культура;Класс;Цена закупки\nПшеница;3 класс;15 200\nПшеница;4 класс;13 900\nЯчмень;фуражный;12 400\n"


def put(m, **patch):
    return httpx.put(f"{API}/manager?m={m}", json=patch)


# ---------- справочники ----------
def load(m, name, text):
    return httpx.post(f"{API}/catalogs", params={"m": m, "name": name}, content=text.encode("cp1251" if name.endswith("csv") else "utf-8"))


def test_catalogs_of_three_formats_are_searched(camp):
    assert load(camp, "цены.csv", PRICE).json() == {"name": "цены.csv", "count": 3}
    assert load(camp, "склады.json", '{"items":[{"Город":"Омск","Адрес":"Заводская, 5"},{"Город":"Тула","Адрес":"Мира, 1"}]}').json()["count"] == 2
    assert load(camp, "правила.md", "# Оплата\nПлатим за три дня.\n\n# Доставка\nМашины до 20 тонн.").json()["count"] == 2
    find = lambda q: httpx.get(f"{API}/catalogs/search", params={"m": camp, "q": q}).json()["found"]
    assert find("сколько стоит пшеница четвёртого, 4 класса")[0]["Цена закупки"] == "13 900"
    assert find("склад в Омске")[0]["Адрес"] == "Заводская, 5" and find("как платите, какая оплата")[0]["Раздел"] == "Оплата"
    assert find("кирпич") == []
    load(camp, "цены.csv", PRICE.replace("12 400", "12 900"))      # новый прайс заменяет старый
    assert len(httpx.get(f"{API}/catalogs?m={camp}").json()) == 3 and find("ячмень")[0]["Цена закупки"] == "12 900"
    assert load(camp, "плохой.json", "{").status_code == 422 and load(camp, "пустой.txt", " ").status_code == 422
    copy = httpx.post(f"{API}/managers?m={camp}", json={"title": "Копия"}).json()["id"]
    assert len(catalog.listing(copy)) == 3
    httpx.delete(f"{API}/managers/{copy}")
    assert not catalog.listing(copy) and len(catalog.listing(camp)) == 3


def test_robot_searches_catalog_in_call(monkeypatch):
    catalog.add("default", "цены.csv", PRICE.encode())
    fakes.GEMINI["ask"] = {"id": "7", "name": "search_catalog", "args": {"query": "ячмень цена"}}
    try:
        events, _ = run([(2.5, 3.2)], timeout=6)
    finally:
        fakes.GEMINI["ask"] = None
        for c in catalog.listing("default"):
            catalog.drop("default", c["id"])
    names = [f["name"] for f in fakes.GEMINI["setup"]["tools"][0]["functionDeclarations"]]
    assert names == ["end_call", "search_catalog"] and "СПРАВОЧНИКИ" in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]
    reply = fakes.GEMINI["tools"][-1]["functionResponses"][0]["response"]
    assert reply["found"][0]["Цена закупки"] == "12 400" and reply["tool_call_id"].startswith("t")
    call = store.get_call(last_call()["id"])
    line = next(x for x in call["transcript"] if x["who"] == "api")
    assert line["tool_call_id"] == reply["tool_call_id"] == call["api_log"][0]["id"]
    # цена из справочника попадает в карточку со ссылкой на ответ системы
    got = extract.cell(M["columns"][2], {"value": "12400", "line": 1, "quote": "12 400"}, [{"who": "api", "text": line["text"], "tool_call_id": "t1"}])
    assert got[0]["value"] == 12400 and got[0]["source"] == "t1"


# ---------- поля и правила ----------
FIELDS = [{"key": "who", "name": "Имя", "type": "text"}, {"key": "boss", "name": "Решает сам", "type": "bool"},
          {"key": "ship", "name": "Дата отгрузки", "type": "date", "required": True}]


def test_call_fields_with_proof():
    m = {**M, "fields": profile.check("fields", FIELDS, [])}
    talk = [("bot", "С кем говорю?"), ("user", "Иван Петрович, директор. Решаю я сам, отгрузить можно двадцатого декабря.")]
    said = lambda key, value, quote: {"key": key, "value": value, "line": 2, "quote": quote}
    data = {**answer([], ("has_goods", 2, "отгрузить можно")), "fields": [
        said("who", "Иван Петрович", "Иван Петрович"), said("boss", "true", "Решаю я сам"), said("ship", "2026-12-20", "двадцатого декабря")]}
    r = decide(data, talk, m)
    assert {k: v["value"] for k, v in r["fields"].items()} == {"who": "Иван Петрович", "boss": "Да", "ship": "2026-12-20"}
    data["fields"] = [said("who", "Иван Петрович", "Иван Петрович"), said("boss", "Да", "начальник тут я"), said("ship", "скоро", "двадцатого декабря")]
    r = decide(data, talk, m)
    assert r["fields"]["boss"] is None and r["fields"]["ship"] is None and any("Не узнали: Дата отгрузки" in i for i in r["issues"])


def rules(*rows):
    return {**M, "fields": profile.check("fields", FIELDS, []), "rules": profile.check("rules", [dict(zip(("field", "op", "value", "stage"), r)) for r in rows], [])}


@pytest.mark.parametrize("rule,stage", [
    (("quality", "empty", "", "later"), "later"),         # у ячменя качество не назвали
    (("quality", "filled", "", "no_goods"), "no_goods"),
    (("volume", "gt", "30", "evening"), "evening"), (("volume", "gt", "50", "evening"), "has_goods"),
    (("volume", "lt", "15", "evening"), "evening"), (("price", "eq", "12 500", "later"), "later"),
    (("delivery", "eq", "доставка", "later"), "later"), (("culture", "contains", "пшен", "later"), "later"),
    (("vat", "ne", "Включён", "later"), "later"), (("who", "empty", "", "non_target"), "non_target")])
def test_funnel_rules(rule, stage):
    r = decide(answer([WHEAT, BARLEY]), m=rules(rule))
    assert r["stage"] == stage and bool(r["rule"]) == (stage != "has_goods")
    if stage == "non_target":
        assert r["refusal"] == "refused_non_target"


def test_first_rule_wins_and_stop_is_never_overruled():
    m = rules(("volume", "gt", "1", "later"), ("volume", "gt", "1", "evening"))
    assert decide(answer([WHEAT]), m=m)["stage"] == "later"
    talk = [("user", "Пшеница есть, 40 тонн. Больше не звоните.")]
    r = decide(answer([], ("has_goods", 1, "Пшеница есть"), stop=(1, "Больше не звоните")), talk, rules(("who", "empty", "", "later")))
    assert r["refusal"] == "refused_do_not_call" and r["stage"] == "stop" and r["stop_quote"] == "Больше не звоните"


def test_rules_are_set_up_on_the_site(camp):
    rule = {"field": "volume", "op": "gt", "value": "100", "stage": "later"}
    assert put(camp, rules=[rule]).json()["manager"]["rules"] == [rule]
    r = put(camp, columns=[c for c in M["columns"] if c["key"] != "volume"])
    assert r.status_code == 422 and "Правило ссылается" in r.json()["detail"]
    assert put(camp, rules=[{**rule, "value": ""}]).status_code == 422 and put(camp, rules=[{**rule, "op": "?"}]).status_code == 422


# ---------- итог наружу ----------
def test_result_is_delivered_once_per_key(monkeypatch, camp):
    monkeypatch.setattr(actions, "WAITS", (0, 0, 0))
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(503 if len(seen) < 3 else 200)
    ok = asyncio.run(actions.deliver("https://crm.example/hook", "Bearer T", "c9", {"b": 1, "a": "ё"}, httpx.MockTransport(handler)))
    assert ok and len(seen) == 3 and len({r.headers["idempotency-key"] for r in seen}) == 1 and json.loads(seen[0].content) == {"a": "ё", "b": 1}
    got = put(camp, webhook_url="https://crm.example/hook", webhook_auth="Bearer ТАЙНА").json()["manager"]
    assert got["webhook_auth"] == profile.MASK
    put(camp, webhook_auth=got["webhook_auth"])
    assert store.get_manager(camp)["webhook_auth"] == "Bearer ТАЙНА"
    assert put(camp, webhook_url="http://127.0.0.1/x").status_code == 422


def test_call_ends_with_webhook_and_answering_machine_is_retried():
    put("default", webhook_url="demo://webhook")
    try:
        run([(2.5, 3.2)], timeout=5)
        cid = last_call()["id"]
        for _ in range(40):
            log = store.get_call(cid)["api_log"]
            if log:
                break
            time.sleep(0.1)
        assert log[0]["name"] == "Итог разговора наружу" and log[0]["request"]["call"]["id"] == cid and log[0]["status"] == "200"
        store._run("UPDATE calls SET metrics=? WHERE id=?", (json.dumps({"robot_reason": "Автоответчик"}), cid))
        asyncio.run(extract.process(cid))
        r = store.get_result(cid)
        assert r["action"] == "retry" and r["refusal"] == "active" and r["issues"] == ["Ответил автоответчик"]
    finally:
        store._run("DELETE FROM managers WHERE id='default'")


# ---------- история и восстановление ----------
def test_history_reaches_next_call_and_restart_loses_nothing(camp):
    httpx.post(f"{API}/contacts?m={camp}", json={"phone": "+79120000123", "name": "Агро", "consent": "да"})
    c = contacts(camp)[0]
    cid = store.start_call(store.get_manager(camp), camp, c["id"])
    store.checkpoint(cid, [{"id": 1, "who": "user", "text": "Пшеница есть"}])
    store._run("UPDATE contacts SET status='ringing', next_at=NULL WHERE id=?", (c["id"],))
    store.recover()
    call = store.get_call(cid)
    assert call["ended"] and "перезапуском" in call["reason"] and call["transcript"][0]["text"] == "Пшеница есть" and cid in store.unfinished()
    again = contacts(camp)[0]
    assert again["status"] == "queued" and again["next_at"]
    store.save_result(cid, "done", {"stage_name": "Есть товар", "summary": "Сорок тонн пшеницы", "items": []})
    h = httpx.get(f"{API}/contacts/{c['id']}/history").json()
    assert [x["summary"] for x in h] == ["Сорок тонн пшеницы"]
    text = config.system_prompt(store.get_manager(camp), c, store.history(c["id"]))
    assert "Сорок тонн пшеницы" in text and "Вы уже разговаривали" in text


# ---------- GPT и Google ----------
def test_gpt_can_be_campaign_voice():
    assert put("default", voice=CORAL).status_code == 200
    events, audio = run([], timeout=3)
    assert abs(freq(audio) - 660) < 3 and fakes.TUNNEL["said"][0]["voice"] == "coral" and not [e for e in events if e["type"] in ("voice", "error")]


def test_short_first_word_is_ready_in_advance(monkeypatch):
    monkeypatch.setattr(config, "ACKS", {"f": ["Поняла.", "Да."], "m": []})
    old, fakes.ANSWERS[0] = fakes.ANSWERS[0], "Поняла. Какой объём в тоннах?"
    try:
        run([(2.5, 3.2)], timeout=7, query="?voice=" + CORAL)
    finally:
        fakes.ANSWERS[0] = old
    said = [x["input"] for x in fakes.TUNNEL["said"]]
    assert sorted(said[1:3]) == ["Да.", "Поняла."] and said.count("Поняла.") == 1 and "Какой объём в тоннах?" in said
    assert "Поняла. Да." in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]


def test_silent_robot_starts_with_a_clause():
    class Quiet:
        async def send_text(self, text): pass
    async def go():
        c = Call(Quiet(), {**config.DEFAULT_MANAGER, "voice": CORAL})
        for word in "Подскажите заодно, вы сами сеете, или нет? ".split(" "):
            c.speak(word + " ")
        out = [c.tts_queue.get_nowait() for _ in range(c.tts_queue.qsize())]
        c.speak("Вы занимаетесь выращиванием или ")
        out += [c.tts_queue.get_nowait(), c.buf]
        c.buf = ""
        c.rec.bot_end = c.rec.pos + 5 * 16000      # пока робот говорит, фразу не рвём
        c.speak("Скажите пожалуйста, какой объём? ")
        return out, c.tts_queue.get_nowait()
    assert asyncio.run(go()) == (["Подскажите заодно,", "вы сами сеете, или нет?", "Вы занимаетесь выращиванием,", "или "], "Скажите пожалуйста, какой объём?")


async def swap_talk(query, to, at=1.5):
    """Меняет голос на ходу и возвращает звук до и после ответа робота."""
    audio, events, t0 = bytearray(), [], time.monotonic()
    async with websockets.connect(f"ws://{BASE}/ws/call{query}", origin=f"http://{BASE}") as ws:
        go = asyncio.Event()

        async def mic():
            await go.wait()
            for i in range(230):
                await ws.send(LOUD if 2.5 <= i * .04 < 3.2 else QUIET)
                if i == round(at / .04):
                    await ws.send(json.dumps({"type": "voice", "id": to}))
                await asyncio.sleep(.04)
        task = asyncio.create_task(mic())
        try:
            async with asyncio.timeout(8):
                async for m in ws:
                    if isinstance(m, bytes):
                        audio += m
                    else:
                        events.append(json.loads(m))
                        go.set() if events[-1]["type"] == "ready" else None
        except (TimeoutError, websockets.ConnectionClosed):
            pass
        task.cancel()
    return events, bytes(audio), time.monotonic() - t0


def test_voice_is_swapped_during_the_call():
    _, audio, _ = asyncio.run(swap_talk("?voice=" + CORAL, "gemini:Kore"))
    assert abs(freq(audio) - 660) < 3 and abs(freq(audio[-48000:]) - 440) < 3      # начал GPT, продолжил Google
    paid = len(fakes.TUNNEL["said"])
    assert paid == 1
    _, audio, _ = asyncio.run(swap_talk("", CORAL))
    assert abs(freq(audio) - 440) < 3 and abs(freq(audio[-48000:]) - 660) < 3 and len(fakes.TUNNEL["said"]) > paid
