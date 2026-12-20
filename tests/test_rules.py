"""Разбор, правила воронки, очередь, импорт и внешние запросы."""
import asyncio
import hashlib
import json
import time
from datetime import datetime

import httpx
import pytest

from app import actions, config, extract, main, profile, store
from app.numbers_ru import numbers, parse
from tests import fakes
from tests.conftest import BASE
from tests.test_app import last_call, run

M = config.DEFAULT_MANAGER
TZ = profile.tz_of("Europe/Moscow")
WHEN = datetime(2026, 12, 18, 14, 0, tzinfo=TZ)
TALK = [("bot", "Какие культуры и сколько тонн?"), ("user", "Пшеница есть, 40 тонн. И ячменя немного, 12 тонн."),
        ("bot", "Почём пшеница?"), ("user", "15 500 за тонну, с НДС, самовывоз."),
        ("user", "Ячмень 12 500 без НДС, привезём сами."), ("bot", "Пшеница третий класс?"), ("user", "Да."),
        ("user", "Ой, по пшенице я ошибся. 15 000 ровно.")]
API = f"http://{BASE}/api"


def lines(talk):
    return [{"id": i, "who": w, "text": t} for i, (w, t) in enumerate(talk, 1)]


def item(**kw):
    return {"values": [{"key": k, "value": v[0], "line": v[1], "quote": v[2]} for k, v in kw.items()]}


WHEAT = item(culture=("Пшеница", 2, "Пшеница есть"), volume=("40", 2, "40 тонн"), price=("15000", 8, "15 000 ровно"),
             vat=("Включён", 4, "с НДС"), quality=("третий класс", 6, "Пшеница третий класс"), delivery=("Самовывоз", 4, "самовывоз"),
             storage=("40 тонн", 2, "40 тонн"), condition=("Хорошее", 6, "Пшеница третий класс"))
BARLEY = item(culture=("Ячмень", 5, "Ячмень"), volume=("12", 2, "12 тонн"), price=("12500", 5, "12 500"),
              vat=("Без НДС", 5, "без НДС"), delivery=("Доставка", 5, "привезём сами"))


def answer(items=(), stage=("has_goods", 2, "Пшеница есть"), stop=None, callback=None):
    none = {"asked": False, "line": 0, "quote": ""}
    return {"items": list(items), "stage": dict(zip(("key", "line", "quote"), stage)),
            "do_not_call": {"asked": True, "line": stop[0], "quote": stop[1]} if stop else none,
            "callback": dict(zip(("asked", "date", "time", "line", "quote"), (True, *callback))) if callback
            else {**none, "date": "", "time": ""}, "summary": "Итог"}


def decide(data, talk=TALK, m=M, when=WHEN):
    return extract.decide(m, data, lines(talk), when, TZ)


def values(r, i):
    return {k: v and v["value"] for k, v in r["items"][i]["values"].items()}


@pytest.mark.parametrize("text,want", [
    ("15 500 за тонну", {15500}), ("По 15.500", {15500}), ("пятнадцать тысяч пятьсот рублей", {15500}),
    ("двести сорок пять", {245}), ("полторы тысячи", {1500}), ("12,5 процентов", {12.5}), ("пшеница", set()),
    ("сорок и двенадцать", {40, 12})])
def test_numbers(text, want):
    assert numbers(text) == want


def test_spoken_price():
    assert 15500 in numbers("пятнадцать пятьсот") and 14200 in numbers("сто тонн по четырнадцать двести")
    assert parse("15 000 руб") == 15000


def test_two_items_with_proof():
    r = decide(answer([WHEAT, BARLEY]))
    assert values(r, 0) == {"culture": "Пшеница", "volume": 40, "price": 15000, "vat": "Включён",
                            "quality": "Третий класс", "delivery": "Самовывоз", "storage": "40 тонн", "condition": "Хорошее"}
    assert values(r, 1) == {"culture": "Ячмень", "volume": 12, "price": 12500, "vat": "Без НДС", "quality": None,
                            "delivery": "Доставка", "storage": None, "condition": None}
    assert r["items"][0]["values"]["price"]["quote"] == TALK[7][1] and r["items"][0]["values"]["price"]["line"] == 8
    assert r["items"][0]["values"]["quality"]["line"] == 7      # подтвердил словом «Да»
    assert (r["stage"], r["action"], r["refusal"], r["issues"]) == ("has_goods", "complete", "active", [])
    assert r["items"][0]["item_id"] != r["items"][1]["item_id"]


