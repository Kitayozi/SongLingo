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

from . import langs, online, text
from .clips import PAD, Catcher, Clips
from .drills import Moment, best, moments
from .finder import Finder
from .loud import Loudness
from .media import DemoMedia, Playback, SystemMedia, Track, is_yandex
from .models import PACKS, Pack
from .sound import DemoVolume, YandexShuffle
from .store import DAY, Store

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


EARLY = 0.15  # строку показываем чуть раньше, чем её запоют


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
        except Exception as error:  # что бы ни случилось, окно не должно вечно ждать ответа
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
    lang: str = "en"         # язык песни; ru — перевод не нужен
    offset: float = 0.0
    browser: bool = False
    mix: bool = False        # песня внутри длинного ролика
    start: float = 0.0       # с какой секунды ролика она звучит
    stage: str = ""          # чем программа занята, пока текста нет
    heard: bool = False      # строки записаны на слух
    rough: bool = False      # время строк прикинуто по длине песни: настоящего нет
    placed: bool = True      # известно, когда песня началась
    guide: list[float] | None = None  # таймкоды оригинала: годятся, когда известна хотя бы одна строка
    note: str = ""           # пояснение над текстом
    draft: bool = False      # строки пока от запасного переводчика
    words_draft: bool = False  # и слова тоже
    waiting: bool = False    # ждём, когда переводчик снова ответит
    title_draft: str = ""    # перевод названия, пока Google не ответил
    title_ru: str | None = None                             # None — ещё не переводили
    words: dict[str, int] = field(default_factory=dict)     # все слова: номер строки
    words_ru: dict[str, str] = field(default_factory=dict)  # перевод слова именно в этой строке
    sound: list[str] = field(default_factory=list)          # чтение латиницей: корейский, китайский
    turn: int = 0            # номер поиска текста: опоздавший ответ прежнего поиска не нужен

    @property
    def foreign(self) -> bool:
        return self.lang != "ru"

    @property
    def name(self) -> str:
        return f"{self.artist} — {self.title}"

    def fill(self, row: dict) -> None:
        data = row["lyrics"]
        self.artist, self.title = row["artist"], row["title"]
        self.lines, self.times = data["lines"], data["times"]
        self.ru = data.get("ru") or [""] * len(self.lines)
        self.title_ru, self.words_ru = data.get("title_ru"), data.get("words_ru") or {}
        self.guide, self.note, self.stage = data.get("guide"), data.get("note") or "", ""
        self.lang = data.get("lang") or langs.language(self.lines)
        self.words = langs.song_words(self.lines, self.lang)
        self.sound = [langs.reading(s, self.lang) if s else "" for s in self.lines]
        self.offset = row["offset"]
        self._place(self.duration or row["duration"])
        self.state = "ready" if self.lines else "missing"

    def _place(self, duration: float) -> None:
        """Нет таймкодов: прикинуть время строк, чтобы текст всё равно шёл в виджете.

        Для английского кавера ждём, пока время найдёт слух: он точнее. По-русски слух не понимает.
        """
        self.rough = bool(not self.times and self.placed and duration > 30 and any(self.lines) and not (self.guide and self.lang == "en"))
        if self.rough:
            self.times = self.guide or text.spread(self.lines, duration)

    def data(self) -> dict:
        times = None if self.guide or self.rough else self.times  # подогнанное по кавером время для другой записи не годится
        return {"times": times, "lines": self.lines, "lang": self.lang, "guide": self.guide, "note": self.note,
                "title_ru": self.title_ru, "ru": None if self.draft else self.ru,
                "words_ru": {} if self.words_draft else self.words_ru}

    def useful_words(self) -> list[str]:
        return [w for w in self.words if langs.is_useful(w)]


