"""Главное окно: текст песни, словарь, тренировка, песни, настройки."""
from __future__ import annotations

import csv
import ctypes
import random
import re
import time
import webbrowser
from html import escape

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QPushButton, QScrollArea, QSlider, QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout,
    QWidget,
)

from . import VERSION, langs, online, style, text
from .core import Core, Song
from .desktop import SERVICE_KEYS, Hotkeys, PlayerButtons, VolumeBar, key_name, restyle, state_text
from .models import PACKS, SPEECH
from .parts import (
    ElideLabel, FlowWords, IconButton, SongWords, Toggle, WordCard, button, card_html, label,
)
from .style import P


def heading(content: str) -> QLabel:
    return label(content, 26, 700)


def panel() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("panel")
    box = QVBoxLayout(frame)
    box.setContentsMargins(18, 16, 18, 16)
    box.setSpacing(8)
    return frame, box


class Page(QWidget):
    def __init__(self, core: Core):
        super().__init__()
        self.core = core
        self.setObjectName("page")
        self.setAttribute(Qt.WA_StyledBackground)

    def refresh(self) -> None:
        """Вызывается, когда страницу открыли или данные изменились."""


# ---------- текст песни ----------

class LineRow(QWidget):
    def __init__(self, page: "LyricsPage", index: int, line: str):
        super().__init__()
        self.page, self.index = page, index
        self.words = FlowWords(23, 700)
        self.words.wordClicked.connect(lambda w, p: page.card.open(w, p, page.song, index))
        self.sound = label("", 14, muted=True, wrap=True)
        self.ru = label("", 15, muted=True, wrap=True)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addWidget(self.words)
        texts.addWidget(self.sound)
        texts.addWidget(self.ru)
        self.repeat = IconButton("repeat", "Повторить строку", lambda: page.core.replay_line(page.song, index), 30, "muted")
        self.save = IconButton("bookmark", "Сохранить фразу", self._save, 30, "muted")
        self.sync = IconButton("target", "Сейчас звучит эта строка: подвинуть весь текст под неё",
                               lambda: page.core.sync_line(page.song, index), 30, "muted")
        texts.setContentsMargins(0, 7, 12, 7)
        self.setLayout(texts)
        # Кнопки лежат поверх строки и не отнимают у неё ширину.
        self.tools = QFrame(self)
        self.tools.setObjectName("tools")
        tools = QHBoxLayout(self.tools)
        tools.setContentsMargins(3, 2, 3, 2)
        tools.setSpacing(0)
        for b in (self.sync, self.repeat, self.save):
            tools.addWidget(b)
        self.tools.hide()

    def enterEvent(self, _event) -> None:
        page = self.page
        timed = page.live() and bool(page.song.times)
        self.sync.setVisible(page.live() and bool(page.song.times or page.song.guide) and not page.song.heard)
        self.repeat.setVisible(timed and page.core.playback.can_seek)
        self.tools.adjustSize()
        self.tools.move(self.width() - self.tools.width() - 10, 4)
        self.tools.show()

    def leaveEvent(self, _event) -> None:
        self.tools.hide()

    def _save(self) -> None:
        self.page.core.add_phrase(self.page.song, self.index)
        self.save.set_icon("check", "accent")


class FocusView(QWidget):
    """Одна крупная строка посередине: перевод, её сложные слова и переход по строкам.

    В режиме «Пропуски» одно слово строки спрятано: его надо расслышать и выбрать из четырёх.
    """

    def __init__(self, page: "LyricsPage"):
        super().__init__()
        self.page = page
        self.index = -1
        self.counter = label("", 13, muted=True)
        self.line = FlowWords(36, 700, center=True)
        self.line.wordClicked.connect(self._word)
        self.sound = label("", 17, muted=True, wrap=True)
        self.ru = label("", 20, muted=True, wrap=True)
        self.words = label("", 16, wrap=True)
        self.words.setTextFormat(Qt.RichText)
        self.words.linkActivated.connect(lambda w: self._word(w, QCursor.pos()))
        for w in (self.counter, self.sound, self.ru, self.words):
            w.setAlignment(Qt.AlignCenter)
        self._quiz: tuple | None = None        # песня, к которой относятся ответы
        self.answers: dict[int, bool] = {}     # номер строки: угадано ли
        self.choices = QWidget()
        choices = QHBoxLayout(self.choices)
        choices.setContentsMargins(0, 0, 0, 0)
        choices.setSpacing(10)
        choices.addStretch()
        self.options: list[QPushButton] = []
        for n in range(4):
            b = button("", lambda n=n: self._choose(n))
            choices.addWidget(b)
            self.options.append(b)
        choices.addStretch()
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch()
        self.save = IconButton("bookmark", "Сохранить фразу", self._save, 40)
        self.repeat = IconButton("repeat", "Повторить строку", self._repeat, 40)
        self.loop = IconButton("loop", "", self._loop, 40)
        for b in (IconButton("up", "Предыдущая строка", lambda: self.step(-1), 40), self.repeat, self.loop, self.save,
                  IconButton("down", "Следующая строка", lambda: self.step(1), 40)):
            row.addWidget(b)
        row.addStretch()
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 0, 12, 24)
        box.setSpacing(14)
        box.addStretch(2)
        for w in (self.counter, self.line, self.sound, self.ru, self.choices, self.words):
            box.addWidget(w)
        box.addSpacing(10)
        box.addLayout(row)
        box.addStretch(3)

    def show_line(self, index: int) -> None:
        song = self.page.song
        if not song or not song.lines:
            return
        filled = [i for i, s in enumerate(song.lines) if s]
        self.index = index = max((i for i in filled if i <= index), default=filled[0])
        line = song.lines[index]
        self.counter.setText(f"{filled.index(index) + 1} из {len(filled)}")
        hidden = self._hidden(song, index) if self.page.core.store.get("view") == "gaps" else ""
        asking = bool(hidden) and index not in self.answers
        self.line.set_text(langs.hide(line, hidden) if asking else line, self.page.core.store.known(), song.lang)
        self.ru.setText(song.ru[index])
        sound = song.sound[index] if self.page.core.store.get("show_sound") and not asking else ""
        self.sound.setText(sound)
        self.sound.setVisible(bool(sound))
        self._ask(song, index, hidden, asking)
        here = [w for w in dict.fromkeys(langs.line_words(line, song.lang)) if langs.is_useful(w)] if not asking else []
        color, muted = P.accent.name(), P.muted.name()
        self.words.setText(" &nbsp;&nbsp; ".join(
            f"<a href='{w}' style='color:{color};text-decoration:none'>{w}</a>"
            f" <span style='color:{muted}'>{escape(song.words_ru.get(w, ''))}</span>" for w in here[:6]))
        can = self.page.live() and bool(song.times) and self.page.core.playback.can_seek
        self.repeat.setEnabled(can)
        self.loop.setEnabled(can)
        on = bool(self.page.core.loop)
        self.loop.set_icon("loop", "accent" if on else "text")
        self.loop.setToolTip("Отпустить строку" if on else "Повторять строку по кругу")
        saved = self.page.core.store.has_phrase(line)
        self.save.set_icon("check" if saved else "bookmark", "accent" if saved else "text")

    # --- пропуски ---
    def _hidden(self, song: Song, index: int) -> str:
        """Какое слово спрятать в этой строке. Пусто, если прятать нечего или не из чего выбирать."""
        quiz = (song.key, len(song.lines) if not song.heard else 0)
        if self._quiz != quiz:
            self._quiz, self.answers = quiz, {}
        useful = song.useful_words()
        here = [w for w in dict.fromkeys(langs.line_words(song.lines[index], song.lang)) if langs.is_useful(w)]
        return random.Random(f"{song.key}{index}").choice(here) if here and len(useful) >= 4 else ""

    def _ask(self, song: Song, index: int, hidden: str, asking: bool) -> None:
        self.choices.setVisible(asking)
        if self.page.core.store.get("view") != "gaps":
            return
        if self.answers:
            self.counter.setText(f"{self.counter.text()}  ·  угадано {sum(self.answers.values())} из {len(self.answers)}")
        self._answer = hidden
        if asking:
            chance = random.Random(f"{song.key}{index}options")
            others = [w for w in song.useful_words() if w != hidden and w not in langs.line_words(song.lines[index], song.lang)]
            shown = chance.sample(others, min(3, len(others))) + [hidden]
            chance.shuffle(shown)
            for b, word in zip(self.options, shown + [""] * 4):
                b.setText(word)
                b.setVisible(bool(word))

    def _choose(self, n: int) -> None:
        self.answers[self.index] = self.options[n].text() == self._answer
        right = self.answers[self.index]
        self.show_line(self.index)
        color = P.accent.name() if right else P.text.name()
        said = "Верно" if right else "Не угадал, здесь было"
        ru = escape(self.page.song.words_ru.get(self._answer, ""))
        self.words.setText(f"{said}: <a href='{escape(self._answer)}' style='color:{color};text-decoration:none'><b>{escape(self._answer)}</b></a>"
                           f" <span style='color:{P.muted.name()}'>{ru}</span>")

    def _loop(self) -> None:
        self.page.core.toggle_loop(self.page.song, self.index)
        self.show_line(self.index)

    def step(self, by: int) -> None:
        song = self.page.song
        filled = [i for i, s in enumerate(song.lines) if s]
        target = filled[max(0, min(len(filled) - 1, filled.index(self.index) + by))]
        self.page.core.stop_loop()
        if self.page.live() and song.times and self.page.core.playback.can_seek:
            self.page.core.replay_line(song, target)
        self.show_line(target)

    def _repeat(self) -> None:
        self.page.core.replay_line(self.page.song, self.index)

    def _save(self) -> None:
        self.page.core.add_phrase(self.page.song, self.index)
        self.show_line(self.index)

    def _word(self, word: str, point) -> None:
        self.page.card.open(word, point, self.page.song, self.index)


