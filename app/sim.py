"""Имитация обзвона: вся очередь проходит путь настоящего звонка, но никому не звонят и ничего не тратят.

Готовые разговоры разбирает тот же код, что и настоящие. Всё созданное помечено и убирается одной кнопкой:
прежнее состояние контактов хранится в настройке sim:<кампания>.
"""
import asyncio
import random
import time
import uuid
from datetime import datetime, timedelta

from . import config, extract, live, profile, store

MARK = "sim-"      # с этого начинаются учебные контакты: на них нельзя позвонить по-настоящему
MOST = 40          # контактов за одну имитацию
SPEED = 1.0        # тесты ускоряют
KEPT = ("status", "attempts", "next_at", "stage", "action", "refusal", "summary")
# кода 000 в России нет, поэтому по этим номерам не дозвониться даже случайно
FARMS = ["КФХ Соколов", "ООО Агро Плюс", "СПК Рассвет", "КФХ Нива", "ООО Зерноток", "Колхоз Заря", "Тепличный комбинат Юг", "КФХ Степное",
         "ООО Агро-Юг", "СПК Дружба"]

YES = ("user", "Да, слушаю вас.")
ASK = ("bot", "Подскажите, у вас сейчас есть что продать?")
SCENES = [
    {"about": "goods", "stage": "Есть пшеница", "summary": "Есть пшеница третьего класса, 400 тонн по 15 200 ₽ с НДС, самовывоз. Урожай этого года, сухая, лежит на складе с августа.",
     "talk": [YES, ASK, ("user", "Есть пшеница, четыреста тонн, третий класс."), ("bot", "Хорошо. Какая цена за тонну, с НДС или без?"),
              ("user", "Пятнадцать тысяч двести, с НДС."), ("bot", "Понял. А сколько она уже лежит и где?"), ("user", "Этого года урожай, с августа лежит на складе."),
              ("bot", "Сухая? Нет ли гнили, запаха или жучка?"), ("user", "Нет, всё сухое, чистое."), ("bot", "Доставите сами или нужен самовывоз?"), ("user", "Забирайте сами, самовывоз."),
              ("bot", "Пшеница, четыреста тонн по пятнадцать тысяч двести, самовывоз. Всё верно?"), ("user", "Да, верно."),
              ("bot", "Спасибо! Менеджер подготовит предложение. До свидания!")],
     "items": [{"culture": ("Пшеница", "Есть пшеница"), "volume": ("400", "четыреста тонн"), "price": ("15200", "Пятнадцать тысяч двести"),
                "vat": ("Включён", "с НДС"), "quality": ("3 класс", "третий класс"), "storage": ("Урожай этого года, на складе с августа", "Этого года урожай, с августа лежит на складе"),
                "condition": ("Хорошее", "всё сухое, чистое"), "delivery": ("Самовывоз", "Забирайте сами")}]},
    {"status": "no_answer"},
    {"about": "evening", "stage": "наберите вечером", "summary": "Занят на совещании, просит набрать вечером.",
     "talk": [("user", "Я сейчас на совещании, наберите вечером."), ("bot", "Хорошо, перезвоним вечером. Хорошего дня!")]},
    {"about": "goods", "stage": "Подсолнечник есть", "summary": "Есть подсолнечник, 60 тонн по 31 000 ₽ без НДС, привезут сами.",
     "talk": [YES, ASK, ("user", "Подсолнечник есть, шестьдесят тонн."), ("bot", "Какая цена за тонну и с НДС ли она?"), ("user", "Тридцать одна тысяча, без НДС."),
              ("bot", "Как удобнее по отгрузке?"), ("user", "Привезём сами, доставка наша."), ("bot", "Спасибо, всё отмечено. Менеджер свяжется с вами. До свидания!")],
     "items": [{"culture": ("Подсолнечник", "Подсолнечник есть"), "volume": ("60", "шестьдесят тонн"), "price": ("31000", "Тридцать одна тысяча"),
                "vat": ("Без НДС", "без НДС"), "delivery": ("Доставка", "Привезём сами")}]},
    {"status": "busy"},
    {"about": "later", "stage": "Звоните через месяц", "summary": "Товар продан, просит позвонить через месяц.",
     "talk": [YES, ASK, ("user", "Пока нет, всё продали. Звоните через месяц."), ("bot", "Поняли вас, позвоним через месяц. До свидания!")]},
    {"about": "non_target", "stage": "мы огурцы выращиваем", "summary": "Выращивают огурцы в теплицах, предложение не подходит.",
     "talk": [("user", "Вы ошиблись, мы огурцы выращиваем."), ("bot", "Извините за беспокойство. Хорошего дня!")]},
    {"about": "stop", "stage": "больше мне не звоните", "summary": "Попросил больше не звонить.",
     "talk": [("user", "Не интересно, больше мне не звоните."), ("bot", "Поняли, больше не побеспокоим. До свидания.")]},
    # две культуры, и цену одной клиент по ходу исправляет: вторая позиция меняться не должна
    {"about": "goods", "stage": "Пшеница и ячмень", "summary": "Пшеница 40 тонн по 15 000 ₽ с НДС, самовывоз. Ячмень 12 тонн по 12 500 ₽ без НДС, доставка. Цену пшеницы исправил по ходу разговора.",
     "talk": [YES, ASK, ("user", "Пшеница и ячмень."), ("bot", "Сколько пшеницы и по какой цене?"), ("user", "Пшеницы сорок тонн, по пятнадцать пятьсот, с НДС, забирайте сами."),
              ("bot", "Записал. А по ячменю?"), ("user", "Ячменя двенадцать тонн, двенадцать тысяч пятьсот, без НДС, доставка наша."),
              ("bot", "Ячмень, двенадцать тонн. Хорошо."), ("user", "Стойте, пшеница не пятнадцать пятьсот, а пятнадцать тысяч ровно."),
              ("bot", "Исправил: пшеница по пятнадцать тысяч, ячмень без изменений. Верно?"), ("user", "Да, всё верно."), ("bot", "Спасибо, менеджер подготовит предложение. До свидания!")],
     "items": [{"culture": ("Пшеница", "Пшеница и ячмень"), "volume": ("40", "Пшеницы сорок тонн"), "price": ("15000", "пятнадцать тысяч ровно"), "vat": ("Включён", "с НДС"), "delivery": ("Самовывоз", "забирайте сами")},
               {"culture": ("Ячмень", "Пшеница и ячмень"), "volume": ("12", "Ячменя двенадцать тонн"), "price": ("12500", "двенадцать тысяч пятьсот"), "vat": ("Без НДС", "без НДС"), "delivery": ("Доставка", "доставка наша")}]},
    # цену назвать не смогли: робот переспросил дважды, дальше решает менеджер
    {"about": "goods", "stage": "Кукуруза есть", "summary": "Есть кукуруза, 80 тонн, самовывоз. Лежит с прошлого года, снизу появился запах и плесень. Цену и НДС клиент не назвал, нужен менеджер.", "unclear": ["price"],
     "talk": [YES, ASK, ("user", "Кукуруза есть, восемьдесят тонн."), ("bot", "Какая цена за тонну?"), ("user", "Ну, это смотря как договоримся."),
              ("bot", "А примерно на какую цену рассчитываете?"), ("user", "Не скажу пока, пусть ваш менеджер звонит."), ("bot", "Хорошо, уточнит менеджер. А давно кукуруза лежит, в каком она состоянии?"),
              ("user", "С прошлого года лежит на складе, снизу запах пошёл и плесень."), ("bot", "Понятно. А какая часть партии испорчена?"), ("user", "Тонн пять, не больше."),
              ("bot", "Записал, условия предложит менеджер. Заберём сами или привезёте?"),
              ("user", "Забирайте сами."), ("bot", "Спасибо, менеджер вам позвонит. До свидания!")],
     "items": [{"culture": ("Кукуруза", "Кукуруза есть"), "volume": ("80", "восемьдесят тонн"), "storage": ("С прошлого года, на складе", "С прошлого года лежит на складе"),
                "condition": ("Есть порча", "снизу запах пошёл и плесень"), "delivery": ("Самовывоз", "Забирайте сами")}]}]
