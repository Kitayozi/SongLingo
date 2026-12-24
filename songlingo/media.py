"""Что сейчас играет: читаем системную панель медиа Windows (SMTC).

Плееры и браузеры сами сообщают Windows трек, обложку и позицию, поэтому
ни логин, ни токен, ни расширение для браузера не нужны.
"""
from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

YANDEX_MARKS = ("yandex.desktop.music", "yandexmusic", "yandex.music", "яндекс музык", "яндекс.музык")
BROWSER_MARKS = ("chrome", "msedge", "microsoftedge", "firefox", "308046b0af4a39cb", "opera", "brave", "vivaldi",
                 "yandex", "browser", "chromium", "zen.")
POLL_SECONDS = 0.7


@dataclass
class Track:
    title: str = ""
    artist: str = ""
    album: str = ""
    duration: float = 0.0
    cover: bytes = b""
    source: str = ""

    @property
    def browser(self) -> bool:
        return is_browser(self.source)

    @property
    def key(self) -> str:
        return f"{self.artist}\n{self.title}".casefold()


@dataclass
class Playback:
    """Позиция на момент stamp; дальше считаем сами, чтобы не дёргать систему."""
    position: float = 0.0
    playing: bool = False
    rate: float = 1.0
    can_seek: bool = False
    stamp: float = 0.0
    shuffle: bool | None = None  # None — плеер не даёт Windows управлять перемешиванием

    def now(self) -> float:
        if not self.playing:
            return self.position
        return self.position + (time.monotonic() - self.stamp) * self.rate


def is_yandex(source: str) -> bool:
    return any(mark in source.casefold() for mark in YANDEX_MARKS)


def is_browser(source: str) -> bool:
    return not is_yandex(source) and any(mark in source.casefold() for mark in BROWSER_MARKS)


def pick_session(sessions, any_player: bool, playing_status, current: str = ""):
    """Тот плеер, который играет. Если молчат все — прежний, чтобы на паузе песня не менялась.

    При равенстве: прежний, Яндекс Музыка, другие плееры, браузер.
    """
    def rank(session) -> tuple:
        source = session.source_app_user_model_id
        info = session.get_playback_info()
        return (bool(info and info.playback_status == playing_status), source == current,
                is_yandex(source), not is_browser(source))

    pool = [s for s in sessions if any_player or is_yandex(s.source_app_user_model_id)]
    return max(pool, key=rank, default=None)