@pytest.mark.parametrize("bad", [
    {"price": ("16000", 8, "15 000 ровно")},            # модель переврала цифру
    {"price": ("15000", 3, "Почём пшеница")},            # цитата робота без «да»
    {"price": ("15000", 8, "такого не говорили")},       # цитаты нет
    {"culture": ("Айс", 2, "Пшеница есть")},             # выдуманное слово
    {"vat": ("20%", 4, "с НДС")}])                       # не из вариантов
def test_invented_value_becomes_empty(bad):
    raw = {v["key"]: (v["value"], v["line"], v["quote"]) for v in WHEAT["values"]} | bad
    r = decide(answer([item(**raw)]))
    key = next(iter(bad))
    assert values(r, 0)[key] is None and r["action"] == "manager_review" and r["issues"]
    assert sum(v is None for v in values(r, 0).values()) == 1


@pytest.mark.parametrize("ask,say,warn", [
    ("Принято, ячмень 12 тонн. Какая цена?", "По 15 500 за тонну.", True),
    ("Почём пшеница и ячмень?", "По 15 500 за тонну.", False),
    ("Какая цена?", "Всё по 15 500.", False)])
def test_one_number_for_two_items(ask, say, warn):
    talk = [TALK[0], TALK[1], ("bot", ask), ("user", say)]
    both = [item(culture=(c, 2, q), price=("15500", 4, "15 500")) for c, q in (("Пшеница", "Пшеница есть"), ("Ячмень", "ячменя немного"))]
    r = decide(answer(both), talk)
    assert any("не сказал, что это для всех" in x for x in r["issues"]) == warn


def test_missing_required_goes_to_manager():
    r = decide(answer([item(culture=("Пшеница", 2, "Пшеница есть"), volume=("40", 2, "40 тонн"))]))
    assert r["action"] == "manager_review" and "Цена" in r["issues"][0]


def test_refusals():
    talk = [("bot", "Продаёте зерно?"), ("user", "Нет, мы магазин одежды."), ("user", "И больше сюда не звоните.")]
    r = decide(answer(stage=("non_target", 2, "мы магазин одежды")), talk)
    assert (r["refusal"], r["action"], r["stage_name"]) == ("refused_non_target", "complete", "Нецелевой")
    r = decide(answer(stage=("non_target", 2, "мы магазин одежды"), stop=(3, "больше сюда не звоните")), talk)
    assert (r["refusal"], r["stage_name"]) == ("refused_do_not_call", "Не звоните")
    r = decide(answer(stage=("stop", 1, "Продаёте зерно")), talk)    # отказ без слов клиента не принимаем
    assert (r["refusal"], r["action"], r["stage"]) == ("active", "manager_review", None)


def test_callbacks():
    talk = [("bot", "Удобно?"), ("user", "Наберите вечером."), ("user", "Будет в августе."), ("user", "Давайте в 19:15.")]
    at = lambda r: datetime.fromtimestamp(r["callback_at"], TZ).strftime("%Y-%m-%d %H:%M")
    r = decide(answer(stage=("evening", 2, "вечером"), callback=("", "", 2, "вечером")), talk)
    assert r["action"] == "callback_evening" and at(r) == "2026-12-18 18:30"
    r = decide(answer(stage=("evening", 2, "вечером"), callback=("", "19:15", 4, "в 19:15")), talk)
    assert at(r) == "2026-12-18 19:15"
    r = decide(answer(stage=("evening", 2, "вечером")), talk, when=WHEN.replace(hour=21))
    assert at(r) == "2026-12-19 18:30"
    r = decide(answer(stage=("later", 3, "в августе"), callback=("2027-08-01", "", 3, "в августе")), talk)
    assert r["action"] == "schedule_date" and at(r) == "2027-08-01 09:00"
    r = decide(answer(stage=("later", 3, "в августе")), talk)
    assert r["action"] == "manager_review"


def test_silent_call_is_retried():
    r = decide({}, [("bot", "Алло?")])
    assert (r["action"], r["stage"], r["refusal"]) == ("retry", None, "active")


