"""Таблицы: CSV в любой кодировке и книги Excel (.xlsx). Отдаёт строки, где каждая ячейка — текст."""
import csv
import io
import re
import zipfile
from datetime import datetime, timedelta
from xml.etree import ElementTree

MOST_XML = 60_000_000      # распакованный лист больше этого не читаем: так выглядит архив-бомба
DATES = {*range(14, 23), *range(45, 48)}      # встроенные в Excel виды дат и времени


def rows(raw: bytes) -> list:
    if raw[:4] == b"PK\x03\x04":
        return _xlsx(raw)
    if raw[:8] == bytes.fromhex("d0cf11e0a1b11ae1"):
        raise ValueError("Это старый Excel (.xls). Сохраните таблицу как .xlsx или CSV")
    text = decode(raw)
    lines = text.splitlines()
    if not lines:
        raise ValueError("Файл пустой")
    return list(csv.reader(io.StringIO(text), delimiter=max(";,\t", key=lines[0].count)))


def decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251", "replace")


def _plain(node) -> str:
    """Текст ячейки: он бывает разбит на куски с разным оформлением. Подсказки произношения (rPh) не берём."""
    return "".join(t.text or "" for part in node if not part.tag.endswith("}rPh") for t in ([part] if part.tag.endswith("}t") else part.iter() if part.tag.endswith("}r") else []) if t.tag.endswith("}t"))


def _when(number: float) -> str:
    at = datetime(1899, 12, 30) + timedelta(seconds=round(number * 86400))
    return f"{at:%H:%M}" if number < 1 else f"{at:%Y-%m-%d}" if number == int(number) else f"{at:%Y-%m-%d %H:%M}"


def _number(text: str, is_date: bool) -> str:
    try:
        n = float(text)
        if is_date and 0 <= n < 2_900_000:
            return _when(n)
        return str(int(n)) if n == int(n) else repr(round(n, 10))      # телефон хранится числом 7.912E+10
    except (ValueError, OverflowError):
        return text


def _xlsx(raw: bytes) -> list:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            names = z.namelist()

            def xml(name):
                if z.getinfo(name).file_size > MOST_XML:
                    raise ValueError("Таблица слишком большая")
                data = z.read(name)
                if b"<!DOCTYPE" in data[:2000]:
                    raise ValueError("Этот файл Excel не открыть. Сохраните его как CSV")
                return ElementTree.fromstring(data)
            sheets = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=lambda n: int(re.search(r"\d+", n)[0]))
            if not sheets:
                raise ValueError("В файле Excel нет листов")
            shared = [_plain(x) for x in xml("xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in names else []
            dates = _date_styles(xml("xl/styles.xml")) if "xl/styles.xml" in names else []
            out = []
            for row in xml(sheets[0]).iterfind(".//{*}row"):
                cells = []
                for c in row.iterfind("{*}c"):
                    at = re.match(r"[A-Z]{1,3}", c.get("r") or "")
                    i = sum((ord(ch) - 64) * 26 ** p for p, ch in enumerate(reversed(at[0]))) - 1 if at else len(cells)      # пустые ячейки Excel пропускает
                    cells += [""] * (i - len(cells))
                    kind, v = c.get("t"), c.find("{*}v")
                    text = (v.text or "") if v is not None else ""
                    if kind == "s":
                        text = shared[int(text)] if text.isdigit() else ""
                    elif kind == "inlineStr":
                        text = _plain(c.find("{*}is"))
                    elif kind == "b":
                        text = "Да" if text == "1" else "Нет"
                    elif kind == "e":
                        text = ""
                    elif kind in (None, "n") and text:
                        style = int(c.get("s") or 0)
                        text = _number(text, style < len(dates) and dates[style])
                    cells.append(text)
                out.append(cells)
    except (zipfile.BadZipFile, KeyError, IndexError, AttributeError, NotImplementedError, RuntimeError, ElementTree.ParseError):
        raise ValueError("Этот файл Excel не открыть. Сохраните его как CSV") from None
    while out and not any(x.strip() for x in out[-1]):
        out.pop()
    if not out:
        raise ValueError("Файл пустой")
    return out


def _date_styles(styles) -> list:
    """Для каждого оформления ячейки: дата ли это. Сама ячейка хранит только число дней."""
    own = {int(x.get("numFmtId")): re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", x.get("formatCode") or "") for x in styles.iterfind("{*}numFmts/{*}numFmt")}
    return [(i := int(x.get("numFmtId") or 0)) in DATES or bool(re.search(r"[dyhдгч]", own.get(i, ""), re.I)) for x in styles.iterfind("{*}cellXfs/{*}xf")]