class LyricsPage(Page):
    def __init__(self, core: Core, card: WordCard):
        super().__init__(core)
        self.card = card
        self.song: Song | None = None
        self.archive: Song | None = None  # песня, открытая из архива
        self._built: tuple | None = None
        self._rows: dict[int, LineRow] = {}
        self._active = -1
        self._user_scrolled = 0.0

        self.cover = QLabel()
        self.title = ElideLabel(24, 700)
        self.title_ru = ElideLabel(15)
        self.artist = ElideLabel(14, muted=True)
        names = QVBoxLayout()
        names.setSpacing(2)
        names.addStretch()
        names.addWidget(self.title)
        names.addWidget(self.title_ru)
        names.addWidget(self.artist)
        names.addStretch()
        self.buttons = PlayerButtons(core, 40)
        self.volume = VolumeBar(core, 36, 84)
        self.star = IconButton("star", "В любимые песни", self._star, 40)
        self.back = button("К текущей песне", self.show_live, chip=True)
        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(self.cover)
        top.addLayout(names, 1)
        top.addWidget(self.back)
        top.addWidget(self.star)
        top.addLayout(self.buttons)
        top.addWidget(self.volume)

        self.views: dict[str, QPushButton] = {}
        self.bar = QWidget()
        bar = QHBoxLayout(self.bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)
        for view, name, tip in (("text", "Весь текст", "Все строки сразу"), ("focus", "Фокус", "Одна крупная строка"),
                                ("gaps", "Пропуски", "Угадай на слух спрятанное слово")):
            b = button(name, lambda v=view: self._view(v), chip=True)
            b.setCheckable(True)
            b.setToolTip(tip)
            bar.addWidget(b)
            self.views[view] = b
        self.wrong = button("Не та песня?", self._ask, chip=True)
        bar.addWidget(self.wrong)
        self.playlist = button("", self._playlist, chip=True)
        self.playlist.setToolTip("Все песни этого ролика")
        bar.addWidget(self.playlist)
        bar.addStretch()
        self.sync = QWidget()
        sync = QHBoxLayout(self.sync)
        sync.setContentsMargins(0, 0, 0, 0)
        sync.setSpacing(6)
        self.sync_name = label("Сдвиг текста", 13, muted=True)
        sync.addWidget(self.sync_name)
        for sign, by, tip in (("−0,5 с", -0.5, "Текст спешит: показывать строки позже"),
                              ("+0,5 с", 0.5, "Текст отстаёт: показывать строки раньше")):
            b = button(sign, lambda by=by: core.shift(by), chip=True)
            b.setToolTip(tip)
            sync.addWidget(b)
        bar.addWidget(self.sync)
        self.asking = False  # человек сам ищет песню

        self.hint = QWidget()
        hint = QHBoxLayout(self.hint)
        hint.setContentsMargins(0, 0, 0, 0)
        hint.setSpacing(10)
        self.note = label("", 13, muted=True, wrap=True)
        self.note_listen = button("", core.finder.allow_words, chip=True)
        self.note_translate = button("", self._offline, chip=True)
        hint.addWidget(self.note, 1)
        hint.addWidget(self.note_translate)
        hint.addWidget(self.note_listen)

        self.list = QWidget()
        self.rows_box = QVBoxLayout(self.list)
        self.rows_box.setContentsMargins(0, 8, 0, 240)
        self.rows_box.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.list)
        self.list.setObjectName("lines")
        self.scroll.verticalScrollBar().sliderPressed.connect(self._touched)
        self.scroll.wheelEvent = self._wheel
        self.glide = QPropertyAnimation(self.scroll.verticalScrollBar(), b"value", self)
        self.glide.setDuration(420)
        self.glide.setEasingCurve(QEasingCurve.OutCubic)

        self.message = label("", 17, 500, wrap=True)
        self.query = QLineEdit(placeholderText="Исполнитель – песня")
        self.query.returnPressed.connect(self._find)
        self.find = button("Найти", self._find, primary=True)
        self.cancel = button("Отмена", self._cancel)
        self.finder = QWidget()
        finder = QHBoxLayout(self.finder)
        finder.setContentsMargins(0, 0, 0, 0)
        finder.setSpacing(8)
        finder.addWidget(self.query, 1)
        finder.addWidget(self.find)
        finder.addWidget(self.cancel)
        self.listen = button("", core.finder.allow_words)
        self.action = button("", self._action, primary=True)
        empty = QWidget()
        empty_box = QVBoxLayout(empty)
        empty_box.setContentsMargins(0, 24, 0, 0)
        empty_box.setSpacing(16)
        empty_box.addWidget(self.message)
        empty_box.addWidget(self.finder)
        empty_box.addWidget(self.listen, 0, Qt.AlignLeft)
        empty_box.addWidget(self.action, 0, Qt.AlignLeft)
        empty_box.addStretch()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.scroll)
        self.stack.addWidget(empty)
        self.focus = FocusView(self)
        self.stack.addWidget(self.focus)

        self.side, side_box = panel()
        self.side.setFixedWidth(320)
        side_box.setContentsMargins(14, 14, 8, 10)
        side_box.addWidget(label("Слова из песни", 16, 700))
        self.words = SongWords(core, card)
        side_box.addWidget(self.words, 1)

        middle = QHBoxLayout()
        middle.setSpacing(20)
        middle.addWidget(self.stack, 1)
        middle.addWidget(self.side)
        box = QVBoxLayout(self)
        box.setContentsMargins(32, 26, 24, 20)
        box.setSpacing(14)
        box.addLayout(top)
        box.addWidget(self.bar)
        box.addWidget(self.hint)
        box.addLayout(middle, 1)

        core.lineChanged.connect(self._on_line)
        core.playbackChanged.connect(self._playback)
        core.modelChanged.connect(self._model)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.side.setFixedWidth(320 if self.width() > 780 else 250)
        self.sync_name.setVisible(self.width() > 860)  # в узком окне хватит кнопок

    def _playback(self) -> None:
        self.buttons.refresh()
        self.volume.refresh()
        if self.stack.currentWidget() is self.focus and self.song and self.song.state == "ready":
            self.focus.show_line(self.focus.index)

    def _offline(self) -> None:
        if self.song and self.core.pack_for(self.song):
            self.core.offline_translator(self.song.lang)

    def live(self) -> bool:
        return self.archive is None

    def show_live(self) -> None:
        self.archive = None
        self.refresh()

    def open_archive(self, song: Song) -> None:
        current = self.core.song
        self.archive = None if current and current.key == song.key else song
        self.core.reading = self.archive
        self.refresh()
        if self.archive and self.archive.state == "ready":
            self.core.translate(self.archive)  # песню могли сохранить, пока переводчик молчал

    def refresh(self) -> None:
        core = self.core
        song = self.archive or core.song
        if song is not self.song:
            self.asking = False
            self.query.clear()
            self.focus.index = -1
        self.song = song
        track = core.track if self.live() else None
        self.cover.setPixmap(style.rounded_cover(track.cover if track else b"", 72, 12))
        self.title.set_text(song.title if song else "Сейчас ничего не играет")
        self.title_ru.set_text(song.title_ru or song.title_draft if song else "")
        self.title_ru.setVisible(bool(song and (song.title_ru or song.title_draft)))
        self.artist.set_text(song.artist if song else "Включи песню в Яндекс Музыке, на YouTube или в другом плеере")
        ready = bool(song and song.state == "ready")
        fav = bool(song and core.store.is_fav_song(song.key))
        self.star.setVisible(ready and not song.heard)
        self.star.set_icon("star-on" if fav else "star", "accent" if fav else "text")
        self.star.setToolTip("Убрать из любимых" if fav else "В любимые песни")
        tracks = core.finder.tracks if self.live() else []
        self.bar.setVisible((ready or bool(tracks)) and not self.asking)
        for b in (*self.views.values(), self.wrong):
            b.setVisible(ready)
        self.views["gaps"].setVisible(ready and song.foreign)
        self.playlist.setVisible(bool(tracks))
        self.playlist.setText(f"Песня {core.finder.item + 1} из {len(tracks)}")
        self.buttons.refresh()
        view = core.store.get("view")
        if view == "gaps" and song and not song.foreign:
            view = "focus"  # в русской песне прятать нечего
        for name, chip in self.views.items():
            chip.setChecked(name == view)
        self.back.setVisible(not self.live())
        self.words.show_song(song)
        self.side.setVisible(ready and song.foreign and not self.asking and view != "gaps")  # там были бы ответы
        self.sync.setVisible(bool(self.live() and song and song.times and not song.heard))
        self._notes(song if ready and not self.asking else None)

        if self.asking or not ready:
            self.stack.setCurrentIndex(1)
            state = song.state if song else ""
            if self.asking:
                self.message.setText("Какая песня звучит на самом деле?")
            elif song and song.stage:
                self.message.setText(song.stage)
            elif state == "missing" and song.mix:
                self.message.setText("Песню узнать не удалось. Впиши, что сейчас звучит, или пусть программа "
                                     "сама записывает слова на слух.")
            elif state == "missing":
                self.message.setText("Текста этой песни в базе нет. Проверь название или впиши его сам.")
            else:
                self.message.setText(state_text(song) if song else
                                     "Текст появится здесь сам, как только заиграет песня.")
            self.finder.setVisible(self.asking or state == "missing")
            self.cancel.setVisible(self.asking)
            self.listen.setVisible(self.live() and state == "missing" and not self.asking and not core.finder.words_on())
            self._model()
            self.action.setVisible(not self.asking and state in ("", "error"))
            self.action.setText("Попробовать ещё раз" if state == "error" else f"Открыть {core.player_name}")
            return
        self._build(song)
        self.stack.setCurrentIndex(0 if view == "text" else 2)
        if view != "text":
            synced = self.live() and song.times
            self.focus.show_line(core.line if synced else max(0, self.focus.index))

    def _notes(self, song: Song | None) -> None:
        """Пояснение над текстом: откуда он и как подогнать его под музыку."""
        said, live = "", self.live()
        if not live:
            pass
        elif song and song.heard:
            said = "Записано на слух: возможны ошибки, неразборчивое пропускается. Строки появляются через несколько секунд."
        elif song and song.guide:
            said = song.note or "Неизвестно, когда песня началась."
            if not song.times:
                said += (" Слушаю, чтобы найти нужную строку." if self.core.finder.words_on() else
                         " Наведи на строку, которая звучит, и нажми на прицел.")
        pack = self.core.pack_for(song)
        silent = bool(song and song.foreign and song.waiting and not any(song.ru))
        if silent:
            said += " Онлайн-переводчики просят подождать: русский текст появится, когда они ответят."
        self.hint.setVisible(bool(said))
        self.note.setText(said.strip())
        self.note_translate.setVisible(bool(silent and pack and not pack.ready()))
        self.note_listen.setVisible(bool(live and song and song.guide and not song.times and not self.core.finder.words_on()))
        self._model()

    def _model(self) -> None:
        for b in (self.listen, self.note_listen):
            b.setText(SPEECH.label("Записывать слова на слух"))
            b.setEnabled(SPEECH.share is None)
        if pack := self.core.pack_for(self.song):
            self.note_translate.setText(pack.label("Переводить на компьютере"))
            self.note_translate.setEnabled(not pack.busy)

    def _playlist(self) -> None:
        finder, menu = self.core.finder, QMenu(self)
        for i, t in enumerate(finder.tracks):
            minutes, seconds = divmod(int(t["start"]), 60)
            action = menu.addAction(f"{minutes}:{seconds:02}   {t['artist']} – {t['title']}".replace("&", "&&"),
                                    lambda i=i: finder.jump(i))
            action.setCheckable(True)
            action.setChecked(i == finder.item)
            action.setEnabled(self.core.playback.can_seek)
        menu.exec(self.playlist.mapToGlobal(self.playlist.rect().bottomLeft()))

    def _view(self, view: str) -> None:
        self.core.store.set("view", view)
        self.refresh()
        if view == "text":
            self._on_line(self._active)

    def _star(self) -> None:
        if self.song:
            self.core.set_fav("songs", self.song.key, not self.core.store.is_fav_song(self.song.key))

    def _ask(self) -> None:
        self.asking = True
        self.query.setText("" if self.song.heard and not self.core.finder.tracks else f"{self.song.artist} – {self.song.title}")
        self.refresh()
        self.query.setFocus()
        self.query.selectAll()

    def _cancel(self) -> None:
        self.asking = False
        self.refresh()

    def _find(self) -> None:
        query, song = self.query.text().strip(), self.song
        if not query or not song:
            return
        self.find.setEnabled(False)
        self.find.setText("Ищу…")

        def done(found: bool) -> None:
            self.find.setEnabled(True)
            self.find.setText("Найти")
            if found:
                self.asking = False
                self._built = None
                self.refresh()
            else:
                self.message.setText("Не нашлось. Попробуй по-английски: исполнитель – песня.")
        self.core.find_song(song, query, done)

    def _action(self) -> None:
        if self.song:
            self.core.load_song(self.song)
            self.refresh()
        else:
            self.core.open_player()

    def _build(self, song: Song) -> None:
        built = (song.key, song.heard or tuple(song.lines), song.title)
        if built != self._built or any(i >= len(song.lines) for i in self._rows):
            self._built = built
            while self.rows_box.count():
                old = self.rows_box.takeAt(0).widget()
                if old:
                    old.hide()
                    old.deleteLater()
            self._rows = {}
            self.rows_box.addStretch()
            self._active = -1
            self.scroll.verticalScrollBar().setValue(0)
        for i, line in enumerate(song.lines):  # записанное на слух растёт, поэтому добавляем только новое
            if line and i not in self._rows:
                self._rows[i] = LineRow(self, i, line)
                self.rows_box.insertWidget(self.rows_box.count() - 1, self._rows[i])
        known = self.core.store.known()
        sounds = self.core.store.get("show_sound")
        for i, row in self._rows.items():
            row.words.set_text(song.lines[i], known, song.lang)
            row.sound.setText(song.sound[i] if sounds else "")
            row.sound.setVisible(bool(row.sound.text()))
            row.ru.setText(song.ru[i])
            row.ru.setVisible(bool(song.ru[i]))
        self._colors()
        if self.live():
            QTimer.singleShot(0, lambda: self._on_line(self.core.line))

    def _colors(self) -> None:
        dim = style.mix(P.bg, P.text, 0.42)
        synced = self.live() and self.song and self.song.times
        for i, row in self._rows.items():
            row.words.set_color(P.text if not synced or i == self._active else dim)

    def _on_line(self, index: int) -> None:
        if not self.live() or not self.song or self.song is not self.core.song or not self._rows:
            return
        while index >= 0 and index not in self._rows:
            index -= 1  # проигрыш: остаёмся на последней строке
        self._active = index
        if self.stack.currentWidget() is self.focus:
            self.focus.show_line(index)
            return
        self._colors()
        row = self._rows.get(index)
        if row and self.isVisible() and time.monotonic() - self._user_scrolled > 4:
            target = row.y() - self.scroll.viewport().height() // 3
            self.glide.stop()
            self.glide.setStartValue(self.scroll.verticalScrollBar().value())
            self.glide.setEndValue(max(0, target))
            self.glide.start()

    def _touched(self) -> None:
        self._user_scrolled = time.monotonic()
        self.glide.stop()

    def _wheel(self, event) -> None:
        self._touched()
        QScrollArea.wheelEvent(self.scroll, event)


