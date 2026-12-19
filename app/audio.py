"""Запись разговора (слева клиент, справа робот, 16 кГц) и слух: где в звуке микрофона живая речь."""
import logging
import wave
from collections import deque
from functools import lru_cache
from pathlib import Path

import numpy as np

log = logging.getLogger("audio")
IN_RATE, OUT_RATE = 16000, 24000
TAIL = (0.06, 0.18)   # перебитый робот замолкает не раньше и не позже, с
FADE = 0.04


def soft_end(a: np.ndarray, rate: int) -> np.ndarray:
    """Как замолкает человек: договаривает слог до ближайшего тихого места и гасит голос, а не рубит слово."""
    lo, hi, win = int(TAIL[0] * rate), int(TAIL[1] * rate), rate // 50
    a = a[:hi]
    if len(a) > lo + win:
        power = np.convolve(a.astype(np.float32) ** 2, np.ones(win, np.float32), "valid")[lo:]
        a = a[: lo + int(np.argmin(power)) + win]
    n = min(len(a), int(FADE * rate))
    out = a.astype(np.float32)
    out[len(out) - n:] *= np.linspace(1, 0, n, dtype=np.float32)
    return out.astype("<i2")


def rms(pcm: bytes) -> float:
    a = np.frombuffer(pcm, "<i2").astype(np.float32)
    return float(np.sqrt(np.mean(a * a)) / 32768) if a.size else 0.0


