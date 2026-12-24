"""Страница «Тренировка»: повторение слов и упражнения на слух из строк песен."""
from __future__ import annotations

import random
import re
import textwrap
import time

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QMenu, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QVBoxLayout, QWidget,
)

from . import drills, langs, style, text
from .core import Core, Song
from .parts import ElideLabel, IconButton, Page, Toggle, button, heading, label, panel
from .style import P

SOURCES = {"clip": "Звучит момент из песни", "live": "Играет сама песня в плеере", "voice": "Читает диктор: этот момент ещё не записан"}


def gap_line(line: str, word: dict) -> str | None:
    """Строка песни с пропуском на месте слова."""
    for match in text.WORD.finditer(line):
        if text.normalize(match.group()) in (word["form"], word["word"]):
            return line[:match.start()] + "_____" + line[match.end():]
    return None


def same_answer(typed: str, word: dict) -> bool:
    typed = re.sub(r"\s+", " ", typed.replace("’", "'")).strip().lower()
    return typed in (word["form"], word["word"])


def mark(b: QPushButton, state: str) -> None:
    b.setProperty("state", state)
    b.style().unpolish(b)
    b.style().polish(b)


def plural(n: int, one: str, few: str, many: str) -> str:
    """1 строка, 2 строки, 5 строк"""
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    return f"{n} {few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many}"


class Flow(QLayout):
    """Кнопки друг за другом с переносом на новую строку."""

    def __init__(self, parent: QWidget, gap: int = 8):
        super().__init__(parent)
        self._items: list = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(gap)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._place(rect, True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        edge = self.contentsMargins()
        return size + QSize(edge.left() + edge.right(), edge.top() + edge.bottom())

    def _place(self, rect: QRect, move: bool) -> int:
        edge = self.contentsMargins()
        outer, rect = rect, rect.marginsRemoved(edge)
        x, y, row = rect.x(), rect.y(), 0
        for item in self._items:
            size = item.sizeHint()
            if x > rect.x() and x + size.width() > rect.right() + 1:
                x, y, row = rect.x(), y + row + self.spacing(), 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), size))
            x, row = x + size.width() + self.spacing(), max(row, size.height())
        return y + row + edge.bottom() - outer.y()

    def clear(self) -> None:
        while item := self.takeAt(0):
            item.widget().hide()
            item.widget().deleteLater()


# ---------- слова на сегодня ----------

class Review(QWidget):
    """Слова, которым пора повториться. Новое — выбор, затем пропуск в строке, затем карточка."""

    def __init__(self, core: Core, leave):
        super().__init__()
        self.core, self.leave = core, leave
        self.queue: list[dict] = []
        self.word: dict | None = None
        self.kind = ""
        self.right = self.total = self.done = 0

        self.counter = label("", 14, muted=True)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(IconButton("back", "К списку тренировок", leave, 36))
        top.addWidget(label("Слова на сегодня", 20, 700))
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

    def _show(self, *visible: QWidget) -> None:
        for w in (self.hint, self.context, self.answer, self.input, self.options,
                  self.main, self.forgot, self.hard, self.good, self.sound):
            w.setVisible(w in visible)

    def start(self) -> None:
        self.queue = self.core.store.due(20)
        self.right = self.done = 0
        self.total = len(self.queue)
        self._next()

    def _result(self) -> None:
        self.word, self.kind = None, "result"
        left = self.core.store.due_count()
        self.counter.setText("")
        self.question.setText(f"Верно {self.right} из {self.total}")
        self.context.setText("Забытые слова вернутся через 10 минут, остальные позже.")
        self.main.setText(f"Продолжить: ещё {left}" if left else "К тренировкам")
        self._show(self.context, self.main)
        self.main.setFocus()

    def _main_action(self) -> None:
        if self.kind == "result":
            self.start() if self.core.store.due_count() else self.leave()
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
            self._result()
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
                mark(b, "")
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
                mark(b, "right")
            elif i == index:
                mark(b, "wrong")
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


# ---------- упражнения из строк ----------