# ---------- словарь и песни ----------

class RowDelegate(QStyledItemDelegate):
    """Строка списка: заголовок, подпись, звёздочка любимого и точки прогресса."""

    def sizeHint(self, _option, _index) -> QSize:
        return QSize(200, 60)

    def paint(self, painter: QPainter, option, index) -> None:
        title, subtitle, strength, fav = index.data(Qt.UserRole + 1)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(0, 2, -6, -2)
        if option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            painter.setPen(Qt.NoPen)
            painter.setBrush(P.raised if option.state & QStyle.State_Selected else P.surface)
            painter.drawRoundedRect(rect, 10, 10)
        inner = rect.adjusted(14, 8, -14, -8)
        room = inner.width() - (56 if strength is not None else 0) - 30
        painter.setPen(P.text)
        painter.setFont(style.font(15, 600))
        painter.drawText(inner, Qt.AlignTop | Qt.AlignLeft,
                         painter.fontMetrics().elidedText(title, Qt.ElideRight, room))
        painter.setPen(P.muted)
        painter.setFont(style.font(13))
        painter.drawText(inner, Qt.AlignBottom | Qt.AlignLeft,
                         painter.fontMetrics().elidedText(subtitle, Qt.ElideRight, room))
        if fav is not None:
            star = style.icon("star-on" if fav else "star", P.accent if fav else P.muted, 18)
            star.paint(painter, inner.right() - (74 if strength is not None else 18), inner.center().y() - 9, 18, 18)
        if strength is not None:
            painter.setPen(Qt.NoPen)
            for i in range(4):
                painter.setBrush(P.accent if i < strength else P.raised if not option.state
                                 & QStyle.State_Selected else P.surface)
                painter.drawEllipse(QRectF(inner.right() - 44 + i * 12, inner.center().y() - 3, 7, 7))
        painter.restore()