def test_own_scenario_without_code():
    """Другая ниша только настройками: запись в стоматологию."""
    m = {**M, "item_name": "Услуга", "columns": profile.check("columns", [
        {"name": "Услуга", "type": "text", "required": True}, {"name": "Зубов", "type": "number"}], None),
        "stages": profile.check("stages", [{"name": "Записан", "when": "", "action": "complete", "refusal": "active", "items": True}], None)}
    a, b = [c["key"] for c in m["columns"]]
    talk = [("user", "Хочу чистку и две пломбы")]
    r = decide(answer([item(**{a: ("чистка", 1, "Хочу чистку")}), item(**{a: ("пломбы", 1, "пломбы"), b: ("2", 1, "две пломбы")})],
                      stage=(m["stages"][0]["key"], 1, "Хочу")), talk, m)
    assert [list(values(r, i).values()) for i in (0, 1)] == [["Чистка", None], ["Пломбы", 2]] and r["action"] == "complete"


# ---------- через сервер ----------
def add(phone="8 (912) 345-67-89", m="default", **kw):
    return httpx.post(f"{API}/contacts?m={m}", json={"phone": phone, "consent": "договор 01.12.2026", **kw}).json()


@pytest.fixture
def camp():
    mid = httpx.post(f"{API}/managers", json={"title": "Тест"}).json()["id"]
    httpx.put(f"{API}/manager?m={mid}", json={"work_from": "00:00", "work_to": "23:59"})
    yield mid
    httpx.delete(f"{API}/managers/{mid}")


def contacts(m):
    return httpx.get(f"{API}/contacts?m={m}").json()


def test_call_fills_card_and_one_edit_touches_one_cell():
    fakes.EXTRACT["answer"] = answer([item(culture=("клиента", 2, "Реплика клиента"), volume=("1", 2, "клиента 1")),
                                      item(culture=("Реплика", 4, "Реплика клиента"), volume=("2", 4, "клиента 2"))],
                                     stage=("has_goods", 2, "Реплика"))
    fakes.EXTRACT["fail"] = 1      # первая попытка: модель перегружена
    run([(3, 4), (7, 8), (11, 12)])
    cid = last_call()["id"]
    for _ in range(30):
        r = httpx.get(f"{API}/calls/{cid}").json()["result"]
        if r["status"] != "processing":
            break
        time.sleep(0.2)
    assert r["status"] == "done" and len(r["items"]) == 2 and r["items"][0]["values"]["volume"]["value"] == 1
    before = r["items"]
    r2 = httpx.patch(f"{API}/results/{cid}", json={"item_id": before[0]["item_id"], "key": "price", "value": "15 000"}).json()
    assert r2["items"][0]["values"]["price"]["value"] == 15000 and r2["items"][0]["values"]["price"]["source"] == "manual"
    assert r2["items"][1] == before[1]
    assert {k: v for k, v in r2["items"][0]["values"].items() if k != "price"} == {k: v for k, v in before[0]["values"].items() if k != "price"}
    assert httpx.patch(f"{API}/results/{cid}", json={"item_id": before[0]["item_id"], "key": "price", "value": "дорого"}).status_code == 422
    csv_text = httpx.get(f"{API}/export.csv").content.decode("utf-8-sig")
    assert csv_text.splitlines()[0].startswith("Дата;Контакт;Телефон;Продукция") and ";15000;" in csv_text
    assert [x for x in httpx.get(f"{API}/export.json").json() if x["call_id"] == cid]
    httpx.post(f"{API}/calls/{cid}/extract")
    time.sleep(1)
    assert sum(x["call_id"] == cid for x in httpx.get(f"{API}/results").json()) == 1     # повтор не плодит карточки
    httpx.delete(f"{API}/calls/{cid}")
    assert httpx.get(f"{API}/calls/{cid}").status_code == 404 and httpx.get(f"http://{BASE}/audio/call/{cid}").status_code == 404


