"""Отдельный голос не ждёт каждое слово: текст ответа приходит сразу, фразы звучат без дыр."""
import asyncio

import numpy as np
import pytest

from app import config, gem, speech, store
from app.call import Call
from tests import fakes
from tests.test_app import last_call, run
from tests.test_services import ONE, keys, say  # noqa: F401
from tests.test_spend import CORAL, freq
from tests.test_tz import swap_talk

YANDEX = ONE["yandex"]


def said():
    return [x["body"]["text"] for x in fakes.VOICES["said"] if x["service"] == "yandex"]


def gaps(audio, silence=250):
    """Длина каждой тишины внутри звука, секунды."""
    loud = np.flatnonzero(np.abs(np.frombuffer(audio, "<i2").astype(int)) > silence)
    return [round(float(d) / 24000, 2) for d in np.diff(loud) if d > 1200]


def test_service_voice_gets_the_whole_answer_at_once(keys):  # noqa: F811
    fakes.GEMINI["drawl"] = 0.5      # с обычной моделью фраза из семи слов шла бы три с половиной секунды
    events, audio = run([(2.5, 3.2)], timeout=8, query="?voice=" + YANDEX)
    assert fakes.GEMINI["models"] == [config.FAST_MODEL]
    assert said()[1:] == ["Понял, пшеница.", "Какой объём в тоннах?"]      # целыми фразами, а не обрывками
    done = [e["at"] for e in events if e["type"] == "line" and "тоннах" in e["text"]]
    first = [e["at"] for e in events if e["type"] == "line" and "Понял" in e["text"]]
    assert done[0] - first[0] < 0.5
    assert store._run("SELECT DISTINCT model FROM gem WHERE kind='live'") == [] or gem.PRICES[config.FAST_MODEL]


def test_google_voice_keeps_its_own_model():
    run([(2.5, 3.2)], timeout=5)
    assert fakes.GEMINI["models"] == [config.DEFAULT_MANAGER["model"]] and not fakes.GEMINI["notes"]


def test_silence_around_phrases_is_cut(keys):  # noqa: F811
    fakes.VOICES["edges"] = 500
    pcm = say(YANDEX)
    assert 1.0 + 0.2 <= len(pcm) / 48000 <= 1.0 + 0.3      # было две секунды
    assert len(say(YANDEX)) == pytest.approx(len(pcm), abs=100)      # из записи звучит так же
    assert len(say(YANDEX, "Ячмень,")) < len(pcm) - 4000      # после запятой пауза короче
    _, audio = run([(2.5, 3.2)], timeout=8, query="?voice=" + YANDEX)
    assert gaps(audio) and max(gaps(audio)) <= 0.3


def test_quiet_sounds_inside_a_phrase_survive():
    async def go(parts, tail):
        async def source():
            for p in parts:
                yield p
        return [p async for p in speech.tight(source(), tail)]
    loud, hush = fakes.tone(200), bytes(4800)
    out = asyncio.run(go([hush, hush, loud, hush, hush, loud, hush * 5], 2400))
    whole = b"".join(out)
    assert len(whole) == pytest.approx(2 * len(loud) + 2 * len(hush) + speech.HEAD * 2 + 4800, abs=40)
    assert asyncio.run(go([hush] * 4, 2400)) == []


def test_fast_model_down_means_old_way(keys):  # noqa: F811
    fakes.GEMINI["down"] = config.FAST_MODEL
    events, audio = run([(2.5, 3.2)], timeout=8, query="?voice=" + YANDEX)
    assert fakes.GEMINI["models"] == [config.FAST_MODEL, config.DEFAULT_MANAGER["model"]]
    assert "тоннах" in " ".join(said()) and abs(freq(audio[-48000:]) - 550) < 3 and not [e for e in events if e["type"] == "error"]


def test_new_model_learns_what_was_said(keys):  # noqa: F811
    _, audio, _ = asyncio.run(swap_talk("", YANDEX))
    assert fakes.GEMINI["models"] == [config.DEFAULT_MANAGER["model"], config.FAST_MODEL]
    assert abs(freq(audio) - 440) < 3 and abs(freq(audio[-48000:]) - 550) < 3
    note = fakes.GEMINI["notes"][0]
    assert note.startswith("[Разговор до этого места.") and "Ты: «Здравствуйте!" in note and len(fakes.GEMINI["notes"]) == 1
    call = last_call()
    assert call["reason"] != "Ошибка" and "тоннах" in call["transcript"][-1]["text"]
    fakes.GEMINI.update(models=[], notes=[])
    _, audio, _ = asyncio.run(swap_talk("?voice=" + YANDEX, "gemini:Leda"))
    assert fakes.GEMINI["models"] == [config.FAST_MODEL, config.DEFAULT_MANAGER["model"]]
    assert fakes.GEMINI["setup"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Leda"
    assert abs(freq(audio) - 550) < 3 and abs(freq(audio[-48000:]) - 440) < 3


def test_fast_text_is_cut_only_where_it_is_safe():
    class Quiet:
        async def send_text(self, text): pass

    async def go(*words, voiced=False):
        c = Call(Quiet(), {**config.DEFAULT_MANAGER, "voice": CORAL})
        c.model, c.voiced = config.FAST_MODEL, voiced
        for w in words:
            c.speak(w)
        return [c.tts_queue.get_nowait() for _ in range(c.tts_queue.qsize())], c.buf
    assert asyncio.run(go("Отлично. ", "Подскажите, ваше хозяйство", " занимается зерном?")) == (["Отлично.", "Подскажите, ваше хозяйство занимается зерном?"], "")
    assert asyncio.run(go("Значит, пятнадцать т.")) == ([], "Значит, пятнадцать т.")      # «тонн» ещё может продолжиться
    assert asyncio.run(go("Какую культуру вы продаёте сейчас, пшеницу")) == (["Какую культуру вы продаёте сейчас,"], "пшеницу")      # длинное начало звучит раньше
    assert asyncio.run(go("Какую культуру вы продаёте сейчас, пшеницу", voiced=True))[0] == []
