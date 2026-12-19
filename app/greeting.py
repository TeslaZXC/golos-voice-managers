"""Первая фраза, записанная заранее: человек слышит робота сразу, пока идёт соединение с Gemini."""
import asyncio
import base64
import hashlib
import json
import logging
import re
from difflib import SequenceMatcher

import numpy as np

from . import config, gem, lexicon, links, services, speech
from .audio import OUT_RATE

log = logging.getLogger("greeting")
PIECE = OUT_RATE // 10 * 2      # 100 мс: первый кусок доезжает сразу
KEEP = 300


def path(m: dict):
    """Запись голосом Google. Записи остальных голосов хранит speech."""
    parts = [m["voice"], m["greeting"].strip(), m["model"], *filter(None, [lexicon.guide(m["say"], m["greeting"])])]      # поправили произношение — записываем заново
    return config.DATA / "greetings" / (hashlib.sha256("\n".join(parts).encode()).hexdigest()[:32] + ".pcm")


def same_words(said: str, want: str) -> bool:
    a, b = (re.sub(r"[^\w]+", " ", t.lower().replace("ё", "е")).strip() for t in (said, want))
    # Gemini иногда не досылает конец текста, хотя звук целый
    return bool(a) and (b.startswith(a) or SequenceMatcher(None, a, b, autojunk=False).ratio() > 0.9)


def good(pcm: bytes, said: str | None, want: str) -> bool:
    """Записываем только то, что произнесено целиком и без отсебятины."""
    sec = len(pcm) / 2 / OUT_RATE
    return len(want) / 25 < sec < len(want) / 7 + 3 and (said is None or same_words(said, want))


HELLO = ("Ты телефонный менеджер, и человек только что снял трубку. Произнеси приветствие дословно, живо и дружелюбно, без единого лишнего слова. ", "Поздоровайся, дословно сказав: ")
ASIDE = ("Ты говоришь по телефону. Произнеси ровно то, что попросят, коротко и между делом, без единого лишнего слова. ", "Произнеси, дословно сказав: ")


async def speak(m: dict, how=HELLO):
    """Фраза голосом Google. Отдаёт (звук, сказанный текст)."""
    voice, text = config.voice(m["voice"]), m["greeting"].strip()
    size = 0
    async with links.gemini(m["model"]) as ws:
        await ws.send(json.dumps({"setup": {
            "model": "models/" + m["model"], "generationConfig": links.voice_setup(voice),
            "systemInstruction": {"parts": [{"text": how[0] + m["style"] + lexicon.guide(m["say"], text)}]},
            "outputAudioTranscription": {}}}, ensure_ascii=False))
        await asyncio.wait_for(ws.recv(), 12)
        await ws.send(json.dumps({"realtimeInput": {"text": how[1] + text}}, ensure_ascii=False))
        async with asyncio.timeout(30):
            async for raw in ws:
                sc = json.loads(raw).get("serverContent") or {}
                if said := (sc.get("outputTranscription") or {}).get("text"):
                    yield b"", said
                for p in (sc.get("modelTurn") or {}).get("parts") or []:
                    if data := p.get("inlineData", {}).get("data"):
                        pcm = base64.b64decode(data)
                        size += len(pcm)
                        yield pcm, None
                if sc.get("generationComplete") or sc.get("turnComplete"):
                    sound = size // (2 * OUT_RATE) * 25      # отчёт о токенах пришёл бы позже, а секунда звука — это 25 токенов
                    gem.record("greeting", m["model"], {"responseTokenCount": sound, "totalTokenCount": sound, "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": sound}]})
                    return


def trim(pcm: bytes) -> bytes:
    loud = np.flatnonzero(np.abs(np.frombuffer(pcm, "<i2").astype(np.int32)) > 250)
    return pcm[max(0, int(loud[0]) - OUT_RATE // 50) * 2:] if loud.size else pcm


async def stream(m: dict, call_id="", http=None, how=HELLO):
    """Куски звука: из записи, а если её ещё нет, то прямо от того, кто озвучивает."""
    voice = config.voice(m["voice"])
    if voice["provider"] != "gemini":
        own = http or services.client(voice["provider"])
        try:
            async for pcm in speech.speak(own, voice, lexicon.apply(m["greeting"], m["say"]), "greeting", call_id):
                yield pcm
        finally:
            if not http:
                await own.aclose()
        return
    file = path(m)
    if file.is_file():
        pcm = file.read_bytes()
        for i in range(0, len(pcm), PIECE):
            yield pcm[i:i + PIECE]
        return
    pcm, said = bytearray(), ""
    async for chunk, text in speak(m, how):
        said += text or ""
        pcm += chunk
        if chunk:
            yield chunk
    want = m["greeting"].strip()
    sounds = lexicon.plain(lexicon.apply(want, m["say"]))      # словарное слово расшифровка может записать так, как оно звучит
    keep(file, bytes(pcm), said, sounds if same_words(lexicon.plain(said), sounds) else want)


def keep(file, pcm, said, want) -> bool:
    if not good(pcm, said, want):
        return False
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_bytes(trim(pcm))
    tmp.replace(file)
    for old in sorted(file.parent.glob("*.pcm"), key=lambda f: f.stat().st_mtime)[:-KEEP]:
        old.unlink(missing_ok=True)
    return True


async def prepare(m: dict, more=()):
    """Готовит записи заранее: после сохранения кампании и при запуске сервера. more — короткие фразы для разговора."""
    if config.voice(m["voice"])["provider"] != "gemini":      # платное заранее не записываем
        return
    for text in (m["greeting"], *more):
        one, how = {**m, "greeting": text}, ASIDE if text in more else HELLO
        for _ in range(3):
            if path(one).is_file() or not config.key_for("gemini"):
                break
            try:
                async for _ in stream(one, how=how):
                    pass
            except (links.CallError, TimeoutError) as e:
                log.warning("фраза не записана: %s", e or type(e).__name__)
                return