def test_import_csv(camp):
    text = ("Предприятие;Телефон;Часовой пояс;Согласие\nООО Агро-Юг;8 912 345-67-89;МСК+2;договор\nДубль;+7(912)3456789;;да\n"
            "КФХ Рассвет;9051112233;;\nОшибка;12345;;да\nНе тот пояс;+79990000000;Марс;да\n;;;\n")
    for raw in (text.encode("utf-8-sig"), text.encode("cp1251")):
        r = httpx.post(f"{API}/contacts?m={camp}", content=raw, headers={"content-type": "text/csv"}).json()
    assert r["added"] == 0 and r["doubles"] == 3
    assert [b["line"] for b in r["bad"]] == [5, 6]
    got = {c["phone"]: c for c in contacts(camp)}
    assert set(got) == {"+79123456789", "+79051112233"}
    assert got["+79123456789"]["blocked"] == "" and got["+79051112233"]["blocked"] == "Нет согласия на звонок"
    assert httpx.post(f"{API}/contacts?m={camp}", content="a;b\n1;2", headers={"content-type": "text/csv"}).status_code == 422


def test_busy_is_retried_and_repeat_event_ignored(camp):
    add(m=camp)
    c = contacts(camp)[0]
    ev = lambda i, s: httpx.post(f"{API}/contacts/{c['id']}/event", json={"event_id": i, "status": s}).json()
    a = ev(camp + "1", "busy")
    assert a["contact"]["attempts"] == 1 and a["contact"]["stage"] is None and a["contact"]["next_at"] > time.time() + 3500
    assert ev(camp + "1", "busy")["repeated"] and contacts(camp)[0]["attempts"] == 1
    assert contacts(camp)[0]["blocked"] == "Ждёт своего времени"
    ev(camp + "2", "no_answer")
    last = ev(camp + "3", "busy")["contact"]
    assert last["next_at"] is None and last["action"] == "manager_review" and last["refusal"] == "active"


def test_queue_order_and_hours(camp):
    add("+79120000001", camp)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=TZ).timestamp()
    cid = contacts(camp)[0]["id"]
    store._run("UPDATE contacts SET next_at=? WHERE id=?", (now - 10, cid))
    store.save_manager({"work_from": "09:00", "work_to": "18:00"}, camp)
    assert store.next_contact(camp, now)["id"] == cid
    assert store.next_contact(camp, now + 8 * 3600) is None                      # 20:00 — поздно
    store._run("UPDATE contacts SET tz='МСК+7' WHERE id=?", (cid,))
    assert store.next_contact(camp, now) is None                                 # у абонента уже 19:00
    store._run("UPDATE contacts SET action='callback_evening' WHERE id=?", (cid,))
    assert store.next_contact(camp, now)["id"] == cid                            # сам просил вечером


def test_stop_list_blocks_every_campaign(camp):
    add("+79120000777", camp)
    c = contacts(camp)[0]
    call = {"id": "x" * 32, "contact_id": c["id"]}
    store.apply_to_contact(call, {"stage_name": "Не звоните", "action": "complete", "refusal": "refused_do_not_call"}, M)
    assert contacts(camp)[0]["blocked"] == "Отказ: не звоним" and store.next_contact(camp) is None
    other = httpx.post(f"{API}/managers", json={"title": "Другая"}).json()["id"]
    add("8 912 000-07-77", other)
    assert contacts(other)[0]["blocked"]
    httpx.delete(f"{API}/managers/{other}")
    import websockets

    async def dial():
        async with websockets.connect(f"ws://{BASE}/ws/call?m={camp}&contact={c['id']}", origin=f"http://{BASE}") as ws:
            return json.loads(await ws.recv())
    got = asyncio.run(dial())
    assert got["type"] == "error" and "Звонить нельзя" in got["text"]


def test_campaign_settings_checked(camp):
    bad = [{"columns": []}, {"columns": [{"name": "X", "type": "choice", "options": ["a"]}]}, {"stages": [{"name": "X", "action": "?"}]},
           {"evening_time": "25:00"}, {"timezone": "Марс"}, {"need_consent": "да"},
           {"actions": [{"name": "X", "method": "GET", "url": "http://127.0.0.1/"}]}]
    for patch in bad:
        assert httpx.put(f"{API}/manager?m={camp}", json=patch).status_code == 422, patch
    act = {"name": "CRM", "method": "POST", "url": "https://example.com/x", "auth": "Bearer СЕКРЕТ", "enabled": True, "params": []}
    got = httpx.put(f"{API}/manager?m={camp}", json={"actions": [act]}).json()["manager"]["actions"][0]
    assert got["auth"] == profile.MASK
    httpx.put(f"{API}/manager?m={camp}", json={"actions": [got]})
    assert store.get_manager(camp)["actions"][0]["auth"] == "Bearer СЕКРЕТ"


