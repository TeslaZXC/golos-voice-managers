"""Плохая связь: второй путь до Gemini, обрыв посреди звонка, запасной запрос вдогонку опоздавшему."""
import asyncio
import importlib.util
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest

from app import config, net, spend, store
from tests import fakes
from tests.test_app import last_call, put, run


class Relay:
    """Провод до Gemini, который можно пережать (freeze) или перерезать (cut). Новые соединения после этого работают."""

    def __init__(self, port):
        self.port, self.pairs, self.frozen = port, [], set()
        self.door = socket.create_server(("127.0.0.1", 0))
        self.url = f"ws://127.0.0.1:{self.door.getsockname()[1]}"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                a = self.door.accept()[0]
            except OSError:
                return
            pair = (a, socket.create_connection(("127.0.0.1", self.port)))
            self.pairs.append(pair)
            for x, y in (pair, pair[::-1]):
                threading.Thread(target=self.pump, args=(pair, x, y), daemon=True).start()

    def pump(self, pair, x, y):
        try:
            while data := x.recv(65536):
                if pair not in self.frozen:      # пакеты пропадают, а соединение для обеих сторон живо
                    y.sendall(data)
        except OSError:
            pass
        for s in pair:
            s.close()

    def freeze(self):
        self.frozen.update(self.pairs)

    def cut(self):
        for pair in self.pairs:
            for s in pair:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


@pytest.fixture
def wire(monkeypatch):
    relay = Relay(8972)
    monkeypatch.setenv("GEMINI_WS_URL", relay.url)
    yield relay
    relay.door.close()


@pytest.fixture
def yandex(monkeypatch):
    monkeypatch.setenv("YANDEX_API_KEY", "SECRET-Y")
    put(ear="auto")


def later(sec, do):
    t = threading.Timer(sec, do)
    t.daemon = True
    t.start()


def said(call, who):
    return [x["text"] for x in call["transcript"] if x["who"] == who]


# ---------- связь с Gemini ----------
@pytest.mark.parametrize("trouble,mark", [("freeze", "detours"), ("cut", "revived")])
def test_broken_link_does_not_lose_the_phrase(wire, yandex, trouble, mark):
    """Связь пропала, пока человек говорил: разговор переходит на новое соединение, и ответ всё равно звучит."""
    fakes.YANDEX["text"] = "пятнадцать тонн зерна"
    later(3.2, getattr(wire, trouble))
    events, _ = run([(2.5, 3.6)], timeout=9)
    assert not any(e["type"] in ("error", "ended") for e in events)
    c = last_call()
    assert c["metrics"][mark] == 1 and said(c, "user") == ["пятнадцать тонн зерна"] and any("тоннах" in x for x in said(c, "bot"))
    assert len(fakes.GEMINI["texts"]) == 1 and fakes.GEMINI["texts"][0].endswith("пятнадцать тонн зерна")
    assert "Разговор до этого места" in fakes.GEMINI["texts"][0]      # новое соединение знает, о чём уже говорили
    start = next(e["at"] for e in events if e["type"] == "ready")
    heard = next(e["at"] for e in events if e["type"] == "line" and "тоннах" in e["text"])
    assert heard - start < 3.6 + 2.6      # без второго пути ждали бы, пока связь вернётся сама


def test_broken_link_when_gemini_listens_itself(wire):
    later(3.2, wire.cut)
    events, _ = run([(2.5, 3.6)], timeout=9)
    c = last_call()
    assert c["metrics"]["revived"] == 1 and said(c, "user") and any("тоннах" in x for x in said(c, "bot"))
    assert not any(e["type"] in ("error", "ended") for e in events) and fakes.GEMINI["phrases"][-1] > 30000      # фраза ушла заново целиком


def test_refusal_is_not_retried(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "bad")
    put(greeting="Добрый день, это проверка ключа!")
    events, _ = run([], timeout=4)
    assert any("не принял ключ" in e.get("text", "") for e in events if e["type"] == "error")


# ---------- запасной запрос ----------
def rows(kind):
    return [dict(r) for r in store._run("SELECT * FROM spend WHERE kind=? AND saved=0", (kind,))]


def test_late_recognition_is_asked_twice(yandex):
    """Первый запрос застрял в сети: второй уходит через полсекунды, и его текста хватает."""
    fakes.YANDEX.update(text="пятнадцать тонн", wait=lambda n: 2.2 if n == 1 else 0)
    run([(2.5, 3.5)], timeout=7)
    c = last_call()
    assert len(fakes.YANDEX["sent"]) == 2 and c["metrics"]["ear_ms"][0] < 900 and said(c, "user") == ["пятнадцать тонн"]
    assert [r["rub"] for r in rows("hear")] == [0.16, 0.16]      # оба запроса в учёте: Яндекс мог взять деньги и за опоздавший