MISSED = [{"status": "no_answer"}, {"status": "busy"}]
# кто «снимает трубку» в кампаниях не про зерно
PEOPLE = ["Ирина Соколова", "ООО Вектор", "Павел Андреев", "ИП Лаптева", "Мария Гусева", "ООО Новый город", "Сергей Белов", "Мастерская Линия", "Олег Тарасов", "ООО Северный берег"]
REASONS = {"busy": "Занято", "no_answer": "Не ответил"}


def seen(mid) -> dict:
    """Кому имитация уже позвонила и какими эти контакты были до неё."""
    return store.setting("sim:" + mid) or {}


def waiting(mid) -> list:
    """Кому ещё звонить. Время суток имитации не важно, а отказы и согласие важны. Прерванных перезапуском берём снова."""
    people, m = seen(mid), store.get_manager(mid)
    busy = {c["contact_id"] for c in live.CALLS.values() if c["state"] != "ended"}
    over = {cid for cid, x in people.items() if x.get("done", True)}
    if len(over | busy) >= MOST:
        return []
    return [c for c in store.list_contacts(mid) if c["id"] not in over | busy and c["refusal"] == "active"
            and (c["id"].startswith(MARK) or not store.forbidden(c, m))]


def own(mid) -> list:
    """Разговоры, придуманные под эту кампанию. Если её этапы с тех пор поменяли, старые не подходят."""
    stages = {s["key"] for s in store.get_manager(mid)["stages"]}
    kept = [s for s in store.setting("scenes:" + mid) or [] if s["key"] in stages]
    return kept if len(kept) >= 3 else []