# ---------- внешние запросы ----------
ACT = {"key": "book", "name": "Запись", "method": "POST", "url": "https://crm.example/book/{day}", "auth": "T", "params": [
    {"key": "day", "name": "День", "hint": "", "required": True}]}


def act(handler, args=None, a=ACT):
    return asyncio.run(actions.run(a, args or {"day": "1/2"}, "c1", httpx.MockTransport(handler)))


def test_action_key_and_conflict():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(409, json={"free": ["5"]}) if len(seen) == 1 else httpx.Response(200, json={"id": 7})
    r = act(handler)
    assert not r["ok"] and r["answer"] == {"free": ["5"]} and "замену" in r["what_to_do"]
    r = act(handler)
    assert r["ok"] and r["tool_call_id"].startswith("t")
    assert str(seen[0].url).endswith("/book/1%2F2") and seen[0].headers["idempotency-key"] == seen[1].headers["idempotency-key"]
    act(handler, {"day": "3"})
    assert seen[2].headers["idempotency-key"] != seen[0].headers["idempotency-key"]


def test_action_timeout_and_missing_data():
    async def slow(req):
        await asyncio.sleep(10)
    t = time.monotonic()
    r = act(slow)
    assert time.monotonic() - t < 3.5 and not r["ok"] and "НЕ выполнена" in r["what_to_do"]
    assert not act(lambda q: httpx.Response(200), {"day": ""})["ok"]


def test_demo_crm_conflict():
    day = actions.demo("slots", {}, "k")[1]["free_days"][0]
    assert actions.demo("book", {"day": day}, "k1")[0] == 200
    assert actions.demo("book", {"day": day}, "k1")[0] == 200      # повтор того же запроса — та же запись
    status, body = actions.demo("book", {"day": day}, "k2")
    assert status == 409 and day not in body["free_days"]


def test_csv_formula_is_defused():
    assert main.safe_cell("=1+1") == "'=1+1" and main.safe_cell("+79123456789") == "+79123456789" and main.safe_cell(-5) == "-5"


# ---------- имя собеседника ----------
@pytest.mark.parametrize("bot,client,value,want", [
    ("Меня зовут Мария. Удобно говорить?", "зеленоводная пятнадцать тонн", "Зеленоводная", None),      # непонятное слово именем не становится
    ("Как я могу к вам обращаться?", "Сергей Иванович", "Сергей Иванович", "Сергей Иванович"),
    ("Вас зовут Олег, верно?", "Да", "Олег", "Олег"),
    ("Удобно говорить?", "Да, меня зовут Пётр, агроном", "Пётр, агроном", "Пётр, агроном"),
    ("Удобно говорить?", "Это Пётр Иванов", "Пётр Иванов", "Пётр Иванов"),
    ("Что продаёте?", "это пшеница", "Пшеница", None),
    ("Удобно говорить?", "я главный агроном", "Главный агроном", "Главный агроном"),
    ("Здравствуйте, компания «ЗерноТрейд».", "Иванов слушает", "Иванов", "Иванов"),
    ("Как вас зовут?", "Пшеница есть", "Пшеница", None)])
def test_only_a_person_gets_into_the_name(bot, client, value, want):
    quote = client if client != "Да" else "Вас зовут Олег, верно?"
    data = {**answer([item(culture=("Пшеница", 2, client))] if "шеница" in client else [], stage=("has_goods", 2, client)),
            "fields": [{"key": "person", "value": value, "line": 2, "quote": quote}]}
    r = decide(data, [("bot", bot), ("user", client)])
    assert (r["fields"]["person"] and r["fields"]["person"]["value"]) == want
    assert not [x for x in r["issues"] if "С кем говорили" in x]