def test_fast_recognition_is_paid_once(yandex):
    fakes.YANDEX.update(text="пятнадцать тонн", wait=0.2)
    run([(2.5, 3.5)], timeout=6)
    assert len(fakes.YANDEX["sent"]) == 1 and len(rows("hear")) == 1


def test_late_voice_is_asked_twice(monkeypatch):
    monkeypatch.setenv("FISH_API_KEY", "SECRET-F")
    voice = next(v["id"] for v in config.VOICE_BY_ID.values() if v["provider"] == "fish")
    put(voice=voice, greeting="Добрый день!")
    fakes.VOICES["wait"] = lambda n: 2.5 if fakes.VOICES["said"][n - 1]["body"]["text"].startswith("Понял") and n == first() else 0

    def first():
        return next(i for i, x in enumerate(fakes.VOICES["said"], 1) if x["body"]["text"].startswith("Понял"))
    run([(2.5, 3.5)], timeout=8)
    texts = [x["body"]["text"] for x in fakes.VOICES["said"]]
    assert sum(t.startswith("Понял") for t in texts) == 2 and "free_after" not in last_call()["metrics"]


def test_limit_is_told_before_the_call(yandex):
    """Деньги на сегодня кончились: слушает сам Gemini, и человек знает почему."""
    spend.set_limits({"day": 0.1})
    events, _ = run([(2.5, 3.5)], timeout=7)
    note = next(e["text"] for e in events if e["type"] == "note")
    assert "дневной лимит" in note and "Gemini" in note and not fakes.YANDEX["sent"] and fakes.GEMINI["phrases"]
    assert "приходят тебе текстом" not in fakes.GEMINI["setup"]["systemInstruction"]["parts"][0]["text"]


# ---------- гонка и пути ----------
def test_race_takes_the_first_good_answer():
    closed = []

    async def job(sec, value):
        await asyncio.sleep(sec)
        if isinstance(value, Exception):
            raise value
        return value

    async def drop(value):
        closed.append(value)

    async def go(starts, late=0.1):
        t = time.monotonic()
        return await net.race([lambda a=a: job(*a) for a in starts], late, drop), time.monotonic() - t
    assert asyncio.run(go([(0.02, "a"), (0, "b")]))[0] == "a"      # второй не понадобился
    value, sec = asyncio.run(go([(1, "a"), (0.05, "b")]))
    assert value == "b" and sec < 0.5
    value, sec = asyncio.run(go([(0, OSError("нет")), (0.02, "b")], late=3))      # неудачу не пережидаем
    assert value == "b" and sec < 0.5
    with pytest.raises(OSError, match="первый"):
        asyncio.run(go([(0, OSError("первый")), (0, OSError("второй"))]))
    assert not closed


def test_second_path_goes_first_after_trouble(monkeypatch):
    monkeypatch.delenv("GEMINI_PROXY", raising=False)
    assert net.routes() == [""]
    monkeypatch.setenv("GEMINI_PROXY", "socks5h://127.0.0.1:1, socks5h://127.0.0.1:2,socks5h://127.0.0.1:3")
    assert [w[-1] for w in net.routes()] == ["1", "2", "3"] and [w[-1] for w in net.routes("socks5h://127.0.0.1:1")] == ["2", "3", "1"]


def test_client_keeps_two_connections_ready():
    async def go():
        async with net.client(5) as http:
            await net.warm(http, "http://127.0.0.1:8971/api/managers")
            assert (await http.get("http://127.0.0.1:8971/api/managers")).status_code == 200
            await net.warm(http, "http://127.0.0.1:1/")      # сервис недоступен: прогрев молчит
    asyncio.run(go())


def test_tunnel_is_built_from_ready_exits():
    spec = importlib.util.spec_from_file_location("tunnel_tool", Path(__file__).parent.parent / "deploy" / "tunnel.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    way = lambda n, network="xhttp": {"tag": f"proxy-{n}", "protocol": "vless", "settings": {"n": n}, "streamSettings": {"network": network, "sockopt": {"mark": 0}}}
    made = tool.build({"outbounds": [way(1), way(2, "grpc"), way(3), way(4), {"tag": "direct", "protocol": "freedom"}]})
    assert [(o["tag"], o["settings"]["n"]) for o in made["outbounds"]] == [("a-1", 1), ("a-2", 4), ("b-1", 3)]      # группы не пересекаются, gRPC не берём
    assert all(o["streamSettings"]["sockopt"]["customSockopt"] for o in made["outbounds"])
    assert [x["port"] for x in made["inbounds"]] == list(tool.PORTS) and all(x["listen"] == "127.0.0.1" for x in made["inbounds"])
    with pytest.raises(SystemExit):
        tool.build({"outbounds": []})