def star_hit(widget: QListWidget, item: QListWidgetItem, right: int) -> bool:
    """Попал ли щелчок по звёздочке, которая рисуется в right точках от правого края."""
    edge = widget.visualItemRect(item).right() - 6 - 14
    x = widget.viewport().mapFromGlobal(QCursor.pos()).x()
    return edge - right - 6 <= x <= edge - right + 26


def fill_list(widget: QListWidget, rows: list[tuple[str, str, int | None, dict]]) -> None:
    current = widget.currentItem().data(Qt.UserRole) if widget.currentItem() else None
    widget.blockSignals(True)
    widget.clear()
    for title, subtitle, strength, data in rows:
        item = QListWidgetItem(title)
        item.setData(Qt.UserRole, data)
        item.setData(Qt.UserRole + 1, (title, subtitle, strength, data.get("fav")))
        widget.addItem(item)
        if current and data["id"] == current["id"]:
            widget.setCurrentItem(item)
    if widget.count() and not widget.currentItem():
        widget.setCurrentRow(0)
    widget.blockSignals(False)


def make_list() -> QListWidget:
    widget = QListWidget()
    widget.setItemDelegate(RowDelegate(widget))
    widget.setMouseTracking(True)
    widget.setUniformItemSizes(True)
    widget.setVerticalScrollMode(QListWidget.ScrollPerPixel)
    return widget


