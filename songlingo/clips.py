"""Моменты песен: строки в несколько секунд, записанные, пока песня играет, чтобы тренироваться на слух.

Пишется звук колонок, а не микрофон, и только с согласия человека. Записи лежат на его компьютере и никуда не уходят.
"""
from __future__ import annotations

import hashlib
import shutil
import sys
import threading
import time
import wave
import winsound
from pathlib import Path

from .store import HOME

RATE = 24000
PAD = 0.3             # чуть раньше и чуть позже строки: таймкоды не точнее этого
QUIET = 0.003         # тише — плеер молчит или звук выключен
LIMIT_MB = 300
SLOW = 0.72           # во сколько раз медленнее звучит кнопка «медленно»


def _name(value: str) -> str:
    return hashlib.sha1(value.casefold().encode()).hexdigest()[:16]


def stretch(sound, speed: float):
    """Замедлить, не понижая голос: склеиваем короткие куски там, где волна совпадает лучше всего."""
    import numpy as np
    frame, seek = RATE // 20, RATE // 80
    hop = frame // 2
    window = np.hanning(frame).astype(np.float32)
    sound = np.concatenate([sound, np.zeros(frame + seek * 2, np.float32)])
    count = max(1, int((sound.size - frame * 2 - seek * 2) / (hop * speed)))
    out = np.zeros(count * hop + frame, np.float32)
    at = 0
    for i in range(count):
        out[i * hop:i * hop + frame] += sound[at:at + frame] * window
        follow = sound[at + hop:at + hop + frame]
        near = max(0, int((i + 1) * hop * speed) - seek)
        area = sound[near:near + frame + seek * 2]
        if follow.size < frame or area.size < frame:
            break
        at = near + int(np.argmax(np.correlate(area, follow, "valid")))
    return out