def kind(mid) -> str:
    """Что разыгрывает стенд: own — придумано под кампанию, grain — закупка зерна, plain — общие разговоры."""
    columns = {c["key"] for c in store.get_manager(mid)["columns"]}
    return "own" if own(mid) else "grain" if {"culture", "volume", "price"} <= columns else "plain"


def scenes(mid) -> list:
    what = kind(mid)
    if what == "grain":
        return SCENES
    talks = own(mid) if what == "own" else plain(store.get_manager(mid))
    return [*talks[:1], MISSED[0], *talks[1:3], MISSED[1], *talks[3:]]


def plain(m) -> list:
    """Разговоры из самих настроек, без нейросети: вопросы — это столбцы, ответы — варианты и обычные числа."""
    talk, cells = [("user", "Да, слушаю вас.")], []
    for i, c in enumerate(m["columns"]):
        low, high = c["low"], c["high"]
        value, said = {"choice": lambda: (c["options"][i % len(c["options"])],) * 2, "bool": lambda: ("Да", "Да, конечно"),
                       "number": lambda: (str(n := round(low + (high - low) / 3) if None not in (low, high) else max(10, round(low or 0)) if high is None else min(10, round(high))), f"Примерно {n}"),
                       "text": lambda: (m["item_name"],) * 2 if i == 0 else ("", "")}.get(c["type"], lambda: ("", ""))()
        if value:
            talk += [("bot", f"{c['name']}: что записать?"), ("user", said + ".")]
            cells.append({"key": c["key"], "value": value, "quote": said})
    good = next((s for s in m["stages"] if s["items"]), None) or next((s for s in m["stages"] if s["refusal"] == "active" and s["action"] == "complete"), None)
    out = [{"key": good["key"], "quote": "слушаю вас", "summary": "Ответил на вопросы.", "items": [{"values": cells}] if cells else [], "talk": [*talk, ("bot", "Спасибо, всё записано. До свидания!")]}] if good else []
    for want, about in ((("action", "callback_evening"), "evening"), (("action", "schedule_date"), "later"), (("refusal", "refused_non_target"), "non_target"), (("refusal", "refused_do_not_call"), "stop")):
        if s := next((s for s in m["stages"] if s[want[0]] == want[1]), None):
            said, summary, bye = {"evening": ("Я сейчас занят, наберите вечером.", "Занят, просит набрать вечером.", "Хорошо, перезвоним вечером."),
                                  "later": ("Сейчас не готов, звоните через месяц.", "Просит позвонить через месяц.", "Хорошо, позвоним через месяц."),
                                  "non_target": ("Вы ошиблись, мне это не подходит.", "Предложение не подходит.", "Извините за беспокойство."),
                                  "stop": ("Не интересно, больше мне не звоните.", "Попросил больше не звонить.", "Поняли, больше не побеспокоим.")}[about]
            out.append({"key": s["key"], "quote": said, "summary": summary, "stop": about == "stop", "days": 30 if about == "later" else 0, "back": said, "talk": [("user", said), ("bot", bye + " До свидания!")]})
    return out