class WordsPage(Page):
    def __init__(self, core: Core):
        super().__init__(core)
        self.mode = "words"
        self.item: dict | None = None
        self.search = QLineEdit(placeholderText="Найти слово, перевод или песню")
        self.search.textChanged.connect(lambda _t: self.refresh())
        self.tabs = {}
        tabs = QHBoxLayout()
        tabs.setSpacing(6)
        group = QButtonGroup(self)
        for mode, name in (("words", "Слова"), ("phrases", "Фразы")):
            b = button(name, lambda m=mode: self._switch(m), chip=True)
            b.setCheckable(True)
            group.addButton(b)
            tabs.addWidget(b)
            self.tabs[mode] = b
        self.tabs["words"].setChecked(True)
        self.only_fav = button("Любимые", self.refresh, chip=True)
        self.only_fav.setCheckable(True)
        tabs.addSpacing(8)
        tabs.addWidget(self.only_fav)
        tabs.addStretch()
        tabs.addWidget(IconButton("download", "Сохранить в CSV (подходит для Anki)", self._export, 36))

        self.list = make_list()
        self.list.currentItemChanged.connect(lambda item, _old: self._select(item))
        self.list.itemClicked.connect(self._clicked)
        self.empty = label("", 15, muted=True, wrap=True)

        left = QVBoxLayout()
        left.setSpacing(12)
        left.addLayout(tabs)
        left.addWidget(self.search)
        left.addWidget(self.empty)
        left.addWidget(self.list, 1)

        self.detail, box = panel()
        self.word = label("", 28, 700, wrap=True)
        self.ipa = label("", 14, muted=True)
        self.translation = QLineEdit()
        self.translation.setToolTip("Перевод можно поправить")
        self.translation.editingFinished.connect(self._edit)
        self.line = label("", 16, 600, wrap=True)
        self.line_ru = label("", 14, muted=True, wrap=True)
        self.source = label("", 13, muted=True, wrap=True)
        self.info = label("", 14, wrap=True)
        self.info.setTextFormat(Qt.RichText)
        actions = QHBoxLayout()
        actions.addWidget(IconButton("speaker", "Произнести", self._speak, 38, "accent"))
        self.star = IconButton("star", "В любимые", self._star, 38)
        actions.addWidget(self.star)
        actions.addStretch()
        actions.addWidget(IconButton("trash", "Удалить", self._delete, 38, "muted"))
        for w in (self.word, self.ipa, self.translation, self.line, self.line_ru, self.source, self.info):
            box.addWidget(w)
        box.addStretch()
        box.addLayout(actions)

        columns = QHBoxLayout()
        columns.setSpacing(20)
        columns.addLayout(left, 5)
        columns.addWidget(self.detail, 6)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(32, 26, 24, 24)
        outer.setSpacing(16)
        outer.addWidget(heading("Словарь"))
        outer.addLayout(columns, 1)

    def _switch(self, mode: str) -> None:
        self.mode = mode
        self.list.clear()
        self.refresh()

    def refresh(self) -> None:
        query, store, fav = self.search.text().strip(), self.core.store, self.only_fav.isChecked()
        if self.mode == "words":
            rows = [(w["word"], w["translation"], min(4, w["reps"]), w) for w in store.words(query, fav)]
        else:
            rows = [(p["line"], p["line_ru"] or p["song"], None, p) for p in store.phrases(query, fav)]
        fill_list(self.list, rows)
        self.empty.setVisible(not rows)
        self.empty.setText("Ничего не нашлось." if query else "Здесь будет то, что ты отметишь звёздочкой." if fav else {
            "words": "Пока пусто. Нажми плюсик у слова справа от текста песни, и оно появится здесь.",
            "phrases": "Пока пусто. Сохраняй строку закладкой или протяни мышкой по нескольким словам.",
        }[self.mode])
        self._select(self.list.currentItem())

    def _select(self, item: QListWidgetItem | None) -> None:
        self.item = data = item.data(Qt.UserRole) if item else None
        self.detail.setVisible(data is not None)
        if not data:
            return
        self.star.set_icon("star-on" if data["fav"] else "star", "accent" if data["fav"] else "text")
        is_word = self.mode == "words"
        self.word.setText(data["word"] if is_word else data["line"])
        info = data["info"] if is_word else {}
        self.ipa.setText(info.get("phonetic", ""))
        self.translation.setText(data["translation"] if is_word else "")
        self.line.setText(data["line"] if is_word else "")
        self.line_ru.setText(data["line_ru"])
        self.source.setText(data["song"])
        self.info.setText(card_html(info, examples=3) if info else "")
        for w in (self.ipa, self.line, self.line_ru, self.source, self.info):
            w.setVisible(bool(w.text()))
        self.translation.setVisible(is_word)

    def _clicked(self, item: QListWidgetItem) -> None:
        if star_hit(self.list, item, 74 if self.mode == "words" else 18):
            self._star()

    def _star(self) -> None:
        if self.item:
            self.core.set_fav(self.mode, self.item["id"], not self.item["fav"])

    def _edit(self) -> None:
        value = self.translation.text().strip()
        if self.item and self.mode == "words" and value and value != self.item["translation"]:
            self.core.store.set_translation(self.item["id"], value)
            self.core.wordsChanged.emit()

    def _speak(self) -> None:
        if self.item:
            is_word = self.mode == "words"
            self.core.speak(self.item["word" if is_word else "line"], "", self.item["info"].get("lang", "en") if is_word else "")

    def _delete(self) -> None:
        if self.item:
            delete = self.core.store.delete_word if self.mode == "words" else self.core.store.delete_phrase
            delete(self.item["id"])
            self.core.wordsChanged.emit()

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить словарь", "songlingo.csv", "CSV (*.csv)")
        if path:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                out = csv.writer(f)
                for w in self.core.store.words():
                    out.writerow([w["word"], w["translation"], w["line"], w["line_ru"], w["song"]])


class SongsPage(Page):
    def __init__(self, core: Core, open_song):
        super().__init__(core)
        self.open_song = open_song
        self.search = QLineEdit(placeholderText="Найти песню или исполнителя")
        self.search.textChanged.connect(lambda _t: self.refresh())
        self.only_fav = button("Любимые", self.refresh, chip=True)
        self.only_fav.setCheckable(True)
        self.list = make_list()
        self.list.itemClicked.connect(self._clicked)
        self.empty = label("Здесь будут все песни, которые ты слушал с SongLingo.", 15, muted=True, wrap=True)
        box = QVBoxLayout(self)
        box.setContentsMargins(32, 26, 24, 24)
        box.setSpacing(14)
        box.addWidget(heading("Песни"))
        find = QHBoxLayout()
        find.setSpacing(10)
        find.addWidget(self.search, 1)
        find.addWidget(self.only_fav)
        box.addLayout(find)
        box.addWidget(self.empty)
        box.addWidget(self.list, 1)

    def refresh(self) -> None:
        fav = self.only_fav.isChecked()
        songs = self.core.store.songs(self.search.text().strip(), fav)
        known = self.core.store.known()
        rows = []
        for s in songs:
            mine = len({w for line in s["lyrics"]["lines"] for w in text.words_of(line)} & known) if known else 0
            ru = s["lyrics"].get("title_ru")
            notes = [s["artist"], ru, f"слов в словаре: {mine}" if mine else "",
                     "" if s["lyrics"]["lines"] else "текста нет в базе"]
            rows.append((s["title"], "  ·  ".join(filter(None, notes)), None, s))
        fill_list(self.list, rows)
        self.empty.setVisible(not rows)
        self.empty.setText("Отмечай песни звёздочкой, и они соберутся здесь." if fav else
                           "Ничего не нашлось." if self.search.text().strip() else
                           "Здесь будут все песни, которые ты слушал с SongLingo.")

    def _clicked(self, item: QListWidgetItem) -> None:
        if star_hit(self.list, item, 18):
            row = item.data(Qt.UserRole)
            self.core.set_fav("songs", row["key"], not row["fav"])
        else:
            self._open(item)

    def _open(self, item: QListWidgetItem) -> None:
        row = item.data(Qt.UserRole)
        song = Song(row["key"], row["artist"], row["title"], row["duration"])
        song.fill(row)
        self.open_song(song)


# ---------- тренировка ----------

def gap_line(line: str, word: dict) -> str | None:
    """Строка песни с пропуском на месте слова."""
    for match in text.WORD.finditer(line):
        if text.normalize(match.group()) in (word["form"], word["word"]):
            return line[:match.start()] + "_____" + line[match.end():]
    return None


def same_answer(typed: str, word: dict) -> bool:
    typed = re.sub(r"\s+", " ", typed.replace("’", "'")).strip().lower()
    return typed in (word["form"], word["word"])