class SystemMedia(threading.Thread):
    """Фоновый поток. on_track(Track | None) и on_playback(Playback)."""

    def __init__(self, on_track, on_playback, any_player: bool = True):
        super().__init__(daemon=True, name="media")
        self.on_track = on_track
        self.on_playback = on_playback
        self.any_player = any_player
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopping = threading.Event()
        self._session = None
        self._source = ""
        self._key: tuple | None = None
        self._own_start = 0.0
        self._own_pos = 0.0
        self._duration = 0.0
        self._stale = 0  # сколько опросов подряд длина осталась от прошлой песни

    # --- команды плееру (вызываются из окна) ---
    def command(self, name: str, seconds: float = 0.0) -> None:
        if self._loop and self._session:
            asyncio.run_coroutine_threadsafe(self._command(name, seconds), self._loop)

    async def _command(self, name: str, seconds: float) -> None:
        s = self._session
        if s is None:
            return
        try:
            if name == "seek":
                await s.try_change_playback_position_async(int(max(0.0, seconds) * 10_000_000))
            elif name == "shuffle":
                await s.try_change_shuffle_active_async(not s.get_playback_info().is_shuffle_active)
            else:
                await {
                    "toggle": s.try_toggle_play_pause_async,
                    "play": s.try_play_async,
                    "pause": s.try_pause_async,
                    "next": s.try_skip_next_async,
                    "prev": s.try_skip_previous_async,
                }[name]()
        except OSError:
            pass  # плеер закрылся между опросом и командой

    def stop(self) -> None:
        """Дождаться конца опроса: брошенный поток WinRT не даёт процессу завершиться."""
        self._stopping.set()
        if self.is_alive():
            self.join(POLL_SECONDS + 2)

    # --- опрос ---
    def run(self) -> None:
        asyncio.run(self._main())
        self._session = self._loop = None

    async def _main(self) -> None:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
        )
        self._loop = asyncio.get_running_loop()
        manager = await Manager.request_async()
        while not self._stopping.is_set():
            try:
                await self._poll(manager, Status.PLAYING)
            except OSError:
                self._session = None  # сессия исчезла, найдём снова
            await asyncio.sleep(POLL_SECONDS)

    async def _poll(self, manager, playing_status) -> None:
        session = pick_session(manager.get_sessions(), self.any_player, playing_status, self._source)
        self._session = session
        if session is None:
            if self._key is not None:
                self._key = None
                self.on_track(None)
            return

        props = await session.try_get_media_properties_async()
        if not props or not props.title:
            return
        self._source = session.source_app_user_model_id
        timeline = session.get_timeline_properties()
        info = session.get_playback_info()
        playing = info.playback_status == playing_status
        duration = timeline.end_time.total_seconds() if timeline else 0.0

        # Обложка иногда приезжает позже названия, поэтому она входит в ключ.
        # У роликов длительность сначала бывает от рекламы, поэтому и она в ключе.
        key = (props.artist, props.title, props.thumbnail is not None, round(duration / 3))
        if key != self._key:
            old = bool(self._key and key[:2] != self._key[:2] and duration and abs(duration - self._duration) < 0.01)
            if old and self._stale < 4:
                self._stale += 1  # название уже новое, а длина и секунда ещё от прошлой песни: подождём
                return
            self._stale, self._duration = 0, duration
            if self._key is None or key[:2] != self._key[:2]:
                self._own_pos, self._own_start = 0.0, time.monotonic()
            self._key = key
            self.on_track(Track(
                title=props.title, artist=props.artist, album=props.album_title or "",
                duration=0.0 if old else duration,  # на паузе плеер так и держит чужую длину: лучше никакой, чем неверная
                cover=await self._cover(props.thumbnail),
                source=session.source_app_user_model_id,
            ))

        self.on_playback(Playback(
            position=self._position(timeline, duration, playing, info.playback_rate or 1.0),
            playing=playing,
            rate=info.playback_rate or 1.0,
            can_seek=bool(info.controls and info.controls.is_playback_position_enabled),
            stamp=time.monotonic(),
            shuffle=bool(info.is_shuffle_active) if info.controls and info.controls.is_shuffle_enabled else None,
        ))

    def _position(self, timeline, duration: float, playing: bool, rate: float = 1.0) -> float:
        now = time.monotonic()
        if duration > 0:
            pos = timeline.position.total_seconds()
            if playing:
                age = datetime.now(timezone.utc) - timeline.last_updated_time
                if timedelta(0) < age < timedelta(hours=1):
                    pos += age.total_seconds() * rate
            return min(pos, duration)
        # Плеер не сообщает позицию — считаем время сами.
        if playing:
            self._own_pos += now - self._own_start
        self._own_start = now
        return self._own_pos

    @staticmethod
    async def _cover(ref) -> bytes:
        if ref is None:
            return b""
        from winrt.windows.storage.streams import DataReader
        try:
            stream = await ref.open_read_async()
            size = stream.size
            if not 0 < size < 8_000_000:
                return b""
            reader = DataReader(stream)
            await reader.load_async(size)
            data = bytearray(size)
            reader.read_bytes(data)
            return bytes(data)
        except OSError:
            return b""


class DemoMedia:
    """Вымышленная песня для `--demo`: посмотреть приложение без музыки."""

    DURATION = 48.0

    def __init__(self, on_track, on_playback, any_player: bool = True):
        self.on_playback = on_playback
        self.any_player = any_player
        self.state = Playback(position=9.0, playing=True, can_seek=True, stamp=time.monotonic(), shuffle=False)
        self.on_track_cb = on_track

    def start(self) -> None:
        self.on_track_cb(Track("Paper Lanterns", "SongLingo Demo", "Demo", self.DURATION, b"", "demo"))
        self.on_playback(self.state)

    def stop(self) -> None:
        pass

    def command(self, name: str, seconds: float = 0.0) -> None:
        pos = self.state.now() % self.DURATION
        playing, shuffle = self.state.playing, self.state.shuffle
        if name == "shuffle":
            shuffle = not shuffle
        elif name == "toggle":
            playing = not playing
        elif name in ("play", "pause"):
            playing = name == "play"
        elif name == "seek":
            pos = seconds
        else:
            pos = 0.0
        self.state = Playback(pos, playing, 1.0, True, time.monotonic(), shuffle)
        self.on_playback(self.state)