def prepare(mid):
    """Перед началом: прошлую законченную имитацию убираем, пустую очередь наполняем учебными номерами."""
    if seen(mid) and not waiting(mid):
        clear(mid)
    if not store.list_contacts(mid):
        talks = scenes(mid)
        names = FARMS if talks is SCENES else [s.get("who") or PEOPLE[i % len(PEOPLE)] for i, s in enumerate(talks)]
        for i, name in enumerate(names, 1):
            store._run("INSERT INTO contacts(id,manager_id,phone,name,note,tz,consent,next_at,refusal,created) VALUES(?,?,?,?,'Учебный номер','','не нужно',?,'active',?)",
                       (MARK + uuid.uuid4().hex, mid, f"+7000000{i:04}", name, time.time(), time.time() + i / 1000))


def clear(mid):
    """Убирает всё, что создала имитация, и возвращает очередь в прежний вид."""
    people = seen(mid)
    store.set_setting("sim:" + mid, None)      # прерванный звонок увидит это и контакт не тронет
    for pid, c in list(live.CALLS.items()):
        if c["manager_id"] == mid:
            if c["state"] == "ended":
                live.CALLS.pop(pid)      # иначе уведомление позовёт в удалённый разговор
            elif not c["_task"].done():
                c["gone"] = True      # и страница о нём больше не вспоминает
                c["_task"].cancel()
    for c in store.list_calls(mid, 1000):
        if (c["metrics"] or {}).get("sim"):
            store.delete_call(c["id"])
    for cid, old in people.items():
        # если с человеком после имитации успели поговорить по-настоящему, этот итог важнее
        if not store._run("SELECT 1 FROM calls WHERE contact_id=? AND started>?", (cid, old["at"]), one=True):
            store._run(f"UPDATE contacts SET {', '.join(k + '=?' for k in KEPT)} WHERE id=?", (*[old[k] for k in KEPT], cid))
    store._run("DELETE FROM contacts WHERE manager_id=? AND substr(id,1,?)=?", (mid, len(MARK), MARK))


def start(mid, contact) -> str:
    people, talks = seen(mid), scenes(mid)
    old = people.get(contact["id"]) or {"scene": len(people) % len(talks), **{k: contact[k] for k in KEPT}}
    store.set_setting("sim:" + mid, {**people, contact["id"]: {**old, "at": time.time(), "done": False}})
    pid = live.new_card(mid, contact["phone"], contact)
    live.CALLS[pid]["_task"] = asyncio.create_task(run(live.CALLS[pid], mid, contact, talks[old.get("scene", 0) % len(talks)]))
    return pid