class Drill(QWidget):
    """Одно упражнение за другим: звук, вопрос, ответ, пояснение."""

    HINTS = {"hear": "Какое слово звучит на месте пропуска?", "build": "Послушай и собери строку. Два слова лишние",
             "write": "Впиши слово, которое звучит на месте пропуска", "meaning": "О чём поётся в этой строке?",
             "pairs": "Соедини слова с переводом"}

    def __init__(self, core: Core, leave, again):
        super().__init__()
        self.core, self.leave, self.again = core, leave, again
        self.tasks: list[drills.Task] = []
        self.task: drills.Task | None = None
        self.state = "wait"          # wait | ask | told | result
        self.total = self.done = self.right = 0
        self.missed: list[drills.Task] = []
        self.setFocusPolicy(Qt.StrongFocus)

        self.name = label("", 20, 700)
        self.counter = label("", 14, muted=True)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(IconButton("back", "К списку тренировок", leave, 36))
        top.addWidget(self.name)
        top.addStretch()
        top.addWidget(self.counter)

        frame, box = panel()
        box.setContentsMargins(28, 24, 28, 24)
        box.setSpacing(14)
        self.song = ElideLabel(13, muted=True)
        self.hint = label("", 15, muted=True, wrap=True)
        self.sound = QWidget()
        sound = QHBoxLayout(self.sound)
        sound.setContentsMargins(0, 0, 0, 0)
        sound.setSpacing(8)
        self.play = button("Послушать", lambda: self._play())
        self.play.setIconSize(QSize(20, 20))
        self.play.setToolTip("Пробел")
        self.slow = button("Медленно", lambda: self._play(True))
        self.source = label("", 13, muted=True, wrap=True)
        sound.addWidget(self.play)
        sound.addWidget(self.slow)
        sound.addWidget(self.source, 1)
        self.question = label("", 27, 700, wrap=True)
        self.reveal = button("Показать текст", self._reveal, chip=True)
        self.built = QFrame()
        self.built.setObjectName("slot")
        self.built_flow = Flow(self.built)
        self.built_flow.setContentsMargins(10, 10, 10, 10)
        self.built.setMinimumHeight(60)
        self.tiles = QWidget()
        self.tiles_flow = Flow(self.tiles)
        self.input = QLineEdit(placeholderText="Что ты услышал?")
        self.input.returnPressed.connect(self._main_action)
        self.options = QWidget()
        self.grid = QGridLayout(self.options)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(10)
        self.option_buttons: list[QPushButton] = []
        self.verdict = label("", 18, 600, wrap=True)
        self.ru = label("", 16, muted=True, wrap=True)
        self.word_row = QWidget()
        word_row = QHBoxLayout(self.word_row)
        word_row.setContentsMargins(0, 0, 0, 0)
        word_row.setSpacing(8)
        self.word = label("", 16, 600)
        self.keep = button("В словарь", self._keep, chip=True)
        word_row.addWidget(self.word)
        word_row.addWidget(IconButton("speaker", "Произнести слово", self._speak, 32))
        word_row.addWidget(self.keep)
        word_row.addStretch()
        self.actions = QWidget()
        actions = QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 4, 0, 0)
        actions.setSpacing(10)
        self.main = button("", self._main_action, primary=True)
        self.skip = button("Не знаю", self._skip)
        self.home = button("К тренировкам", leave)
        for b in (self.main, self.skip, self.home):
            actions.addWidget(b)
        actions.addStretch()
        self.parts = (self.song, self.hint, self.sound, self.question, self.reveal, self.built, self.tiles, self.input, self.options,
                      self.verdict, self.ru, self.word_row, self.actions, self.main, self.skip, self.home)
        for w in self.parts[:13]:
            box.addWidget(w)
        box.setAlignment(self.reveal, Qt.AlignLeft)
        body = QWidget()
        body.setObjectName("page")
        inner = QVBoxLayout(body)
        inner.setContentsMargins(32, 0, 24, 24)
        inner.addWidget(frame)
        inner.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.NoFocus)
        scroll.setWidget(body)
        head = QWidget()
        head.setLayout(top)
        top.setContentsMargins(32, 26, 24, 14)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(head)
        outer.addWidget(scroll, 1)

    def _show(self, *visible: QWidget) -> None:
        for w in self.parts:
            w.setVisible(w in visible)

    # --- ход тренировки ---
    def wait(self, name: str) -> None:
        self.state, self.task = "wait", None
        self.name.setText(name)
        self.counter.setText("")
        self.question.setText("Готовлю задания…")
        self._show(self.question)

    def nothing(self, why: str) -> None:
        self.state = "result"
        self.question.setText("Заданий пока нет")
        self.ru.setText(why)
        self._show(self.question, self.ru, self.actions, self.home)

    def start(self, tasks: list[drills.Task]) -> None:
        self.tasks, self.missed = list(tasks), []
        self.total, self.done, self.right = len(tasks), 0, 0
        self._next()

    def _next(self) -> None:
        self.core.quiet()
        if not self.tasks:
            self._result()
            return
        task = self.task = self.tasks.pop(0)
        self.state = "ask"
        if not task.again:
            self.done += 1
        self.counter.setText("Ещё раз то, где была ошибка" if task.again else f"{self.done} из {self.total}")
        self.hint.setText(self.HINTS[task.kind])
        self.play.setIcon(style.icon("speaker", P.text))
        self.play.setText("Послушать")
        m = task.moment
        if m:
            source = self.core.sound_of(m)
            self.song.set_text(m.name)
            self.source.setText(SOURCES[source])
            self.slow.setVisible(source != "live")
        self.main.setText("Проверить")
        common = (self.song, self.hint, self.sound, self.actions, self.skip)
        getattr(self, f"_ask_{task.kind}")(task, common)
        if task.kind != "write":
            self.setFocus()
        if m:
            QTimer.singleShot(350, lambda: self.task is task and self.state == "ask" and self.isVisible() and self._play())

    def _set_options(self, values: list[str], columns: int, done) -> None:
        while item := self.grid.takeAt(0):
            item.widget().hide()
            item.widget().deleteLater()
        self.option_buttons = []
        for i, value in enumerate(values):
            b = button(value)
            b.setMinimumHeight(46)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _=False, n=i: done(n))
            self.grid.addWidget(b, i // columns, i % columns)
            self.option_buttons.append(b)

    def _ask_hear(self, task: drills.Task, common: tuple) -> None:
        self.question.setText(langs.hide(task.moment.line, task.word))
        self._set_options(task.options, 3, self._chosen)
        self._show(*common, self.question, self.options)

    def _ask_meaning(self, task: drills.Task, common: tuple) -> None:
        self.question.setText(task.moment.line)
        self._set_options([textwrap.fill(s, 58) for s in task.options], 1, self._chosen)
        self._show(*common, self.reveal, self.options)

    def _ask_write(self, task: drills.Task, common: tuple) -> None:
        self.question.setText(langs.hide(task.moment.line, task.word))
        self.input.clear()
        self.input.setEnabled(True)
        self._show(*common, self.question, self.input, self.main)
        self.input.setFocus()

    def _ask_build(self, task: drills.Task, common: tuple) -> None:
        self.chosen: list[int] = []
        self._tiles()
        self._show(*common, self.built, self.tiles, self.main)

    def _ask_pairs(self, task: drills.Task, common: tuple) -> None:
        left, right = [w for w, _ in task.pairs], [ru for _, ru in task.pairs]
        random.shuffle(left)
        random.shuffle(right)
        self.picked: int | None = None
        self.slips = 0
        self._set_options([v for pair in zip(left, right) for v in pair], 2, self._pair)
        self._show(self.hint, self.options, self.actions, self.skip)

    # --- ответы ---
    def _tiles(self) -> None:
        """Перерисовать плитки: выбранные сверху по порядку, остальные снизу на своих местах."""
        for flow, numbers in ((self.built_flow, self.chosen), (self.tiles_flow, range(len(self.task.options)))):
            flow.clear()
            for n in numbers:
                b = button(self.task.options[n], lambda n=n: self._tile(n))
                b.setFocusPolicy(Qt.NoFocus)
                if flow is self.tiles_flow and n in self.chosen:
                    b.setEnabled(False)
                    b.setProperty("used", True)
                b.setMinimumWidth(QFontMetrics(b.font()).horizontalAdvance(b.text()) + 34)
                flow.addWidget(b)
                b.show()
        self.built.updateGeometry()
        self.tiles.updateGeometry()
        self.main.setEnabled(bool(self.chosen) or self.state != "ask")

    def _tile(self, n: int) -> None:
        if self.state == "ask":
            self.chosen.remove(n) if n in self.chosen else self.chosen.append(n)
            self._tiles()

    def _pair(self, n: int) -> None:
        if self.picked is None or self.picked % 2 == n % 2:  # первый в паре или передумал
            if self.picked is not None:
                mark(self.option_buttons[self.picked], "")
            self.picked = n
            mark(self.option_buttons[n], "picked")
            return
        first, second = self.option_buttons[self.picked], self.option_buttons[n]
        word, ru = (first, second) if self.picked % 2 == 0 else (second, first)
        self.picked = None
        if (word.text(), ru.text()) in self.task.pairs:
            for b in (word, ru):
                mark(b, "right")
                b.setEnabled(False)
            if not any(b.isEnabled() for b in self.option_buttons):
                self._tell(self.slips == 0, "Все пары на месте" if not self.slips else
                           f"Готово, но с ошибками: {self.slips}")
        else:
            self.slips += 1
            for b in (word, ru):
                mark(b, "wrong")
            QTimer.singleShot(600, lambda: [mark(b, "") for b in (word, ru) if self._alive(b) and b.isEnabled()
                                            and b.property("state") == "wrong"])

    def _alive(self, b: QPushButton) -> bool:
        return any(b is o for o in self.option_buttons)

    def _chosen(self, n: int) -> None:
        if self.state != "ask":
            return
        ok = self.task.options[n] == self.task.right
        for i, b in enumerate(self.option_buttons):
            b.setEnabled(False)
            if self.task.options[i] == self.task.right:
                mark(b, "right")
            elif i == n:
                mark(b, "wrong")
        self._tell(ok, "Верно" if ok else "Не то")

    def _main_action(self) -> None:
        if self.state == "told":
            self._next()
        elif self.state == "result":
            self.again()
        elif self.state == "ask" and self.task.kind == "write":
            if typed := self.input.text().strip():
                result = drills.close(typed, self.task.word)
                self._tell(result != "wrong", {"right": "Верно", "almost": f"Почти: пишется {self.task.word}",
                                               "wrong": f"Здесь поётся {self.task.word}"}[result])
        elif self.state == "ask" and self.task.kind == "build" and self.chosen:
            ok = drills.same_words([self.task.options[n] for n in self.chosen], self.task.right)
            self._tell(ok, "Верно" if ok else "Не совсем. В песне так:")

    def _skip(self) -> None:
        if self.state != "ask":
            return
        if self.task.kind == "pairs":
            for b in self.option_buttons:
                b.setEnabled(False)
            self._tell(False, "\n".join(f"{w} — {ru}" for w, ru in self.task.pairs))
        else:
            for i, b in enumerate(self.option_buttons):
                b.setEnabled(False)
                if self.task.kind in ("hear", "meaning") and self.task.options[i] == self.task.right:
                    mark(b, "right")
            self._tell(False, f"Здесь поётся {self.task.word}" if self.task.word else "Вот эта строка:")

    def _tell(self, ok: bool, said: str) -> None:
        """Показать ответ: строку целиком, перевод и слово."""
        task, m = self.task, self.task.moment
        self.state = "told"
        if not task.again:
            self.right += ok
            self.core.count_answer(ok)
            if not ok:
                self.missed.append(task)
                task.again = True
                self.tasks.append(task)
        self.verdict.setText(said)
        self.verdict.setProperty("accent", ok)
        self.verdict.style().unpolish(self.verdict)
        self.verdict.style().polish(self.verdict)
        self.main.setText("Дальше")
        self.main.setEnabled(True)
        self.input.setEnabled(False)
        for w in (self.verdict, self.main):
            w.show()
        for w in (self.skip, self.reveal, self.tiles):
            w.hide()
        if m:
            self.question.setText(m.line)
            self.question.show()
            self.ru.setText(m.ru)
            self.ru.setVisible(bool(m.ru))
        if task.word:
            self.word.setText(f"{task.word} — {task.word_ru}" if task.word_ru else task.word)
            saved = self.core.store.has_word(task.word)
            self.keep.setText("В словаре" if saved else "В словарь")
            self.keep.setEnabled(not saved)
            self.word_row.show()
        self.setFocus()

    def _result(self) -> None:
        self.state, self.task = "result", None
        self.counter.setText("")
        self.question.setText(f"Верно {self.right} из {self.total}")
        wrong = [t for t in self.missed if t.moment][:6]
        self.verdict.setText("Без единой ошибки" if self.right == self.total else "Что стоит переслушать:" if wrong else "")
        self.ru.setText("\n".join(f"{t.moment.line}  ({t.word})" if t.word else t.moment.line for t in wrong))
        self.main.setText("Ещё раз")
        self.main.setEnabled(True)
        self._show(self.question, self.actions, self.main, self.home, *([self.verdict] if self.verdict.text() else []),
                   *([self.ru] if wrong else []))
        self.setFocus()

    # --- звук и словарь ---
    def _play(self, slow: bool = False) -> None:
        if self.task and self.task.moment:
            self.source.setText(SOURCES[self.core.play_moment(self.task.moment, slow)])

    def _reveal(self) -> None:
        self.question.show()
        self.reveal.hide()

    def _speak(self) -> None:
        if self.task and self.task.word:
            self.core.quiet()
            m = self.task.moment
            self.core.speak(self.task.word, "", langs.line_language(m.line, m.lang))

    def _keep(self) -> None:
        task = self.task
        row = self.core.store.song(task.moment.key)
        if not row:
            return
        song = Song(row["key"], row["artist"], row["title"], row["duration"])
        song.fill(row)
        i = task.moment.index
        if not (0 <= i < len(song.lines)) or song.lines[i] != task.moment.line:
            i = next((n for n, s in enumerate(song.lines) if s == task.moment.line), -1)
        if i >= 0 and not song.ru[i]:
            song.ru[i] = task.moment.ru
        self.keep.setEnabled(False)

        def ready(card: dict) -> None:
            self.core.add_word(card, song, i)
            if self.task is task:
                self.keep.setText("В словаре")

        def failed(_error) -> None:
            if self.task is task:
                self.keep.setEnabled(True)
                self.keep.setText("Не вышло, ещё раз")
        self.core.lookup(task.word, song, i, ready, failed)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key_Space and self.task and self.task.moment and not event.isAutoRepeat():
            self._play()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            if self.main.isVisible() and self.main.isEnabled():
                self._main_action()
        elif key == Qt.Key_Escape:
            self.leave()
        elif key == Qt.Key_Backspace and self.state == "ask" and self.task.kind == "build" and self.chosen:
            self._tile(self.chosen[-1])
        elif Qt.Key_1 <= key <= Qt.Key_9 and self.state == "ask" and self.options.isVisible():
            n = key - Qt.Key_1
            if n < len(self.option_buttons) and self.option_buttons[n].isEnabled():
                self.option_buttons[n].click()
        else:
            super().keyPressEvent(event)


# ---------- список тренировок ----------

class Mode(QPushButton):
    """Большая кнопка: значок, название, пояснение."""

    def __init__(self, icon_name: str, title: str, note: str, on_click):
        super().__init__()
        self.icon_name = icon_name
        self.setProperty("mode", True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAccessibleName(title)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.clicked.connect(lambda _=False: on_click())
        self.picture = QLabel()
        self.picture.setFixedSize(26, 26)
        self.title = label(title, 16, 700)
        self.note = label(note, 13, muted=True, wrap=True)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(self.title)
        texts.addWidget(self.note)
        box = QHBoxLayout(self)
        box.setContentsMargins(16, 13, 14, 13)
        box.setSpacing(14)
        box.addWidget(self.picture, 0, Qt.AlignTop)
        box.addLayout(texts, 1)
        for w in (self.picture, self.title, self.note):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.restyle()

    def restyle(self) -> None:
        self.picture.setPixmap(style.icon(self.icon_name, P.accent if self.isEnabled() else P.muted, 24).pixmap(24, 24))

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), 76)

    def minimumSizeHint(self) -> QSize:
        return QSize(180, 76)

    def set_ready(self, ready: bool, note: str) -> None:
        self.setEnabled(ready)
        self.note.setText(note)
        self.restyle()


