"""Запуск: сервер на этом компьютере и вкладка в браузере."""
import os
import socket
import threading
import webbrowser

import uvicorn


def free_port(start=8080):
    for port in range(start, start + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise SystemExit("Нет свободного порта от 8080 до 8099")


if __name__ == "__main__":
    port = int(os.environ.get("APP_PORT") or free_port())
    if not os.environ.get("APP_NO_BROWSER"):
        threading.Timer(2, webbrowser.open, [f"http://127.0.0.1:{port}/"]).start()
    host = os.environ.get("APP_HOST") or "127.0.0.1"      # 0.0.0.0 нужен только внутри контейнера Docker
    print(f"Открывайте http://127.0.0.1:{port}/  Чтобы остановить, закройте это окно.")
    uvicorn.run("app.main:app", host=host, port=port, log_level="warning", ws_per_message_deflate=False)
