"""Где стоит виджет и когда он затухает."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from PySide6.QtCore import QObject, QPoint, QPropertyAnimation, QRect, QTimer
from PySide6.QtGui import QCursor, QGuiApplication, QScreen
from PySide6.QtWidgets import QApplication, QWidget

from .store import Store

# Место: доля свободной ширины и высоты экрана и подпись.
SPOTS = {
    "tl": (0, 0, "Слева сверху"), "tc": (.5, 0, "Сверху по центру"), "tr": (1, 0, "Справа сверху"),
    "ml": (0, .5, "Слева посередине"), "mr": (1, .5, "Справа посередине"),
    "bl": (0, 1, "Слева снизу"), "bc": (.5, 1, "Снизу по центру"), "br": (1, 1, "Справа снизу"),
}
MARGIN = 12  # отступ от края экрана
PULL = 14    # при свободном перемещении край или середина притягивают с такого расстояния

USER = ctypes.WinDLL("user32")
USER.GetWindowLongPtrW.argtypes, USER.GetWindowLongPtrW.restype = [wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t
USER.SetWindowLongPtrW.argtypes, USER.SetWindowLongPtrW.restype = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
EX_STYLE, CLICK_THROUGH = -20, 0x20


def spot_point(spot: str, area: QRect, width: int, height: int) -> QPoint:
    x, y, _ = SPOTS[spot]
    return QPoint(area.x() + MARGIN + round((area.width() - width - 2 * MARGIN) * x),
                  area.y() + MARGIN + round((area.height() - height - 2 * MARGIN) * y))


def nearest(point: QPoint, area: QRect, width: int, height: int) -> str:
    def far(spot: str) -> int:
        gap = spot_point(spot, area, width, height) - point
        return gap.x() ** 2 + gap.y() ** 2
    return min(SPOTS, key=far)


def inside(point: QPoint, area: QRect, width: int, height: int) -> QPoint:
    """Ближайшая точка, при которой виджет виден целиком."""
    return QPoint(max(area.x(), min(point.x(), area.x() + area.width() - width)),
                  max(area.y(), min(point.y(), area.y() + area.height() - height)))


def align(point: QPoint, area: QRect, width: int, height: int) -> QPoint:
    """Почти у края или у середины — поставить ровно."""
    def pull(value: int, start: int, spare: int) -> int:
        lines = (start + MARGIN, start + spare // 2, start + spare - MARGIN)
        close = min(lines, key=lambda line: abs(line - value))
        return close if abs(close - value) <= PULL else value
    return QPoint(pull(point.x(), area.x(), area.width() - width), pull(point.y(), area.y(), area.height() - height))


def screen_named(name: str) -> QScreen:
    return next((s for s in QGuiApplication.screens() if s.name() == name), None) or QGuiApplication.primaryScreen()


class Fade(QObject):
    """Гасит виджет, когда мышь не на нём, и возвращает, когда навели.

    Невидимый пропускает нажатия насквозь и появляется, только если мышь задержалась: иначе он выскакивал бы
    под рукой, когда человек закрывает чужое окно.
    """
    DWELL = 0.25

    def __init__(self, widget: QWidget, store: Store):
        super().__init__(widget)
        self.widget, self.store = widget, store
        self.level = 1.0          # к какой видимости идём
        self.cursor, self.now = QCursor.pos, time.monotonic
        self.held = lambda: False  # виджет сейчас тащат
        self._since = self.now()
        self._over: float | None = None
        self._through = False
        self._timer = QTimer(self, interval=100)
        self._timer.timeout.connect(self.step)
        self._anim = QPropertyAnimation(widget, b"windowOpacity", self)

    def low(self) -> float:
        """Видимость, когда мышь не на виджете. 1 — не затухает."""
        mode = self.store.get("widget_fade")
        if mode == "off" or not (self.store.get("widget_compact") or self.store.get("fade_full")):
            return 1.0
        return self.store.get("fade_to") / 100 if mode == "dim" else 0.0

    def refresh(self) -> None:
        """Настройки изменились, виджет показали или спрятали."""
        low = self.low()
        if low < 1 and self.widget.isVisible():
            self._timer.start()
            if self.level < 1:
                self._go(low)
        else:
            self._timer.stop()
            self.wake()

    def wake(self) -> None:
        self._since, self._over = self.now(), None
        self._go(1.0)

    def step(self) -> None:
        now = self.now()
        if self.widget.frameGeometry().contains(self.cursor()):
            if self.level == 0:
                self._over = now if self._over is None else self._over
                if now - self._over < self.DWELL:
                    return
            self.wake()
        elif self.level == 1 and (self.held() or QApplication.activePopupWidget()):
            self._since = now  # открыто меню, громкость или карточка слова
        else:
            self._over = None
            if self.level == 1 and now - self._since >= self.store.get("fade_after"):
                self._go(self.low())

    def _go(self, level: float) -> None:
        if level == self.level:
            return
        self._anim.stop()
        self._anim.setDuration(140 if level > self.level else 450)
        self._anim.setStartValue(self.widget.windowOpacity())
        self._anim.setEndValue(level)
        self.level = level
        self._pass_clicks(level == 0)
        self._anim.start()

    def _pass_clicks(self, on: bool) -> None:
        if on != self._through:
            self._through = on
            hwnd = int(self.widget.winId())
            style = USER.GetWindowLongPtrW(hwnd, EX_STYLE)
            USER.SetWindowLongPtrW(hwnd, EX_STYLE, style | CLICK_THROUGH if on else style & ~CLICK_THROUGH)
