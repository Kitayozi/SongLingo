"""Общие детали интерфейса: кликабельная строка, карточка слова, переключатель, кнопки."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QSizePolicy, QStyle,
    QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget,
)

from . import langs, online, style
from .core import Core, Song
from .style import P


def label(content: str = "", size: float = 14, weight: int = 400, muted: bool = False, wrap: bool = False) -> QLabel:
    w = QLabel(content)
    w.setTextFormat(Qt.PlainText)
    w.setFont(style.font(size, weight))
    w.setStyleSheet(f"font-size: {round(size)}px; font-weight: {weight};")
    w.setProperty("muted", muted)
    w.setWordWrap(wrap)
    return w


def button(content: str, on_click=None, primary: bool = False, chip: bool = False) -> QPushButton:
    b = QPushButton(content)
    b.setCursor(Qt.PointingHandCursor)
    b.setFocusPolicy(Qt.TabFocus)
    b.setProperty("primary", primary)
    b.setProperty("chip", chip)
    if on_click:
        b.clicked.connect(lambda _=False: on_click())
    return b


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


class ElideLabel(QLabel):
    """Однострочная надпись: длинный текст кончается многоточием, а не растягивает окно."""

    def __init__(self, size: float, weight: int = 400, muted: bool = False):
        super().__init__()
        self._full = ""
        self.setTextFormat(Qt.PlainText)
        self.setFont(style.font(size, weight))
        self.setStyleSheet(f"font-size: {round(size)}px; font-weight: {weight};")
        self.setProperty("muted", muted)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def set_text(self, content: str) -> None:
        self._full = content
        self._elide()

    def _elide(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.ElideRight, max(10, self.width()))
        self.setText(shown)
        self.setToolTip(self._full if shown != self._full else "")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()


class IconButton(QToolButton):
    """Кнопка-иконка, которая сама перекрашивается при смене темы."""

    def __init__(self, name: str, tip: str, on_click=None, size: int = 32, role: str = "text"):
        super().__init__()
        self.name, self.role = name, role
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setFixedSize(size, size)
        self.setIconSize(QSize(round(size * .6), round(size * .6)))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        if on_click:
            self.clicked.connect(lambda _=False: on_click())
        self.restyle()

    def set_icon(self, name: str, role: str | None = None) -> None:
        if (name, role or self.role) != (self.name, self.role):
            self.name, self.role = name, role or self.role
            self.restyle()

    def restyle(self) -> None:
        self.setIcon(style.icon(self.name, getattr(P, self.role), self.iconSize().width()))


class FlowWords(QWidget):
    """Строка песни: переносится по ширине. Нажатие выбирает слово, протягивание — словосочетание."""
    wordClicked = Signal(str, QPoint)

    def __init__(self, size: float = 20, weight: int = 600, center: bool = False):
        super().__init__()
        self._center = center
        self._anchor = self._end = -1  # выделение мышкой
        self._font = style.font(size, weight)
        self._words: list[tuple[str, str]] = []   # (как показать, что искать)
        self._spaces: list[bool] = []             # нужен ли пробел после: в японском и китайском слова слитны
        self._boxes: list[QRectF] = []
        self._width = -1
        self._height = 0
        self._hover = -1
        self.known: set[str] = set()
        self.color: QColor | None = None
        self.setMouseTracking(True)
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def set_text(self, line: str, known: set[str], lang: str = "en") -> None:
        found = langs.tokens(line, lang)
        self._words, self._spaces = [(shown, word) for shown, word, _ in found], [space for *_, space in found]
        self._font.setFamilies(style.families())
        self.known = known
        self._hover = -1
        self._width = -1
        self.updateGeometry()
        self.update()

    def has_words(self) -> bool:
        return bool(self._words)

    def set_size(self, size: float) -> None:
        if self._font.pixelSize() == round(size):
            return
        self._font.setPixelSize(round(size))
        self._width = -1
        self.updateGeometry()
        self.update()

    def set_color(self, color: QColor) -> None:
        if color != self.color:
            self.color = color
            self.update()

    def _flow(self, width: int) -> None:
        if width == self._width:
            return
        fm = QFontMetricsF(self._font)
        space, height = fm.horizontalAdvance(" "), fm.height() * 1.12
        x = y = 0.0
        self._boxes = []
        for (token, _), gap in zip(self._words, self._spaces):
            w = fm.horizontalAdvance(token)
            if x and x + w > width:
                x, y = 0.0, y + height
            self._boxes.append(QRectF(x, y, w, height))
            x += w + (space if gap else 0)
        if self._center:
            for top in {b.top() for b in self._boxes}:
                row = [b for b in self._boxes if b.top() == top]
                shift = (width - (row[-1].right() - row[0].left())) / 2
                for b in row:
                    b.translate(shift, 0)
        self._width, self._height = width, int(y + height + 1)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        self._flow(width)
        return self._height

    def sizeHint(self) -> QSize:
        width = self.width() if self.width() > 60 else 320
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        return QSize(60, round(QFontMetricsF(self._font).height() * 1.12) + 1)

    def paintEvent(self, _event) -> None:
        self._flow(self.width())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(self._font)
        color = self.color or P.text
        first, last = sorted((self._anchor, self._end))
        if first >= 0 and first != last:
            mark = QColor(P.accent)
            mark.setAlphaF(0.28)
            painter.setPen(Qt.NoPen)
            painter.setBrush(mark)
            for box in self._boxes[first:last + 1]:
                painter.drawRoundedRect(box.adjusted(-4, 1, 4, -1), 6, 6)
        for i, ((token, word), box) in enumerate(zip(self._words, self._boxes)):
            painter.setPen(P.accent if i == self._hover else color)
            painter.drawText(box, Qt.AlignLeft | Qt.AlignVCenter | Qt.TextDontClip, token)
            if word in self.known:
                line = QColor(P.accent)
                line.setAlphaF(0.9 if color == P.text else 0.45)
                painter.setPen(QPen(line, 2, Qt.SolidLine, Qt.RoundCap))
                bottom = box.bottom() - 1
                painter.drawLine(QPointF(box.left() + 1, bottom), QPointF(box.right() - 1, bottom))

    def _at(self, pos) -> int:
        for i, box in enumerate(self._boxes):
            if box.adjusted(-2, 0, 2, 0).contains(pos) and self._words[i][1]:
                return i
        return -1

    def mouseMoveEvent(self, event) -> None:
        hover = self._at(event.position())
        if self._anchor >= 0:
            if hover >= 0 and hover != self._end:
                self._end = hover
                self.update()
            return
        if hover != self._hover:
            self._hover = hover
            self.setCursor(Qt.PointingHandCursor if hover >= 0 else Qt.ArrowCursor)
            self.update()
        event.ignore()

    def leaveEvent(self, _event) -> None:
        self._hover = -1
        self.update()

    def mousePressEvent(self, event) -> None:
        i = self._at(event.position())
        if event.button() == Qt.LeftButton and i >= 0:
            self._anchor = self._end = i
        else:
            event.ignore()  # пусть окно виджета перетаскивается

    def mouseReleaseEvent(self, event) -> None:
        if self._anchor < 0:
            event.ignore()
            return
        first, last = sorted((self._anchor, self._end))
        self._anchor = self._end = -1
        self.update()
        if first == last:
            chosen = self._words[first][1]
        else:
            chosen = "".join(token + " " * gap for (token, _), gap in zip(
                self._words[first:last + 1], self._spaces[first:last + 1])).strip(" .,!?:;()\"“”、。！？「」")
        self.wordClicked.emit(chosen, self.mapToGlobal(self._boxes[first].bottomLeft().toPoint()))


class Toggle(QAbstractButton):
    def __init__(self, checked: bool, on_change):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(44, 24)
        self.setCursor(Qt.PointingHandCursor)
        self.toggled.connect(lambda value: on_change(value))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(P.accent, 1) if self.hasFocus() else Qt.NoPen)
        painter.setBrush(P.accent if self.isChecked() else P.raised)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 11, 11)
        painter.setPen(Qt.NoPen)
        painter.setBrush(P.on_accent if self.isChecked() else P.muted)
        painter.drawEllipse(QPointF(32 if self.isChecked() else 12, 12), 7, 7)


class Card(QFrame):
    """Скруглённое окно без рамки: основа виджета, меню в трее и карточки слова."""

    def __init__(self, flags, radius: int = 16):
        super().__init__(None, flags | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.radius = radius
        self.opacity = 1.0

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        fill = QColor(P.surface)
        fill.setAlphaF(self.opacity)
        edge = QColor(P.text)
        edge.setAlphaF(0.12)
        painter.setPen(QPen(edge, 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), self.radius, self.radius)

    def place(self, point: QPoint, above: int = 0) -> None:
        """Поставить у точки, не вылезая за экран; above — высота того, что нельзя закрыть."""
        from PySide6.QtGui import QGuiApplication
        self.adjustSize()
        screen = (QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()).availableGeometry()
        x = max(screen.left() + 8, min(point.x(), screen.right() - self.width() - 8))
        y = point.y()
        if y + self.height() > screen.bottom() - 8:
            y = max(screen.top() + 8, point.y() - self.height() - above)
        self.move(x, y)


class WordCard(Card):
    """Всплывающая карточка: перевод, транскрипция, значения, примеры, строка из песни."""

    def __init__(self, core: Core):
        super().__init__(Qt.Popup)
        self.core = core
        self.setFixedWidth(360)
        self._request = 0
        self._card: dict | None = None
        self._song: Song | None = None
        self._index = -1

        self.word = label("", 24, 700)
        self.word.setWordWrap(True)
        self.sound = IconButton("speaker", "Произнести", self._speak)
        self.star = IconButton("star", "В любимые", self._star)
        self.ipa = label("", 14, muted=True)
        self.main = label("", 18, 600, wrap=True)
        self.main.setProperty("accent", True)
        self.body = label("", 13, wrap=True)
        self.body.setTextFormat(Qt.RichText)
        self.line = label("", 14, 500, wrap=True)
        self.line_ru = label("", 13, muted=True, wrap=True)
        self.save = button("В словарь", self._save, primary=True)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.word, 1)
        top.addWidget(self.ipa)
        top.addWidget(self.sound, 0, Qt.AlignTop)
        top.addWidget(self.star, 0, Qt.AlignTop)
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 16, 20, 18)
        box.setSpacing(8)
        box.addLayout(top)
        for w in (self.main, self.body, self.line, self.line_ru):
            box.addWidget(w)
        box.addSpacing(4)
        box.addWidget(self.save)

    def open(self, word: str, point: QPoint, song: Song | None, index: int) -> None:
        self._request += 1
        request = self._request
        self._card, self._song, self._index = None, song, index
        self._text = word
        self.star.setEnabled(False)
        self.star.set_icon("star", "text")
        self.word.setText(word)
        self.ipa.setText("")
        self.main.setText("Перевожу…")
        self.body.hide()
        has_line = bool(song and 0 <= index < len(song.lines))
        self.line.setText(song.lines[index] if has_line else "")
        self.line_ru.setText(song.ru[index] if has_line else "")
        self.line.setVisible(has_line)
        self.line_ru.setVisible(bool(has_line and song.ru[index]))
        self.save.setEnabled(False)
        self.save.setText("В словарь")
        self.sound.restyle()
        self.star.restyle()
        self._point = point + QPoint(0, 6)
        self.place(self._point, above=44)
        self.show()
        self.core.word_opened()
        self.core.lookup(
            word, song, index,
            lambda card: request == self._request and self._fill(card),
            lambda e: request == self._request and self.main.setText(online.trouble(e)))

    def _fill(self, card: dict) -> None:
        self._card = card
        if card["base"] != card["word"]:
            self.word.setText(f"{card['word']} ({card['base']})")
        self.ipa.setText(card["phonetic"])
        self.main.setText(card["in_line"] or card["translation"] or "—")
        self.body.setText(card_html(card))
        self.body.setVisible(bool(self.body.text()))
        self._state()
        self.place(self._point, above=44)

    @property
    def _is_phrase(self) -> bool:
        return " " in self._text

    def _saved(self) -> dict | None:
        """Запись в словаре, если слово или словосочетание уже там."""
        store = self.core.store
        if self._is_phrase:
            return next((p for p in store.phrases(self._text) if p["line"] == self._text), None)
        return store.find_word(self._card["base"])

    def _state(self) -> None:
        saved = self._saved()
        self.save.setEnabled(saved is None)
        self.save.setText("В словарь" if saved is None else "Уже в словаре")
        self.star.setEnabled(True)
        fav = bool(saved and saved["fav"])
        self.star.set_icon("star-on" if fav else "star", "accent" if fav else "text")

    def _star(self) -> None:
        self._save()
        saved = self._saved()
        if saved:
            self.core.set_fav("phrases" if self._is_phrase else "words", saved["id"], not saved["fav"])
            self._state()

    def _speak(self) -> None:
        if self._card:
            self.core.speak(self._card["word"], self._card["audio"], self._card.get("lang", "en"))
        else:
            self.core.speak(self.word.text())

    def _save(self) -> None:
        if not self._card:
            return
        if self._is_phrase:
            self.core.add_fragment(self._text, self._card["translation"], self._song)
        else:
            self.core.add_word(self._card, self._song, self._index)
        self._state()

    def hideEvent(self, event) -> None:
        self._request += 1
        self.core.word_closed()
        super().hideEvent(event)


class _WordRow(QStyledItemDelegate):
    """Слово, перевод из строки и плюсик (или галочка, если слово уже в словаре)."""

    def sizeHint(self, _option, _index) -> QSize:
        return QSize(120, 34)

    def paint(self, painter: QPainter, option, index) -> None:
        word, ru, saved = index.data(Qt.UserRole + 1)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect
        if option.state & QStyle.State_MouseOver:
            painter.setPen(Qt.NoPen)
            painter.setBrush(P.raised)
            painter.drawRoundedRect(QRectF(rect).adjusted(0, 1, -4, -1), 8, 8)
        left = rect.adjusted(8, 0, 0, 0)
        room = rect.width() - 46
        painter.setPen(P.text)
        painter.setFont(style.font(15, 600))
        fm = painter.fontMetrics()
        taken = min(max(fm.horizontalAdvance(word) + 12, round(room * .42)), round(room * .62))
        painter.drawText(left, Qt.AlignVCenter | Qt.AlignLeft, fm.elidedText(word, Qt.ElideRight, taken - 8))
        painter.setPen(P.muted)
        painter.setFont(style.font(13))
        painter.drawText(left.adjusted(taken, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft,
                         painter.fontMetrics().elidedText(ru, Qt.ElideRight, room - taken))
        icon = style.icon("check" if saved else "plus", P.muted if saved else P.accent, 18)
        icon.paint(painter, rect.right() - 32, rect.center().y() - 9, 18, 18)
        painter.restore()


class SongWords(QWidget):
    """Слова песни: главные, все или свои. Нажатие открывает карточку, плюсик кладёт в словарь."""
    MODES = (("useful", "Главные"), ("all", "Все"), ("mine", "Мои"))

    def __init__(self, core: Core, card: WordCard, rows: int = 0):
        super().__init__()
        self.core, self.card = core, card
        self.song: Song | None = None
        self._shown: tuple | None = None
        self.chips: dict[str, QPushButton] = {}
        chips = QHBoxLayout()
        chips.setSpacing(6)
        for mode, _name in self.MODES:
            b = button("", lambda m=mode: self._switch(m), chip=True)
            b.setCheckable(True)
            b.setProperty("tight", True)
            chips.addWidget(b)
            self.chips[mode] = b
        chips.addStretch()
        self.list = QListWidget()
        self.list.setItemDelegate(_WordRow(self.list))
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setCursor(Qt.PointingHandCursor)
        self.list.itemClicked.connect(self._clicked)
        if rows:
            self.list.setFixedHeight(rows * 34)
        self.empty = label("", 13, muted=True, wrap=True)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        box.addLayout(chips)
        box.addWidget(self.empty)
        box.addWidget(self.list, 1)

    def show_song(self, song: Song | None) -> None:
        self.song = song
        ready = song is not None and song.state == "ready" and song.foreign
        known = self.core.store.known()
        words = {"useful": song.useful_words(), "all": list(song.words),
                 "mine": [w for w in song.words if w in known]} if ready else {m: [] for m, _ in self.MODES}
        mode = self.core.store.get("words_view")
        for name, title in self.MODES:
            self.chips[name].setText(f"{title} {len(words[name])}")
            self.chips[name].setChecked(name == mode)
            self.chips[name].setVisible(ready)
        rows = [(w, song.words_ru.get(w, "…"), w in known) for w in words[mode]]
        waiting = bool(ready and song.waiting and (song.heard or not song.words_ru))
        self.empty.setVisible(not rows or waiting)
        self.empty.setText("Переводчик просит подождать. Слова переведутся сами, а любое можно нажать уже сейчас."
                           if waiting else {"useful": "Сложных слов здесь нет. Загляни во «Все».",
                            "mine": "Нажми плюсик у слова, и оно появится здесь."}.get(mode, "")
                           if ready else "Песня на русском, переводить нечего." if song and song.state == "ready" else
                           "Здесь появятся слова из песни.")
        self.list.setVisible(bool(rows))
        shown = (song.key if song else "", mode, tuple(rows))
        if shown == self._shown:
            return
        same = self._shown and self._shown[:2] == shown[:2]
        scrolled = self.list.verticalScrollBar().value() if same else 0
        self._shown = shown
        self.list.clear()
        for row in rows:
            item = QListWidgetItem()
            item.setData(Qt.UserRole + 1, row)
            item.setToolTip(f"{row[0]}: {row[1]}\n{song.lines[song.words[row[0]]]}")
            self.list.addItem(item)
        self.list.verticalScrollBar().setValue(scrolled)

    def _switch(self, mode: str) -> None:
        self.core.store.set("words_view", mode)
        self.show_song(self.song)

    def _clicked(self, item: QListWidgetItem) -> None:
        word, _ru, saved = item.data(Qt.UserRole + 1)
        song, index = self.song, self.song.words[word]
        rect = self.list.visualItemRect(item)
        if self.list.mapFromGlobal(QCursor.pos()).x() > rect.right() - 40 and not saved:
            self.core.lookup(word, song, index, lambda card: self.core.add_word(card, song, index),
                             lambda e: self.core.notify.emit("Слово не добавилось", online.trouble(e)))
        else:
            self.card.open(word, self.list.viewport().mapToGlobal(rect.bottomLeft()), song, index)


POS_RU = {
    "noun": "сущ.", "verb": "глаг.", "adjective": "прил.", "adverb": "нареч.", "pronoun": "мест.",
    "preposition": "предл.", "conjunction": "союз", "interjection": "межд.", "phrase": "фраза",
}


def card_html(card: dict, examples: int = 1) -> str:
    """Варианты перевода, значения и примеры — общий вид для карточки и словаря."""
    from html import escape
    muted = P.muted.name()
    parts = [
        f"<p style='margin:0 0 4px 0'><span style='color:{muted}'>{POS_RU.get(pos, escape(pos))}</span> "
        f"{escape(', '.join(words))}</p>" for pos, words in card.get("variants", [])[:3] if words
    ]
    for _pos, definition, example in card.get("definitions", [])[:examples]:
        parts.append(f"<p style='margin:6px 0 0 0'>{escape(definition)}</p>")
        if example:
            parts.append(f"<p style='margin:2px 0 0 0;color:{muted}'>{escape(example)}</p>")
    if examples > 1:
        parts += [f"<p style='margin:6px 0 0 0;color:{muted}'>• {escape(e)}</p>" for e in card.get("examples", [])]
    return "".join(parts)
