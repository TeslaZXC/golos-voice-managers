"""Кампания по описанию, разговоры под неё, таблицы Excel, проверка внешнего запроса."""
import io
import json
import time
import zipfile

import httpx
import pytest

from app import actions, catalog, config, draft, live, profile, sheet, sim, store
from tests import fakes
from tests.conftest import BASE

API = f"http://{BASE}/api"
TEXT = "Стоматология «Улыбка» зовёт пациентов на осмотр: узнать, что беспокоит, к какому врачу и когда удобно."


def col(name, type="text", **more):
    return {"name": name, "type": type, "options": [], "hint": "", "required": True, **more}


CLINIC = {
    "title": "Запись на осмотр", "company": "Улыбка", "role": "администратор клиники", "greeting": "Здравствуйте, это {Имя}, клиника «Улыбка». Удобно говорить?", "goal": "Записать на осмотр",
    "script": "1. Спроси, что беспокоит.\n2. Повтори и попрощайся.", "knowledge": "Осмотр в клинике.", "objections": "Дорого: цену назовёт администратор.", "style": "Спокойно",
    "branches": [{"when": "Боится врачей", "then": "Успокой"}, {"when": "", "then": "пусто"}], "item_name": "Визит",
    "fields": [col("Имя пациента", "person")],
    "columns": [col("Что беспокоит"), col("Врач", "choice", options=["Терапевт", "Хирург", "Терапевт"]), col("Пол", "choice", options=["М"]), col("Возраст", "number", low=0, high=0), col("врач")],
    "stages": [{"name": "Записан", "when": "Назвал день", "action": "complete", "refusal": "active", "items": True}, {"name": "Вечером", "when": "Занят", "action": "callback_evening", "refusal": "active", "items": False},
               {"name": "Лечится в другом месте", "when": "Есть свой врач", "action": "retry", "refusal": "refused_non_target", "items": True}],
    "rules": [{"field": "Врач", "op": "eq", "value": "Хирург", "stage": "Вечером"}, {"field": "Врач", "op": "eq", "value": "", "stage": "Вечером"}, {"field": "Чего нет", "op": "empty", "value": "", "stage": "Записан"}],
    "to_check": ["Впишите адрес клиники"]}


def talk(stage, quote, *said, **more):
    return {"who": "Ольга", "stage": stage, "stage_quote": quote, "summary": "Итог", "talk": [{"who": w, "text": t} for w, t in said], "fields": [], "items": [], "stop": False,
            "callback_days": 0, "callback_time": "", "callback_quote": "", **more}


def cell(key, value, quote):
    return {"key": key, "value": value, "quote": quote}


SCENES = {"scenes": [
    talk("s1", "болит зуб", ("user", "Да, у меня болит зуб."), ("bot", "К какому врачу?"), ("user", "К терапевту, мне сорок лет."),
         items=[{"values": [cell("c1", "болит зуб", "болит зуб"), cell("c2", "Терапевт", "К терапевту"), cell("c4", "41", "мне сорок лет"), cell("c9", "x", "Да")]}]),
    talk("s2", "наберите вечером", ("user", "Занят, наберите вечером."), callback_quote="наберите вечером"),
    talk("s4", "больше не звоните", ("user", "Не надо, больше не звоните."), stop=True),
    talk("нет такого", "Да", ("user", "Да.")), talk("s1", "Да", ("bot", "Алло?"))]}


@pytest.fixture
def made(monkeypatch):
    monkeypatch.setattr(sim, "SPEED", 0.01)
    monkeypatch.setitem(fakes.EXTRACT, "by", {"ОПИСАНИЕ ЗАДАЧИ": CLINIC, "учебного стенда": SCENES})
    r = httpx.post(f"{API}/managers/draft?m=default", json={"text": TEXT}, timeout=20)
    assert r.status_code == 200, r.text
    yield r.json()
    httpx.delete(f"{API}/dialer/sim?m={r.json()['id']}")
    store.delete_manager(r.json()["id"])
    live.CALLS.clear()


def wait(check, sec=30):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if got := check():
            return got
        time.sleep(0.05)
    raise AssertionError("не дождались")


