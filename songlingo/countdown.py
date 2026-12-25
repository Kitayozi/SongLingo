"""Отсчёт до первых слов: кольцо с секундами, а под конец крупные 3, 2, 1."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import style
from .core import Core
from .style import P

LAST = 3           # с какой секунды считаем крупно
CALM, LIVELY = 200, 33  # как часто перерисовывать: кольцо и последние секунды


def clock(seconds: float) -> str:
    """14 → «14», 65 → «1:05»."""
    whole = max(1, math.ceil(seconds))
    return str(whole) if whole < 60 else f"{whole // 60}:{whole % 60:02}"


def _faded(color: QColor, alpha: float) -> QColor:
    color = QColor(color)
    color.setAlphaF(max(0.0, min(1.0, alpha)))
    return color


class Countdown(QWidget):
    """compact — только кольцо, на месте обложки. Таймер идёт, лишь пока отсчёт виден и песня играет."""

    def __init__(self, core: Core, compact: bool = False):
        super().__init__()
        self.core, self.compact = core, compact
        self.scale = 1.0
        self.title = self.line = self.ru = ""
        self.left = self.total = 0.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents)  # виджет перетаскивается и за отсчёт
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._step)
        core.playbackChanged.connect(self._run)
        core.tick.connect(lambda _at: self.isVisible() and self._step())  # перемотали на паузе

    def begin(self, left: float, total: float, title: str, line: str, ru: str) -> None:
        self.left, self.total = left, max(total, left, 0.1)
        self.title, self.line, self.ru = title, line, ru
        self._run()
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._run()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _run(self) -> None:
        if self.isVisible() and self.core.playback.playing:
            self._timer.start(LIVELY if self.left < LAST + 0.3 else CALM)
        else:
            self._timer.stop()

    def _step(self) -> None:
        found = self.core.until_line()
        if not found:
            return
        left = found[0]
        if 0 < left - self.left < 0.8:
            return  # плеер уточнил секунду: цифра не должна прыгать назад
        lively = self.left < LAST + 0.3
        self.left = left
        if (left < LAST + 0.3) != lively:
            self._run()
        self.update()

    # --- рисунок ---
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.compact:
            self._ring(painter, QRectF(self.rect()), self.left <= LAST)
        elif self.left <= LAST:
            self._three(painter)
        else:
            self._wait(painter)

    def _digit(self, painter: QPainter, where: QRectF, what: str, size: float, color: QColor) -> None:
        painter.setFont(style.font(max(size, 7), 700))
        painter.setPen(color)
        painter.drawText(where, Qt.AlignCenter | Qt.TextDontClip, what)

    def _ring(self, painter: QPainter, where: QRectF, last: bool) -> None:
        width = max(2.5, where.width() * 0.07)
        circle = where.adjusted(width / 2 + 1, width / 2 + 1, -width / 2 - 1, -width / 2 - 1)
        share = self.left / self.total
        if last:  # каждая секунда — новый круг
            share = self.left - math.ceil(self.left) + 1
            painter.setPen(Qt.NoPen)
            painter.setBrush(_faded(P.accent, 0.18 + 0.3 * share))
            painter.drawEllipse(circle)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(P.raised, width))
        painter.drawEllipse(circle)
        painter.setPen(QPen(P.accent, width, Qt.SolidLine, Qt.RoundCap))
        painter.drawArc(circle, 90 * 16, round(share * 360 * 16))
        text = clock(self.left)
        size = where.width() * ((0.42 + 0.14 * max(0.0, share - 0.6)) if last else 0.36 if len(text) < 3 else 0.27)
        self._digit(painter, where, text, size, P.text)

    def _wait(self, painter: QPainter) -> None:
        k, height = self.scale, self.height()
        side = min(height, 68 * k)
        self._ring(painter, QRectF(0, (height - side) / 2, side, side), False)
        left, room = side + 16 * k, self.width() - side - 16 * k
        rows = [(self.title, 17, 600, P.text), (self.line, 14, 500, P.text), (self.ru, 13, 400, P.muted)]
        rows = [(what, style.font(size * k, weight), color) for what, size, weight, color in rows if what]
        heights = [QFontMetricsF(font).height() for _, font, _ in rows]
        y = (height - sum(heights)) / 2
        for (what, font, color), row in zip(rows, heights):
            painter.setFont(font)
            painter.setPen(color)
            painter.drawText(QRectF(left, y, room, row), Qt.AlignLeft | Qt.AlignVCenter,
                             QFontMetricsF(font).elidedText(what, Qt.ElideRight, room))
            y += row

    def _three(self, painter: QPainter) -> None:
        k = self.scale
        now = max(1, math.ceil(self.left))
        fresh = max(0.0, self.left - now + 1)  # 1 — секунда только началась, 0 — кончилась
        pop = max(0.0, (fresh - 0.65) / 0.35) ** 2  # короткий толчок в начале секунды
        side, gap = 50 * k, 26 * k
        font = style.font(14 * k, 500)
        row = QFontMetricsF(font).height()
        top = (self.height() - side - 7 * k - row) / 2
        x = (self.width() - side * LAST - gap * (LAST - 1)) / 2
        for n in range(LAST, 0, -1):
            circle = QRectF(x, top, side, side)
            painter.setPen(Qt.NoPen)
            if n == now:
                spread = (1 - fresh) * 11 * k  # волна, которая расходится от цифры
                painter.setBrush(_faded(P.accent, 0.35 * fresh))
                painter.drawEllipse(circle.adjusted(-spread, -spread, spread, spread))
                grow = pop * 4 * k
                painter.setBrush(P.accent)
                painter.drawEllipse(circle.adjusted(-grow, -grow, grow, grow))
                self._digit(painter, circle, str(n), (26 + 7 * pop) * k, P.on_accent)
            else:
                painter.setBrush(_faded(P.accent, 0.22) if n > now else P.raised)
                painter.drawEllipse(circle)
                self._digit(painter, circle, str(n), 20 * k, _faded(P.muted, 0.6) if n > now else P.muted)
            if n > 1:  # чёрточка к следующей цифре
                painter.setPen(QPen(_faded(P.accent, 0.5) if n > now else P.raised, 2.5 * k, Qt.SolidLine, Qt.RoundCap))
                y = top + side / 2
                painter.drawLine(QPointF(x + side + 8 * k, y), QPointF(x + side + gap - 8 * k, y))
            x += side + gap
        painter.setFont(font)
        painter.setPen(P.muted)
        painter.drawText(QRectF(0, top + side + 7 * k, self.width(), row), Qt.AlignCenter,
                         QFontMetricsF(font).elidedText(self.line, Qt.ElideRight, self.width()))