def loudness(pcm: bytes) -> float:
    """Громкость самой речи, без пауз между словами."""
    a = np.frombuffer(pcm[:len(pcm) // 2 * 2], "<i2").astype(np.float32) / 32768
    n = OUT_RATE // 50
    if len(a) < n:
        return 0.0
    r = np.sqrt((a[:len(a) // n * n].reshape(-1, n) ** 2).mean(1))
    return float(np.sqrt((r[r >= 0.1 * r.max()] ** 2).mean()))


def scaled(pcm: bytes, gain: float) -> bytes:
    """Громче или тише. Пики не срезаем, а мягко прижимаем: срезанный звук хрипит."""
    if abs(gain - 1) < 0.06:
        return pcm
    x = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768 * gain
    over = np.abs(x) > 0.8
    x[over] = np.sign(x[over]) * (0.8 + 0.19 * np.tanh((np.abs(x[over]) - 0.8) / 0.19))
    return (x * 32767).astype("<i2").tobytes()


class Stretch:
    """Речь быстрее или медленнее, а высота голоса прежняя (WSOLA).

    Звук режем на куски по 20 мс и кладём их с другим шагом. Каждый следующий кусок сдвигаем до 10 мс туда, где волна
    продолжает предыдущий, поэтому стыков не слышно. Работает по мере прихода звука, придерживая последние 50 мс.
    """
    HOP, SEEK = OUT_RATE // 50, OUT_RATE // 100
    UP = (0.5 - 0.5 * np.cos(np.pi * (np.arange(HOP) + 0.5) / HOP)).astype(np.float32)

    def __init__(self):
        self.reset()

    def reset(self):
        self.x, self.last, self.at = np.zeros(0, np.float32), None, 0.0      # непроигранный звук; начало прошлого куска; где по темпу быть следующему

    def __call__(self, pcm: bytes, speed=1.0) -> bytes:
        if self.last is None and not len(self.x) and abs(speed - 1) < 0.02:
            return pcm
        self.x, out = np.concatenate([self.x, np.frombuffer(pcm, "<i2").astype(np.float32)]), []
        if self.last is None and len(self.x) >= self.HOP:
            out.append(self.x[:self.HOP])
            self.last, self.at = 0, self.HOP * speed
        while self.last is not None and max(int(self.at) + self.SEEK, self.last + self.HOP) + self.HOP <= len(self.x):
            go_on = self.x[self.last + self.HOP:self.last + 2 * self.HOP]      # как прошлый кусок продолжался бы сам
            low = max(0, int(self.at) - self.SEEK)
            near = self.x[low:int(self.at) + self.SEEK + self.HOP]
            power = np.concatenate([[0.0], np.cumsum(near.astype(np.float64) ** 2)])
            match = np.correlate(near, go_on, "valid") / np.sqrt(power[self.HOP:] - power[:-self.HOP] + 1e3)
            start = low + int(np.argmax(match))
            out.append(go_on * (1 - self.UP) + self.x[start:start + self.HOP] * self.UP)
            self.last, self.at = start, self.at + self.HOP * speed
        if self.last:
            done = min(self.last, max(0, int(self.at) - self.SEEK))
            self.x, self.last, self.at = self.x[done:], self.last - done, self.at - done
        return self._pcm(out)

    def flush(self) -> bytes:
        """Фраза кончилась: отдаёт то, что придержал."""
        rest = self.x[self.last + self.HOP if self.last is not None else 0:]
        self.reset()
        return self._pcm([rest])

    @staticmethod
    def _pcm(parts) -> bytes:
        return np.concatenate(parts).round().clip(-32768, 32767).astype("<i2").tobytes() if parts else b""


class Gain:
    """Тихий микрофон подтягивает до обычной громкости, нормальный не трогает. Меняется медленно, чтобы голос не «дышал»."""
    GOAL, MOST = 0.07, 6

    def __init__(self):
        self.level = 0.0

    def __call__(self, pcm: bytes) -> bytes:
        self.level = max(rms(pcm), self.level * 0.997 ** (len(pcm) / 1280))
        return scaled(pcm, min(self.MOST, max(1.0, self.GOAL / self.level))) if self.level > 0.003 else pcm


class Recorder:
    """Часы звонка — это число принятых от микрофона отсчётов."""

    def __init__(self):
        self.client, self.bot, self.asides = [], [], []   # bot и asides («угу»): [начало, отсчёты]
        self.pos = 0
        self.bot_end = 0

    def add_client(self, pcm: bytes):
        a = np.frombuffer(pcm, "<i2")
        self.client.append(a)
        self.pos += len(a)

    @staticmethod
    def _slower(pcm: bytes) -> np.ndarray:
        a = np.frombuffer(pcm, "<i2").astype(np.float32)
        n = round(len(a) * IN_RATE / OUT_RATE)
        return np.interp(np.arange(n) * OUT_RATE / IN_RATE, np.arange(len(a)), a).astype("<i2") if n else np.zeros(0, "<i2")

    def add_bot(self, pcm: bytes):
        b = self._slower(pcm)
        if not len(b):
            return
        start = max(self.pos, self.bot_end)
        self.bot.append([start, b])
        self.bot_end = start + len(b)

    def add_aside(self, pcm: bytes):
        """Поддакивание: слышно в записи, но «робот говорит» это не значит."""
        self.asides.append([self.pos, self._slower(pcm)])

    def cut_bot(self) -> float:
        """Робота перебили: в записи остаётся то, что прозвучало, и плавный конец. Возвращает длину конца, с."""
        ahead = [b[max(0, self.pos - start):] for start, b in self.bot if start + len(b) > self.pos and start <= self.pos]
        tail = soft_end(ahead[0], IN_RATE) if ahead else np.zeros(0, "<i2")
        keep = [[start, b[: self.pos - start]] for start, b in self.bot if start < self.pos]
        if len(tail):
            keep.append([self.pos, tail])
        self.bot, self.bot_end = keep, min(self.bot_end, self.pos + len(tail))
        return len(tail) / IN_RATE

    @property
    def bot_playing(self) -> bool:
        return self.bot_end > self.pos

    def save(self, path):
        if not self.pos:
            return False
        out = np.zeros((self.pos, 2), "<i2")
        out[:, 0] = np.concatenate(self.client)
        for start, b in self.bot:
            b = b[: max(0, self.pos - start)]
            out[start:start + len(b), 1] = b
        for start, b in self.asides:
            b = b[: self.pos - start]
            out[start:start + len(b), 1] += b // 2 if out[start:start + len(b), 1].any() else b
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(IN_RATE)
            w.writeframes(out.tobytes())
        return True


@lru_cache(maxsize=1)
def _net():
    """Silero VAD (лицензия MIT): маленькая нейросеть, которая отличает речь от любого шума. Бесплатно, прямо на сервере."""
    try:
        import onnxruntime as ort
        ort.disable_telemetry_events()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        return ort.InferenceSession(str(Path(__file__).parent / "models" / "silero_vad.onnx"), opts, providers=["CPUExecutionProvider"])
    except Exception as e:      # без неё робот работает как раньше, по громкости
        log.warning("определитель речи не загрузился: %s", type(e).__name__)
        return None


class Speech:
    """Вероятность речи для каждого куска звука."""
    CHUNK, PAST = 512, 64

    def __init__(self):
        self.net, self.last = _net(), 0.0
        self.state, self.past = np.zeros((2, 1, 128), np.float32), np.zeros(self.PAST, np.float32)
        self.rest = np.zeros(0, np.float32)

    def __call__(self, pcm: bytes) -> float:
        if not self.net:
            return 1.0
        x = np.concatenate([self.rest, np.frombuffer(pcm, "<i2").astype(np.float32) / 32768])
        out = []
        while len(x) >= self.CHUNK:
            part, x = x[:self.CHUNK], x[self.CHUNK:]
            p, self.state = self.net.run(None, {"input": np.concatenate([self.past, part])[None], "state": self.state, "sr": np.array(IN_RATE, np.int64)})
            self.past = part[-self.PAST:]
            out.append(float(p[0, 0]))
        self.rest = x
        self.last = max(out) if out else self.last
        return self.last


class Vad:
    """Находит начало и конец фразы. Речь — это когда и громкости хватает, и нейросеть слышит голос.

    Своё определение речи нужно потому, что Gemini в живых проверках
    иногда пропускал первую фразу клиента целиком.
    """
    FLOOR, CEIL = 0.005, 0.03   # у тихого микрофона речь бывает около 0,01
    MAX_PHRASE = 30 * IN_RATE
    FRAME = IN_RATE // 25 * 2   # 40 мс
    LEAD = 7                    # столько кадров до первого звука речи отдаём вместе с ней
    # сколько кадров речи нужно, чтобы поверить: в тишине; пока робот думает над ответом; пока он говорит
    IDLE, PENDING, OVER = 3, 5, 8
    ASIDE = 4                   # короче этого — не слово, а обрывок звука
    LONG_FAINT = 30             # тихая речь тянется дольше 1,2 с: отдаём её на проверку, не дожидаясь конца
    BACKGROUND = 0.2            # во сколько раз тише голоса клиента звучит чужой разговор, который не считаем продолжением фразы

    def __init__(self, pause_ms: int):
        self.pause = pause_ms * IN_RATE // 1000
        self.speech = Speech()
        self.before = deque(maxlen=50)    # звук до начала речи, чтобы не съесть первый слог, и громкость каждого кадра
        self.recent = deque(maxlen=12)    # громкость последних кадров: ноль — это не речь
        self.voiced = []                  # громкость речи в идущей фразе
        self.loud = 0.0                   # обычная громкость этой фразы, а после неё — прошлой
        self.near = 0                     # сколько кадров в незаконченном отрезке сказаны громко, как говорит клиент
        self.faint = False                # последний отрезок речи был тише, чем говорит клиент
        self.noise = deque(maxlen=100)
        self.rest = b""
        self.speaking = False
        self.quiet = self.length = 0
        self.burst = self.hush = 0        # короткий отрезок речи, который ещё не признан фразой
        self.since = 0                    # сколько кадров назад он начался

    def threshold(self) -> float:
        if not self.noise:
            return self.FLOOR
        return max(self.FLOOR, min(3 * sorted(self.noise)[len(self.noise) // 2], self.CEIL))

    def feed(self, pcm: bytes, need=IDLE, gate=0.0):
        """Возвращает (началась, звук для отправки, закончилась, реплика в сторону).

        Реплика в сторону — короткое «угу» поверх робота: для перебивания мало, но и терять его нельзя.
        gate — с какой громкости верим, что говорит клиент, а не кто-то рядом. Тихая речь фразу не начинает, но отдаётся
        как реплика в сторону с пометкой faint.
        """
        started, sound, ended, aside = False, b"", False, b""
        self.rest += pcm
        while len(self.rest) >= self.FRAME:
            frame, self.rest = self.rest[:self.FRAME], self.rest[self.FRAME:]
            a, b, c, d = self._frame(frame, need, gate)
            started, sound, ended, aside = started or a, sound + b, ended or c, aside or d
        return started, sound, ended, aside

    def _take(self, gate=0.0):
        back = self.since
        if gate:      # до клиента мог говорить кто-то рядом: его слова к фразе не цепляем
            levels = [x[1] for x in self.before][-back:]
            back -= next((i for i, x in enumerate(levels) if x >= gate), 0)
        sound = b"".join(x[0] for x in list(self.before)[-(back + self.LEAD):])
        self.before.clear()
        self._forget()
        return sound

    def _forget(self):
        self.recent.clear()
        self.burst = self.hush = self.since = self.near = 0

    def _frame(self, pcm, need, gate):
        level, limit, p = rms(pcm), self.threshold(), self.speech(pcm)
        if self.speaking:
            n = len(pcm) // 2
            self.length += n
            if p > 0.35 and level > max(limit * 0.6, self.BACKGROUND * self.loud):
                self.quiet = 0
                self.voiced.append(level)
                self.loud = float(np.median(self.voiced))
            else:
                self.quiet += n
            if self.quiet >= self.pause or self.length > self.MAX_PHRASE:
                if self.length > self.MAX_PHRASE:
                    self.noise.extend([level] * 50)   # это не фраза, а постоянный шум
                self.speaking = False
                return False, pcm, True, b""
            return False, pcm, False, b""
        voice = p > 0.5 and level > (max(limit, 0.012) if need >= self.OVER else limit)
        self.before.append((pcm, level if voice else 0.0))
        self.recent.append(level if voice else 0.0)
        if p < 0.5 or not self.speech.net:
            self.noise.append(level)   # ровный шум поднимает порог сам, речь в паузах между фразами нет
        if voice:
            self.burst, self.hush, self.near = self.burst + 1, 0, self.near + (level >= gate)
        elif self.burst:
            self.hush += 1
        self.since += bool(self.burst)
        heard = [x for x in (list(self.recent)[-8:] if need < self.OVER else self.recent) if x]
        loud = float(np.median(heard)) if heard else 0.0
        if len(heard) >= need and loud >= gate:
            self.speaking, self.quiet, self.length, self.faint = True, 0, 0, False
            self.voiced, self.loud = heard, loud
            return True, self._take(gate), False, b""
        if self.burst and (self.hush >= 6 or self.burst >= self.LONG_FAINT):      # 240 мс тишины: отрезок закончился, а фразой не стал
            if self.burst >= self.ASIDE:
                levels = [x[1] for x in self.before if x[1]]
                self.faint = bool(gate) and float(np.median(levels)) < gate
                return False, b"", False, self._take()
            self._forget()
        return False, b"", False, b""