def test_campaign_from_words(made):
    m = store.get_manager(made["id"])
    assert (m["title"], m["company"], m["role"], m["voice"]) == ("Запись на осмотр", "Улыбка", "администратор клиники", store.get_manager("default")["voice"])
    assert config.NAME in m["greeting"] and "{Имя}" not in m["greeting"] and made["notes"] == ["Впишите адрес клиники"]
    assert [(c["key"], c["name"], c["type"], c["options"], c["high"]) for c in m["columns"]] == [
        ("c1", "Что беспокоит", "text", [], None), ("c2", "Врач", "choice", ["Терапевт", "Хирург"], None), ("c3", "Пол", "text", [], None), ("c4", "Возраст", "number", [], None)]
    assert [(s["name"], s["action"], s["refusal"], s["items"]) for s in m["stages"]] == [
        ("Записан", "complete", "active", True), ("Вечером", "callback_evening", "active", False), ("Лечится в другом месте", "complete", "refused_non_target", False),
        ("Не звоните", "complete", "refused_do_not_call", False)]
    assert m["rules"] == [{"field": "c2", "op": "eq", "value": "Хирург", "stage": "s2"}] and m["branches"] == [{"when": "Боится врачей", "then": "Успокой"}]
    assert m["actions"] == [] and m["webhook_url"] == ""      # чужие запросы и адреса не переносим
    assert TEXT in fakes.EXTRACT["prompts"][0] or any(TEXT in p for p in fakes.EXTRACT["prompts"])


def test_stand_plays_its_own_talks(made):
    mid = made["id"]
    wait(lambda: httpx.get(f"{API}/dialer?m={mid}").json()["scenes"] == "own")
    first, second, third = sim.own(mid)      # два негодных разговора отброшены
    assert [v["key"] for v in first["items"][0]["values"]] == ["c1", "c2"]      # 41 вместо сорока и чужой столбец не прошли
    httpx.post(f"{API}/dialer?m={mid}", json={"on": True})
    wait(lambda: not httpx.get(f"{API}/dialer?m={mid}").json()["on"])
    results = httpx.get(f"{API}/results?m={mid}").json()
    assert sorted(r["stage"] for r in results) == ["s1", "s2", "s4"]
    good = next(r for r in results if r["stage"] == "s1")
    assert good["items"][0]["values"]["c2"]["value"] == "Терапевт"
    store.set_setting("scenes:" + mid, None)
    assert sim.kind(mid) == "plain"


def test_plain_talks_for_any_campaign():
    """Своих разговоров нет, нейросеть не спрашивали: стенд всё равно играет разговоры из настроек кампании."""
    m, notes = draft.assemble({**CLINIC, "company": "", "greeting": "Алло"}, store.get_manager("default"))
    assert m["company"] == "Наша компания" and len(notes) == 3 and config.NAME in m["greeting"]
    mid = store.new_manager(m)
    try:
        talks = sim.scenes(mid)
        assert sim.kind(mid) == "plain" and [s.get("key") for s in talks] == ["s1", None, "s2", "s3", None, "s4"]
        assert "пшениц" not in json.dumps(talks, ensure_ascii=False)
        assert draft.proved(config.dress(m), talk("s1", "Терапевт", ("user", "Терапевт."), items=[{"values": [cell("c2", "Терапевт", "Терапевт")]}]))["items"]
    finally:
        store.delete_manager(mid)


def test_empty_answer_still_makes_a_campaign():
    m, _ = draft.assemble({}, store.get_manager("default"))
    assert m["title"] == "Новая кампания" and len(m["columns"]) == 1 and [s["refusal"] for s in m["stages"]] == ["active", "refused_non_target", "refused_do_not_call"]


def test_bad_description_and_silent_model(monkeypatch):
    count = len(store.list_managers())
    assert "двух-трёх" in httpx.post(f"{API}/managers/draft", json={"text": "зерно"}).json()["detail"]
    monkeypatch.setitem(fakes.EXTRACT, "fail", 2)
    r = httpx.post(f"{API}/managers/draft", json={"text": TEXT}, timeout=20)
    assert r.status_code == 422 and "не отвечает" in r.json()["detail"] and len(store.list_managers()) == count


# ---------- роль и развилки ----------
def test_role_and_branches_reach_the_robot():
    m = config.dress({**store.get_manager("default"), "role": "закупщик", "branches": [{"when": "Просит прайс", "then": "Скажи, что пришлёт менеджер"}]})
    text = config.system_prompt(m)
    assert "закупщик компании" in text and "Просит прайс" in text and "пришлёт менеджер" in text
    assert "РАЗВИЛКИ" not in config.system_prompt({**m, "branches": []})
    with pytest.raises(ValueError):
        profile.check("branches", [{"when": "Просит прайс", "then": ""}], [])


