"""Звонки, которые идут сейчас или только что закончились: их показывают страница «Обзвон» и уведомления."""
import time
import uuid

CALLS: dict[str, dict] = {}
KEEP = 50


def new_card(manager_id, phone, contact) -> str:
    pid = uuid.uuid4().hex
    CALLS[pid] = {"id": pid, "manager_id": manager_id, "phone": phone, "name": (contact or {}).get("name") or "", "state": "dialing", "lines": [], "reason": "",
                  "call_id": None, "contact_id": contact and contact["id"], "started": time.time(), "answered": None, "sim": True}
    for old in sorted(CALLS, key=lambda k: CALLS[k]["started"])[:-KEEP]:
        if CALLS[old]["state"] == "ended":
            CALLS.pop(old)
    return pid


def hang_up(pid):
    if (task := CALLS[pid].get("_task")) and not task.done():
        task.cancel()
