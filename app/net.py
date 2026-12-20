"""Сеть под живой разговор: тёплые соединения, второй путь и второй запрос, когда первый опаздывает.

Пакеты по дороге теряются, и каждый потерянный стоит от 0,2 с до нескольких секунд тишины. Поэтому соединяемся сразу двумя
путями, соединения держим открытыми, а опоздавший запрос повторяем по другому соединению и берём тот ответ, что пришёл первым.
"""
import asyncio
import socket
import sys
from urllib.request import getproxies

import httpx

from . import config

# Без склейки мелких пакетов. На Linux потерянный пакет короткого сообщения повторяется с ровным шагом, а не всё реже (TCP_THIN_LINEAR_TIMEOUTS)
SOCKET = [(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)] + ([(socket.IPPROTO_TCP, 16, 1)] if sys.platform == "linux" else [])
SPARE = 0.4      # через столько секунд пробуем второй путь до Gemini, не дожидаясь первого
IDLE = 15        # раз в столько секунд греем соединения бесплатным запросом: новое открывается в несколько раз дольше готового


def routes(avoid="") -> list:
    """Пути до Gemini из GEMINI_PROXY, через запятую. avoid — путь, который только что подвёл: он уходит в конец."""
    ways = [w.strip() for w in config.env("GEMINI_PROXY").split(",") if w.strip()]
    return sorted(ways, key=lambda w: w == avoid) or [""]


def client(timeout, proxy="") -> httpx.AsyncClient:
    limits = httpx.Limits(keepalive_expiry=60)
    if proxy:
        return httpx.AsyncClient(timeout=timeout, limits=limits, proxy=proxy)
    if getproxies().keys() & {"http", "https", "all"}:      # на этом компьютере в сеть ходят через прокси из настроек системы
        return httpx.AsyncClient(timeout=timeout, limits=limits)
    return httpx.AsyncClient(timeout=timeout, transport=httpx.AsyncHTTPTransport(socket_options=SOCKET, limits=limits))


async def race(starts, late, drop=None):
    """Первый удачный ответ. Следующий запрос уходит, когда прошлый молчит дольше late секунд или не удался. drop закрывает опоздавший ответ."""
    left, running, problem = list(starts), set(), None
    try:
        while left or running:
            if left:
                running.add(asyncio.ensure_future(left.pop(0)()))
            done, running = await asyncio.wait(running, timeout=late if left else None, return_when=asyncio.FIRST_COMPLETED)
            good = [job for job in done if job.exception() is None]
            if good:
                running.update(good[1:])      # ответили оба сразу: второй закроем
                return good[0].result()
            problem = problem or next((job.exception() for job in done), None)
        raise problem
    finally:
        for job in running:
            job.add_done_callback(lambda j: _late(j, drop))
            job.cancel()


def _late(job, drop):
    if not job.cancelled() and job.exception() is None and drop:
        asyncio.ensure_future(drop(job.result()))


async def warm(http: httpx.AsyncClient, url: str, timeout=4, headers=None):
    """Держит открытыми два соединения: на одном идёт запрос, второе наготове, если первый опоздает."""
    async def knock():
        try:
            await http.get(url, timeout=timeout, headers=headers)
        except httpx.HTTPError:
            pass
    await asyncio.gather(knock(), knock())
