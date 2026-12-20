"""Память разговора: что сказано, то записано, и об этом больше не спрашивают."""
import pytest

from app import config, extract
from app.notes import Notes

M = config.DEFAULT_MANAGER


def after(*notes, m=M):
    n = Notes(m)
    for text in notes:
        n.take(text)
    return n


def left(n) -> str:
    return n.brief().partition("Осталось узнать: ")[2]


def test_everything_said_at_once_is_not_asked_again():
    """Так было в звонке 20.12.2026: человек сразу назвал культуру, класс и урожай, а робот спросил о них снова."""
    n = after("<Овёс: Объём=300; Цена=12 000; НДС=Включён; Качество=3 класс, урожай 2026; Отгрузка=Самовывоз> Записала. Где лежит?")
    brief = n.brief()
    assert brief.startswith("[Памятка. Известно: Овёс — Объём 300, Цена 12 000, НДС Включён") and "3 класс" in brief
    assert not {"Объём", "Цена", "НДС", "Качество", "Отгрузка"} & set(left(n).rstrip(".]").split(", ")) and left(n)


def test_class_and_harvest_find_their_columns():
    """Модель называет столбец по-своему: «Класс» и «Урожай» есть только в подсказках столбцов."""
    n = after("<Овёс: Класс=3; Урожай=2026>")
    n.take("<Овёс: Хранение=Склад; Урожай=2025>")      # исправил год, а про склад добавил
    assert n.items["Овёс"] == {"quality": "класс 3", "storage": "Склад, урожай 2025"} and not {"Качество", "Хранение"} & set(left(n).rstrip(".]").split(", "))


def test_several_goods_keep_their_own_numbers():
    n = after("<Пшеница: Объём=40><Ячмень: Объём=25; Цена=12000>", "<Пшеницы: Цена=15000>")
    assert [(k, v["volume"], v["price"]) for k, v in n.items.items()] == [("Пшеница", "40", "15000"), ("Ячмень", "25", "12000")]
    one = after("<Пшеница: Объём=40, Цена=15 000; Ячмень: Объём=25>")      # две позиции в одной скобке
    assert one.items["Пшеница"] == {"volume": "40", "price": "15 000"} and one.items["Ячмень"] == {"volume": "25"}


def test_common_answer_covers_every_item():
    n = after("<Пшеница: Объём=40><Ячмень: Объём=25>", "<Все: НДС=Включён>", "<Овёс: Объём=10>")
    assert [v["vat"] for v in n.items.values()] == ["Включён"] * 3
    n = after("<Все: НДС=Включён>")      # условие назвали раньше, чем товар
    assert "НДС" not in left(n)
    n.take("<Рожь: Объём=5>")
    assert n.items["Рожь"] == {"vat": "Включён", "volume": "5"}


def test_corrections_and_removals():
    n = after("<Овёс: Объём=300><Рожь: Объём=20>", "<Овёс: Объём=350>", "<Рожь: убрать>")
    assert n.items == {"Овёс": {"volume": "350"}}
    n.take("<Овёс: Цена=не указана; НДС=?>")      # пустых ответов не записываем
    assert n.items == {"Овёс": {"volume": "350"}}


def test_strange_number_is_asked_once():
    n = after("<Овёс: Цена=500>")
    first = n.brief()
    assert "Цена (Овёс) точно 500? Обычно " in first and "Осталось узнать" not in first and "Узнали всё" not in first
    n.told("Поняла. А какой год урожая?")      # робот спросил о другом: напоминаем ещё раз
    assert "точно 500" in n.brief()
    n.told("Пятьсот рублей за тонну, верно?")
    assert "точно 500" not in n.brief() and "Осталось узнать" in n.brief()
    n.take("<Овёс: Цена=600>")
    assert ["точно 600" in n.brief() for _ in range(4)] == [True, True, True, False]      # не послушался три раза — идём дальше
    assert "точно" not in after("<Овёс: Цена=15000>").brief()


