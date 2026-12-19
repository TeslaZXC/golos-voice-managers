"""Обзвон на стенде: сам берёт следующих из очереди и разыгрывает звонки (sim). Включение хранится в базе и переживает перезапуск."""
import asyncio
import logging
import time

from . import live, sim, store

log = logging.getLogger("dialer")
MANY = 10          # столько звонков показываем сразу
WAVE = 3           # по столько новых звонков в секунду


def state(mid: str) -> dict:
    now = {"on": False, "note": "", "since": 0, "many": MANY, **(store.setting("dialer:" + mid) or {})}
    return {**{k: now[k] for k in ("on", "note", "since")}, "together": now["many"], "most": MANY}


def switch(mid: str, on: bool, note="", together=None) -> dict:
    now = state(mid)
    if together is not None:
        if isinstance(together, bool) or not isinstance(together, int) or not 1 <= together <= MANY:
            raise ValueError(f"Звонков сразу может быть от 1 до {MANY}")
        now["together"] = together
    if on and not now["on"]:      # число звонков меняют и на ходу, очередь тогда не трогаем
        sim.prepare(mid)
    keep = now["since"] if on and now["on"] else time.time()
    store.set_setting("dialer:" + mid, {"on": on, "note": note, "since": keep, "many": now["together"]})
    return state(mid)


def talking(mid: str) -> list:
    return [c for c in live.CALLS.values() if c["state"] != "ended" and c["manager_id"] == mid]


def shown(mid: str) -> list:
    """Звонки для страницы: все, что идут, и закончившиеся за этот обзвон. После него итог виден ещё полминуты."""
    now = state(mid)
    return sorted((c for c in live.CALLS.values() if c["manager_id"] == mid and not c.get("gone") and (
        c["state"] != "ended" or (now["on"] and c["started"] >= now["since"]) or time.time() - c.get("finished", 0) < 30)), key=lambda c: c["started"])


def step(mid: str):
    """Звоним нескольким сразу, но не всем в одну секунду."""
    now = state(mid)
    if not now["on"]:
        return
    going, people = len(talking(mid)), sim.waiting(mid)
    for c in people[:max(0, min(WAVE, now["together"] - going))]:
        sim.start(mid, c)
    if not people and not going:
        switch(mid, False, f"Обзвон закончен, звонков: {len(sim.seen(mid))}. Итоги в «Результатах» с пометкой «Имитация»")


async def loop():
    while True:
        for mid in store.settings_like("dialer:"):
            try:
                step(mid)
            except KeyError:      # кампанию удалили
                store.set_setting("dialer:" + mid, None)
            except Exception as e:
                log.error("обзвон: %s", type(e).__name__)
        await asyncio.sleep(1)
