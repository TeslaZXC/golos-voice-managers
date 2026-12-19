"""Вход по паролю. Включается, если в .env задан APP_PASSWORD (на сервере задан всегда)."""
import hashlib
import hmac
import time
from http.cookies import SimpleCookie
from urllib.parse import parse_qs

from . import config

COOKIE, DAYS = "voice_session", 14
TRIES, WINDOW = 8, 300
_fails: dict[str, list[float]] = {}

PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Вход</title><link rel="icon" href="data:,"><link rel="stylesheet" href="style.css"></head>
<body><div class="scene"></div><main class="login"><div class="glass"><h1>Голосовые менеджеры</h1><form method="post" action="login">
<label>Пароль<input name="password" type="password" autocomplete="current-password" required autofocus></label>
<div class="save"><button class="main">Войти</button><span class="err">{error}</span></div></form></div></main></body></html>"""


def _sign(until: int) -> str:
    key = hashlib.sha256(b"voice-session:" + config.env("APP_PASSWORD").encode()).digest()
    return f"{until}.{hmac.new(key, str(until).encode(), 'sha256').hexdigest()}"


def valid(cookie_header: str) -> bool:
    try:
        token = SimpleCookie(cookie_header)[COOKIE].value
        until = int(token.partition(".")[0])
    except (KeyError, ValueError):
        return False
    return until > time.time() and hmac.compare_digest(token, _sign(until))


class Gate:
    """ASGI-прослойка: закрывает страницы, API, записи и канал разговора."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or not config.env("APP_PASSWORD"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        path = scope["path"]
        if path in ("/style.css", "/scene.webp", "/scene-night.webp", "/scene-phone.webp", "/scene-night-phone.webp") or valid(headers.get("cookie", "")):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        if path == "/login" and scope["method"] == "POST":
            return await self.login(scope, headers, receive, send)
        if path in ("/", "/login", "/index.html"):
            return await self.reply(send, 200, PAGE.format(error=""))
        await self.reply(send, 401, '{"detail":"Нужно войти заново: обновите страницу"}', "application/json")

    async def login(self, scope, headers, receive, send):
        who = headers.get("x-real-ip") or (scope.get("client") or ["?"])[0]
        now = time.time()
        fails = _fails[who] = [t for t in _fails.get(who, []) if now - t < WINDOW]
        if len(fails) >= TRIES:
            return await self.reply(send, 429, PAGE.format(error="Слишком много попыток. Подождите 5 минут."))
        body, more = b"", True
        while more and len(body) < 4096:
            m = await receive()
            body, more = body + m.get("body", b""), m.get("more_body", False)
        given = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0].strip()
        if not hmac.compare_digest(given.encode(), config.env("APP_PASSWORD").encode()):
            fails.append(now)
            return await self.reply(send, 403, PAGE.format(error="Пароль не подошёл"))
        _fails.pop(who, None)
        secure = "; Secure" if headers.get("x-forwarded-proto") == "https" else ""
        cookie = (f"{COOKIE}={_sign(int(now) + DAYS * 86400)}; Path={config.env('APP_BASE', '/')}; "
                  f"Max-Age={DAYS * 86400}; HttpOnly; SameSite=Lax{secure}")
        await self.reply(send, 303, "", extra=[(b"location", b"./"), (b"set-cookie", cookie.encode())])

    @staticmethod
    async def reply(send, status, text, kind="text/html", extra=()):
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", f"{kind}; charset=utf-8".encode()), (b"cache-control", b"no-store"), *extra]})
        await send({"type": "http.response.body", "body": text.encode()})
