"""Слух программы: что звучит в колонках (не микрофон), какая это песня и какие в ней слова.

Песню узнаём по отпечатку: сам звук никуда не отправляется. Слова разбирает модель Whisper
прямо на компьютере; её файл скачивается один раз и только с согласия человека.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import sys
import threading
import time
import uuid
import wave

import requests

from . import online
from .store import HOME

SHAZAM = "https://amp.shazam.com/discovery/v5/en/US/iphone/-/tag/"
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en-q5_1.bin"
MODEL_HASH = "4baf70dd0d7c4247ba2b81fafd9c01005ac77c2f9ef064e00dcf195d0e2fdd2f"
MODEL_MB = 57
MODEL = HOME / "models" / "ggml-base.en-q5_1.bin"

PRINTS = (4, 4, 8)   # длина отпечатка по попыткам: короткие узнаются чаще, чем длинные
KEEP_SECONDS = 20
SHORT, LONG = 7.0, 13.0  # сколько слушать перед разбором слов: обычно и самое большее


class Recorder:
    """Последние секунды того, что играет в колонках или наушниках."""

    def __init__(self):
        import pyaudiowpatch as audio
        self._audio = audio.PyAudio()
        try:
            device = self._audio.get_default_wasapi_loopback()
            self.rate, self.channels = int(device["defaultSampleRate"]), int(device["maxInputChannels"])
            self._second = self.rate * self.channels * 2
            self._data = bytearray()
            self._lock = threading.Lock()
            self.fresh = time.monotonic()  # когда звук приходил в последний раз

            def more(data, *_):
                with self._lock:
                    self._data += data
                    del self._data[:max(0, len(self._data) - KEEP_SECONDS * self._second)]
                self.fresh = time.monotonic()
                return None, audio.paContinue
            self._stream = self._audio.open(
                format=audio.paInt16, channels=self.channels, rate=self.rate, input=True,
                input_device_index=device["index"], frames_per_buffer=self.rate // 10, stream_callback=more)
        except (OSError, LookupError) as error:
            self._audio.terminate()
            raise OSError(f"звук колонок недоступен: {error}") from error

    @property
    def seconds(self) -> float:
        return len(self._data) / self._second

    def last(self, seconds: float) -> bytes:
        size = int(seconds * self.rate) * self.channels * 2
        with self._lock:
            return bytes(self._data[-size:])

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def close(self) -> None:
        self._stream.close()
        self._audio.terminate()


def identify(raw: bytes, rate: int, channels: int) -> dict | None:
    """{'artist', 'title', 'offset'}: песня и её секунда, с которой начинается запись."""
    import shazamio_core
    file = io.BytesIO()
    with wave.open(file, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(raw)

    async def sign():
        return await shazamio_core.Recognizer(segment_duration_seconds=12).recognize_bytes(file.getvalue())
    try:
        found = asyncio.run(sign())
    except shazamio_core.SignatureError:
        return None  # тишина или слишком короткий кусок
    r = online.http.post(f"{SHAZAM}{str(uuid.uuid4()).upper()}/{str(uuid.uuid4()).upper()}", timeout=12, json={
        "timezone": "Europe/London", "timestamp": found.timestamp, "context": {}, "geolocation": {},
        "signature": {"uri": found.signature.uri, "samplems": found.signature.samples}})
    r.raise_for_status()
    data = r.json()
    if not data.get("track") or not data.get("matches"):
        return None
    return {"artist": data["track"]["subtitle"], "title": data["track"]["title"],
            "offset": float(data["matches"][0]["offset"])}


# ---------- слова на слух ----------

def has_model() -> bool:
    return MODEL.exists()


def fetch_model(progress) -> None:
    """Скачать модель. progress(доля от 0 до 1). Файл появляется на месте только целым и проверенным."""
    if has_model():
        return
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    part, digest, done = MODEL.with_suffix(".part"), hashlib.sha256(), 0
    try:
        with online.http.get(MODEL_URL, stream=True, timeout=30) as r, open(part, "wb") as out:
            r.raise_for_status()
            size = int(r.headers.get("Content-Length") or MODEL_MB * 1_048_576)
            for block in r.iter_content(262_144):
                out.write(block)
                digest.update(block)
                done += len(block)
                progress(min(1.0, done / size))
        if digest.hexdigest() != MODEL_HASH:
            raise ValueError("модель скачалась с ошибкой")
        part.replace(MODEL)
    finally:
        part.unlink(missing_ok=True)


class _Whisper:
    lock = threading.Lock()
    context = params = None

    @classmethod
    def load(cls) -> None:
        import _pywhispercpp as whisper
        context = whisper.whisper_init_from_file_with_params(str(MODEL), whisper.whisper_context_default_params())
        if context is None:
            raise OSError("модель распознавания не открылась")
        params = whisper.whisper_full_default_params(whisper.whisper_sampling_strategy.WHISPER_SAMPLING_GREEDY)
        params.n_threads = max(1, min(4, (os.cpu_count() or 2) // 2))
        params.no_context = True
        params.language = "en"
        params.print_progress = params.print_realtime = params.print_timestamps = params.print_special = False
        cls.context, cls.params = context, params


def transcribe(raw: bytes, rate: int, channels: int) -> list[tuple[float, float, str]]:
    """[(начало, конец, текст)] в секундах от начала куска."""
    import _pywhispercpp as whisper
    import numpy as np
    sound = np.frombuffer(raw, np.int16).reshape(-1, channels).mean(axis=1).astype(np.float32) / 32768
    if not sound.size or float(np.sqrt(np.mean(sound * sound))) < 0.002:
        return []
    if rate % 16000 == 0:
        step = rate // 16000
        sound = sound[:sound.size // step * step].reshape(-1, step).mean(axis=1)
    else:
        sound = np.interp(np.arange(0, sound.size, rate / 16000), np.arange(sound.size), sound)
    sound = np.ascontiguousarray(sound, np.float32)
    with _Whisper.lock:
        if _Whisper.context is None:
            _Whisper.load()
        c = _Whisper.context
        if whisper.whisper_full(c, _Whisper.params, sound, sound.size):
            return []
        out = []
        for i in range(whisper.whisper_full_n_segments(c)):
            said = whisper.whisper_full_get_segment_text(c, i)
            out.append((whisper.whisper_full_get_segment_t0(c, i) / 100, whisper.whisper_full_get_segment_t1(c, i) / 100,
                        said.decode("utf-8", "replace") if isinstance(said, bytes) else said))
        return out


# ---------- поток ----------

class Ear(threading.Thread):
    """Слушает, пока нужен. position() → (секунда ролика, играет ли).

    on_match(песня или None, секунда ролика, где началась запись, был ли ответ), on_words([(начало, текст)]), on_error(ошибка).
    """

    def __init__(self, position, on_match, on_words, on_error):
        super().__init__(daemon=True, name="ear")
        self.position, self.on_match, self.on_words, self.on_error = position, on_match, on_words, on_error
        self.identify_at: float | None = None  # когда узнавать песню (time.monotonic)
        self._tries = 0
        self.busy = False                      # узнаём прямо сейчас
        self.words = False                     # разбирать ли слова
        self._done = 0.0                       # до этой секунды ролика слова уже разобраны
        self._stopping = threading.Event()

    def stop(self) -> None:
        self._stopping.set()

    def run(self) -> None:
        recorder = None
        try:
            recorder = Recorder()
            self._listen(recorder)
        except (OSError, ImportError) as error:
            if not self._stopping.is_set():
                print(f"[songlingo] слух: {error}", file=sys.stderr)
                self.on_error(error)
        finally:
            if recorder:
                recorder.close()

    def _listen(self, recorder: Recorder) -> None:
        was, stamp = self.position()[0], time.monotonic()
        self._done = was
        while not self._stopping.wait(0.4):
            at, playing = self.position()
            now = time.monotonic()
            if not playing or abs(at - was - (now - stamp)) > 2.5:  # пауза или перемотка: старый звук не годится
                recorder.clear()
                self._done = at
            was, stamp = at, now
            if not playing:
                recorder.fresh = now
                continue
            if now - recorder.fresh > 4:
                raise OSError("звука нет: устройство сменилось или отключено")
            if self.identify_at and now >= self.identify_at and recorder.seconds >= PRINTS[0] + 1:
                self.busy, self.identify_at = True, None
                self._identify(recorder)
                self.busy = False
            elif self.words:
                self._hear(recorder)

    def _identify(self, recorder: Recorder) -> None:
        seconds = min(PRINTS[self._tries % len(PRINTS)], recorder.seconds)
        self._tries += 1
        raw, start, answered = recorder.last(seconds), self.position()[0] - seconds, True
        try:
            match = identify(raw, recorder.rate, recorder.channels)
        except (requests.RequestException, ValueError, KeyError) as error:
            print(f"[songlingo] отпечаток: {error}", file=sys.stderr)
            match, answered = None, False
        if not self._stopping.is_set():
            self.on_match(match, start, answered)

    def _hear(self, recorder: Recorder) -> None:
        end = self.position()[0]
        length = min(end - self._done, recorder.seconds, LONG + 1)
        if length < SHORT:
            return
        start = end - length
        parts = transcribe(recorder.last(length), recorder.rate, recorder.channels)
        whole = [p for p in parts if p[1] < length - 0.8]  # последняя фраза могла оборваться на полуслове
        if not whole and parts and length < LONG:
            return
        whole = whole or parts
        self._done = start + whole[-1][1] if whole else end - 1.5
        if whole and not self._stopping.is_set():
            self.on_words([(start + begin, said) for begin, _end, said in whole])
