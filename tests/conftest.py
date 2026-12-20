"""Общий запуск для всех тестов: программа и имитации Gemini и ElevenLabs."""
import asyncio
import os
import shutil
import threading
import time

import pytest
import uvicorn

from app import audio, config, main, mind, services, speech, store
from tests import fakes

BASE = "127.0.0.1:8971"
VOICE, MARINA = "eleven:qJBO8ZmKp4te7NTtYgzz", "eleven:ymDCYd8puC7gYjxIamPt"      # мужской и женский голоса, ключ к ним в тестах есть всегда


@pytest.fixture(scope="session", autouse=True)
def servers(tmp_path_factory):
    config.DATA = tmp_path_factory.mktemp("data")
    # фоновые задачи переживают тест, поэтому имитации и пустой .env задаём на весь прогон
    os.environ.update(GEMINI_WS_URL="ws://127.0.0.1:8972", ELEVENLABS_URL="http://127.0.0.1:8973",
                      GEMINI_HTTP_URL="http://127.0.0.1:8973", YANDEX_TTS_URL="http://127.0.0.1:8973/yandex", YANDEX_STT_URL="http://127.0.0.1:8973/yandexstt",
                      CARTESIA_URL="http://127.0.0.1:8973/cartesia", INWORLD_URL="http://127.0.0.1:8973/inworld", AITUNNEL_URL="http://127.0.0.1:8973", CBR_URL="off", YANDEX_LLM_URL="off", YANDEX_STREAM_URL="off", APP_ENV_FILE=str(config.DATA / "no.env"))
    threading.Thread(target=lambda: asyncio.run(fakes.serve(8972, 8973, 8974)), daemon=True).start()
    from app.main import app
    s = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8971, log_level="warning"))
    threading.Thread(target=s.run, daemon=True).start()
    while not s.started:
        time.sleep(0.05)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setenv("GEMINI_WS_URL", "ws://127.0.0.1:8972")
    monkeypatch.setenv("ELEVENLABS_URL", "http://127.0.0.1:8973")
    monkeypatch.setenv("GEMINI_HTTP_URL", "http://127.0.0.1:8973")
    monkeypatch.setenv("GEMINI_API_KEY", "SECRET-G")
    fakes.EXTRACT.update(answer={}, fail=0, prompts=[], lines=[], proofs=[])
    monkeypatch.setenv("ELEVENLABS_API_KEY", "SECRET-E")
    monkeypatch.setenv("AITUNNEL_URL", "http://127.0.0.1:8973")
    monkeypatch.setenv("AITUNNEL_API_KEY", "SECRET-T")
    fakes.TUNNEL.update(balance=500.0)
    monkeypatch.setattr(config, "NODS", [])      # у «угу» и фразы ожидания свои тесты, остальным не мешают
    monkeypatch.setattr(config, "WAIT", "")
    monkeypatch.setattr(config, "STALL", "")
    store._run("DELETE FROM spend")
    store._run("DELETE FROM gem")
    store._run("DELETE FROM settings")
    speech.GAINS.clear()
    services.load()
    for key in ("YANDEX_API_KEY", "CARTESIA_API_KEY", "INWORLD_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    shutil.rmtree(config.DATA / "tts", ignore_errors=True)
    (config.DATA / "keys.json").unlink(missing_ok=True)
    fakes.ELEVEN.clear()
    fakes.VOICES.update(said=[], fail={}, lists=0, edges=0, wait=0, ms=1000, eleven=1200)
    main.asked.clear()
    fakes.GEMINI.update(interrupted=0, slow=0, deaf=0, phrases=[], usage=None, models=[], notes=[], texts=[], down=None, drawl=0)
    fakes.YANDEX.update(text="", sent=[], wait=0, fail=0)
    monkeypatch.setattr(audio, "_net", lambda: None)      # голос в тестах — тон, нейросеть его речью не считает; у неё свои тесты
    fakes.HEARD.update(text="", sent=0, wait=0)
    fakes.MIND.update(asked=[], answers=[], wait=0, fail=0, models=0, pause=0, cached=0)      # быструю модель и поток включают их собственные тесты
    fakes.STREAM.update(text="", heard=[], opened=0, down=False, deaf=False, cut=0)
    mind._resting.clear()
    mind._names.clear()
    store.save_manager({**config.DEFAULT_MANAGER, "ear": "", "tempo": "normal", "names_f": "Анна", "names_m": "Алексей", "voice": VOICE})
