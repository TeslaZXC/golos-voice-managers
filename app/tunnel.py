"""AITUNNEL: адрес, ключ и баланс. Озвучка живёт в speech, распознавание в stt."""
import logging
import time

import httpx

from . import config, services, spend

log = logging.getLogger("tunnel")
TIMEOUT = httpx.Timeout(15, connect=5)
_asked = 0.0


def base() -> str:
    return services.base("tunnel")


def auth() -> dict:
    return {"Authorization": "Bearer " + config.key_for("tunnel")}


async def refresh(now=False):
    """Спрашивает баланс, денег за это не берут. Чаще раза в 20 секунд не нужно."""
    global _asked
    if not config.key_for("tunnel") or not now and time.monotonic() - _asked < 20:
        return
    _asked = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as http:
            r = await http.get(base() + "/aitunnel/balance", headers=auth())
        if r.status_code == 200:
            data = r.json()
            spend.set_balance(min(float(data[k]) for k in ("balance", "budget") if data.get(k) is not None))
        else:
            log.warning("баланс AITUNNEL: %s", r.status_code)
    except (httpx.HTTPError, ValueError, TypeError):
        log.warning("баланс AITUNNEL не получен")
