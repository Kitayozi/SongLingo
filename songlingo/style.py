"""Темы, иконки и таблица стилей. Цвета берутся из assets/themes.json."""
from __future__ import annotations

import json
import sys
from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import langs
from .core import ROOT

ASSETS = ROOT / "assets"
THEMES: dict[str, dict[str, str]] = json.loads((ASSETS / "themes.json").read_text("utf-8"))
# Второй шрифт в списке стоит 50 МБ памяти: Qt сразу читает все шрифты Windows. Поэтому обычно он один.
# Ровные шрифты для японского, корейского и китайского добавляются, когда такой текст встретился: без них он рисуется точками.
FONTS = ("Segoe UI Variable Display" if sys.getwindowsversion().build >= 22000 else "Segoe UI",)
ASIAN = ("Yu Gothic UI", "Malgun Gothic", "Microsoft YaHei UI")
_families = list(FONTS)


def families() -> list[str]:
    return _families


def meet(text: str) -> bool:
    """Посмотреть на новый текст. True — в нём впервые азиатское письмо, шрифты сменились и окна пора перерисовать."""
    if len(_families) > 1 or not langs.ASIAN.search(text):
        return False
    _families.extend(ASIAN)
    return True


class Palette:
    """Текущие цвета. Один объект на приложение, обновляется через apply()."""
    bg = surface = raised = text = muted = accent = on_accent = QColor()
    dark = True

    def apply(self, theme: str, cover_accent: QColor | None = None) -> None:
        colors = THEMES.get(theme) or next(iter(THEMES.values()))
        for name, value in colors.items():
            setattr(self, name, QColor(value))
        self.dark = self.bg.lightnessF() < 0.5
        if cover_accent:
            self.accent = readable(cover_accent, self.dark)
        self.on_accent = QColor("#141416" if luminance(self.accent) > 0.32 else "#FFFFFF")


P = Palette()


