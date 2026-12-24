"""Состояние приложения: связывает плеер, тексты, словарь и окна."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path

import requests
from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal, Slot

from . import online, text
from .media import DemoMedia, Playback, SystemMedia, Track
from .store import Store

FROZEN = bool(getattr(sys, "frozen", False))  # собранный exe, а не исходники
ROOT = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent.parent
YANDEX_EXE = Path.home() / "AppData/Local/Programs/YandexMusic/Яндекс Музыка.exe"

DEMO_LYRICS = [
    (0.0, "Paper lanterns drifting over the harbor", "Бумажные фонарики плывут над гаванью"),
    (4.0, "I whisper your name to the restless tide", "Я шепчу твоё имя беспокойному приливу"),
    (8.0, "Every promise we folded in silver", "Каждое обещание, что мы сложили из серебра"),
    (12.0, "Glows a little brighter tonight", "Сегодня светится чуть ярче"),
    (16.0, "", ""),
    (18.0, "So let the current carry us further", "Так пусть течение несёт нас дальше"),
    (22.0, "Beyond the shallow edge of the town", "За мелководный край города"),
    (26.0, "We were never afraid of the thunder", "Мы никогда не боялись грома"),
    (30.0, "Only of settling down", "Только осесть на одном месте"),
    (34.0, "", ""),
    (36.0, "Paper lanterns drifting over the harbor", "Бумажные фонарики плывут над гаванью"),
    (40.0, "Stubborn as embers refusing to fade", "Упрямые, как угли, что не хотят гаснуть"),
]


class _Main(QObject):
    """Исполняет функции в главном потоке, откуда бы их ни прислали."""
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(self._run)

    @Slot(object)
    def _run(self, fn) -> None:
        fn()


class _Job(QRunnable):
    def __init__(self, main: _Main, fn, done, failed):
        super().__init__()
        self.main, self.fn, self.done, self.failed = main, fn, done, failed

    def run(self) -> None:
        try:
            result = self.fn()
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, OSError) as error:
            print(f"[songlingo] {type(error).__name__}: {error}", file=sys.stderr)
            if self.failed:
                self.main.call.emit(lambda e=error: self.failed(e))
        else:
            if self.done:
                self.main.call.emit(lambda: self.done(result))


@dataclass
class Song:
    """Песня с текстом. state: loading | ready | missing | error."""
    key: str
    artist: str
    title: str
    duration: float = 0.0
    state: str = "loading"
    lines: list[str] = field(default_factory=list)
    ru: list[str] = field(default_factory=list)
    times: list[float] | None = None
    english: bool = True
    offset: float = 0.0
    browser: bool = False
    draft: bool = False      # строки пока от запасного переводчика
    waiting: bool = False    # ждём, когда переводчик снова ответит
    title_ru: str | None = None                             # None — ещё не переводили
    words: dict[str, int] = field(default_factory=dict)     # все слова: номер строки
    words_ru: dict[str, str] = field(default_factory=dict)  # перевод слова именно в этой строке

    @property
    def name(self) -> str:
        return f"{self.artist} — {self.title}"

    def fill(self, row: dict) -> None:
        data = row["lyrics"]
        self.artist, self.title = row["artist"], row["title"]
        self.lines, self.times = data["lines"], data["times"]
        self.ru = data.get("ru") or [""] * len(self.lines)
        self.title_ru, self.words_ru = data.get("title_ru"), data.get("words_ru") or {}
        self.words = text.song_words(self.lines)
        self.english, self.offset = data["english"], row["offset"]
        self.state = "ready" if self.lines else "missing"

    def useful_words(self) -> list[str]:
        return [w for w in self.words if text.is_useful(w)]


class Core(QObject):
    songChanged = Signal()        # новый трек, загрузился текст или перевод
    lineChanged = Signal(int)     # сменилась звучащая строка
    playbackChanged = Signal()    # пауза/игра
    tick = Signal(float)          # позиция, дважды в секунду
    wordsChanged = Signal()       # изменился словарь
    notify = Signal(str, str)     # подсказка у часов: заголовок, текст
    styleChanged = Signal()       # тема, размер, цвет обложки
    widgetChanged = Signal()      # показать/скрыть/перезакрепить виджет

    def __init__(self, demo: bool = False):
        super().__init__()
        self.store = Store()
        self.track: Track | None = None
        self.song: Song | None = None
        self.playback = Playback()
        self.line = -1
        self._paused_for_word = False
        self._main = _Main()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(4)

        self._clock = QTimer(self, interval=120)
        self._clock.timeout.connect(self._on_clock)
        self._last_tick = 0.0

        self.demo = demo
        media = DemoMedia if demo else SystemMedia
        self.media = media(
            lambda track: self._main.call.emit(lambda: self._on_track(track)),
            lambda pb: self._main.call.emit(lambda: self._on_playback(pb)),
            self.store.get("any_player"),
        )

    def start(self) -> None:
        self.media.start()

    def background(self, fn, done=None, failed=None) -> None:
        self._pool.start(_Job(self._main, fn, done, failed))

    def shutdown(self) -> None:
        self._clock.stop()
        self.media.stop()
        self._pool.clear()
        self._pool.waitForDone(1500)
        self.store.close()

    # --- плеер ---
    def _on_track(self, track: Track | None) -> None:
        same = track and self.track and track.key == self.track.key
        self.track = track
        if same and self.song.state != "missing":
            self.styleChanged.emit()  # приехала обложка или длительность
            return
        self.line = -1
        self.song = None
        if track:
            self.song = Song(track.key, track.artist, track.title, track.duration, browser=track.browser)
            self.load_song(self.song, count_play=True)
        self.styleChanged.emit()
        self.songChanged.emit()

    def _on_playback(self, playback: Playback) -> None:
        changed = playback.playing != self.playback.playing or playback.can_seek != self.playback.can_seek
        self.playback = playback
        if playback.playing and not self._clock.isActive():
            self._clock.start()
        elif not playback.playing and self._clock.isActive():
            self._clock.stop()
        if changed:
            self.playbackChanged.emit()
        self._on_clock()

    def _on_clock(self) -> None:
        position = self.playback.now()
        song = self.song
        if song and song.times:
            line = text.line_at(song.times, position + song.offset + 0.15)
            if line != self.line:
                self.line = line
                self.lineChanged.emit(line)
        now = time.monotonic()
        if now - self._last_tick > 0.5:
            self._last_tick = now
            self.tick.emit(position)

    def command(self, name: str, seconds: float = 0.0) -> None:
        self.media.command(name, seconds)

    def replay_line(self, song: Song, index: int) -> None:
        if song is self.song and song.times:
            self.command("seek", song.times[index] - song.offset)
            self.command("play")

    def shift(self, seconds: float) -> None:
        """Подвинуть текст, если он спешит или отстаёт. Запоминается для песни."""
        if self.song and self.song.times:
            self.song.offset = round(self.song.offset + seconds, 2)
            self.store.set_offset(self.song.key, self.song.offset)
            self._on_clock()

    def word_opened(self) -> None:
        if self.store.get("pause_on_word") and self.playback.playing:
            self._paused_for_word = True
            self.command("pause")

    def word_closed(self) -> None:
        if self._paused_for_word:
            self._paused_for_word = False
            self.command("play")

    @property
    def player_name(self) -> str:
        return "Яндекс Музыку" if YANDEX_EXE.exists() else "YouTube Music"

    def open_player(self) -> None:
        if YANDEX_EXE.exists():
            subprocess.Popen([str(YANDEX_EXE)], cwd=YANDEX_EXE.parent)
        else:
            webbrowser.open("https://music.youtube.com")

    def sync_line(self, song: Song, index: int) -> None:
        """«Сейчас звучит эта строка»: подвинуть весь текст под неё."""
        if song is self.song and song.times:
            self.shift(song.times[index] - self.playback.now() - song.offset)

    # --- тексты ---
    def load_song(self, song: Song, count_play: bool = False) -> None:
        song.state = "loading"
        row = self.store.song(song.key)
        if row and row["lyrics"]["lines"]:
            song.fill(row)
            if count_play:
                self.store.touch_song(song.key)
            self._translate(song)
            return
        if self.demo:
            self._loaded(song, {"times": [t for t, _, _ in DEMO_LYRICS], "english": True,
                                "lines": [s for _, s, _ in DEMO_LYRICS], "ru": [r for _, _, r in DEMO_LYRICS]})
            return
        self.background(
            lambda: online.fetch_lyrics(song.artist, song.title, song.duration, song.browser),
            lambda lyrics: self._loaded(song, lyrics),
            lambda _e: self._failed(song))

    def _failed(self, song: Song) -> None:
        song.state = "error"
        self.songChanged.emit()

    def _loaded(self, song: Song, lyrics: dict | None) -> None:
        if lyrics is None:
            song.state = "missing"
            if not song.browser:  # ролики без текста не копим: чаще всего это не песни
                self.store.save_song(song.key, song.artist, song.title, song.duration,
                                     {"lines": [], "times": None, "english": False})
        else:
            song.fill(self.store.save_song(song.key, lyrics.get("artist") or song.artist,
                                           lyrics.get("title") or song.title, song.duration, lyrics))
            self.store.touch_song(song.key)
            self._translate(song)
        self.songChanged.emit()
        self._on_clock()

    def find_song(self, song: Song, query: str, done) -> None:
        """Поиск по запросу человека, когда сама программа песню не узнала. done(нашлось)."""
        def found(lyrics: dict | None) -> None:
            if lyrics:
                if song.duration > online.MIX_SECONDS:  # сборник: храним песню саму по себе, а не под именем ролика
                    lyrics["times"] = None              # и неизвестно, когда она началась
                    song.key = Track(lyrics["title"], lyrics["artist"]).key
                self._loaded(song, lyrics)
            done(bool(lyrics))
        self.background(lambda: online.fetch_lyrics("", query, 0, browser=True), found, lambda _e: done(False))

    def _translate(self, song: Song) -> None:
        """Строки, название и каждое слово — тремя независимыми запросами; готовое не повторяем."""
        if not song.english:
            return

        def keep(name: str, value) -> None:
            setattr(song, name, value)
            self.store.save_song(song.key, song.artist, song.title, song.duration, {
                "times": song.times, "lines": song.lines, "english": song.english, "ru": song.ru,
                "title_ru": song.title_ru, "words_ru": song.words_ru})
            self.songChanged.emit()

        def lines_ready(ru: list[str]) -> None:
            song.draft = False
            keep("ru", ru)

        def draft_ready(ru: list[str]) -> None:
            if song.draft:  # Google ещё не ответил; черновик показываем, но не сохраняем
                song.ru = ru
                self.songChanged.emit()

        def lines_failed(error) -> None:
            if not any(song.ru):
                song.draft = True
                self.background(lambda: online.backup_lines(song.lines), draft_ready)
            self._retry_later(song)

        def failed(_error) -> None:
            self._retry_later(song)

        if song.draft or not any(song.ru):
            self.background(lambda: online.translate_lines(song.lines), lines_ready, lines_failed)
        if song.title_ru is None:
            self.background(lambda: online.translate_title(song.title), lambda ru: keep("title_ru", ru), failed)
        if not song.words_ru:
            self.background(lambda: online.translate_words(song.lines, song.words),
                            lambda ru: keep("words_ru", ru), failed)

    def _retry_later(self, song: Song) -> None:
        """Перевод не пришёл: сказать об этом и повторить самим, один раз на все отказы песни."""
        if song.waiting:
            return
        song.waiting = True

        def again() -> None:
            song.waiting = False
            if song is self.song:
                self._translate(song)
                self.songChanged.emit()
        QTimer.singleShot(round(max(online.translator_pause(), 20) * 1000) + 1000, again)
        self.songChanged.emit()

    # --- слова ---
    def lookup(self, word: str, song: Song | None, index: int, done, failed=None) -> None:
        """Карточка слова или словосочетания; in_line — перевод по смыслу строки."""
        line = song.lines[index] if song and 0 <= index < len(song.lines) else ""
        ready = song.words_ru.get(word, "") if line and song.words.get(word) == index else ""

        def work() -> dict:
            card = dict(online.lookup(self.store, word))
            card["in_line"] = ready
            if line and not ready and " " not in word:
                try:
                    card["in_line"] = online.in_line(self.store, word, line)
                except online.TranslatorBusy:
                    pass  # обойдёмся переводом без строки
            card["in_line_base"] = self._base_form(card["in_line"], card["variants"])
            return card
        self.background(work, done, failed)

    def _base_form(self, in_line: str, variants: list) -> str:
        """«шепчу» → «шептать». Сначала спрашиваем словарь, а без сети ищем похожее среди вариантов."""
        if not in_line or " " in in_line:
            return in_line
        try:
            base = online.russian_base(self.store, in_line)
        except (requests.RequestException, ValueError):
            base = in_line
        return base if base != in_line else text.dictionary_form(in_line, variants)

    def speak(self, phrase: str, audio: str = "") -> None:
        self.background(lambda: online.speak(phrase, audio))

    def add_word(self, card: dict, song: Song | None, index: int) -> bool:
        line = song.lines[index] if song and 0 <= index < len(song.lines) else ""
        line_ru = song.ru[index] if line else ""
        translation = card["translation"]
        if card.get("in_line_base"):
            translation = card["in_line_base"]  # смысл из песни, форма из словаря
        elif card["base"] != card["word"] and card["variants"]:
            translation = card["variants"][0][1][0]  # перевод начальной формы: lantern, а не lanterns
        added = self.store.add_word(card["base"], card["word"], translation, card,
                                    line, line_ru, song.name if song else "")
        if added:
            self.wordsChanged.emit()
        return added

    def add_phrase(self, song: Song, index: int) -> bool:
        added = self.store.add_phrase(song.lines[index], song.ru[index], song.name)
        if added:
            self.wordsChanged.emit()
        return added

    def add_fragment(self, phrase: str, ru: str, song: Song | None) -> bool:
        """Словосочетание, выделенное мышкой в строке."""
        added = self.store.add_phrase(phrase, ru, song.name if song else "")
        if added:
            self.wordsChanged.emit()
        return added

    def toggle_widget(self) -> None:
        self.store.set("widget", not self.store.get("widget"))
        self.widgetChanged.emit()

    def set_fav(self, table: str, row_id, fav: bool) -> None:
        self.store.set_fav(table, row_id, fav)
        self.wordsChanged.emit()

    # --- ярлыки ---
    def make_shortcut(self, folder: str, done=None) -> None:
        """folder: Desktop или Startup."""
        script = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
            f"[Environment]::GetFolderPath('{folder}')+'\\SongLingo.lnk');"
            "$s.TargetPath=$env:SL_EXE;$s.Arguments=$env:SL_ARGS;"
            "$s.WorkingDirectory=$env:SL_ROOT;$s.IconLocation=$env:SL_ICON;$s.Save()")
        quiet = "--quiet" if folder == "Startup" else ""
        if FROZEN:  # значок берём из самого exe: распакованные assets живут, только пока он запущен
            exe = Path(sys.executable)
            env = dict(os.environ, SL_EXE=str(exe), SL_ROOT=str(exe.parent), SL_ICON=str(exe), SL_ARGS=quiet)
        else:
            env = dict(os.environ, SL_EXE=str(Path(sys.executable).with_name("pythonw.exe")), SL_ROOT=str(ROOT),
                       SL_ICON=str(ROOT / "assets/logo.ico"), SL_ARGS=f'"{ROOT / "main.py"}" {quiet}')
        self.background(lambda: subprocess.run(
            ["powershell", "-NoProfile", "-Command", script], env=env, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW), done)

    def set_autostart(self, enabled: bool) -> None:
        self.store.set("autostart", enabled)
        if enabled:
            self.make_shortcut("Startup")
        else:
            (Path.home() / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/SongLingo.lnk"
             ).unlink(missing_ok=True)