def tidy(raw: bytes, rate: int, channels: int):
    """Запись с колонок → один канал, одинаковая громкость, мягкие края. None, если там тишина."""
    import numpy as np
    sound = np.frombuffer(raw, np.int16).reshape(-1, channels).mean(axis=1).astype(np.float32) / 32768
    if sound.size < rate // 2 or float(np.sqrt(np.mean(sound * sound))) < QUIET:
        return None
    if rate % RATE == 0:
        step = rate // RATE
        sound = sound[:sound.size // step * step].reshape(-1, step).mean(axis=1)
    else:
        sound = np.interp(np.arange(0, sound.size, rate / RATE), np.arange(sound.size), sound).astype(np.float32)
    sound = sound * (0.85 / max(float(np.abs(sound).max()), 1e-6))
    edge = np.linspace(0, 1, RATE // 25, dtype=np.float32)
    sound[:edge.size] *= edge
    sound[-edge.size:] *= edge[::-1]
    return sound


def _write(path: Path, sound) -> None:
    import numpy as np
    part = path.with_suffix(".part")
    with wave.open(str(part), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((np.clip(sound, -1, 1) * 32767).astype(np.int16).tobytes())
    part.replace(path)


class Clips:
    """Папка с записями: по папке на песню, по файлу на строку."""

    def __init__(self, folder: Path | None = None):
        self.folder = folder or HOME / "clips"

    def path(self, key: str, line: str) -> Path:
        return self.folder / _name(key) / f"{_name(line)}.wav"

    def has(self, key: str, line: str) -> bool:
        return self.path(key, line).exists()

    def save(self, key: str, line: str, raw: bytes, rate: int, channels: int) -> bool:
        sound = tidy(raw, rate, channels)
        if sound is None:
            return False
        path = self.path(key, line)
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, sound)
        return True

    def files(self) -> list[Path]:
        return list(self.folder.glob("*/*.wav"))

    def megabytes(self) -> float:
        return sum(f.stat().st_size for f in self.files()) / 1_048_576

    def prune(self) -> None:
        """Когда записей слишком много, забываем самые старые песни."""
        songs = sorted((d for d in self.folder.glob("*") if d.is_dir()), key=lambda d: d.stat().st_mtime)
        while len(songs) > 1 and self.megabytes() > LIMIT_MB:
            shutil.rmtree(songs.pop(0), ignore_errors=True)

    def clear(self) -> None:
        self.stop()
        shutil.rmtree(self.folder, ignore_errors=True)

    # --- звук ---
    def play(self, key: str, line: str, slow: bool = False) -> float:
        """Проиграть запись, не дожидаясь конца. Возвращает её длину в секундах."""
        path = self.path(key, line)
        self.stop()
        if slow:
            import numpy as np
            with wave.open(str(path)) as file:
                sound = np.frombuffer(file.readframes(file.getnframes()), np.int16).astype(np.float32) / 32768
            path = self.folder / "slow.wav"
            _write(path, stretch(sound, SLOW))
        with wave.open(str(path)) as file:
            length = file.getnframes() / file.getframerate()
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        return length

    @staticmethod
    def stop() -> None:
        winsound.PlaySound(None, 0)


class Catcher(threading.Thread):
    """Записывает нужные строки, пока песня играет.

    state() → None, если записывать нечего, иначе (ключ песни, [(строка, начало, конец)], секунда песни, since).
    since — с какой секунды песня точно звучит без перемотки; None — неизвестно, следим сами.
    hold — идёт тренировка: звук держим открытым и в паузах, чтобы не упустить начало строки.
    on_saved(ключ песни) вызывается из этого потока.
    """

    def __init__(self, clips: Clips, state, on_saved):
        super().__init__(daemon=True, name="clips")
        self.clips, self.state, self.on_saved = clips, state, on_saved
        self.hold = False
        self._stopping = threading.Event()

    def stop(self) -> None:
        self._stopping.set()

    def run(self) -> None:
        from .ear import Recorder
        recorder, idle, retry = None, 0.0, 0.0
        key, was, stamp = "", 0.0, 0.0
        tried: set[tuple[str, float]] = set()  # что не вышло записать в этот раз: тишина
        try:
            while not self._stopping.wait(0.2):
                state, now = self.state(), time.monotonic()
                if state is None:
                    tried.clear()
                    key = ""
                    if recorder:
                        recorder.fresh = now  # на паузе звука и не должно быть
                    if recorder and not self.hold and (idle := idle or now) and now - idle > 15:
                        recorder.close()
                        recorder = None
                    if recorder or not self.hold:
                        continue
                else:
                    idle = 0.0
                if recorder and now - recorder.fresh > 4:  # сменились наушники или колонки
                    recorder.close()
                    recorder, retry = None, now + 3
                if recorder is None:
                    if now < retry:
                        continue
                    try:
                        recorder = Recorder()
                    except (OSError, ImportError) as error:
                        print(f"[songlingo] моменты песен: {error}", file=sys.stderr)
                        retry = now + 30
                        continue
                    key = ""
                if state is None:
                    continue
                song, plan, at, since = state
                if since is None and (song != key or abs(at - was - (now - stamp)) > 0.7):  # новая песня или перемотка
                    recorder.clear()
                    tried.clear()
                key, was, stamp = song if since is None else "", at, now  # после куска в буфере остались чужие места
                self._cut(recorder, song, plan, at, tried, since)
        except Exception as error:  # из-за записи программа падать не должна
            print(f"[songlingo] моменты песен: {type(error).__name__}: {error}", file=sys.stderr)
        finally:
            if recorder:
                recorder.close()

    def _cut(self, recorder, song: str, plan: list, at: float, tried: set, since: float | None = None) -> None:
        tail = PAD if since is None else PAD / 2  # в тренировке плеер вот-вот замолчит, ждать некогда
        since = max(at - recorder.seconds, since if since is not None else -1e9)
        for line, begin, end in plan:
            if begin - PAD / 2 < since or at < end + tail or (line, begin) in tried or self.clips.has(song, line):
                continue
            raw = recorder.last(at - max(begin - PAD, since))
            size = int((end - begin + 2 * PAD) * recorder.rate) * recorder.channels * 2
            if self.clips.save(song, line, raw[:size], recorder.rate, recorder.channels):
                self.on_saved(song)
            else:
                tried.add((line, begin))