def done(mid, contact_id):
    people = seen(mid)
    if contact_id in people:
        store.set_setting("sim:" + mid, {**people, contact_id: {**people[contact_id], "done": True}})


def answer(m, scene, now) -> dict:
    """То, что прислала бы модель разбора. Этапы ищем по смыслу: в своей кампании ключи могут быть другими."""
    if "key" in scene:      # разговор придуман под эту кампанию, ключи в нём уже её
        quote = scene["quote"]
        return {"stage": {"key": scene["key"], "quote": quote}, "summary": scene["summary"], "fields": scene.get("fields", []), "items": scene.get("items", []),
                "do_not_call": {"asked": scene.get("stop", False), "quote": quote},
                "callback": {"asked": True, "date": (now + timedelta(days=scene["days"])).date().isoformat() if scene.get("days") else "", "time": scene.get("time", ""), "quote": scene["back"]} if scene.get("back") else {}}
    about, quote = scene["about"], scene["stage"]
    want = {"goods": ("items", True), "evening": ("action", "callback_evening"), "later": ("action", "schedule_date"),
            "non_target": ("refusal", "refused_non_target"), "stop": ("refusal", "refused_do_not_call")}[about]
    return {"stage": {"key": next((s["key"] for s in m["stages"] if s[want[0]] == want[1]), ""), "quote": quote}, "summary": scene["summary"],
            "do_not_call": {"asked": about == "stop", "quote": quote},
            "callback": {"asked": True, "date": (now + timedelta(days=30)).date().isoformat(), "quote": quote} if about == "later" else {},
            "unclear": [{"key": k, "about": ""} for k in scene.get("unclear", [])],
            "items": [{"values": [{"key": k, "value": v, "quote": q} for k, (v, q) in item.items()]} for item in scene.get("items", [])]}


async def run(card, mid, contact, scene):
    async def state(s, sec):
        card["state"] = s
        store.call_event(uuid.uuid4().hex, contact["id"], s)
        await asyncio.sleep(sec * SPEED)
    try:
        m = config.dress(store.get_manager(mid), "", contact["id"])
        await asyncio.sleep(random.uniform(0, 0.6) * SPEED)      # живая очередь не набирает всех в одну и ту же долю секунды
        await state("dialing", random.uniform(1, 2))
        await state("ringing", random.uniform(2, 5) if "talk" in scene else random.uniform(6, 9))
        if "talk" not in scene:
            store.call_event(uuid.uuid4().hex, contact["id"], scene["status"])
            card["status"], card["reason"] = scene["status"], REASONS[scene["status"]]
            return
        await state("answered", 0)
        started = card["answered"] = time.time()
        card["state"] = "talking"
        for i, (who, text) in enumerate([("bot", m["greeting"].strip()), *scene["talk"]], 1):
            card["lines"].append({"id": i, "who": who, "text": text, "cut": False})
            await asyncio.sleep(min(4, 1 + len(text) / 25) * SPEED)
        tz = profile.tz_of(contact["tz"] or m["timezone"])
        result = extract.decide(m, answer(m, scene, datetime.now(tz)), card["lines"], datetime.fromtimestamp(started, tz), tz)
        cid = store.start_call(m, mid, contact["id"])
        store._run("UPDATE calls SET started=? WHERE id=?", (started, cid))
        store.finish_call(cid, "Разговор завершил робот", card["lines"], {"sim": 1})
        store.save_result(cid, "done", result)
        store.apply_to_contact(store.get_call(cid), result, m)
        card["call_id"], card["reason"] = cid, "Разговор завершил робот"
    except asyncio.CancelledError:
        card["reason"] = "Звонок отменён"
        if contact["id"] in seen(mid):      # имитацию не убрали, значит, трубку положил человек
            store.requeue(contact["id"])
    except KeyError:
        card["reason"] = "Контакт удалён"
    finally:
        card["state"], card["finished"] = "ended", time.time()
        done(mid, contact["id"])
