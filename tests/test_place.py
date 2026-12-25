"""Где стоит виджет, как его тащат и как он затухает. Сеть и плеер не нужны."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("SONGLINGO_HOME", tempfile.mkdtemp(prefix="songlingo-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QT = QApplication.instance() or QApplication(["test", "--demo"])
QT.setQuitOnLastWindowClosed(False)

import main  # noqa: E402
from songlingo import place  # noqa: E402

AREA = QRect(100, 50, 1500, 800)
AWAY = QPoint(-9000, -9000)


class Geometry(unittest.TestCase):
    def test_every_spot_is_its_own_nearest(self):
        for spot in place.SPOTS:
            point = place.spot_point(spot, AREA, 440, 60)
            self.assertEqual(place.nearest(point + QPoint(20, -9), AREA, 440, 60), spot)
            self.assertTrue(AREA.contains(QRect(point.x(), point.y(), 440, 60)), spot)
        self.assertEqual(place.spot_point("tl", AREA, 440, 60), QPoint(112, 62))
        self.assertEqual(place.spot_point("br", AREA, 440, 60), QPoint(1600 - 12 - 440, 850 - 12 - 60))
        self.assertEqual(place.spot_point("tc", AREA, 440, 60).x() + 220, 850)

    def test_nothing_stays_behind_the_edge(self):
        for x in (-5000, 90, 700, 1590, 9000):
            for y in (-5000, 40, 400, 849, 9000):
                point = place.inside(QPoint(x, y), AREA, 440, 60)
                self.assertTrue(AREA.contains(QRect(point.x(), point.y(), 440, 60)), (x, y))

    def test_free_move_is_pulled_only_when_close(self):
        self.assertEqual(place.align(QPoint(120, 55), AREA, 440, 60), QPoint(112, 62))
        self.assertEqual(place.align(QPoint(625, 300), AREA, 440, 60), QPoint(630, 300))
        self.assertEqual(place.align(QPoint(300, 200), AREA, 440, 60), QPoint(300, 200))


class Widget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.App(QT)
        cls.core, cls.widget, cls.fade = cls.app.core, cls.app.widget, cls.app.widget.fade

    @classmethod
    def tearDownClass(cls):
        cls.app.quit()

    def setUp(self):
        self.time = 100.0
        self.fade.now, self.fade.cursor = lambda: self.time, lambda: AWAY
        self.set(widget=True, widget_compact=True, widget_mode="top", widget_place="magnet", widget_spot="tr", widget_screen="",
                 widget_pos=None, widget_fade="dim", fade_after=3, fade_to=50, fade_full=False, scale=100)
        self.fade._timer.stop()
        self.land()

    def tearDown(self):
        self.set(widget=False, widget_compact=False)

    def set(self, **values):
        for key, value in values.items():
            self.core.store.set(key, value)
        self.core.widgetChanged.emit()

    def land(self):
        """Дождаться конца проезда."""
        if self.widget._slide.state() == self.widget._slide.State.Running:
            self.widget._slide.setCurrentTime(self.widget._slide.duration())
        QT.processEvents()

    def mouse(self, kind, point: QPoint, buttons=Qt.LeftButton):
        w = self.widget
        QT.sendEvent(w, QMouseEvent(kind, QPointF(point - w.pos()), QPointF(point), Qt.LeftButton, buttons, Qt.NoModifier))

    def drag(self, to: QPoint):
        """Взять за левый верхний угол и отпустить в точке to."""
        start = self.widget.pos() + QPoint(5, 5)
        self.mouse(QEvent.MouseButtonPress, start)
        self.mouse(QEvent.MouseMove, start + QPoint(30, 30))
        self.mouse(QEvent.MouseMove, to)
        held = QRect(self.widget.geometry())
        self.mouse(QEvent.MouseButtonRelease, to, Qt.NoButton)
        self.land()
        return held

    def spot(self, name):
        area = place.screen_named("").availableGeometry()
        return place.spot_point(name, area, self.widget.width(), self.widget.height())

    def test_magnet_takes_the_nearest_spot(self):
        area = place.screen_named("").availableGeometry()
        for name in place.SPOTS:
            self.drag(self.spot(name) + QPoint(area.width() // 14, area.height() // 14 * (-1 if name[0] == "b" else 1)))
            self.assertEqual((self.core.store.get("widget_spot"), self.widget.pos()), (name, self.spot(name)))

    def test_place_from_the_settings(self):
        page = self.app.window.pages["settings"]
        for name, button in page.map.spots.items():
            button.click()
            self.land()
            self.assertEqual(self.widget.pos(), self.spot(name))
            self.assertEqual([n for n, b in page.map.spots.items() if b.isChecked()], [name])
        page.place.buttons["free"].click()
        self.assertEqual((self.core.store.get("widget_place"), [b for b in page.map.spots.values() if b.isChecked()]), ("free", []))
        self.assertEqual(self.widget.pos(), self.spot("br"))  # остался, где стоял
        page.place.buttons["magnet"].click()
        self.assertTrue(page.map.spots["br"].isChecked())

    def test_folding_keeps_the_edge(self):
        for name in place.SPOTS:
            for compact in (False, True):
                self.set(widget_spot=name, widget_compact=compact)
                self.land()
                self.assertEqual(self.widget.pos(), self.spot(name), (name, compact))

    def test_free_place_never_leaves_the_screen(self):
        self.set(widget_place="free", widget_pos=[300, 300])
        self.land()
        self.assertEqual(self.widget.pos(), QPoint(300, 300))
        whole = place.screen_named("").availableGeometry()
        for corner in (whole.topLeft(), whole.topRight(), whole.bottomLeft(), whole.bottomRight()):
            held = self.drag(corner)
            self.assertTrue(whole.contains(held), corner)
            self.assertTrue(whole.contains(self.widget.geometry()), corner)
            self.assertEqual(self.core.store.get("widget_pos"), [self.widget.x(), self.widget.y()])
        full = place.screen_named("").geometry()
        self.set(widget_pos=[570, full.bottom() - 30])  # стоял на панели задач: она закрывала его собой
        self.land()
        self.assertTrue(whole.contains(self.widget.geometry()))
        self.set(widget_pos=[90000, 90000])  # монитор отключили
        self.land()
        self.assertTrue(whole.contains(self.widget.geometry()))

    def test_first_start_keeps_the_side_where_it_was(self):
        old = self.spot("bl") + QPoint(60, -70)
        self.widget.hide()
        self.set(widget_spot=None, widget_pos=[old.x(), old.y()])
        self.assertEqual((self.core.store.get("widget_spot"), self.widget.pos()), ("bl", self.spot("bl")))

    def test_a_click_does_not_move_it(self):
        before = self.widget.pos()
        self.mouse(QEvent.MouseButtonPress, before + QPoint(9, 9))
        self.mouse(QEvent.MouseMove, before + QPoint(11, 10))
        self.mouse(QEvent.MouseButtonRelease, before + QPoint(11, 10), Qt.NoButton)
        self.assertEqual((self.widget.pos(), self.widget._grab), (before, None))

    def after(self, seconds):
        self.time += seconds
        self.fade.step()
        return self.fade.level

    def over(self):
        self.fade.cursor = lambda: self.widget.geometry().center()

    def test_dims_and_comes_back(self):
        self.assertEqual((self.after(2.9), self.after(0.2)), (1.0, 0.5))
        self.assertTrue(self.widget.seen())
        self.over()
        self.assertEqual((self.after(0.1), self.after(60)), (1.0, 1.0))
        self.fade.cursor = lambda: AWAY
        self.assertEqual((self.after(2), self.after(1.5)), (1.0, 0.5))
        self.core.store.set("fade_to", 30)
        self.core.styleChanged.emit()  # ползунок в настройках виден сразу
        self.assertEqual(self.fade.level, 0.3)

    def test_invisible_waits_for_the_mouse_to_stay(self):
        def through():
            return bool(place.USER.GetWindowLongPtrW(int(self.widget.winId()), place.EX_STYLE) & place.CLICK_THROUGH)
        self.set(widget_fade="hide")
        self.assertEqual((self.after(4), through(), self.widget.seen()), (0.0, True, False))
        self.over()
        self.assertEqual((self.after(0.1), self.after(0.1)), (0.0, 0.0))
        self.fade.cursor = lambda: AWAY
        self.after(0.1)
        self.over()
        self.assertEqual((self.after(0.1), self.after(0.1), self.after(0.2)), (0.0, 0.0, 1.0))
        self.assertFalse(through())
        self.fade.cursor = lambda: AWAY
        self.assertEqual(self.after(4), 0.0)
        self.core.toggle_widget()  # клавиша показывает невидимый, а не прячет его совсем
        self.assertEqual((self.core.store.get("widget"), self.fade.level), (True, 1.0))
        self.core.toggle_widget()
        self.assertFalse(self.core.store.get("widget"))

    def test_only_the_strip_fades_unless_asked(self):
        self.set(widget_compact=False)
        self.assertFalse(self.fade._timer.isActive())
        self.set(fade_full=True)
        self.assertEqual(self.after(4), 0.5)
        self.set(widget_fade="off")
        self.assertEqual((self.fade.level, self.fade._timer.isActive()), (1.0, False))

    def test_stays_while_a_menu_is_open_or_it_is_dragged(self):
        with mock.patch.object(place.QApplication, "activePopupWidget", lambda: self.widget):
            self.assertEqual(self.after(10), 1.0)
        self.widget._grab = QPoint(1, 1)
        self.assertEqual(self.after(10), 1.0)
        self.widget._grab = None
        self.assertEqual(self.after(10), 0.5)

    def test_strip_has_a_pause_button(self):
        with mock.patch.object(self.core, "command") as command:
            self.assertTrue(self.widget.play.isVisible())
            self.widget.play.click()
        command.assert_called_once_with("toggle")
        self.set(widget_compact=False)
        self.assertFalse(self.widget.play.isVisible())


if __name__ == "__main__":
    unittest.main()
