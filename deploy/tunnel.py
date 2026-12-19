#!/usr/bin/env python3
"""Туннель до Gemini только для голосовых менеджеров: собирает настройки xray из уже готовых на сервере.

Выходы делим на две группы, у каждой свой порт. Программа открывает соединение сразу через обе и берёт то, что ответило первым,
а если связь посреди разговора встала, переходит на другую группу. Внутри группы xray сам выбирает самый ровный выход:
проверяет их тем же адресом Google, куда потом пойдёт разговор.

Запуск: tunnel.py откуда куда. Его зовёт служба voicebot-tunnel при каждом старте, поэтому новые выходы подхватит перезапуск.
"""
import json
import os
import sys
import tempfile

PORTS = (10811, 10812)
PROBE = "https://generativelanguage.googleapis.com/"
# Потерянный пакет маленького сообщения ядро повторяет с ровным шагом, а не всё реже и реже: связь не встаёт на секунды
THIN = {"system": "linux", "network": "tcp", "level": "6", "opt": "16", "value": "1", "type": "int"}


def build(source: dict) -> dict:
    ways = [o for o in source.get("outbounds", []) if o.get("protocol") in ("vless", "vmess", "trojan", "shadowsocks")]
    if not ways:
        raise SystemExit("В исходных настройках нет ни одного выхода")
    # gRPC в замерах 19.12.2026 срывался на 2–4 секунды раз в минуту, остальные держались в пределах 0,8 с
    ways = [w for w in ways if w.get("streamSettings", {}).get("network") != "grpc"] or ways
    groups = [ways[::2], ways[1::2] or ways]
    out, rules, balancers, entrances = [], [], [], []
    for name, port, group in zip("ab", PORTS, groups):
        for i, way in enumerate(group, 1):
            stream = {**way.get("streamSettings", {})}
            stream["sockopt"] = {**(stream.get("sockopt") or {}), "tcpNoDelay": True, "customSockopt": [THIN]}
            out.append({**way, "tag": f"{name}-{i}", "streamSettings": stream})
        entrances.append({"tag": "in-" + name, "listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {"auth": "noauth", "udp": False}})
        balancers.append({"tag": "way-" + name, "selector": [name + "-"], "fallbackTag": name + "-1",
                          "strategy": {"type": "leastLoad", "settings": {"expected": 1, "maxRTT": "1500ms", "tolerance": 0.1}}})
        rules.append({"type": "field", "inboundTag": ["in-" + name], "balancerTag": "way-" + name})
    return {"log": {"loglevel": "error"}, "inbounds": entrances, "outbounds": out,
            "burstObservatory": {"subjectSelector": ["a-", "b-"], "pingConfig": {"destination": PROBE, "interval": "20s", "sampling": 8, "timeout": "3s"}},
            "routing": {"domainStrategy": "AsIs", "balancers": balancers, "rules": rules}}


def main(src, dst):
    with open(src, encoding="utf-8") as f:
        made = build(json.load(f))
    folder, old = os.path.dirname(dst), os.stat(os.path.dirname(dst))
    fd, tmp = tempfile.mkstemp(dir=folder)      # внутри ключи выходов: читает только сама служба
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(made, f, indent=1)
    os.chown(tmp, 0, old.st_gid)
    os.chmod(tmp, 0o640)
    os.replace(tmp, dst)
    print(f"выходов: {len(made['outbounds'])}, порты: {', '.join(map(str, PORTS))}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