def luminance(c: QColor) -> float:
    def lin(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(c.redF()) + 0.7152 * lin(c.greenF()) + 0.0722 * lin(c.blueF())


def readable(c: QColor, dark: bool) -> QColor:
    """Подтянуть светлоту цвета, чтобы он читался на фоне темы."""
    h, s, l, _ = c.getHslF()
    s = min(s, 0.85)
    for _ in range(40):
        c = QColor.fromHslF(max(h, 0), s, l)
        if (luminance(c) > 0.34) if dark else (luminance(c) < 0.16):
            break
        l = min(0.95, l + 0.02) if dark else max(0.05, l - 0.02)
    return c


def cover_color(data: bytes) -> QColor | None:
    """Самый заметный насыщенный цвет обложки; None для чёрно-белых."""
    image = QImage.fromData(data)
    if image.isNull():
        return None
    image = image.scaled(24, 24, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    buckets: dict[int, list] = {}
    for y in range(24):
        for x in range(24):
            c = image.pixelColor(x, y)
            weight = c.hslSaturationF() * (1 - abs(2 * c.lightnessF() - 1))
            if weight > 0.12:
                bucket = buckets.setdefault(c.hslHue() // 24, [0.0, 0.0, c])
                bucket[0] += weight
                if weight > bucket[1]:
                    bucket[1:] = [weight, c]
    if not buckets:
        return None
    best = max(buckets.values(), key=lambda b: b[0])
    return best[2] if best[0] > 12 else None


def font(size: float, weight: int = 400) -> QFont:
    f = QFont()
    f.setFamilies(_families)
    f.setPixelSize(round(size))
    f.setWeight(QFont.Weight(weight))
    return f


def mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor.fromRgbF(*(x + (y - x) * t for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


@lru_cache(maxsize=256)
def _pixmap(name: str, color: str, size: int) -> QPixmap:
    svg = (ASSETS / "icons" / f"{name}.svg").read_text("utf-8").replace("currentColor", color)
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return pixmap


def icon(name: str, color: QColor, size: int = 20) -> QIcon:
    return QIcon(_pixmap(name, color.name(), size))


def logo(size: int = 64) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(str(ASSETS / "logo.svg")).render(painter)
    painter.end()
    return pixmap


def rounded_cover(data: bytes, size: int, radius: int) -> QPixmap:
    """Обложка со скруглением; без обложки — нота на фоне темы."""
    out = QPixmap(size * 2, size * 2)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size * 2, size * 2), radius * 2, radius * 2)
    painter.setClipPath(path)
    image = QImage.fromData(data) if data else QImage()
    if image.isNull():
        painter.fillRect(out.rect(), mix(P.raised, P.accent, 0.25))
        note = _pixmap("lyrics", P.accent.name(), size)
        margin = size // 2
        painter.drawPixmap(QRectF(margin, margin, size, size), note, QRectF(note.rect()))
    else:
        image = image.scaled(out.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        painter.drawImage((out.width() - image.width()) // 2, (out.height() - image.height()) // 2, image)
    painter.end()
    out.setDevicePixelRatio(2)
    return out


def rgba(c: QColor, alpha: float) -> str:
    return f"rgba({c.red()},{c.green()},{c.blue()},{round(alpha * 255)})"


def sheet() -> str:
    t, m, a, r, s, b = (c.name() for c in (P.text, P.muted, P.accent, P.raised, P.surface, P.bg))
    hover = mix(P.raised, P.text, 0.08).name()
    return f"""
    * {{ font-family: {", ".join(f'"{name}"' for name in _families)}; color: {t}; outline: none; }}
    QLabel {{ background: transparent; }}
    QLabel[muted="true"] {{ color: {m}; }}
    QLabel[accent="true"] {{ color: {a}; }}
    #page, #root {{ background: {b}; }}
    #side {{ background: {s}; }}
    #panel {{ background: {s}; border-radius: 14px; }}
    #lines {{ background: transparent; }}
    #tools {{ background: {r}; border-radius: 10px; }}
    QToolTip {{ background: {r}; color: {t}; border: none; padding: 5px 8px; }}
    QPushButton {{ background: {r}; border: none; border-radius: 10px; padding: 9px 16px; font-size: 14px; }}
    QPushButton:hover {{ background: {hover}; }}
    QPushButton:focus {{ border: 1px solid {a}; padding: 8px 15px; }}
    QPushButton:disabled {{ color: {m}; }}
    QPushButton[primary="true"] {{ background: {a}; color: {P.on_accent.name()}; font-weight: 600; }}
    QPushButton[primary="true"]:hover {{ background: {mix(P.accent, P.text, 0.18).name()}; }}
    QPushButton[primary="true"]:disabled {{ background: {r}; color: {m}; }}
    QPushButton[state="right"] {{ background: {mix(P.raised, QColor("#3FBF7F"), 0.55).name()}; }}
    QPushButton[state="wrong"] {{ background: {mix(P.raised, QColor("#E5484D"), 0.55).name()}; }}
    QPushButton[state="right"]:disabled, QPushButton[state="wrong"]:disabled {{ color: {t}; }}
    QPushButton[state="picked"] {{ border: 1px solid {a}; padding: 8px 15px; }}
    QPushButton[used="true"] {{ background: transparent; color: {r}; }}
    QPushButton[mode="true"] {{ background: {s}; border-radius: 14px; }}
    QPushButton[mode="true"]:hover {{ background: {r}; }}
    QPushButton[mode="true"]:focus {{ border: 1px solid {a}; }}
    QPushButton[mode="true"] QLabel:disabled {{ color: {m}; }}
    #slot {{ background: {b}; border-radius: 12px; }}
    QPushButton[nav="true"] {{ background: transparent; text-align: left; padding: 10px 12px; color: {m}; }}
    QPushButton[nav="true"]:hover {{ background: {rgba(P.text, .06)}; color: {t}; }}
    QPushButton[nav="true"]:checked {{ background: {r}; color: {t}; font-weight: 600; }}
    QPushButton[chip="true"] {{ padding: 6px 12px; border-radius: 9px; font-size: 13px; }}
    QPushButton[tight="true"] {{ padding: 6px 9px; }}
    QPushButton[chip="true"]:checked {{ background: {a}; color: {P.on_accent.name()}; }}
    QToolButton {{ background: transparent; border: none; border-radius: 9px; }}
    QToolButton:hover {{ background: {rgba(P.text, .10)}; }}
    QToolButton:focus {{ border: 1px solid {a}; }}
    QLineEdit {{ background: {r}; border: 1px solid transparent; border-radius: 10px; padding: 9px 12px;
                 font-size: 14px; selection-background-color: {a}; selection-color: {P.on_accent.name()}; }}
    QLineEdit:focus {{ border-color: {a}; }}
    QScrollArea, QListWidget {{ background: transparent; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {rgba(P.text, .18)}; border-radius: 3px; min-height: 36px; }}
    QScrollBar::handle:vertical:hover {{ background: {rgba(P.text, .32)}; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page
        {{ background: transparent; height: 0; }}
    QSlider::groove:horizontal {{ background: {r}; height: 4px; border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {a}; border-radius: 2px; }}
    QSlider::handle:horizontal {{ background: {t}; width: 16px; margin: -6px 0; border-radius: 8px; }}
    QSlider::handle:horizontal:disabled {{ background: {r}; }}
    QSlider::sub-page:horizontal:disabled {{ background: {r}; }}
    QMenu {{ background: {s}; border: 1px solid {r}; padding: 6px; }}
    QMenu::item {{ padding: 7px 22px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {r}; }}
    QMenu::separator {{ height: 1px; background: {r}; margin: 5px 8px; }}
    """