def test_when_all_is_known_the_robot_sums_up():
    n = after("<Овёс: " + "; ".join(f"{c['name']}={12000 if c['key'] == 'price' else 1}" for c in M["columns"][1:]) + ">")
    assert "Узнали всё" in n.brief() and "Осталось узнать" not in n.brief()


def test_summary_is_said_once():
    """Согласился с итогом — прощаемся, а не повторяем всё второй раз."""
    full = "<Овёс: " + "; ".join(f"{c['name']}={12000 if c['key'] == 'price' else 1}" for c in M["columns"][1:]) + ">"
    n = after(full)
    n.told("Записала, самовывоз.")
    assert "Узнали всё" in n.brief()
    n.told("Овёс, триста тонн по двенадцать тысяч, самовывоз. Всё верно?")
    assert "Итог ты уже повторил" in n.brief() and "Узнали всё" not in n.brief()
    n.take("<Рожь: Объём=5>")      # вспомнил ещё одну позицию: о ней спросить надо
    assert "Осталось узнать" in n.brief()
    early = after("<Овёс: Объём=300; Цена=500>")
    early.brief()
    early.told("Пятьсот рублей за тонну, верно?")      # это вопрос о странном числе, а не итог
    assert "Осталось узнать" in early.brief() and "Итог" not in early.brief()


@pytest.mark.parametrize("text", ["", "<>", "Просто ответ.", "<конец: договорились>", "<Памятка: Объём=3>", "<Осталось узнать: Объём=3>", "<<<", "<=5>", "< : >", "<Овёс: Объём"])
def test_odd_marks_do_no_harm(text):
    n = after(text)
    assert all(not v for v in n.items.values()) and isinstance(n.brief(), str)


def test_forgotten_bracket_does_not_take_the_speech():
    n = after("<Овёс: Объём=300\nЗаписала. Цена = пятнадцать?")
    assert n.items["Овёс"] == {"volume": "300"}


def test_other_campaigns_have_their_own_words():
    m = {**M, "item_name": "Услуга", "columns": [{"key": "a", "name": "Название", "type": "text", "options": [], "hint": "", "required": True}, {"key": "b", "name": "Срок", "type": "text", "options": [], "hint": "", "required": True}],
         "fields": [{"key": "who", "name": "Имя", "type": "person", "options": [], "hint": "", "required": True}]}
    n = after("<Разговор: Имя=Пётр; Город=Омск><Чистка: Срок=завтра>", m=m)
    assert n.talk == {"who": "Пётр"} and n.items == {"Чистка": {"b": "завтра"}} and "Город: Омск" in n.brief() and "Узнали всё" in n.brief()


# ---------- карточка ----------
def test_number_confirmed_by_yes_is_accepted():
    """Расслышали «сто рублей», робот переспросил «триста тонн, верно?», человек согласился: верим тому, с чем согласились."""
    col = next(c for c in M["columns"] if c["key"] == "volume")
    lines = [{"who": "user", "text": "овёс трицетон"}, {"who": "bot", "text": "Триста тонн овса, верно?"}, {"who": "user", "text": "Да, верно."}]
    got, why = extract.cell(col, {"value": "300", "line": 1, "quote": "трицетон"}, lines)
    assert got["value"] == 300 and got["line"] == 3 and not why
    lines[2]["text"] = "Нет, двести."
    assert extract.cell(col, {"value": "300", "line": 1, "quote": "трицетон"}, lines)[0] is None


@pytest.mark.parametrize("value,said,ok", [("овёс", "вот триста тонн овса на складе", True), ("рожь", "двадцать тонн ржи", True), ("лён", "льна нет", True), ("овёс", "вес триста", False), ("пшеница", "триста тонн овса", False)])
def test_product_is_found_in_any_form_of_the_word(value, said, ok):
    """Живая проверка 20.12.2026: человек сказал «овса», а карточка не признала в этом овёс."""
    got, why = extract.cell(M["columns"][0], {"value": value, "line": 1, "quote": said}, [{"who": "user", "text": said}])
    assert bool(got) is ok and bool(why) is not ok