class TrainPage(Page):
    """Слова, которым пора повториться. Новое — выбор, затем пропуск в строке, затем карточка."""

    def __init__(self, core: Core):
        super().__init__(core)
        self.queue: list[dict] = []
        self.word: dict | None = None
        self.right = self.total = self.done = 0

        self.counter = label("", 14, muted=True)
        top = QHBoxLayout()
        top.addWidget(heading("Тренировка"))
        top.addStretch()
        top.addWidget(self.counter)

        frame, self.box = panel()
        self.box.setContentsMargins(32, 30, 32, 28)
        self.box.setSpacing(12)
        self.hint = label("", 14, muted=True, wrap=True)
        self.question = label("", 30, 700, wrap=True)
        self.context = label("", 16, muted=True, wrap=True)
        self.answer = label("", 20, 600, wrap=True)
        self.answer.setProperty("accent", True)
        self.input = QLineEdit(placeholderText="Впиши слово из песни")
        self.input.returnPressed.connect(self._typed)
        self.options = QWidget()
        grid = QGridLayout(self.options)
        grid.setContentsMargins(0, 6, 0, 0)
        grid.setSpacing(10)
        self.option_buttons: list[QPushButton] = []
        for i in range(4):
            b = button("")
            b.setMinimumHeight(48)
            b.clicked.connect(lambda _=False, n=i: self._chosen(n))
            grid.addWidget(b, i // 2, i % 2)
            self.option_buttons.append(b)
        self.actions = QWidget()
        actions = QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 6, 0, 0)
        actions.setSpacing(10)
        self.main = button("", self._main_action, primary=True)
        self.forgot = button("Забыл", lambda: self._grade(0))
        self.hard = button("С трудом", lambda: self._grade(1))
        self.good = button("Помню", lambda: self._grade(2), primary=True)
        self.sound = IconButton("speaker", "Произнести", self._speak, 40)
        for b in (self.main, self.forgot, self.hard, self.good):
            actions.addWidget(b)
        actions.addStretch()
        actions.addWidget(self.sound)
        for w in (self.hint, self.question, self.context, self.answer, self.input, self.options, self.actions):
            self.box.addWidget(w)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(32, 26, 24, 24)
        outer.setSpacing(16)
        outer.addLayout(top)
        outer.addWidget(frame)
        outer.addStretch()

    def refresh(self) -> None:
        if self.word is None:
            self._home()

    def _show(self, *visible: QWidget) -> None:
        for w in (self.hint, self.context, self.answer, self.input, self.options,
                  self.main, self.forgot, self.hard, self.good, self.sound):
            w.setVisible(w in visible)

    def _home(self) -> None:
        due, total = self.core.store.due_count(), len(self.core.store.words())
        self.word = None
        self.counter.setText("")
        if self.total:
            self.question.setText(f"Верно {self.right} из {self.total}")
            self.context.setText("Забытые слова вернутся через 10 минут, остальные позже.")
        elif due:
            self.question.setText(f"Слов на сегодня: {due}")
            self.context.setText("Слова приходят вместе со строками песен, из которых ты их взял.")
        else:
            self.question.setText("На сегодня всё" if total else "Словарь пока пуст")
            self.context.setText("Новые слова можно добавить прямо из текста песни.")
        self.main.setText("Продолжить" if self.total else "Начать")
        self._show(self.context, *([self.main] if due else []))

    def _main_action(self) -> None:
        if self.word is None:
            self.queue = self.core.store.due(20)
            self.right = self.done = 0
            self.total = len(self.queue)
            self._next()
        elif self.kind == "card" and not self.answer.isVisible():
            self.answer.setText(self.word["translation"])
            self._show(self.answer, self.context, self.forgot, self.hard, self.good, self.sound)
            self.good.setFocus()
        elif self.kind == "gap" and not self.answer.isVisible():
            self._typed()
        else:
            self._next()

    def _next(self) -> None:
        if not self.queue:
            self._home()
            self.total = 0
            return
        self.word = word = self.queue.pop(0)
        self.done += 1
        self.counter.setText(f"{self.done} из {self.total}")
        others = list({w["translation"] for w in self.core.store.words()} - {word["translation"]})
        gap = gap_line(word["line"] or "", word)
        if word["reps"] == 0 and len(others) >= 3:
            self.kind = "choice"
            self.hint.setText("Выбери перевод")
            self.question.setText(word["word"])
            self.context.setText(word["line"])
            options = random.sample(others, 3) + [word["translation"]]
            random.shuffle(options)
            for b, option in zip(self.option_buttons, options):
                b.setText(option)
                self._mark(b, "")
                b.setEnabled(True)
            self._show(self.hint, self.options, self.sound, *([self.context] if word["line"] else []))
        elif word["reps"] == 1 and gap:
            self.kind = "gap"
            self.hint.setText(f"Впиши пропущенное слово: {word['translation']}")
            self.question.setText(gap)
            self.context.setText(word["line_ru"])
            self.input.clear()
            self.input.setEnabled(True)
            self.main.setText("Проверить")
            self._show(self.hint, self.context, self.input, self.main)
            self.input.setFocus()
        else:
            self.kind = "card"
            self.hint.setText("Вспомни перевод")
            self.question.setText(word["word"])
            self.context.setText(word["line"])
            self.main.setText("Показать перевод")
            self._show(self.hint, self.main, self.sound, *([self.context] if word["line"] else []))
            self.main.setFocus()

    @staticmethod
    def _mark(b: QPushButton, state: str) -> None:
        b.setProperty("state", state)
        b.style().unpolish(b)
        b.style().polish(b)

    def _finish(self, ok: bool) -> None:
        self.right += ok
        self.core.store.review(self.word, 2 if ok else 0)
        self.main.setText("Дальше")
        self.main.show()
        self.sound.show()
        self.main.setFocus()

    def _chosen(self, index: int) -> None:
        right = self.word["translation"]
        for i, b in enumerate(self.option_buttons):
            b.setEnabled(False)
            if b.text() == right:
                self._mark(b, "right")
            elif i == index:
                self._mark(b, "wrong")
        self._finish(self.option_buttons[index].text() == right)

    def _typed(self) -> None:
        if self.answer.isVisible():
            self._next()
            return
        ok = same_answer(self.input.text(), self.word)
        self.input.setEnabled(False)
        self.answer.setText("Верно" if ok else f"Правильно: {self.word['form']}")
        self.answer.show()
        self.question.setText(self.word["line"])
        self._finish(ok)

    def _grade(self, grade: int) -> None:
        self.right += grade > 0
        self.core.store.review(self.word, grade)
        self._next()

    def _speak(self) -> None:
        if self.word:
            self.core.speak(self.word["word"], self.word["info"].get("audio", ""), self.word["info"].get("lang", "en"))


# ---------- настройки ----------

class Swatch(QAbstractButton):
    """Миниатюра темы её собственными цветами."""

    def __init__(self, name: str, colors: dict[str, str]):
        super().__init__()
        self.name, self.colors = name, colors
        self.setCheckable(True)
        self.setAccessibleName(name)
        self.setFixedSize(106, 84)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, _event) -> None:
        c = {k: QColor(v) for k, v in self.colors.items()}
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        painter.setPen(QPen(P.accent if self.isChecked() else P.raised, 2))
        painter.setBrush(c["bg"])
        painter.drawRoundedRect(rect, 12, 12)
        painter.setPen(Qt.NoPen)
        for color, box in ((c["accent"], QRectF(14, 16, 46, 7)), (c["muted"], QRectF(14, 29, 66, 5))):
            painter.setBrush(color)
            painter.drawRoundedRect(box, 2.5, 2.5)
        painter.setPen(c["text"])
        painter.setFont(style.font(13, 600))
        painter.drawText(rect.adjusted(12, 0, -8, -9), Qt.AlignBottom | Qt.AlignLeft, self.name)


