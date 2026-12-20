"""Первая фраза разговора: звучит, пока идёт соединение с тем, кто отвечает. Один раз озвученная, дальше играет из записи."""
import numpy as np

from . import config, lexicon, speech
from .audio import OUT_RATE


def trim(pcm: bytes) -> bytes:
    loud = np.flatnonzero(np.abs(np.frombuffer(pcm, "<i2").astype(np.int32)) > 250)
    return pcm[max(0, int(loud[0]) - OUT_RATE // 50) * 2:] if loud.size else pcm


async def stream(m: dict, call_id, http):
    """Куски звука: из записи, а если её ещё нет, то прямо от сервиса голоса."""
    async for pcm in speech.speak(http, config.voice(m["voice"]), lexicon.apply(m["greeting"], m["say"]), "greeting", call_id):
        yield pcm
