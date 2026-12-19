"""Связь с Gemini Live. Тексты ошибок можно показывать людям: ключей в них нет."""
from contextlib import asynccontextmanager

import websockets

from . import config, gem


class CallError(Exception):
    """Текст ошибки можно показывать пользователю: ключей в нём нет."""


def explain(text: str, code=None) -> str:
    t = (text or "").lower()
    if "location" in t:
        return "Gemini не работает из вашей страны. Нужен сервер или VPN в поддерживаемой стране."
    if "api key" in t or "api_key" in t or code in (401, 403):
        return "Gemini не принял ключ. Вставьте его заново в настройках, раздел «Ключи»."
    if "quota" in t or "exhausted" in t or code == 429:
        return "Закончился лимит Gemini. Подождите или смените модель в настройках."
    if "not found" in t or "not supported" in t or code == 404:
        return "Эта модель Gemini недоступна для вашего ключа. Смените модель в настройках."
    return "Gemini закрыл соединение" + (f" (код {code})." if code else ".")


def check_keys():
    if not config.key_for("gemini"):
        raise CallError("Нет ключа Gemini. Вставьте его в настройках, раздел «Ключи», и нажмите ещё раз.")


@asynccontextmanager
async def gemini(model=config.MODELS[0]):
    """Соединение с Gemini Live. Без сжатия: звук не сжимается, а задержку оно добавляет."""
    try:
        async with websockets.connect(config.env("GEMINI_WS_URL", config.GEMINI_WS),
                                      additional_headers={"x-goog-api-key": config.key_for("gemini")},
                                      max_size=None, compression=None, open_timeout=12, close_timeout=1,
                                      proxy=config.env("GEMINI_PROXY") or True) as ws:
            yield ws
    except websockets.InvalidStatus as e:
        if e.response.status_code == 429:
            gem.refused("live", model)
        raise CallError(explain((e.response.body or b"").decode("utf-8", "replace"), e.response.status_code)) from None
    except websockets.ConnectionClosed as e:
        if e.rcvd and "quota" in (e.rcvd.reason or "").lower():
            gem.refused("live", model)
        raise CallError(explain(e.rcvd.reason if e.rcvd else "", e.rcvd.code if e.rcvd else None)) from None
    except (OSError, TimeoutError, websockets.WebSocketException):
        raise CallError("Нет связи с Gemini. Проверьте интернет и VPN.") from None


def voice_setup(voice: dict) -> dict:
    # у платных голосов звук Gemini нужен только про запас, но пол должен совпасть
    name = voice["voice"] if voice["provider"] == "gemini" else config.FREE_VOICE[voice["gender"]].split(":")[1]
    return {"responseModalities": ["AUDIO"], "speechConfig": {
        "languageCode": "ru-RU", "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": name}}}}
