"""То, что живёт на рабочем столе: виджет, меню у часов и иконка в трее."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QEasingCurve, QPoint, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QCursor, QFontMetrics, QGuiApplication, QIcon, QPainter
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMenu, QSlider, QSystemTrayIcon, QToolTip, QVBoxLayout, QWidget,
)

from . import place, style
from .core import Core, Song
from .countdown import Countdown
from .parts import Card, ElideLabel, FlowWords, IconButton, SongWords, WordCard, button, label
from .style import P

USER = ctypes.WinDLL("user32")
USER.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
USER.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
USER.WindowFromPoint.argtypes, USER.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
USER.GetAncestor.argtypes, USER.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
TOPMOST, NOT_TOPMOST, NO_SIZE, NO_MOVE, NO_ACTIVATE, GA_ROOT = -1, -2, 1, 2, 0x10, 2

FADES = (("off", "Всегда виден"), ("dim", "Полупрозрачный"), ("hide", "Невидимый"))

STATE_TEXT = {
    "loading": "Ищу текст песни…",
    "missing": "Для этой песни текста нет в базе.",
    "error": "Текст не загрузился. Проверь интернет.",
}


def state_text(song: Song) -> str:
    if song.stage:
        return song.stage
    if song.state == "missing" and song.mix:
        return "Песню узнать не удалось. Открой SongLingo: можно вписать название или записывать слова на слух."
    return STATE_TEXT[song.state]


def restyle(root: QWidget) -> None:
    for b in root.findChildren(IconButton):
        b.restyle()
    root.update()


class Progress(QWidget):
    def __init__(self, core: Core):
        super().__init__()
        self.core = core
        self.setFixedHeight(3)
        core.tick.connect(self._tick)
        self._share = 0.0

    def _tick(self, position: float) -> None:
        track = self.core.track
        share = min(1.0, position / track.duration) if track and track.duration else 0.0
        if abs(share - self._share) * self.width() >= 0.5:
            self._share = share
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), P.raised)
        painter.fillRect(0, 0, round(self.width() * self._share), self.height(), P.accent)


class PlayerButtons(QHBoxLayout):
    def __init__(self, core: Core, size: int = 32):
        super().__init__()
        self.core = core
        self.setSpacing(2)
        self.shuffle = IconButton("shuffle", "", core.toggle_shuffle, size, "muted")
        self.addWidget(self.shuffle)
        self.toggle = IconButton("play", "Играть или пауза", lambda: core.command("toggle"), size)
        self.addWidget(IconButton("prev", "Предыдущая песня", lambda: core.command("prev"), size))
        self.addWidget(self.toggle)
        self.addWidget(IconButton("next", "Следующая песня", lambda: core.command("next"), size))
        self.refresh()

    def refresh(self) -> None:
        self.toggle.set_icon("pause" if self.core.playback.playing else "play")
        on = bool(self.core.shuffle)
        can = self.core.can_shuffle()
        self.shuffle.setEnabled(can)  # не прячем: иначе соседние кнопки сдвигались бы от плеера к плееру
        self.shuffle.set_icon("shuffle", "accent" if on else "muted")
        self.shuffle.setToolTip("Этот плеер не даёт перемешивать песни отсюда" if not can else
                                "Играть по порядку" if on else "Перемешать песни")


class VolumeBar(QWidget):
    """Громкость плеера, а не всего компьютера. Пока плеер не звучал, ползунка нет: Windows о нём ещё не знает."""

    def __init__(self, core: Core, size: int = 32, width: int = 0):
        super().__init__()
        self.core, self._loud = core, 50
        self.mute = IconButton("speaker", "", self._mute, size, "muted")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setAccessibleName("Громкость")
        self.slider.setFocusPolicy(Qt.TabFocus)
        if width:
            self.slider.setFixedWidth(width)
        self.slider.valueChanged.connect(self._moved)
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        box.addWidget(self.mute)
        box.addWidget(self.slider, 1)
        self._poll = QTimer(self, interval=1000)  # громкость могли поменять в самом плеере или в микшере
        self._poll.timeout.connect(self.refresh)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self._poll.start()

    def hideEvent(self, event) -> None:
        self._poll.stop()
        super().hideEvent(event)

    def refresh(self) -> None:
        if self.slider.isSliderDown():
            return
        value = self.core.get_volume()
        for w in (self.mute, self.slider):
            w.setEnabled(value is not None)
        self._show(value or 0)

    def _show(self, value: int) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(value)
        self.slider.blockSignals(False)
        known = self.slider.isEnabled()
        self.mute.set_icon("speaker" if value else "mute")
        self.mute.setToolTip("Включи песню, и здесь можно будет менять её громкость" if not known else
                             "Выключить звук плеера" if value else "Вернуть звук")
        self.slider.setToolTip(f"Громкость плеера: {value}%" if known else "")

    def _moved(self, value: int) -> None:
        self.core.set_volume(value)
        self._show(value)

    def _mute(self) -> None:
        value = self.slider.value()
        if value:
            self._loud = value
        self._moved(0 if value else self._loud)

    def wheelEvent(self, event) -> None:
        if self.slider.isEnabled():
            self.slider.setValue(self.slider.value() + (5 if event.angleDelta().y() > 0 else -5))
        event.accept()


class VolumePopup(Card):
    """Ползунок громкости, который открывается из виджета."""

    def __init__(self, core: Core):
        super().__init__(Qt.Popup, radius=12)
        box = QHBoxLayout(self)
        box.setContentsMargins(8, 6, 14, 6)
        self.bar = VolumeBar(core, 30, 150)
        box.addWidget(self.bar)

    def open(self, button: QWidget) -> None:
        self.bar.mute.restyle()
        self.adjustSize()
        self.place(button.mapToGlobal(QPoint(0, button.height() + 4)), above=button.height() + 8)
        self.show()


class Verse(QWidget):
    """Место для строки и перевода. Его высота не меняется: длинной строке уменьшаем шрифт, а не раздвигаем виджет."""
    HEIGHT, LINE, SOUND, RU, GAP = 96, 22, 13, 15, 3
    STEPS = (1.0, 0.92, 0.85, 0.78, 0.71, 0.64, 0.57, 0.5)

    def __init__(self, core: Core):
        super().__init__()
        self.scale = 1.0
        self.line = FlowWords(self.LINE, 700)
        self.sound = label("", self.SOUND, muted=True, wrap=True)
        self.ru = label("", self.RU, muted=True, wrap=True)
        self.player = button("", core.open_player, chip=True)
        self.countdown = Countdown(core)
        for w in (self.line, self.sound, self.ru, self.player, self.countdown):
            w.setParent(self)
        self.player.hide()
        self.countdown.hide()
        self._sizes: dict[QWidget, int] = {}

    def set_scale(self, scale: float) -> None:
        self.scale = self.countdown.scale = scale
        self.setFixedHeight(round(self.HEIGHT * scale))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.countdown.setGeometry(self.rect())
        self.arrange()

    def show_text(self, line: str, ru: str, sound: str, known: set[str], lang: str) -> None:
        self.countdown.hide()
        self.line.set_text(line, known, lang)
        self.sound.setText(sound)
        self.ru.setText(ru)
        self.arrange()

    def show_countdown(self, *what) -> None:
        for w in (self.line, self.sound, self.ru, self.player):
            w.hide()
        self.countdown.begin(*what)
        self.countdown.show()

    def arrange(self) -> None:
        """Подобрать размер букв, чтобы всё поместилось, и поставить посередине по высоте."""
        if not self.countdown.isHidden():
            return
        rows = [(self.sound, self.SOUND), (self.ru, self.RU)]
        width, spare = self.width(), 0 if self.player.isHidden() else self.player.sizeHint().height() + 8
        for step in self.STEPS:
            k = self.scale * step
            self.line.set_size(self.LINE * k)
            heights = {self.line: self.line.heightForWidth(width) if self.line.has_words() else 0}
            small = {w: max(size * k, 11 * self.scale) for w, size in rows}  # перевод мельче уже не прочитать
            for w, size in small.items():
                fm = QFontMetrics(style.font(size))
                heights[w] = fm.boundingRect(0, 0, width, 9999, Qt.TextWordWrap, w.text()).height() if w.text() else 0
            shown = [w for w in heights if heights[w]]
            total = sum(heights.values()) + self.GAP * max(0, len(shown) - 1) + spare
            if total <= self.height():
                break
        for w, size in small.items():
            if self._sizes.get(w) != (pixels := round(size)):
                self._sizes[w] = pixels
                w.setStyleSheet(f"font-size: {pixels}px;")
        y = max(0, (self.height() - total) // 2)
        for w, height in heights.items():
            w.setVisible(bool(height))
            if height:
                w.setGeometry(0, y, width, height)
                y += height + self.GAP
        if spare:
            self.player.adjustSize()
            self.player.move(0, y + 8 - self.GAP)


class DesktopWidget(Card):
    """Виджет: обложка, управление, звучащая строка и её перевод. Сам не появляется — только по просьбе."""
    SHORT = 5.0  # проигрыш короче не отсчитываем: цифры только мелькнули бы

    def __init__(self, core: Core, card: WordCard, open_window):
        super().__init__(Qt.Tool, radius=18)
        self.core, self.card, self.open_window = core, card, open_window
        self.setWindowTitle("SongLingo — виджет")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.ClickFocus)  # иначе при первом нажатии рамка фокуса вставала на случайную кнопку
        self._grab: QPoint | None = None    # за какую точку держат виджет
        self._dragging = False
        self._slide = QPropertyAnimation(self, b"pos", self, duration=170, easingCurve=QEasingCurve.OutCubic)
        self.fade = place.Fade(self, core.store)
        self.fade.held = lambda: self._grab is not None
        self._screens = QTimer(self, interval=400, singleShot=True)  # экран отключили, сменили размер или панель задач
        self._screens.timeout.connect(self._put)
        app = QGuiApplication.instance()
        for signal in (app.screenAdded, app.screenRemoved, app.primaryScreenChanged):
            signal.connect(self._watch_screens)
        self._watched: list = []
        self._watch_screens()
        self._size = None

        self.cover = QLabel()
        self.title = ElideLabel(14, 600)
        self.artist = ElideLabel(13, muted=True)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addStretch()
        names.addWidget(self.title)
        names.addWidget(self.artist)
        names.addStretch()
        self.pin = IconButton("pin", "", self._pin, 26, "muted")
        self.fold = IconButton("minus", "", self._fold, 26, "muted")
        self.play = IconButton("play", "Играть или пауза", lambda: core.command("toggle"), 26)  # в полоске: больших кнопок там нет
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self.cover)
        top.addLayout(names, 1)
        tools = QHBoxLayout()
        tools.setSpacing(0)
        for b in (self.play, IconButton("expand", "Открыть в большом окне", self._expand, 26, "muted"), self.pin, self.fold,
                  IconButton("close", "Скрыть виджет", self.close_widget, 26, "muted")):
            tools.addWidget(b, 0, Qt.AlignTop)
        top.addLayout(tools)

        self.ring = Countdown(core, compact=True)  # в полоске отсчёт встаёт на место обложки
        self.ring.setFixedSize(36, 36)
        self.ring.hide()
        top.insertWidget(1, self.ring)
        self.verse = Verse(core)
        self.verse.line.wordClicked.connect(self._word)
        for w in (self.title, self.artist):
            w.setFixedHeight(QFontMetrics(w.font()).height())  # пустая надпись занимает столько же, сколько полная

        self.buttons = PlayerButtons(core, 30)
        self.repeat = IconButton("repeat", "Повторить строку", self._repeat, 30)
        self.loud = IconButton("speaker", "Громкость (или колесо мыши над виджетом)", self._volume, 30)
        self.popup = VolumePopup(core)
        self.save = IconButton("bookmark", "Сохранить фразу", self._save, 30)
        self.bottom = QWidget()
        bottom = QHBoxLayout(self.bottom)
        bottom.setContentsMargins(0, 2, 0, 0)
        bottom.setSpacing(8)
        bottom.addLayout(self.buttons)
        bottom.addWidget(Progress(core), 1)
        bottom.addWidget(self.loud)
        bottom.addWidget(self.repeat)
        bottom.addWidget(self.save)

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 10, 12)
        box.setSpacing(6)
        box.addLayout(top)
        box.addWidget(self.verse)
        box.addWidget(self.bottom)

        core.songChanged.connect(self.refresh)
        core.lineChanged.connect(self._on_line)
        core.tick.connect(self._on_tick)
        core.playbackChanged.connect(self._playback)
        core.wordsChanged.connect(self.refresh)
        core.styleChanged.connect(self.apply_style)
        core.widgetChanged.connect(self.apply_mode)
        core.widget_seen = self.seen
        self.apply_style()

    # --- вид ---
    def apply_style(self) -> None:
        store = self.core.store
        k = store.get("scale") / 100
        compact = store.get("widget_compact")
        self.opacity = store.get("opacity") / 100
        self.setFixedWidth(round(440 * k))
        self.verse.set_scale(k)
        self.verse.setVisible(not compact)
        on_top = store.get("widget_mode") == "top"
        self.pin.set_icon("pin-on" if on_top else "pin", "accent" if on_top else "muted")
        self.pin.setToolTip("Поверх всех окон. Нажми, чтобы открепить" if on_top else "Закрепить поверх всех окон")
        self.fold.set_icon("unfold" if compact else "minus")
        self.fold.setToolTip("Развернуть" if compact else "Свернуть в полоску")
        self.bottom.setVisible(not compact)
        self.play.setVisible(compact)
        restyle(self)
        self.refresh()
        self._fit()
        self.fade.refresh()

    def _playback(self) -> None:
        self.buttons.refresh()
        self.play.set_icon("pause" if self.core.playback.playing else "play")
        self.repeat.set_icon("loop" if self.core.loop else "repeat", "accent" if self.core.loop else "text")
        self.repeat.setToolTip("Строка повторяется по кругу. Нажми, чтобы отпустить" if self.core.loop else "Повторить строку")

    def _show_track(self) -> None:
        track, song = self.core.track, self.core.song
        size = 36 if self.core.store.get("widget_compact") else 44
        self.cover.setFixedSize(size, size)
        self.cover.setPixmap(style.rounded_cover(track.cover if track else b"", size, 9))
        self.title.set_text(song.title if song else "SongLingo")
        self.artist.set_text(song.artist if song else "Музыка не играет")

    def refresh(self) -> None:
        core, song = self.core, self.core.song
        self._show_track()
        self._playback()
        self.verse.player.setText(f"Открыть {core.player_name}")
        self.verse.player.setVisible(core.track is None)
        self.save.setEnabled(False)
        if song is None:
            word = core.store.random_word()
            if word:
                self._text(word["line"] or word["word"], f"{word['word']} — {word['translation']}")
            else:
                self._text("", "Включи песню, и здесь появится её текст с переводом.")
        elif song.state != "ready":
            self._text("", state_text(song))
        elif not song.times:
            self._text("", "Жду, когда услышу знакомую строку…" if song.guide and core.finder.words_on() else
                       "Текст есть, но без привязки ко времени. Открой его в окне SongLingo.")
        else:
            self._on_line(core.line)

    def _on_line(self, index: int) -> None:
        song = self.core.song
        if not song or song.state != "ready" or not song.times:
            return
        silence = self.core.until_line()
        if silence and (silence[1] >= self.SHORT or index < 0):
            self._countdown(song, *silence)
        elif index < 0:
            self._text("", "Сейчас начнётся текст…")
        elif not song.lines[index]:
            self._text("♪", song.ru[silence[2]] if silence else "")
        else:
            below = "Перевод появится чуть позже…" if song.waiting and song.foreign else "Время строк примерное" if song.rough and not song.foreign else ""
            self._text(song.lines[index], song.ru[index] or below,
                       song.sound[index] if self.core.store.get("show_sound") else "", song.lang)
        on_line = 0 <= index and bool(song.lines[index])
        self.save.setEnabled(on_line)
        self.repeat.setEnabled(on_line and self.core.playback.can_seek)
        saved = on_line and self.core.store.has_phrase(song.lines[index])
        self.save.set_icon("check" if saved else "bookmark", "accent" if saved else "text")

    def _on_tick(self, _position: float) -> None:
        """У новой песни секунда приходит позже названия, а «строки ещё нет» остаётся тем же: проверить, не пора ли считать."""
        counting = not self.ring.isHidden() if self.core.store.get("widget_compact") else not self.verse.countdown.isHidden()
        if not counting and self.isVisible():
            silence = self.core.until_line()
            if silence and silence[1] >= self.SHORT:
                self._on_line(self.core.line)

    def _countdown(self, song: Song, left: float, total: float, upcoming: int) -> None:
        """Слов пока нет: показать, через сколько они начнутся и какая строка будет первой."""
        title = "Проигрыш, скоро продолжение" if any(song.lines[:upcoming]) else "Сейчас начнётся текст"
        what = (left, total, title, song.lines[upcoming], song.ru[upcoming])
        if self.core.store.get("widget_compact"):
            self.title.set_text(title)
            self.artist.set_text(song.lines[upcoming])
            self.ring.begin(*what)
            self._swap(True)
        else:
            self.verse.show_countdown(*what)

    def _swap(self, ring: bool) -> None:
        self.cover.setVisible(not ring)
        self.ring.setVisible(ring)

    def _text(self, line: str, ru: str, sound: str = "", lang: str = "en") -> None:
        self._swap(False)
        if self.core.store.get("widget_compact"):  # в полоске на месте названия — сама строка
            self.title.set_text(line or (self.core.song.title if self.core.song else "SongLingo"))
            self.artist.set_text(ru or (self.core.song.name if line and self.core.song else ""))
        else:
            self.verse.show_text(line, ru, sound, self.core.store.known(), lang)

    def _fit(self) -> None:
        """Высота зависит только от вида и размера, но не от строки. Внизу экрана на месте стоит нижний край."""
        old = self.geometry()
        self.layout().activate()
        self.setFixedHeight(self.layout().sizeHint().height())
        same, self._size = self._size == self.size(), self.size()
        if not self.isVisible() or self._grab is not None:
            return
        if self.core.store.get("widget_place") == "free" and self.height() != old.height():
            if old.center().y() > self.screen().availableGeometry().center().y():
                self.move(self.x(), old.bottom() - self.height() + 1)
                self._remember()
        self._put(slide=same)  # вырос или сложился: край экрана держим сразу, без проезда

    # --- положение ---
    def apply_mode(self) -> None:
        store = self.core.store
        if not store.get("widget"):
            self.hide()
            return
        self.apply_style()
        if not self.isVisible():
            self._put(slide=False)
            self.show()
        self._surface()
        self.fade.refresh()
        self.fade.wake()

    def _surface(self) -> None:
        """Поднять над окнами. Незакреплённый потом ведёт себя как обычное окно: другие могут его закрыть."""
        for after in (TOPMOST, NOT_TOPMOST)[:1 if self.core.store.get("widget_mode") == "top" else 2]:
            USER.SetWindowPos(int(self.winId()), after, 0, 0, 0, 0, NO_SIZE | NO_MOVE | NO_ACTIVATE)

    def seen(self) -> bool:
        """Видит ли человек виджет, или его закрыли другие окна."""
        if not self.isVisible() or self.fade.level == 0:
            return False
        if self.core.store.get("widget_mode") == "top":
            return True
        rect, mine = wintypes.RECT(), int(self.winId())
        USER.GetWindowRect(mine, ctypes.byref(rect))
        popups = {int(w.winId()) for w in QApplication.topLevelWidgets() if w.isVisible() and w.windowType() == Qt.Popup}
        hits = [USER.GetAncestor(USER.WindowFromPoint(wintypes.POINT(
            rect.left + (rect.right - rect.left) * x // 6, rect.top + (rect.bottom - rect.top) * y // 4)), GA_ROOT)
            for x in range(1, 6) for y in range(1, 4)]
        hits = [h for h in hits if h not in popups]  # наше же меню над виджетом не считается
        return not hits or hits.count(mine) * 2 >= len(hits)

    def _watch_screens(self, *_args) -> None:
        for screen in QGuiApplication.screens():
            if screen not in self._watched:
                screen.availableGeometryChanged.connect(lambda _area: self._screens.start())
        self._watched = QGuiApplication.screens()
        self._screens.start()

    def _put(self, slide: bool = True) -> None:
        """Поставить на своё место: у края, если работает магнит, или туда, где виджет оставили, но целиком на экране."""
        if self._grab is not None:
            return
        store, size = self.core.store, (self.width(), self.height())
        saved = QPoint(*store.get("widget_pos")) if store.get("widget_pos") else None
        if store.get("widget_place") == "free" and saved is not None:
            screen = QGuiApplication.screenAt(saved + QPoint(size[0] // 2, size[1] // 2)) or place.screen_named(store.get("widget_screen"))
            point = place.inside(saved, screen.availableGeometry(), *size)
        else:
            spot, screen = store.get("widget_spot"), place.screen_named(store.get("widget_screen"))
            if spot not in place.SPOTS:  # магнит включился впервые: берём угол, рядом с которым виджет стоял
                screen = (QGuiApplication.screenAt(saved + QPoint(40, 40)) if saved is not None else None) or screen
                spot = place.nearest(saved, screen.availableGeometry(), *size) if saved is not None else "br"
                store.set("widget_spot", spot)
                store.set("widget_screen", screen.name())
            point = place.spot_point(spot, screen.availableGeometry(), *size)
        self._slide.stop()
        if slide and self.isVisible() and point != self.pos():
            self._slide.setStartValue(self.pos())
            self._slide.setEndValue(point)
            self._slide.start()
        else:
            self.move(point)

    def _remember(self) -> None:
        store, screen = self.core.store, QGuiApplication.screenAt(self.geometry().center()) or self.screen()
        store.set("widget_screen", screen.name())
        store.set("widget_pos", [self.x(), self.y()])
        if store.get("widget_place") != "free":
            store.set("widget_spot", place.nearest(self.pos(), screen.availableGeometry(), self.width(), self.height()))

    def set_place(self, spot: str) -> None:
        """Место из настроек или меню: один из краёв или "free"."""
        store = self.core.store
        if spot == "free":
            if self.isVisible():
                self._remember()
            store.set("widget_place", "free")
        else:
            store.set("widget_place", "magnet")
            store.set("widget_spot", spot)
        self.core.widgetChanged.emit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._slide.stop()
            self._pressed = event.globalPosition().toPoint()
            self._grab, self._dragging = self._pressed - self.pos(), False

    def mouseMoveEvent(self, event) -> None:
        if self._grab is None:
            return
        cursor = event.globalPosition().toPoint()
        if not self._dragging and (cursor - self._pressed).manhattanLength() < QApplication.startDragDistance():
            return
        self._dragging = True
        point, size = cursor - self._grab, (self.width(), self.height())
        screen = QGuiApplication.screenAt(cursor) or self.screen()
        if self.core.store.get("widget_place") == "free":
            point = place.align(point, screen.availableGeometry(), *size)
        self.move(place.inside(point, screen.availableGeometry(), *size))  # ни за край, ни на панель задач: она закрыла бы виджет

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._grab is not None:
            self._grab = None
            if self._dragging:
                self._remember()
            self._put()

    def mouseDoubleClickEvent(self, _event) -> None:
        self._fold()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._grab = None
        self.fade.refresh()

    def contextMenuEvent(self, event) -> None:
        store = self.core.store
        menu = QMenu(self)
        on_top = store.get("widget_mode") == "top"
        menu.addAction("Открепить" if on_top else "Закрепить поверх окон", self._pin)
        menu.addAction("Развернуть" if store.get("widget_compact") else "Свернуть в полоску", self._fold)
        if self.core.loop or self.repeat.isEnabled():
            menu.addAction("Не повторять строку" if self.core.loop else "Повторять строку по кругу",
                           lambda: self.core.toggle_loop(self.core.song, self.core.line))
        menu.addSeparator()
        free = store.get("widget_place") == "free"
        self._choices(menu.addMenu("Место на экране"), [*((spot, name) for spot, (*_, name) in place.SPOTS.items()), ("free", "Свободно")],
                      "free" if free else store.get("widget_spot"), self.set_place)
        self._choices(menu.addMenu("Когда мышь не здесь"), FADES, store.get("widget_fade"), self._set_fade)
        menu.addSeparator()
        menu.addAction(f"Скрыть виджет\t{key_name(store.get('widget_key'))}", self.close_widget)
        menu.exec(event.globalPos())

    @staticmethod
    def _choices(menu: QMenu, options, current: str, on_pick) -> None:
        for value, name in options:
            action = menu.addAction(name, lambda v=value: on_pick(v))
            action.setCheckable(True)
            action.setChecked(value == current)

    # --- действия ---
    def _set_fade(self, mode: str) -> None:
        self.core.store.set("widget_fade", mode)
        self.core.widgetChanged.emit()

    def _repeat(self) -> None:
        if self.core.loop:
            self.core.toggle_loop(None, -1)
        else:
            self.core.repeat_current()

    def _volume(self) -> None:
        self.popup.open(self.loud)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.core.get_volume()  # узнаётся не мгновенно: пусть будет готова к колесу мыши

    def wheelEvent(self, event) -> None:
        value = self.core.get_volume()
        if value is not None:
            value = max(0, min(100, value + (5 if event.angleDelta().y() > 0 else -5)))
            self.core.set_volume(value)
            QToolTip.showText(QCursor.pos(), f"Громкость: {value}%", self)
        event.accept()

    def _pin(self) -> None:
        store = self.core.store
        store.set("widget_mode", "desktop" if store.get("widget_mode") == "top" else "top")
        self.core.widgetChanged.emit()

    def _fold(self) -> None:
        self.core.store.set("widget_compact", not self.core.store.get("widget_compact"))
        self.apply_style()

    def _expand(self) -> None:
        """То же самое, но в большом окне: виджет поверх него был бы лишним."""
        self.core.store.set("widget", False)
        self.core.widgetChanged.emit()
        self.open_window()

    def close_widget(self) -> None:
        store = self.core.store
        store.set("widget", False)
        self.core.widgetChanged.emit()
        if not store.get("widget_hint"):
            store.set("widget_hint", True)
            self.core.notify.emit("Виджет скрыт", f"Вернуть его: {key_name(store.get('widget_key'))} или меню у часов.")

    def _word(self, word: str, point: QPoint) -> None:
        self.card.open(word, point, self.core.song, self.core.line if self.core.song else -1)

    def _save(self) -> None:
        self.core.add_phrase(self.core.song, self.core.line)


# ---------- горячие клавиши ----------

MOD_NAMES = ((2, "Ctrl"), (1, "Alt"), (4, "Shift"))


# Клавиши, у которых нет своей буквы. Знаки подписаны так, как они стоят на английской раскладке.
KEY_NAMES = {
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'", 0xE2: "\\",
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x13: "Pause", 0x20: "Пробел", 0x21: "PgUp", 0x22: "PgDn", 0x23: "End", 0x24: "Home",
    0x25: "←", 0x26: "↑", 0x27: "→", 0x28: "↓", 0x2C: "PrtSc", 0x2D: "Insert", 0x2E: "Delete", 0x6A: "Num *", 0x6B: "Num +",
    0x6D: "Num -", 0x6E: "Num .", 0x6F: "Num /", 0x90: "NumLock", 0x91: "ScrollLock",
    **{0x60 + n: f"Num {n}" for n in range(10)}}
SERVICE_KEYS = {0, 0x10, 0x11, 0x12, 0x14, 0x1B, 0x5B, 0x5C, 0xE5, 0xE7, 0xFF, *range(0xA0, 0xA6)}  # сами по себе не сочетание


def key_name(key: list[int] | None) -> str:
    """[3, 0x4C] → Ctrl+Alt+L"""
    if not key:
        return "не задано"
    mods, code = key
    name = KEY_NAMES.get(code) or (chr(code) if 0x30 <= code <= 0x5A else f"F{code - 0x6F}" if 0x70 <= code <= 0x87 else f"клавиша {code}")
    return "+".join([title for bit, title in MOD_NAMES if mods & bit] + [name])


class Hotkeys(QAbstractNativeEventFilter):
    """Сочетания, которые работают в любой программе. actions: {настройка с сочетанием: что сделать}"""
    NO_REPEAT, WM_HOTKEY = 0x4000, 0x0312

    def __init__(self, actions: dict):
        super().__init__()
        self.actions = list(actions.items())
        self.active: set[str] = set()
        QGuiApplication.instance().installNativeEventFilter(self)

    def _id(self, name: str) -> int:
        return 1 + [n for n, _ in self.actions].index(name)

    def assign(self, name: str, key: list[int] | None) -> bool:
        """False — сочетание занято другой программой или другим действием."""
        self.release(name)
        if key and USER.RegisterHotKey(None, self._id(name), key[0] | self.NO_REPEAT, key[1]):
            self.active.add(name)
        return name in self.active or not key

    def assign_all(self, store) -> list[str]:
        """Включить всё из настроек. Возвращает занятые сочетания."""
        return [key_name(store.get(name)) for name, _ in self.actions if not self.assign(name, store.get(name))]

    def release(self, name: str = "") -> None:
        for n in [name] if name else list(self.active):
            if n in self.active:
                USER.UnregisterHotKey(None, self._id(n))
                self.active.discard(n)

    def nativeEventFilter(self, _kind, message):
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == self.WM_HOTKEY and 0 < msg.wParam <= len(self.actions):
            self.actions[msg.wParam - 1][1]()
            return True, 0
        return False, 0


class Flyout(Card):
    """Меню у часов: что играет, новые слова песни, быстрые переходы."""

    def __init__(self, core: Core, card: WordCard, open_page):
        super().__init__(Qt.Popup)
        self.core = core
        self.setFixedWidth(372)
        self._hidden_at = 0.0
        self.cover = QLabel()
        self.title = ElideLabel(15, 600)
        self.artist = ElideLabel(13, muted=True)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(self.title)
        names.addWidget(self.artist)
        self.buttons = PlayerButtons(core)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(self.cover)
        top.addLayout(names, 1)
        top.addLayout(self.buttons)

        self.words = SongWords(core, card, rows=7)
        self.volume = VolumeBar(core, 30)
        self.train = button("", lambda: self._go(open_page, "train"), primary=True)
        self.toggle = IconButton("widget", "Показать или скрыть виджет", self._toggle_widget, 38)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        bottom.addWidget(self.train, 1)
        bottom.addWidget(IconButton("book", "Словарь", lambda: self._go(open_page, "words"), 38))
        bottom.addWidget(self.toggle)
        bottom.addWidget(IconButton("settings", "Настройки", lambda: self._go(open_page, "settings"), 38))

        box = QVBoxLayout(self)
        box.setContentsMargins(16, 16, 16, 14)
        box.setSpacing(12)
        box.addLayout(top)
        box.addWidget(self.volume)
        box.addWidget(self.words)
        box.addLayout(bottom)
        for signal in (core.songChanged, core.wordsChanged, core.styleChanged, core.playbackChanged):
            signal.connect(self._live)

    def _go(self, open_page, name: str) -> None:
        self.hide()
        open_page(name)

    def _toggle_widget(self) -> None:
        self.core.toggle_widget()
        self._live()

    def _live(self) -> None:
        if self.isVisible():
            self.refresh()

    def refresh(self) -> None:
        track, song = self.core.track, self.core.song
        self.cover.setPixmap(style.rounded_cover(track.cover if track else b"", 52, 10))
        self.title.set_text(song.title if song else "Музыка не играет")
        self.artist.set_text((song.title_ru or song.title_draft or song.artist) if song else "Включи песню")
        self.buttons.refresh()
        self.words.show_song(self.core.song)
        due = self.core.store.due_count()
        self.train.setText(f"Повторить слова: {due}" if due else "Тренировка")
        self.toggle.role = "accent" if self.core.store.get("widget") and self.core.widget_seen() else "muted"
        self.toggle.setToolTip(f"Показать или скрыть виджет ({key_name(self.core.store.get('widget_key'))})")
        restyle(self)
        self.adjustSize()

    def hideEvent(self, event) -> None:
        self._hidden_at = time.monotonic()
        super().hideEvent(event)

    def open(self) -> None:
        if time.monotonic() - self._hidden_at < 0.3:
            return  # этот же щелчок по иконке только что закрыл меню
        self.refresh()
        cursor = QCursor.pos()
        area = (QGuiApplication.screenAt(cursor) or QGuiApplication.primaryScreen()).availableGeometry()
        self.adjustSize()
        x = min(cursor.x() - self.width() // 2, area.right() - self.width() - 12)
        top = cursor.y() < area.center().y()
        self.move(max(area.left() + 12, x), area.top() + 12 if top else area.bottom() - self.height() - 12)
        self.show()
        self.activateWindow()


class Tray(QSystemTrayIcon):
    def __init__(self, core: Core, flyout: Flyout, open_page, quit_app):
        super().__init__(QIcon(str(style.ASSETS / "logo.ico")))
        self.core, self.flyout, self.open_page = core, flyout, open_page
        self.setToolTip("SongLingo")
        self.menu = QMenu()
        self.menu.addAction("Открыть SongLingo", lambda: open_page("now"))
        self.menu.addAction("Показать или скрыть виджет", flyout._toggle_widget)
        self.menu.addSeparator()
        self.menu.addAction("Выйти", quit_app)
        self.setContextMenu(self.menu)
        self.activated.connect(self._activated)
        core.songChanged.connect(self._tip)
        core.notify.connect(lambda title, body: self.showMessage(title, body, self.icon(), 6000))
        self.messageClicked.connect(lambda: open_page("now"))

    def _activated(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self.flyout.open()
        elif reason == QSystemTrayIcon.DoubleClick:
            self.flyout.hide()
            self.open_page("now")

    def _tip(self) -> None:
        self.setToolTip(self.core.song.name[:120] if self.core.song else "SongLingo")