class TrainPage(Page):
    def __init__(self, core: Core):
        super().__init__(core)
        self._found: dict[tuple, list[drills.Moment]] = {}  # строки песен: разбор повторяем, только когда текст изменился
        self._kind = ""
        self._turn = 0
        self.review = Review(core, self.home)
        self.drill = Drill(core, self.home, lambda: self.start(self._kind))

        body = QWidget()
        body.setObjectName("page")
        box = QVBoxLayout(body)
        box.setContentsMargins(32, 26, 24, 24)
        box.setSpacing(12)
        self.today = label("", 14, muted=True)
        top = QHBoxLayout()
        top.addWidget(heading("Тренировка"))
        top.addStretch()
        top.addWidget(self.today)
        box.addLayout(top)

        frame, mix = panel()
        row = QHBoxLayout()
        row.setSpacing(12)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(label("Вперемешку", 20, 700))
        self.mix_note = label("", 14, muted=True, wrap=True)
        texts.addWidget(self.mix_note)
        row.addLayout(texts, 1)
        self.songs = button("", self._pick, chip=True)
        self.songs.setToolTip("Из каких песен брать строки")
        self.go = button("Начать", lambda: self.start("mix"), primary=True)
        row.addWidget(self.songs)
        row.addWidget(self.go)
        mix.addLayout(row)
        box.addWidget(frame)

        self.modes: dict[str, Mode] = {}
        grid = QGridLayout()
        grid.setSpacing(10)
        self.words = Mode("book", "Слова на сегодня", "", self._review)
        for i, (kind, (icon_name, title, note)) in enumerate(drills.KINDS.items()):
            self.modes[kind] = Mode(icon_name, title, note, lambda kind=kind: self.start(kind))
            grid.addWidget(self.modes[kind], i // 2, i % 2)
        grid.addWidget(self.words, 2, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        box.addLayout(grid)

        keep, keep_box = panel()
        row = QHBoxLayout()
        row.setSpacing(12)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(label("Запоминать моменты песен", 15, 600))
        self.keep_note = label("", 13, muted=True, wrap=True)
        texts.addWidget(self.keep_note)
        row.addLayout(texts, 1)
        self.forget = button("Удалить", self._forget, chip=True)
        self.keep = Toggle(core.store.get("clips"), self._keep)
        row.addWidget(self.forget)
        row.addWidget(self.keep)
        keep_box.addLayout(row)
        box.addWidget(keep)
        box.addStretch()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        self.stack = QStackedWidget()
        for w in (scroll, self.review, self.drill):
            self.stack.addWidget(w)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.stack)
        self._soon = QTimer(self, interval=400, singleShot=True)
        self._soon.timeout.connect(lambda: self.isVisible() and self.refresh())
        core.clipsChanged.connect(self._soon.start)

    # --- откуда берём строки ---
    def _rows(self) -> list[dict]:
        """Песни для тренировки по выбору человека."""
        rows = [r for r in self.core.store.songs() if r["lyrics"]["lines"]]
        chosen = self.core.store.get("train_song")
        if chosen == "now":
            chosen = self.core.song.key if self.core.song else ""
            return [r for r in rows if r["key"] == chosen]
        return [r for r in rows if r["key"] == chosen] or rows

    def _moments(self, row: dict) -> list[drills.Moment]:
        data = row["lyrics"]
        stamp = (row["key"], len(data["lines"]), hash(tuple(data["times"] or ())), any(data.get("ru") or []))
        if stamp not in self._found:
            self._found[stamp] = drills.of_song(row)
        return self._found[stamp]

    def _pick(self) -> None:
        menu, store = QMenu(self), self.core.store

        def add(title: str, value: str) -> None:
            action = menu.addAction(title.replace("&", "&&"), lambda: (store.set("train_song", value), self.refresh()))
            action.setCheckable(True)
            action.setChecked(store.get("train_song") == value)
        add("Все песни", "")
        add("Та, что сейчас играет", "now")
        menu.addSeparator()
        for row in [r for r in store.songs() if r["lyrics"]["lines"] and self._moments(r)][:18]:
            loud = sum(self.core.clips.has(m.key, m.line) for m in self._moments(row))
            add(textwrap.shorten(f"{row['artist']} — {row['title']}", 58, placeholder="…") + (f"  ·  записано {loud}" if loud else ""),
                row["key"])
        menu.exec(self.songs.mapToGlobal(QPoint(0, self.songs.height() + 4)))

    # --- список ---
    def refresh(self) -> None:
        if self.stack.currentIndex():
            return
        core, store = self.core, self.core.store
        rows = self._rows()
        lines = sum(len(self._moments(r)) for r in rows)
        chosen = store.get("train_song")
        self.songs.setText("Песня: играет сейчас" if chosen == "now" else "Песни: все" if len(rows) != 1 or not chosen else
                           "Песня: " + textwrap.shorten(rows[0]["title"], 26, placeholder="…"))
        ready = lines >= 4
        self.mix_note.setText(f"До 10 заданий разного вида. В запасе {plural(lines, 'строка', 'строки', 'строк')} из "
                              f"{plural(len(rows), 'песни', 'песен', 'песен')}" if ready else
                              "Сейчас ничего не играет или у песни нет текста. Выбери другие песни справа" if chosen == "now" else
                              "Включи песню с текстом, и здесь появятся задания из её строк")
        self.go.setEnabled(ready)
        for kind, mode in self.modes.items():
            mode.set_ready(ready, drills.KINDS[kind][2])
        due, total = store.due_count(), len(store.words())
        self.words.set_ready(bool(due), f"Пора повторить: {due}" if due else
                             "Всё повторено, загляни позже" if total else "Словарь пуст: добавляй слова из песен")
        done, right = store.get("train_days").get(time.strftime("%Y-%m-%d"), (0, 0))
        self.today.setText(f"Сегодня верно {right} из {done}" if done else "")
        files = core.clips.files()
        self.forget.setVisible(bool(files))
        have = f" Записано: {plural(len(files), 'строка', 'строки', 'строк')}, {core.clips.megabytes():.0f} МБ." if files else ""
        self.keep_note.setText("Пока музыка играет, программа записывает короткие строки со звука колонок, чтобы ты слышал в упражнениях "
                               f"саму песню, а не диктора. Записи остаются на этом компьютере.{have}")
        self.keep.blockSignals(True)
        self.keep.setChecked(store.get("clips"))
        self.keep.blockSignals(False)
        self.keep.update()

    def _keep(self, on: bool) -> None:
        self.core.store.set("clips", on)
        self.core.catch()

    def _forget(self) -> None:
        menu = QMenu(self)
        menu.addAction("Удалить все записи песен", lambda: (self.core.clips.clear(), self.refresh()))
        menu.exec(self.forget.mapToGlobal(QPoint(0, self.forget.height() + 4)))

    # --- запуск ---
    def home(self) -> None:
        self._turn += 1
        self.drill.task = None
        self.core.leave_training()
        self.stack.setCurrentIndex(0)
        self.refresh()

    def _review(self) -> None:
        self.stack.setCurrentWidget(self.review)
        self.review.start()

    def start(self, kind: str) -> None:
        core, store = self.core, self.core.store
        self._kind, self._turn = kind, self._turn + 1
        turn, rows = self._turn, self._rows()
        found = [m for r in rows for m in self._moments(r)]
        ready = {w: ru for r in rows for w, ru in (r["lyrics"].get("words_ru") or {}).items()}
        liked = store.known()
        self.drill.wait("Вперемешку" if kind == "mix" else drills.KINDS[kind][1])
        self.stack.setCurrentWidget(self.drill)
        core.enter_training()

        def done(tasks: list[drills.Task]) -> None:
            if turn != self._turn:
                return  # пока готовили, человек вышел или начал другую
            if tasks:
                self.drill.start(tasks)
            else:
                self.drill.nothing("Переводчик просит подождать. Включи запасной переводчик в настройках или выбери упражнение без "
                                   "перевода." if kind in ("meaning", "pairs") else "Из этих строк задания не получились. Выбери другую песню.")
        core.background(lambda: drills.round_of(kind, found, lambda m: core.sound_of(m) != "voice", ready, liked), done,
                        lambda _e: done([]))

    def showEvent(self, event) -> None:
        if self.stack.currentWidget() is self.drill and self.drill.task:
            self.core.enter_training()  # вернулись к недоделанной тренировке
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        if self.stack.currentWidget() is self.drill:
            self.core.leave_training()
        super().hideEvent(event)