class KeyButton(QPushButton):
    """Нажми и набери сочетание: запоминается физическая клавиша, поэтому раскладка не важна."""

    def __init__(self, core: Core, hotkeys: Hotkeys, name: str):
        super().__init__(key_name(core.store.get(name)))
        self.core, self.hotkeys, self.name, self.waiting = core, hotkeys, name, False
        self.setProperty("chip", True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumWidth(170)
        self.clicked.connect(self._wait)

    def _wait(self) -> None:
        self.waiting = True
        self.hotkeys.release()  # иначе прежние сочетания перехватят нажатие
        self.setText("Нажми сочетание…")
        self.setFocus()

    def _done(self, content: str = "") -> None:
        self.waiting = False
        self.hotkeys.assign_all(self.core.store)
        self.setText(content or key_name(self.core.store.get(self.name)))
        self.core.widgetChanged.emit()  # подсказки с сочетанием

    def focusOutEvent(self, event) -> None:
        if self.waiting:
            self._done()
        super().focusOutEvent(event)

    def event(self, event) -> bool:
        if self.waiting and event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress):
            event.accept()  # Tab, пробел и стрелки тоже наши, а не для перехода между кнопками
            if event.type() == QEvent.KeyPress:
                self._pressed(event)
            return True
        return super().event(event)

    def _pressed(self, event) -> None:
        code, held = event.nativeVirtualKey(), event.modifiers()
        mods = sum(bit for bit, flag in ((2, Qt.ControlModifier), (1, Qt.AltModifier), (4, Qt.ShiftModifier))
                   if held & flag)
        if event.key() == Qt.Key_Escape:
            self._done()
        elif not mods and code in (0x08, 0x2E):  # Backspace или Delete без Ctrl и Alt
            self.core.store.set(self.name, None)
            self._done()
        elif code in SERVICE_KEYS:
            pass  # пока зажаты только Ctrl, Alt или Shift
        elif not mods & 3:
            self.setText("Нужен Ctrl или Alt")
        else:
            others = [n for n, _ in self.hotkeys.actions if n != self.name]
            if any(self.core.store.get(n) == [mods, code] for n in others) or not self.hotkeys.assign(self.name, [mods, code]):
                self._done(f"{key_name([mods, code])} занято")
            else:
                self.core.store.set(self.name, [mods, code])
                self._done()


class SettingsPage(Page):
    def __init__(self, core: Core, hotkeys: Hotkeys):
        super().__init__(core)
        store = core.store
        body = QWidget()
        body.setObjectName("page")
        box = QVBoxLayout(body)
        box.setContentsMargins(32, 26, 24, 24)
        box.setSpacing(14)
        box.addWidget(heading("Настройки"))

        look, look_box = panel()
        look_box.addWidget(label("Внешний вид", 16, 700))
        swatches = QHBoxLayout()
        swatches.setSpacing(5)
        group = QButtonGroup(self)
        for name, colors in style.THEMES.items():
            s = Swatch(name, colors)
            s.setChecked(name == store.get("theme"))
            s.clicked.connect(lambda _=False, n=name: self._set("theme", n, core.styleChanged))
            group.addButton(s)
            swatches.addWidget(s)
        swatches.addStretch()
        look_box.addLayout(swatches)
        self._toggle(look_box, "Цвет акцента из обложки", "Подстраивается под каждую песню",
                     "cover_accent", core.styleChanged)
        box.addWidget(look)

        widget, widget_box = panel()
        widget_box.addWidget(label("Виджет", 16, 700))
        self.widget_toggle = self._toggle(widget_box, "Показывать виджет", "Сам не появляется: включи здесь, у часов или клавишами",
                                          "widget", core.widgetChanged)
        self.top_toggle = self._row(
            widget_box, "Поверх всех окон", "Если выключить, другие окна могут закрывать виджет",
            Toggle(store.get("widget_mode") == "top",
                   lambda on: self._set("widget_mode", "top" if on else "desktop", core.widgetChanged)))
        self._slider(widget_box, "Размер", "scale", 80, 150)
        self._slider(widget_box, "Непрозрачность", "opacity", 40, 100)
        box.addWidget(widget)

        keys, keys_box = panel()
        keys_box.addWidget(label("Горячие клавиши", 16, 700))
        keys_box.addWidget(label("Работают в любой программе. Нажми на кнопку и набери сочетание с Ctrl или Alt: подойдут буквы, "
                                 "цифры, знаки и F1–F12. Убрать сочетание: Delete.", 13, muted=True, wrap=True))
        for title, name in (("Показать или скрыть виджет", "widget_key"), ("Играть или пауза", "play_key"),
                            ("Повторить строку", "repeat_key"), ("Сохранить фразу", "save_key")):
            self._row(keys_box, title, "", KeyButton(core, hotkeys, name))
        box.addWidget(keys)

        tongues, tongues_box = panel()
        tongues_box.addWidget(label("Перевод", 16, 700))
        self.offline = button("", core.offline_translator, chip=True)
        self._row(tongues_box, "Запасной переводчик", "Английский без интернета, когда онлайн-переводчик просит подождать",
                  self.offline)
        self.offline_other = button("", self._languages, chip=True)
        self._row(tongues_box, "Другие языки без интернета", "Корейский, японский, китайский, испанский, французский, немецкий, "
                  "итальянский. Онлайн переводятся и остальные", self.offline_other)
        self._toggle(tongues_box, "Чтение латиницей", "Под строками на корейском и китайском", "show_sound", core.songChanged)
        box.addWidget(tongues)

        other, other_box = panel()
        other_box.addWidget(label("Поведение", 16, 700))
        self._toggle(other_box, "Пауза, пока смотрю слово", "Песня продолжится, когда карточка закроется",
                     "pause_on_word")
        self._row(other_box, "YouTube и другие плееры", "Браузер, Spotify и прочие. Показывается тот, что сейчас играет",
                  Toggle(store.get("any_player"), self._any_player))
        self._toggle(other_box, "Узнавать песни по звуку", "Для сборников и роликов без понятного названия. "
                     "Звук остаётся на компьютере, отправляется только его отпечаток", "by_sound")
        self.words_toggle = self._row(
            other_box, "Записывать слова на слух", f"Если текста песни нет нигде. Один раз скачает {SPEECH.mb} МБ",
            Toggle(store.get("by_words"), self._by_words))
        core.modelChanged.connect(self.refresh)
        self._row(other_box, "Запускать вместе с Windows", "Сразу в трей, без окна",
                  Toggle(store.get("autostart"), core.set_autostart))
        self.shortcut = button("Создать", self._shortcut, chip=True)
        self._row(other_box, "Ярлык на рабочем столе", "", self.shortcut)
        box.addWidget(other)

        about, about_box = panel()
        about_box.addWidget(label(f"SongLingo {VERSION}", 16, 700))
        self.update_button = button("Проверить", self._update, chip=True)
        self._row(about_box, "Новая версия", "Словарь при обновлении сохраняется", self.update_button)
        self._toggle(about_box, "Сообщать о новых версиях", "Раз в день спрашивает у GitHub номер последней", "check_updates")
        core.updateFound.connect(self._update_state)
        box.addWidget(about)
        box.addStretch()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

    def refresh(self) -> None:
        for toggle, value in ((self.widget_toggle, self.core.store.get("widget")),
                              (self.top_toggle, self.core.store.get("widget_mode") == "top"),
                              (self.words_toggle, self.core.store.get("by_words"))):
            toggle.blockSignals(True)
            toggle.setChecked(value)
            toggle.blockSignals(False)
            toggle.update()
        english, busy = PACKS["en"], next((p for code, p in PACKS.items() if code != "en" and p.models[0].share is not None), None)
        self.offline.setText("Готов" if english.ready() else english.label("Включить"))
        self.offline.setEnabled(not english.busy and not english.ready())
        ready = sum(p.ready() for code, p in PACKS.items() if code != "en")
        self.offline_other.setText(busy.label("") if busy else f"Готово: {ready}" if ready else "Выбрать")

    def _languages(self) -> None:
        menu = QMenu(self)
        for code, pack in PACKS.items():
            if code != "en":
                name = langs.NAMES[code]
                action = menu.addAction(f"{name}: готов" if pack.ready() else pack.label(name),
                                        lambda code=code: self.core.offline_translator(code))
                action.setEnabled(not pack.ready() and not pack.busy)
        menu.exec(self.offline_other.mapToGlobal(self.offline_other.rect().bottomLeft()))

    def _update_state(self) -> None:
        self.update_button.setText(f"Скачать {self.core.newer}" if self.core.newer else "Проверить")

    def _update(self) -> None:
        if self.core.newer:
            webbrowser.open(online.RELEASES)
            return

        def done(version: str | None) -> None:
            self.update_button.setEnabled(True)
            self.update_button.setText("GitHub не ответил" if version is None else f"Скачать {version}" if version else "Стоит последняя")
        self.update_button.setEnabled(False)
        self.update_button.setText("Проверяю…")
        self.core.look_for_update(done)

    def _set(self, key: str, value, signal=None) -> None:
        self.core.store.set(key, value)
        if signal:
            signal.emit()

    @staticmethod
    def _row(box: QVBoxLayout, title: str, note: str, control: QWidget) -> QWidget:
        row = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addWidget(label(title, 14, 500))
        if note:
            hint = label(note, 13, muted=True, wrap=True)
            hint.setMinimumWidth(120)  # иначе в узком окне строка не переносится, а уезжает вбок
            texts.addWidget(hint)
        row.addLayout(texts, 1)
        row.addWidget(control)
        box.addSpacing(4)
        box.addLayout(row)
        control.setAccessibleName(title)
        return control

    def _toggle(self, box, title: str, note: str, key: str, signal=None) -> QWidget:
        return self._row(box, title, note,
                         Toggle(self.core.store.get(key), lambda on: self._set(key, on, signal)))

    def _slider(self, box, title: str, key: str, low: int, high: int) -> None:
        slider = QSlider(Qt.Horizontal)
        slider.setRange(low, high)
        slider.setValue(self.core.store.get(key))
        slider.setFixedWidth(200)
        slider.valueChanged.connect(lambda v: self._set(key, v, self.core.styleChanged))
        self._row(box, title, "", slider)

    def _by_words(self, on: bool) -> None:
        if on:
            self.core.finder.allow_words()
        else:
            self._set("by_words", False, self.core.songChanged)

    def _any_player(self, on: bool) -> None:
        self._set("any_player", on)
        self.core.media.any_player = on

    def _shortcut(self) -> None:
        self.core.make_shortcut("Desktop", lambda _r: self.shortcut.setText("Готово"))