def test_old_campaign_gets_the_name_kind(tmp_path, monkeypatch):
    old = json.loads(json.dumps(M))
    old["fields"][0]["type"] = "text"
    monkeypatch.setattr(config, "DATA", tmp_path)
    store.db().close()
    store._run("INSERT INTO managers VALUES('a',?)", (json.dumps(old, ensure_ascii=False),))
    con = store.db()
    con.execute("PRAGMA user_version=3")
    con.commit()
    con.close()
    store._ready.pop(tmp_path / "app.db").close()
    assert store.get_manager("a")["fields"][0]["type"] == "person"
    store._ready.pop(tmp_path / "app.db").close()


@pytest.mark.parametrize("own", [False, True])
def test_untouched_grain_script_learns_to_ask_about_storage(tmp_path, monkeypatch, own):
    """Прежний скрипт обновляется сам, а исправленный человеком остаётся как был."""
    new = [c["key"] for c in M["columns"]]
    old = {**json.loads(json.dumps(M)), "script": "Свой план" if own else "прежний", "columns": [c for c in M["columns"] if c["key"] not in ("storage", "condition")], "company": "Нива"}
    monkeypatch.setattr(store, "GRAIN", {k: ("x", hashlib.sha256(json.dumps({**old, "script": "прежний"}[k], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]) for k in ("script", "columns")})
    got = store.newer_script(old)
    assert got["company"] == "Нива" and (got == old) is own
    assert own or got["script"] == M["script"] and [c["key"] for c in got["columns"]] == new and "гнили" in got["script"] and "один раз" in got["script"].lower()


# ---------- кампания файлом ----------
def test_campaign_goes_to_a_file_and_back(camp):
    out = [{"key": "stock", "name": "Остатки", "enabled": True, "method": "GET", "url": "https://shop.example/stock", "auth": "Bearer TOP-SECRET", "when": "Спросили остатки", "params": []},
           {"key": "slots", "name": "Окна", "enabled": True, "method": "GET", "url": "demo://slots", "auth": "", "when": "Нужен день", "params": []}]
    r = httpx.put(f"{API}/manager?m={camp}", json={"item_name": "Услуга", "actions": out, "webhook_url": "https://shop.example/hook", "webhook_auth": "Bearer TOP-SECRET"})
    assert r.status_code == 200, r.text
    httpx.post(f"{API}/catalogs?name=прайс.csv&m={camp}", content="Услуга;Цена\nЧистка;3000\n".encode())
    raw = httpx.get(f"{API}/managers/file?m={camp}")
    assert raw.status_code == 200 and "TOP-SECRET" not in raw.text
    made = httpx.post(f"{API}/managers/file", json=raw.json()).json()
    try:
        assert made["id"] != camp and len(made["notes"]) == 2
        a, b = (httpx.get(f"{API}/manager?m={x}").json()["manager"] for x in (camp, made["id"]))
        same = set(a) - {"actions", "webhook_url", "webhook_auth"}
        assert {k: a[k] for k in same} == {k: b[k] for k in same} and b["item_name"] == "Услуга"
        assert [x["enabled"] for x in b["actions"]] == [False, True] and b["webhook_url"] == ""      # наружу само ничего не уйдёт
        assert httpx.get(f"{API}/catalogs/search?q=чистка&m={made['id']}").json()["found"][0]["Цена"] == "3000"
    finally:
        httpx.delete(f"{API}/managers/{made['id']}")


def test_bad_campaign_file_creates_nothing():
    good, count = httpx.get(f"{API}/managers/file").json(), len(httpx.get(f"{API}/managers").json())
    for bad in ({}, {"file": "other"}, {**good, "manager": []}, {**good, "manager": {**good["manager"], "stages": []}}, {**good, "catalogs": [{"name": "x", "rows": ["y"]}]},
                {**good, "manager": {**good["manager"], "rules": [{"field": "нет", "op": "empty", "value": "", "stage": "нет"}]}}):
        assert httpx.post(f"{API}/managers/file", json=bad).status_code == 422
    assert len(httpx.get(f"{API}/managers").json()) == count
    made = httpx.post(f"{API}/managers/file", json={**good, "manager": {**good["manager"], "voice": ["нет"], "model": "старая"}}).json()      # чужой голос кампанию не ломает
    assert len(made["notes"]) == 2 and httpx.delete(f"{API}/managers/{made['id']}").status_code == 200