class Core(QObject):
    songChanged = Signal()        # новый трек, загрузился текст или перевод
    lineChanged = Signal(int)     # сменилась звучащая строка
    playbackChanged = Signal()    # пауза/игра
    tick = Signal(float)          # позиция, дважды в секунду
    wordsChanged = Signal()       # изменился словарь
    notify = Signal(str, str)     # подсказка у часов: заголовок, текст
    styleChanged = Signal()       # тема, размер, цвет обложки
    widgetChanged = Signal()      # показать/скрыть/закрепить виджет
    modelChanged = Signal()       # скачивается или скачалась модель
    updateFound = Signal()        # на GitHub есть версия новее
    clipsChanged = Signal()       # записалась строка песни

    def __init__(self, demo: bool = False):
        super().__init__()
        self.store = Store()
        self.track: Track | None = None
        self.song: Song | None = None
        self.reading: Song | None = None  # песня, открытая из архива
        self.playback = Playback()
        self.line = -1
        self._paused_for_word = False
        self.loop: tuple[Song, int] | None = None  # строка, которую крутим по кругу
        self._looped = 0.0
        self.shuffle: bool | None = None  # включено ли перемешивание; None — неизвестно
        self._shuffling = False
        self.volume = DemoVolume() if demo else Loudness()
        self.newer = ""  # номер новой версии, если она вышла
        self.clips = Clips()
        self._catcher: Catcher | None = None
        self._plan: tuple[object, list] = (None, [])  # какие строки этой песни записывать
        self._moment: tuple[float, float, float, Moment] | None = None  # играем кусок песни: начало, конец, когда начали, строка
        self._moved = False  # перематывали ли песню ради тренировки
        self._voice = 0.0  # до какого времени звучит диктор
        self._before: tuple[str, float, bool] | None = None  # что играло до тренировки: песня, секунда, играла ли
        self._main = _Main()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(4)

        self._clock = QTimer(self, interval=120)
        self._clock.timeout.connect(self._on_clock)
        self._last_tick = 0.0

        self.widget_seen = lambda: True  # видно ли виджет на экране на самом деле
        self.watched = lambda: True  # видит ли человек окно или виджет: без этого не слушаем
        self.finder = Finder(self)
        self.demo = demo
        media = DemoMedia if demo else SystemMedia
        self.media = media(
            lambda track: self._main.call.emit(lambda: self._on_track(track)),
            lambda pb: self._main.call.emit(lambda: self._on_playback(pb)),
            self.store.get("any_player"),
        )

    def start(self) -> None:
        self.media.start()
        self.catch()
        if not self.demo:
            self.background(self.store.backup)
            if self.store.get("check_updates") and time.time() - self.store.get("updates_at") > DAY:
                self.look_for_update()

    def look_for_update(self, done=None) -> None:
        """Спросить у GitHub номер последней версии. done(номер или пусто; None — ответа нет)."""
        def found(version: str) -> None:
            self.store.set("updates_at", time.time())
            if version and version != self.newer and not done:
                self.notify.emit(f"Вышла SongLingo {version}", "Скачать её можно в настройках. Словарь сохранится.")
            self.newer = version
            self.updateFound.emit()
            if done:
                done(version)
        self.background(online.newer_version, found, lambda _e: done and done(None))

    def in_main(self, fn) -> None:
        self._main.call.emit(fn)

    def background(self, fn, done=None, failed=None) -> None:
        self._pool.start(_Job(self._main, fn, done, failed))

    def shutdown(self) -> None:
        self._clock.stop()
        self.volume.close()
        self.finder.wait()
        self.clips.stop()
        if self._catcher:
            self._catcher.stop()
            self._catcher.join(3)
        self.media.stop()
        self._pool.clear()
        self._pool.waitForDone(1500)
        self.store.close()

    # --- плеер ---
    def _on_track(self, track: Track | None) -> None:
        old, self.track = self.track, track
        if track and old and track.key == old.key and online.is_mix(track) == online.is_mix(old) and (
                self.song.state != "missing" or abs(track.duration - old.duration) < 3):
            song = self.song
            if song and not song.mix and track.duration and abs(track.duration - song.duration) > 3:
                song.duration = track.duration  # длина уточнилась: по прежней мог найтись текст другой версии
                self.load_song(song)
            self.styleChanged.emit()  # приехала обложка или длительность
            return
        self.finder.close()
        self.loop = self._moment = None
        if track and is_yandex(track.source):
            self.background(YandexShuffle.run, self._shuffle_is)
        elif not track or not old or track.source != old.source:
            self.shuffle = None
        self.line = -1
        self.song = None
        if online.is_mix(track):
            self.finder.open(track)
        elif track:
            self.song = Song(track.key, track.artist, track.title, track.duration, browser=track.browser)
            self.load_song(self.song, count_play=True)
        self.styleChanged.emit()
        self.songChanged.emit()

    def new_song(self, artist: str, title: str, start: float = 0.0, duration: float = 0.0, stage: str = "") -> Song:
        """Песня внутри ролика."""
        return Song(Track(title, artist).key, artist, title, duration, browser=True, mix=True, start=start, stage=stage)

    def show_song(self, song: Song, load: bool = True) -> None:
        """Сменить песню, не меняя ролика."""
        self.song, self.line, self.loop = song, -1, None
        if load and not song.stage and not song.lines:
            self.load_song(song, count_play=True)
        self.styleChanged.emit()
        self.songChanged.emit()
        self.refresh_line()

    def refresh_line(self) -> None:
        self.line = -2  # строка та же, а время или текст поменялись: сообщить заново
        self._show_line(self.playback.now())

    def _on_playback(self, playback: Playback) -> None:
        old = self.playback
        changed = (playback.playing, playback.can_seek, playback.shuffle) != (old.playing, old.can_seek, old.shuffle)
        self.playback = playback
        if playback.shuffle is not None:
            self.shuffle = playback.shuffle
        if playback.playing and not self._clock.isActive():
            self._clock.start()
        elif not playback.playing and self._clock.isActive():
            self._clock.stop()
            self.finder.stop()
        if changed:
            self.playbackChanged.emit()
        self._on_clock()

    def _on_clock(self) -> None:
        position = self.playback.now()
        now = time.monotonic()
        if now - self._last_tick > 0.5:
            self._last_tick = now
            self.tick.emit(position)
            self.finder.follow(position)
        if self.loop:
            self._keep_loop(position)
        if self._moment:
            self._end_moment(position)
        self._show_line(position)

    def _show_line(self, position: float) -> None:
        song = self.song
        if song and song.times:
            line = text.line_at(song.times, position - song.start + song.offset + EARLY)
            if line != self.line:
                self.line = line
                self.lineChanged.emit(line)

    def until_line(self) -> tuple[float, float, int] | None:
        """Пока слов нет: сколько секунд до следующей строки, сколько длится вся пауза и номер этой строки.

        None — строка уже звучит, слов больше не будет или время строк неизвестно.
        """
        song = self.song
        if not song or song.state != "ready" or not song.times or song.rough:
            return None
        at = self.playback.now() - song.start + song.offset + EARLY
        line = text.line_at(song.times, at)
        if line >= 0 and song.lines[line]:
            return None
        upcoming = next((i for i in range(max(line, 0), len(song.lines)) if song.lines[i]), None)
        if upcoming is None:
            return None
        sung = next((i for i in range(upcoming - 1, -1, -1) if song.lines[i]), -1)  # последняя спетая строка
        begin = song.times[sung + 1] if sung >= 0 else 0.0
        return max(0.0, song.times[upcoming] - at), song.times[upcoming] - begin, upcoming

    # --- повтор строки ---
    def _bounds(self, song: Song, index: int) -> tuple[float, float]:
        """Когда строка звучит в ролике или песне."""
        begin = song.times[index]
        end = next((t for t in song.times[index + 1:] if t > begin + 0.3), begin + 6)
        shift = song.start - song.offset
        return begin + shift, min(end, begin + 15) + shift

    def toggle_loop(self, song: Song | None, index: int) -> None:
        """Крутить строку по кругу, пока не нажмут ещё раз."""
        if self.loop:
            self.stop_loop()
            return
        if song and song is self.song and song.times and self.playback.can_seek and 0 <= index < len(song.lines) and song.lines[index]:
            self.loop, self._looped = (song, index), time.monotonic()
            self.replay_line(song, index)
        self.playbackChanged.emit()

    def stop_loop(self) -> None:
        if self.loop:
            self.loop = None
            self.playbackChanged.emit()

    def _keep_loop(self, position: float) -> None:
        song, index = self.loop
        begin, end = self._bounds(song, index)
        if time.monotonic() - self._looped < 1.5:
            return  # плеер ещё не успел перейти к началу строки
        if position < begin - 3 or position > end + 3:
            self.stop_loop()  # человек сам перемотал песню
        elif position >= end - 0.1 and self.playback.playing:
            self._looped = time.monotonic()
            self.command("seek", begin)

    # --- моменты песен для тренировки ---
    def catch(self) -> None:
        """Записывать ли строки: по настройке, в отдельном потоке."""
        if self.store.get("clips") and not self.demo and not self._catcher:
            self.background(self.clips.prune)
            self._catcher = Catcher(self.clips, self._to_catch, lambda _key: self.clipsChanged.emit())
            self._catcher.start()
        elif not self.store.get("clips") and self._catcher:
            self._catcher.stop()
            self._catcher = None

    def _to_catch(self) -> tuple[str, list, float, float | None] | None:
        """Что записывать прямо сейчас. Вызывается из потока записи."""
        song, playback = self.song, self.playback
        if time.monotonic() < self._voice:
            return None  # диктор говорит поверх песни
        if not song or not playback.playing or song.state != "ready" or not song.times or song.rough or song.guide or song.heard or not song.foreign:
            return None
        if playback.rate != 1:
            return None
        at, moment = playback.now() - song.start + song.offset, self._moment
        if moment:
            line = moment[3]
            return (song.key, [(line.line, line.begin, line.end)], at, line.begin - PAD) if self._sounded(moment) else None
        if self._plan[0] is not song.times:
            found = best(moments(song.key, song.name, song.lines, song.times, [], song.lang))
            self._plan = (song.times, [(m.line, m.begin, m.end) for m in found])
        return song.key, self._plan[1], at, None

    def _sounded(self, moment: tuple) -> bool:
        """Прошло ли столько времени, что кусок мог отзвучать. Плеер сообщает о перемотке не сразу, его секундам верить рано."""
        begin, end, since, _ = moment
        return (time.monotonic() - since) * (self.playback.rate or 1) > end - begin - 0.6

    def sound_of(self, moment: Moment) -> str:
        """Чем озвучить строку: clip — записью, live — самой песней в плеере, voice — диктором."""
        if self.clips.has(moment.key, moment.line):
            return "clip"
        song = self.song
        live = song and song.key == moment.key and song.times and not song.rough and moment.begin is not None and self.playback.can_seek
        return "live" if live else "voice"

    def play_moment(self, moment: Moment, slow: bool = False) -> str:
        """Проиграть строку. Возвращает, чем озвучили."""
        source = self.sound_of(moment)
        self.quiet()
        if source == "clip":
            try:
                self.clips.play(moment.key, moment.line, slow)
                return source
            except (OSError, EOFError, RuntimeError, ValueError) as error:  # файл испорчен: пусть запишется заново
                print(f"[songlingo] запись строки: {error}", file=sys.stderr)
                self.clips.path(moment.key, moment.line).unlink(missing_ok=True)
                source = self.sound_of(moment)
        if source == "live":
            shift = self.song.start - self.song.offset
            begin, end = moment.begin + shift - PAD, moment.end + shift + PAD + 0.25  # запас, чтобы строка успела записаться
            self._moment = (begin, end, time.monotonic(), moment)
            self._moved = True
            self.command("seek", max(0.0, begin))
            self.command("play")
        else:
            self.speak(moment.line, "", langs.line_language(moment.line, moment.lang), slow)
        return source

    def _end_moment(self, position: float) -> None:
        begin, end, since, _ = self._moment
        if self._sounded(self._moment) and end <= position < end + 5:
            self._moment = None
            self.command("pause")
        elif time.monotonic() - since > 3 and not begin - 2 < position < end + 5:
            self._moment = None  # человек сам перемотал или плеер не послушался

    def quiet(self) -> None:
        """Замолчать перед следующим звуком."""
        self.clips.stop()
        online.hush()
        if self._moment or self.playback.playing:
            self._moment = None
            self.command("pause")

    def enter_training(self) -> None:
        if self._before is None and self.track:
            self._before = (self.track.key, self.playback.now(), self.playback.playing)
        if self._catcher:
            self._catcher.hold = True
        self.quiet()

    def leave_training(self) -> None:
        """Вернуть музыку, как была до тренировки."""
        before, self._before = self._before, None
        moved, self._moved = self._moved, False
        if self._catcher:
            self._catcher.hold = False
        if before is None:
            return
        same = self.track and self.track.key == before[0]
        if not (same and before[2]):
            self.quiet()
        self.clips.stop()
        online.hush()
        self._moment = None
        if not same:
            return
        state = "play" if before[2] else "pause"
        if moved:  # сравнивать секунды нельзя: о перемотке плеер сообщает с опозданием
            self.command("seek", max(0.1, before[1]))
            # Яндекс Музыка после перемотки решает сама, играть ли, поэтому говорим ей об этом чуть позже
            QTimer.singleShot(400, lambda: self._before is None and self.command(state))
        elif before[2]:
            self.command("play")

    def count_answer(self, right: bool) -> None:
        """Счёт за день; храним две недели."""
        days, today = dict(self.store.get("train_days")), time.strftime("%Y-%m-%d")
        done, good = days.get(today, (0, 0))
        days[today] = [done + 1, good + right]
        self.store.set("train_days", dict(sorted(days.items())[-14:]))

    # --- громкость и перемешивание ---
    def get_volume(self) -> int | None:
        return self.volume.get(self.track.source, self.track.title) if self.track else None

    def set_volume(self, value: int) -> None:
        if self.track:
            self.volume.set(self.track.source, value, self.track.title)

    def can_shuffle(self) -> bool:
        return bool(self.track) and (is_yandex(self.track.source) or self.playback.shuffle is not None)

    def _shuffle_is(self, on: bool | None) -> None:
        self._shuffling = False
        if on != self.shuffle:
            self.shuffle = on
            self.playbackChanged.emit()

    def toggle_shuffle(self) -> None:
        if not self.can_shuffle() or self._shuffling:
            return
        if self.playback.shuffle is not None:
            self.media.command("shuffle")
            return

        def done(on: bool | None) -> None:
            if on is None:
                self.notify.emit("Перемешивание не переключилось", "Разверни окно Яндекс Музыки и нажми ещё раз.")
            self._shuffle_is(self.shuffle if on is None else on)
        self._shuffling = True
        self.background(lambda: YandexShuffle.run(toggle=True), done, lambda _e: done(None))

    # --- действия для клавиш ---
    def repeat_current(self) -> None:
        song = self.song
        if song and song.times and self.line >= 0:
            index = next((i for i in range(self.line, -1, -1) if song.lines[i]), -1)
            if index >= 0:
                self.replay_line(song, index)

    def save_current(self) -> None:
        song = self.song
        if song and song.times and 0 <= self.line < len(song.lines) and song.lines[self.line]:
            added = self.add_phrase(song, self.line)
            if not self.watched():
                self.notify.emit("Фраза сохранена" if added else "Фраза уже сохранена", song.lines[self.line])

    def command(self, name: str, seconds: float = 0.0) -> None:
        if name in ("next", "prev") and self.finder.step(1 if name == "next" else -1):
            return
        self.media.command(name, seconds)

    def replay_line(self, song: Song, index: int) -> None:
        if song is self.song and song.times:
            self.command("seek", song.start + song.times[index] - song.offset)
            self.command("play")

    def shift(self, seconds: float) -> None:
        """Подвинуть текст, если он спешит или отстаёт. Запоминается для песни."""
        if self.song and self.song.times:
            self.song.offset = round(self.song.offset + seconds, 2)
            if not self.song.guide and not self.song.heard:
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
        if song is not self.song:
            return
        if song.guide and not song.times:
            song.times = song.guide
            self.songChanged.emit()
        if song.times:
            self.shift(song.times[index] - (self.playback.now() - song.start) - song.offset)

    # --- тексты ---
    def load_song(self, song: Song, count_play: bool = False) -> None:
        song.state, song.stage, song.turn = "loading", "", song.turn + 1
        turn = song.turn
        row = self.store.song(song.key)
        stale = False
        if row and row["lyrics"]["lines"]:
            song.fill(row)
            if count_play:
                self.store.touch_song(song.key)
            self._translate(song)
            stale = bool(song.duration and row["duration"] and abs(song.duration - row["duration"]) > 3 and not song.mix)
            if not stale:
                return
        if self.demo:
            self._loaded(song, {"times": [t for t, _, _ in DEMO_LYRICS], "lang": "en",
                                "lines": [s for _, s, _ in DEMO_LYRICS], "ru": [r for _, _, r in DEMO_LYRICS]})
            return
        if song.mix:
            def fetch() -> dict | None:
                return online.mix_lyrics(song.artist, song.title, song.duration)
        else:
            def fetch() -> dict | None:
                return online.fetch_lyrics(song.artist, song.title, song.duration, song.browser)
        if stale:  # текст сохранён для записи другой длины: проверяем, нет ли точнее, а пока показываем его
            self.background(fetch, lambda lyrics: turn == song.turn and self._better(song, lyrics))
            return
        self.background(
            fetch,
            lambda lyrics: turn == song.turn and self._loaded(song, lyrics),
            lambda _e: turn == song.turn and self._failed(song))

    def _better(self, song: Song, lyrics: dict | None) -> None:
        if lyrics and lyrics["times"] and lyrics["lines"] != song.lines:
            known = {} if song.draft else {s: ru for s, ru in zip(song.lines, song.ru) if ru}
            if all(s in known for s in lyrics["lines"] if s):
                lyrics["ru"] = [known.get(s, "") for s in lyrics["lines"]]  # те же строки: перевод уже есть
            self._loaded(song, lyrics)
            return
        if lyrics and lyrics["times"] and lyrics["times"] != song.times and not song.guide:
            song.times, song.offset, song.rough = lyrics["times"], 0.0, False
            self.store.set_offset(song.key, 0.0)
        self.store.save_song(song.key, song.artist, song.title, song.duration, song.data())
        self.songChanged.emit()

    def _failed(self, song: Song) -> None:
        song.state = "error"
        self.songChanged.emit()

    def _loaded(self, song: Song, lyrics: dict | None) -> None:
        if lyrics is None:
            song.state = "missing"
            if song is self.song and song.browser:
                self.finder.lost(song)
            if not song.browser:  # ролики без текста не копим: чаще всего это не песни
                self.store.save_song(song.key, song.artist, song.title, song.duration,
                                     {"lines": [], "times": None})
        else:
            self.take_lyrics(song, lyrics)
        self.songChanged.emit()
        self._on_clock()

    def take_lyrics(self, song: Song, lyrics: dict) -> None:
        song.duration = song.duration or lyrics.get("duration") or 0.0
        song.fill(self.store.save_song(song.key, lyrics.get("artist") or song.artist,
                                       lyrics.get("title") or song.title, song.duration, lyrics))
        self.store.touch_song(song.key)
        self._translate(song)

    def find_song(self, song: Song, query: str, done) -> None:
        """Поиск по запросу человека, когда сама программа песню не узнала. done(нашлось)."""
        def found(lyrics: dict | None) -> None:
            if lyrics:
                if song.mix:  # храним песню саму по себе, а не под именем ролика
                    known_start = bool(self.finder.tracks)
                    if not known_start or abs(lyrics["duration"] - song.duration) > 8:
                        lyrics["guide"], lyrics["times"] = lyrics["times"], None  # когда она началась, неизвестно
                        song.placed = False
                    song.key = Track(lyrics["title"], lyrics["artist"]).key
                    song.offset = 0.0
                    self.finder.rename(lyrics["artist"], lyrics["title"])
                song.heard = False
                self._loaded(song, lyrics)
            done(bool(lyrics))
        self.background(lambda: online.fetch_lyrics("", query, 0, browser=True), found, lambda _e: done(False))

    def _translate(self, song: Song) -> None:
        """Строки, название и каждое слово — тремя независимыми запросами; готовое не повторяем."""
        if not song.foreign or song.heard:
            return
        known, spoken = song.lines, song.lang

        def ours(ready):
            """Пока ждали ответа, песне могли подобрать другой текст: тогда этот перевод уже не к месту."""
            return lambda *result: ready(*result) if song.lines == known else None

        def keep(name: str, value) -> None:
            setattr(song, name, value)
            self.store.save_song(song.key, song.artist, song.title, song.duration, song.data())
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
                self.background(lambda: online.backup_lines(known, spoken), ours(draft_ready))
            self.retry_later(song)

        def title_failed(_error) -> None:
            if not song.title_draft and online.offline(langs.line_language(song.title, spoken)):
                self.background(lambda: online.backup_lines([song.title], spoken)[0], ours(title_draft))
            self.retry_later(song)

        def title_draft(ru: str) -> None:
            if song.title_ru is None and text.plain(ru) != text.plain(song.title):
                song.title_draft = ru
                self.songChanged.emit()

        def words_ready(ru: dict[str, str]) -> None:
            song.words_draft = False
            keep("words_ru", ru)

        def words_draft(ru: dict[str, str]) -> None:
            if song.words_draft:
                song.words_ru = ru
                self.songChanged.emit()

        def words_failed(error) -> None:
            if not song.words_ru:
                song.words_draft = True
                self.background(lambda: online.backup_words(known, song.words, spoken), ours(words_draft))
            self.retry_later(song)

        if song.draft or not any(song.ru):
            self.background(lambda: online.translate_lines(known, spoken), ours(lines_ready), ours(lines_failed))
        if song.title_ru is None:
            self.background(lambda: online.translate_title(song.title, spoken), ours(lambda ru: keep("title_ru", ru)),
                            ours(title_failed))
        if song.words_draft or not song.words_ru:
            self.background(lambda: online.translate_words(known, song.words, spoken), ours(words_ready), ours(words_failed))

    def translate(self, song: Song) -> None:
        """Перевести то, что осталось без перевода."""
        self.finder.catch_up(song) if song.heard else self._translate(song)
        self.songChanged.emit()

    def pack_for(self, song: Song | None) -> Pack | None:
        """Какой переводчик на компьютере подойдёт этой песне; None — для её языка такого нет."""
        return PACKS.get(song.lang) if song else None

    def offline_translator(self, code: str = "en") -> None:
        """Человек согласился держать запасной переводчик на компьютере; при первом разе скачиваем его."""
        def ready() -> None:
            for song in {id(s): s for s in (self.song, self.reading) if s and s.state == "ready"}.values():
                song.waiting = False
                self.translate(song)
        PACKS[code].get(self, ready)

    def retry_later(self, song: Song) -> None:
        """Перевод не пришёл: сказать об этом и повторить самим, один раз на все отказы песни."""
        if song.waiting:
            return
        song.waiting = True

        def again() -> None:
            song.waiting = False
            if song in (self.song, self.reading):
                self.translate(song)
        QTimer.singleShot(round(max(online.translator_pause(), 20) * 1000) + 1000, again)
        self.songChanged.emit()

    # --- слова ---
    def lookup(self, word: str, song: Song | None, index: int, done, failed=None) -> None:
        """Карточка слова или словосочетания; in_line — перевод по смыслу строки."""
        line = song.lines[index] if song and 0 <= index < len(song.lines) else ""
        lang = langs.line_language(line or word, song.lang if song else "en")
        ready = song.words_ru.get(word, "") if line and song.words.get(word) == index else ""

        def work() -> dict:
            card = dict(online.lookup(self.store, word, lang))
            card["in_line"] = ready
            if line and not ready and " " not in word:
                try:
                    card["in_line"] = online.in_line(self.store, word, line, lang)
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

    def speak(self, phrase: str, audio: str = "", lang: str = "", slow: bool = False) -> None:
        lang = lang or langs.language([phrase])
        self._voice = time.monotonic() + 3 + len(phrase) / 8
        self.background(lambda: online.speak(phrase, audio, "en" if lang == "auto" and phrase.isascii() else lang, slow))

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
        """Виджет, закрытый другими окнами, для человека не показан: тогда не прячем, а поднимаем."""
        self.store.set("widget", not (self.store.get("widget") and self.widget_seen()))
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