# ---------- окно ----------

class MainWindow(QWidget):
    PAGES = (("now", "lyrics", "Сейчас играет"), ("words", "book", "Словарь"), ("train", "cards", "Тренировка"),
             ("songs", "disc", "Песни"), ("settings", "settings", "Настройки"))

    def __init__(self, core: Core, card: WordCard, hotkeys: Hotkeys):
        super().__init__()
        self.core = core
        self.setObjectName("root")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle("SongLingo")
        self.setWindowIcon(QIcon(str(style.ASSETS / "logo.ico")))
        self.resize(1080, 700)
        self.setMinimumSize(860, 540)
        self.setFocusPolicy(Qt.StrongFocus)  # чтобы фокус не прыгал на первую кнопку

        self._widget_shown = None
        self.lyrics = LyricsPage(core, card)
        self.pages: dict[str, Page] = {
            "now": self.lyrics, "words": WordsPage(core), "train": TrainPage(core),
            "songs": SongsPage(core, self._open_song), "settings": SettingsPage(core, hotkeys)}
        self.stack = QStackedWidget()
        side = QWidget()
        side.setObjectName("side")
        side.setAttribute(Qt.WA_StyledBackground)
        side.setFixedWidth(200)
        side_box = QVBoxLayout(side)
        side_box.setContentsMargins(12, 18, 12, 14)
        side_box.setSpacing(4)
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 0, 14)
        brand.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(style.logo(28))
        brand.addWidget(mark)
        brand.addWidget(label("SongLingo", 16, 700), 1)
        side_box.addLayout(brand)
        self.nav: dict[str, QPushButton] = {}
        group = QButtonGroup(self)
        for name, icon_name, title in self.PAGES:
            b = button(title, lambda n=name: self.open_page(n))
            b.setProperty("nav", True)
            b.setCheckable(True)
            b.setIconSize(QSize(20, 20))
            group.addButton(b)
            if name == "settings":
                side_box.addStretch()
                self.widget_button = button("Виджет", core.toggle_widget)
                self.widget_button.setProperty("nav", True)
                self.widget_button.setIconSize(QSize(20, 20))
                side_box.addWidget(self.widget_button)
            side_box.addWidget(b)
            self.nav[name] = b
            self.stack.addWidget(self.pages[name])

        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(side)
        box.addWidget(self.stack, 1)

        core.songChanged.connect(self._refresh)
        core.wordsChanged.connect(self._refresh)
        core.widgetChanged.connect(self._refresh)
        core.widgetChanged.connect(lambda: QTimer.singleShot(0, self._widget_state))  # сначала пусть сменится сам виджет
        self._looking = QTimer(self, interval=700)  # виджет могли закрыть или открыть другие окна
        self._looking.timeout.connect(lambda: self.isVisible() and self._widget_state())
        self._looking.start()
        core.styleChanged.connect(self.apply_style)
        self.nav["now"].setChecked(True)
        self.setFocus()
        self.apply_style()

    def apply_style(self) -> None:
        for name, icon_name, _title in self.PAGES:
            self.nav[name].setIcon(style.icon(icon_name, P.text if self.nav[name].isChecked() else P.muted))
        self._widget_state()
        restyle(self)
        self._title_bar()
        self._refresh()

    def _widget_state(self) -> None:
        on = self.core.store.get("widget") and self.core.widget_seen()
        if self._widget_shown == (on, P.accent.name(), P.muted.name(), self.core.store.get("widget_key")):
            return
        self._widget_shown = (on, P.accent.name(), P.muted.name(), self.core.store.get("widget_key"))
        self.widget_button.setIcon(style.icon("widget", P.accent if on else P.muted))
        self.widget_button.setText("Скрыть виджет" if on else "Показать виджет")
        self.widget_button.setToolTip(key_name(self.core.store.get("widget_key")))

    def _title_bar(self) -> None:
        """Заголовок окна в цвет темы (Windows 11)."""
        dwm, hwnd = ctypes.windll.dwmapi, int(self.winId())
        color = P.surface.red() | P.surface.green() << 8 | P.surface.blue() << 16
        for attribute, value in ((20, int(P.dark)), (35, color)):
            dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(ctypes.c_int(value)), 4)

    def _refresh(self) -> None:
        if self.isVisible():
            self.stack.currentWidget().refresh()

    def _open_song(self, song: Song) -> None:
        self.lyrics.open_archive(song)
        self.open_page("now")

    def open_page(self, name: str) -> None:
        if name == "now" and self.stack.currentWidget() is self.lyrics and self.isVisible():
            self.lyrics.archive = None
        self.nav[name].setChecked(True)
        self.stack.setCurrentWidget(self.pages[name])
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        self.apply_style()

    def closeEvent(self, event) -> None:
        event.ignore()  # живём в трее
        self.hide()
        if not self.core.store.get("tray_hint"):
            self.core.store.set("tray_hint", True)
            self.core.notify.emit("SongLingo работает дальше", "Иконка у часов. Выйти совсем: правая кнопка, «Выйти».")