# ---------- таблицы ----------
def book(rows) -> bytes:
    """Маленькая книга Excel: слова общим списком, числа числами, (число,) — ячейка с датой."""
    words, body = [], ""
    for r, row in enumerate(rows, 1):
        cells = ""
        for i, v in enumerate(row):
            at = f"{chr(65 + i)}{r}"
            if isinstance(v, tuple):
                cells += f'<c r="{at}" s="1"><v>{v[0]}</v></c>'
            elif isinstance(v, (int, float)):
                cells += f'<c r="{at}"><v>{v!r}</v></c>'
            elif v is not None:
                words.append(v)
                cells += f'<c r="{at}" t="s"><v>{len(words) - 1}</v></c>'
        body += f'<row r="{r}">{cells}</row>'
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData>{body}</sheetData></worksheet>")
        z.writestr("xl/sharedStrings.xml", f"<sst {ns}>" + "".join(f"<si><t>{w}</t></si>" for w in words) + "</sst>")
        z.writestr("xl/styles.xml", f'<styleSheet {ns}><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>')
    return out.getvalue()


def test_excel_is_read_like_csv():
    assert sheet.rows(book([["Имя", "Телефон", "Дата"], ["ООО Поле", 7.9125550101e10, (46357,)], ["Без даты", None, 12.5]])) == [
        ["Имя", "Телефон", "Дата"], ["ООО Поле", "79125550101", "2026-12-01"], ["Без даты", "", "12.5"]]
    for raw, why in ((b"PK\x03\x04junk", "Excel"), (bytes.fromhex("d0cf11e0a1b11ae1") + b"0" * 99, ".xls"), (b"", "пустой")):
        with pytest.raises(ValueError, match=why):
            sheet.rows(raw)


def test_excel_contacts_and_catalog():
    mid = store.copy_manager("default", "Таблицы")
    try:
        raw = book([["Предприятие", "Телефон", "Согласие"], ["ООО Поле", 79125550101, "договор"], ["Плохой", 123, ""]])
        r = httpx.post(f"{API}/contacts?m={mid}", content=raw, headers={"Content-Type": "text/csv"}).json()
        assert r["added"] == 1 and len(r["bad"]) == 1 and r["bad"][0]["line"] == 3
        assert store.list_contacts(mid)[0]["phone"] == "+79125550101"
        r = httpx.post(f"{API}/catalogs?m={mid}&name=прайс.xlsx", content=book([["Культура", "Цена"], ["Пшеница", 14500], ["Ячмень", 12000]])).json()
        assert r["count"] == 2
        found = httpx.get(f"{API}/catalogs/search?m={mid}&q=почём пшеница").json()["found"]
        assert found and "14500" in json.dumps(found).replace(" ", "")
    finally:
        store.delete_manager(mid)


# ---------- внешний запрос ----------
def test_action_can_be_tried():
    a = {"name": "Запись", "method": "POST", "url": "demo://book", "when": "", "auth": "", "enabled": False, "params": [{"name": "День", "key": "day", "hint": "", "required": True}]}
    send = lambda args, **more: httpx.post(f"{API}/manager/action?m=default", json={"action": {**a, **more}, "args": args})      # noqa: E731
    logged = len(store._run("SELECT 1 FROM api_log"))
    day = actions.demo("slots", {}, "")[1]["free_days"][0]
    assert send([day]).json()["status"] == 200
    busy = send([day]).json()
    assert busy["status"] == 409 and not busy["ok"] and busy["answer"]["free_days"]
    assert "узнай" in send([]).json()["answer"]["error"] and send([day], url="http://x").status_code == 422
    assert len(store._run("SELECT 1 FROM api_log")) == logged      # проба не попадает в журнал разговоров
    actions.DEMO["booked"].clear()


def test_names_of_parameters_are_readable():
    base = {"name": "Запись", "method": "POST", "url": "https://crm.example/x", "when": "", "auth": "", "enabled": True}
    params = lambda *p: [x["key"] for x in profile.check("actions", [{**base, "params": [{"hint": "", **x} for x in p]}], [])[0]["params"]]      # noqa: E731
    assert params({"name": "День визита"}, {"name": "день визита"}, {"name": "Имя", "key": "clientName"}) == ["den_vizita", "den_vizita_2", "clientName"]
    for bad in ("имя", "a b", "1a"):
        with pytest.raises(ValueError, match="латинские"):
            params({"name": "Имя", "key": bad})
