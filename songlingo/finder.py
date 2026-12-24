"""Что звучит внутри длинного ролика и что делать, если песню не узнать.

Три ступени: список песен самого ролика → отпечаток звука → слова, записанные на слух.
Слушаем, только пока музыка играет и окно или виджет открыты.
"""
from __future__ import annotations

import time

from . import online, text
from .ear import MODEL_MB, Ear, fetch_model, has_model
from .media import Track

UNKNOWN = "Песню узнать не удалось"
TRIES = 4  # столько отпечатков подряд должны остаться без ответа


class Finder:
    def __init__(self, core):
        self.core = core
        self.track: Track | None = None
        self.tracks: list[dict] = []   # песни ролика: start, end, artist, title
        self.item = -1
        self.loading: float | None = None  # доля скачанной модели
        self._ear: Ear | None = None
        self._reset()

    def _reset(self) -> None:
        self.stop()
        self.track, self.tracks, self.item = None, [], -1
        self.by_print = False    # следим за сменой песен по отпечатку
        self.wanted = False      # человек сам попросил записывать слова
        self._misses = 0
        self._next: float | None = None  # когда снова узнавать песню
        self._rest = 0.0         # до этого времени слова не нужны: текст уже подогнан
        self._told = self._broken = False
        self._kept: dict[str, object] = {}  # записанное на слух, пока ролик открыт
        self._foreign = 0
        self._searched = ""
        self._ended = None       # песня, о конце которой уже знаем
        self._was = (0.0, 0.0)   # секунда ролика и когда это было: чтобы заметить перемотку

    # --- начало ---
    def open(self, track: Track) -> None:
        """Длинный ролик: сначала ищем в нём список песен."""
        self._reset()
        self.track = track
        self.core.show_song(self.core.new_song(track.artist, track.title, stage="Ищу список песен этого ролика…"))
        store = self.core.store

        def listed(tracks: list[dict]) -> None:
            if self.track is track:
                self.tracks = tracks
                if tracks:
                    self.follow(self.core.playback.now())
                else:
                    self._start_prints()
        self.core.background(lambda: online.video_tracks(store, track.artist, track.title, track.duration),
                             listed, lambda _e: listed([]))

    def close(self) -> None:
        self._reset()

    def lost(self, song) -> None:
        """Текста песни нет в базе. Обычный ролик пробуем узнать по звуку, остальным предлагаем запись на слух."""
        if self.track is None:
            self._reset()
            self.track = self.core.track
            if self.track and self.track.browser and self.core.store.get("by_sound"):
                self._start_prints()
                return
        self._no_text(song)

    def _start_prints(self) -> None:
        if not self.core.store.get("by_sound"):
            self._no_text(self.core.song)
            return
        self.by_print = True
        self._next = time.monotonic()
        song = self.core.song
        song.state, song.stage = "loading", "Слушаю, какая песня играет…"
        self.core.songChanged.emit()
        self.follow(self.core.playback.now())

    # --- ход ролика ---
    def index_at(self, position: float) -> int:
        return max(0, text.line_at([t["start"] for t in self.tracks], position + 0.3))

    def follow(self, position: float) -> None:
        """Вызывается вместе с часами проигрывания."""
        if self.track is None:
            return
        if self.tracks:
            index = self.index_at(position)
            if index != self.item:
                self.item = index
                self._play(self.tracks[index])
        elif self.by_print:
            song, now = self.core.song, time.monotonic()
            jumped = self._was[1] and abs(position - self._was[0] - (now - self._was[1])) > 4
            self._was = (position, now)
            if jumped and self.core.playback.playing:
                self._misses, self._next = 0, now
            elif song.duration and not song.heard and not song.start - 2 < position < song.start + song.duration + 2:
                if self._ended is not song:
                    self._ended, self._next = song, now + 7  # началась другая песня: пусть наберётся её звук
        self._listen()

    def _play(self, item: dict) -> None:
        self._foreign, self._searched = 0, ""
        self._misses, self._rest = 0, 0.0
        self._next = time.monotonic() + 7 if self.core.store.get("by_sound") else None  # уточнить начало песни
        song = self.core.new_song(item["artist"], item["title"], item["start"], item["end"] - item["start"])
        self.core.show_song(self._kept.get(song.key) or song)

    def step(self, by: int) -> bool:
        """Кнопки «следующая» и «предыдущая» внутри сборника. False — пусть решает плеер."""
        if not self.tracks or not self.core.playback.can_seek:
            return False
        if by < 0 and self.core.playback.now() - self.tracks[self.item]["start"] > 5:
            by = 0
        if not 0 <= self.item + by < len(self.tracks):
            return False
        self.jump(self.item + by)
        return True

    def jump(self, index: int) -> None:
        self.core.media.command("seek", self.tracks[index]["start"] + 0.1)
        self.core.media.command("play")

    def rename(self, artist: str, title: str) -> None:
        """Человек поправил песню сборника: запомнить для следующего раза."""
        if self.tracks:
            self.tracks[self.item].update(artist=artist, title=title)
            self._kept.clear()
            online.keep_tracks(self.core.store, self.track.artist, self.track.title, self.track.duration, self.tracks)

    # --- слух ---
    def words_on(self) -> bool:
        return self.core.store.get("by_words") and has_model() and (self.wanted or online.is_mix(self.track))

    def _listen(self) -> None:
        """Включить или выключить слух по тому, что сейчас нужно."""
        core, song, now = self.core, self.core.song, time.monotonic()
        no_text = song and (song.state == "missing" or song.heard or bool(song.guide))
        writing = bool(no_text and self._foreign < 2 and self.words_on())
        words = writing and now > self._rest
        soon = self._next is not None and self._next - now < 11
        asked = self._ear is not None and (self._ear.busy or self._ear.identify_at is not None)
        need = (writing or soon or asked) and not self._broken
        if not need or not core.playback.playing or not core.watched():
            self.stop()
            return
        if self._ear is None or not self._ear.is_alive():
            track = self.track

            def safely(fn):  # из потока — в главный, и только если ролик тот же
                return lambda *args: core.in_main(lambda: self.track is track and fn(*args))
            self._ear = Ear(lambda: (core.playback.now(), core.playback.playing),
                            safely(self._matched), safely(self._heard), safely(self._deaf))
            self._ear.start()
        if soon:
            self._ear.identify_at, self._next = self._next, None
        self._ear.words = words
        if words and song.state == "missing":
            self._write_down(song)

    def stop(self) -> None:
        if self._ear:
            if self._ear.identify_at:
                self._next = self._ear.identify_at  # не успели: узнаем, когда снова заиграет
            self._ear.stop()
            self._ear = None

    def wait(self) -> None:
        ear = self._ear
        self.stop()
        if ear and ear.is_alive():
            ear.join(1.5)

    def _deaf(self, _error) -> None:
        """Устройство сменилось: одна новая попытка, дальше без слуха."""
        self._ear = None
        self._misses += 1
        if self._misses < 4:
            self._next = time.monotonic() + 2
            return
        self._broken = True
        if self.core.song.state != "ready":
            self._no_text(self.core.song)

    def _matched(self, match: dict | None, began: float, answered: bool = True) -> None:
        core, song, now = self.core, self.core.song, time.monotonic()
        if not answered:  # сервис просит подождать или нет сети
            self._next = now + 60
            if song.stage and not song.heard:
                self._no_text(song)
            return
        if match:
            self._misses = 0
            start = began - match["offset"]
            if text.plain(text.clean_title(match["title"])) == text.plain(text.clean_title(song.title)):
                near = not self.tracks or abs(start - song.start) < 20
                if near and abs(start - song.start) > 0.25 and not song.guide:
                    song.start = start
                    core.refresh_line()
                if self.by_print:
                    self._next = now + 45
                if song.state != "missing" and not song.stage:
                    return
            if self.by_print or song.state == "missing":
                self._foreign, self._searched = 0, ""
                found = core.new_song(match["artist"], match["title"], start if self.by_print else song.start,
                                      0.0 if self.by_print else song.duration)
                if found.key != song.key or song.stage and not song.heard:
                    known = self._kept.setdefault(found.key, found)  # второй раз за тем же текстом не ходим
                    known.start = found.start
                    core.show_song(known)
                if self.by_print:
                    self._next = now + 45
            return
        self._misses += 1
        if not self.by_print:
            self._next = now + 5 if self._misses < TRIES else None
            return
        inside = song.duration and song.start - 2 < core.playback.now() < song.start + song.duration
        long = online.is_mix(self.track)
        self._next = now + (25 if inside else 2.5 if self._misses < TRIES else 40) if long or self._misses < TRIES else None
        if self._misses >= TRIES and not inside and not song.heard:
            unknown = core.new_song(self.track.artist, self.track.title)
            unknown.key = f"heard\n{self.track.key}"
            core.show_song(self._kept.get(unknown.key) or unknown, load=False)
            if not core.song.heard:
                self._no_text(core.song)

    # --- слова на слух ---
    def _no_text(self, song) -> None:
        song.state, song.stage = "missing", ""
        if self.words_on() and not self._broken:
            if self._foreign < 2:
                self._tell("Записываю слова на слух, возможны ошибки.")
        else:
            self._tell("Открой SongLingo: можно вписать название или записывать слова на слух.")
        self.core.songChanged.emit()
        self._listen()

    def _tell(self, what: str) -> None:
        if not self._told and online.is_mix(self.track):
            self._told = True
            self.core.notify.emit(UNKNOWN, what)

    def _write_down(self, song) -> None:
        song.state, song.heard, song.english = "loading", True, True
        song.stage = "Песню узнать не удалось, поэтому записываю слова на слух. Первые строки появятся через несколько секунд."
        song.lines, song.ru, song.times = [], [], []
        self._kept[song.key] = song
        self.core.songChanged.emit()

    def allow_words(self) -> None:
        """Человек согласился записывать слова на слух; при первом разе скачиваем модель."""
        core = self.core
        core.store.set("by_words", True)
        self.wanted, self._foreign, self._broken, self._rest = True, 0, False, 0.0
        self.track = self.track or core.track  # Яндекс Музыка и другие плееры сюда сами не попадают
        if has_model():
            self._listen()
            core.songChanged.emit()
            return
        if self.loading is not None:
            return
        self.loading = 0.0

        def progress(share: float) -> None:
            if share - (self.loading or 0) >= 0.01:
                self.loading = share
                core.in_main(core.modelChanged.emit)

        def ended(_=None) -> None:
            self.loading = None
            core.modelChanged.emit()
            self._listen()

        def failed(error) -> None:
            core.store.set("by_words", False)
            ended()
            core.notify.emit("Модель не скачалась", "Проверь интернет и место на диске, потом нажми ещё раз.")
        core.background(lambda: fetch_model(progress), ended, failed)
        core.modelChanged.emit()

    def words_label(self) -> str:
        if self.loading is not None:
            return f"Скачиваю: {round(self.loading * 100)}%"
        return "Записывать слова на слух" + ("" if has_model() else f" (скачать {MODEL_MB} МБ)")

    def _heard(self, parts: list[tuple[float, str]]) -> None:
        song = self.core.song
        lines = []
        for begin, said in parts:
            if text.is_foreign_mark(said):
                self._foreign += 1
            lines += [(begin + shift, line) for shift, line in text.heard_lines(said)]
        if self._foreign >= 2 and not song.lines:
            song.state, song.heard = "missing", False
            song.stage = "Похоже, поют не по-английски, поэтому слова не записываю."
            self.core.songChanged.emit()
        if not lines:
            return
        self._foreign = 0
        if song.guide:
            self._align(song, lines)
        elif song.heard:
            self._append(song, lines)

    def _align(self, song, heard: list[tuple[float, str]]) -> None:
        """Найти услышанную строку в тексте и сдвинуть весь текст под неё."""
        for at, line in reversed(heard):
            here = at - song.start
            i = text.find_line(song.lines, song.guide, line, here + song.offset)
            if i < 0:
                continue
            offset = song.guide[i] - here
            fresh = song.times is None
            if fresh or abs(offset - song.offset) > 0.6:
                song.times, song.offset = song.guide, offset
            else:  # совпало второй раз; но ремиксы вырезают куски, поэтому скоро сверимся снова
                self._rest = time.monotonic() + 6
            if fresh:
                self.core.songChanged.emit()
            self.core.refresh_line()
            return

    def _append(self, song, heard: list[tuple[float, str]]) -> None:
        after = song.times[-1] if song.times else float("-inf")
        new = [(at - song.start, s) for at, s in heard if at - song.start > after]
        new = [(at, s) for at, s in new if song.lines[-2:].count(s) < 2]  # зацикленные выдумки модели
        if not new:
            return
        first = len(song.lines)
        song.times += [at for at, _ in new]
        song.lines += [s for _, s in new]
        song.ru += [""] * len(new)
        song.state, song.stage = "ready", ""
        fresh = {w: i for w, i in text.song_words(song.lines).items() if w not in song.words}
        song.words.update(fresh)
        self.core.songChanged.emit()
        self.core.refresh_line()
        self._translate(song, first, fresh)
        self._guess(song)

    def catch_up(self, song) -> None:
        """Переводчики снова отвечают: переводим услышанное, что осталось без перевода."""
        first = next((i for i, ru in enumerate(song.ru) if not ru), len(song.ru))
        words = {w: i for w, i in song.words.items() if text.is_useful(w) and w not in song.words_ru}
        if first < len(song.ru) or words:
            self._translate(song, first, words)

    def _translate(self, song, first: int, words: dict[str, int]) -> None:
        if song.waiting:  # оба переводчика на паузе; после неё catch_up заберёт всё сразу
            return
        lines, end = list(song.lines), len(song.lines)

        def work() -> tuple[list[str], dict[str, str]]:
            try:
                return online.translate_heard(lines[first:], lines, words)
            except online.TranslatorBusy:
                useful = [w for w in words if text.is_useful(w)]
                ru = online.backup_lines(lines[first:] + useful)
                return ru[:end - first], {w: s.lower() for w, s in zip(useful, ru[end - first:]) if s}

        def done(result) -> None:
            song.ru[first:end] = result[0]
            song.words_ru.update(result[1])
            if song is self.core.song:
                self.core.songChanged.emit()
        self.core.background(work, done, lambda _e: self.core.retry_later(song))

    def _guess(self, song) -> None:
        """Название известно, а текста этой записи нет: по услышанному выбираем текст оригинала."""
        if not self.tracks or self._searched == song.key or len(text.words_of(" ".join(song.lines))) < 14:
            return
        self._searched = song.key
        heard, title = list(song.lines), song.title

        def found(lyrics: dict | None) -> None:
            if lyrics and song is self.core.song:
                parts = [(t + song.start, s) for t, s in zip(song.times, song.lines)]
                self._kept.pop(song.key, None)
                song.heard, song.times, song.offset = False, None, 0.0
                self.core.take_lyrics(song, lyrics)
                if song.guide:
                    self._align(song, parts)
        self.core.background(lambda: online.original_lyrics(title, heard), found)

