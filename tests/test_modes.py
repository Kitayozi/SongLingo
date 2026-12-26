"""Все режимы подряд: каждая страница, вид, тема, размер и состояние песни.

Проверяет, что нигде нет ошибок и что надписи помещаются. Сеть и плеер не нужны.
Снимки экранов: задай папку в переменной SONGLINGO_SHOTS.
Запуск: python -m unittest tests.test_modes
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("SONGLINGO_HOME", tempfile.mkdtemp(prefix="songlingo-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

QT = QApplication.instance() or QApplication(["test", "--demo"])
QT.setQuitOnLastWindowClosed(False)

import main  # noqa: E402
from songlingo import desktop, drills, langs, online  # noqa: E402
from songlingo.core import DEMO_LYRICS, Song  # noqa: E402
from songlingo.countdown import clock  # noqa: E402
from songlingo.media import Playback, Track  # noqa: E402
from songlingo.parts import ElideLabel  # noqa: E402
from songlingo.style import THEMES  # noqa: E402
from songlingo.window import KeyButton  # noqa: E402

SHOTS = os.environ.get("SONGLINGO_SHOTS")
TEXTS = {
    "en": [s for _, s, _ in DEMO_LYRICS],
    "ko": ["종이 등불이 항구 위로 떠가네", "너의 이름을 속삭여", "", "Dance with me tonight", "오늘 밤 너와 함께 걷고 싶어", "작은 별이 빛나고 있어"],
    "ja": ["紙の灯りが港を渡る", "君の名前をささやく", "", "今夜君と一緒に歩きたい", "小さな星が光っている"],
    "zh": ["纸灯笼飘过海港", "我轻声说你的名字", "", "今晚我想和你一起散步", "小小的星星在发光"],
    "ru": ["Бумажные фонарики плывут над гаванью", "Я шепчу твоё имя приливу", "", "Сегодня светится чуть ярче"],
}


def make_song(kind: str) -> Song | None:
    """Песня в нужном состоянии: код языка или одно из особых."""
    if kind == "none":
        return None
    song = Song(kind, "Очень длинное имя исполнителя и его друзья", "Paper Lanterns Over The Restless Harbor Tonight", 200.0)
    if kind in ("loading", "missing", "error"):
        song.state = kind
        return song
    code = kind if kind in TEXTS else "ru" if kind.startswith("ru") else "en"
    lines = TEXTS[code] if kind != "huge" else ["A line that never wants to end and keeps on going over the harbor " * 3] * 60
    row = {"artist": song.artist, "title": song.title, "offset": 0.0, "duration": 200.0, "lyrics": {
        "lines": lines, "times": None if kind.endswith("untimed") else [i * 4.0 for i in range(len(lines))], "lang": code,
        "ru": None if kind == "waiting" else ["Перевод этой строки на русский язык" if s and code != "ru" else "" for s in lines]}}
    song.fill(row)
    song.words_ru = {} if kind == "waiting" else {w: "перевод" for w in song.words}
    song.waiting, song.mix, song.heard = kind == "waiting", kind == "mix", kind == "heard"
    song.note = "Слова записаны на слух, поэтому в них бывают ошибки." if kind == "heard" else ""
    return song


KINDS = (*TEXTS, "none", "loading", "missing", "error", "waiting", "untimed", "ru untimed", "heard", "mix", "huge")


class ModesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.errors = []
        cls.hook, sys.excepthook = sys.excepthook, lambda kind, error, trace: cls.errors.append(f"{kind.__name__}: {error}")
        cls.patches = [mock.patch.object(online.http, name, side_effect=online.requests.ConnectionError("сети нет")) for name in ("get", "post")]
        cls.patches.append(mock.patch.object(desktop.USER, "RegisterHotKey", return_value=1))  # не отбираем клавиши у работающей программы
        for p in cls.patches:
            p.start()
        main.DEMO = True  # громкость и плеер учебные, настоящие не трогаем
        cls.app = main.App(QT)
        cls.core, cls.window = cls.app.core, cls.app.window
        for w in (cls.window, cls.app.widget, cls.app.flyout, cls.app.card):
            w.setAttribute(Qt.WA_DontShowOnScreen)  # окна живые, но на экране не мелькают
        cls.core.demo = False
        cls.core.background = lambda *_a, **_k: None
        cls.core.track = Track("Paper Lanterns", "Band", "", 200.0, b"", "ru.yandex.desktop.music")
        cls.core.playback = Playback(5.0, False, 1.0, True, time.monotonic())
        cls.core.store.add_word("lantern", "lanterns", "фонарь", {"translation": "фонарь"}, "Paper lanterns", "Фонарики", "A — B")
        cls.core.store.add_word("사랑해", "사랑해", "люблю", {"translation": "люблю", "lang": "ko"}, "나는 너를 사랑해", "Я тебя люблю", "A — B")
        cls.core.store.add_phrase("Paper lanterns", "Фонарики", "A — B")
        for code in ("en", "ko", "ja", "zh"):
            cls.core.store.save_song(code, "Очень длинное имя исполнителя и его друзья", f"Paper Lanterns Over The Restless Harbor {code}", 200.0, {
                "lines": TEXTS[code], "times": [i * 4.0 for i in range(len(TEXTS[code]))], "lang": code,
                "ru": [f"Перевод строки номер {i} на русский язык" if s else "" for i, s in enumerate(TEXTS[code])],
                "words_ru": {w: f"перевод {i}" for i, w in enumerate(langs.song_words(TEXTS[code], code))}})

    @classmethod
    def tearDownClass(cls):
        for w in (cls.window, cls.app.widget, cls.app.flyout, cls.app.card):
            w.hide()
        cls.core._clock.stop()
        for p in cls.patches:
            p.stop()
        sys.excepthook = cls.hook

    def settle(self):
        for _ in range(3):
            QT.processEvents()

    def check(self, root, where: str):
        """Нет ошибок и обрезанных надписей."""
        self.settle()
        clipped = []
        for w in root.findChildren(QLabel) + root.findChildren(QPushButton):
            if not w.isVisible() or not w.text() or isinstance(w, ElideLabel):
                continue
            if isinstance(w, QLabel) and w.wordWrap():
                bad = w.height() + 3 < w.heightForWidth(w.width())
            else:
                bad = w.width() + 2 < w.sizeHint().width()
            if bad:
                clipped.append(f"{where}: «{w.text()[:50]}» {w.width()}×{w.height()}")
        if SHOTS:
            root.grab().save(os.path.join(SHOTS, where.replace(" ", "_").replace("/", "-") + ".png"))
        errors, self.errors[:] = list(self.errors), []
        self.problems += clipped + [f"{where}: {e}" for e in errors]

    def setUp(self):
        self.problems = []

    def tearDown(self):
        self.assertEqual(self.problems, [])

    def show(self, kind: str, view: str = "text"):
        self.core.store.set("view", view)
        self.core._clock.stop()
        self.core.playback = Playback(5.0, False, 1.0, True, time.monotonic())
        self.core.song, self.core.line = make_song(kind), 1
        self.core.songChanged.emit()
        self.core.lineChanged.emit(1)

    def test_every_song_in_every_view(self):
        for size in ((760, 560), (1100, 760)):
            self.window.resize(*size)
            for kind in KINDS:
                for view in ("text", "focus", "gaps"):
                    self.window.open_page("now")
                    self.show(kind, view)
                    self.check(self.window, f"now {kind} {view} {self.window.width()}")

    def test_every_page_in_every_theme(self):
        self.show("en")
        for theme in THEMES:
            self.core.store.set("theme", theme)
            self.core.styleChanged.emit()
            for page, *_ in self.window.PAGES:
                self.window.open_page(page)
                self.check(self.window, f"page {page} {theme}")
        self.core.store.set("theme", "Ночь")
        self.core.styleChanged.emit()

    def test_widget_in_every_size(self):
        widget = self.app.widget
        self.core.store.set("widget", True)
        for scale in (80, 100, 150):
            for compact in (False, True):
                self.core.store.set("scale", scale)
                self.core.store.set("widget_compact", compact)
                self.core.styleChanged.emit()
                self.core.widgetChanged.emit()
                for kind in KINDS:
                    self.show(kind)
                    self.check(widget, f"widget {kind} {scale} {compact}")
        self.core.store.set("widget", False)
        self.core.store.set("scale", 100)
        self.core.widgetChanged.emit()

    def test_russian_song_is_simply_shown(self):
        """Переводить нечего, но сам текст идёт в виджете и в окне, даже если времени строк в базе нет."""
        widget, window = self.app.widget, self.window
        window.open_page("now")
        self.core.store.set("widget", True)
        for compact in (False, True):
            self.core.store.set("widget_compact", compact)
            self.core.widgetChanged.emit()
            for kind in ("ru", "ru untimed"):
                for view in ("text", "focus", "gaps"):
                    self.show(kind, view)
                    song = self.core.song
                    for index in (0, 1, 3):
                        self.core.playback = Playback(song.times[index] + 0.5, False, 1.0, True, time.monotonic())
                        self.core.refresh_line()
                        self.check(widget, f"widget {kind} {compact} {index}")
                        said = widget.title._full if compact else " ".join(shown for shown, _ in widget.verse.line._words)
                        self.assertEqual(said, TEXTS["ru"][index])
                        self.assertEqual(self.core.line, index)
                    self.assertTrue(window.lyrics.isVisible())
                    self.assertFalse(window.lyrics.side.isVisible() or window.lyrics.message.isVisible())
                    self.assertEqual(window.lyrics.hint.isVisible(), kind == "ru untimed")
                    self.check(window, f"window {kind} {view}")
        self.core.store.set("widget", False)
        self.core.store.set("widget_compact", False)
        self.core.widgetChanged.emit()

    def play(self, at: float, playing: bool = False):
        """Песня с проигрышами на нужной секунде."""
        song = make_song("en")
        lines = ["", "One", "Two long words that go on and on over the harbor and never come back to the shore again " * 2, "", "Three", "", "Four", ""]
        song.fill({"artist": "Band", "title": "Gaps", "offset": 0.0, "duration": 200.0, "lyrics": {
            "lines": lines, "times": [0.0, 20.0, 24.0, 28.0, 40.0, 44.0, 46.0, 50.0], "lang": "en", "ru": [s and "Перевод" for s in lines]}})
        self.core.song = song
        self.core.playback = Playback(at, playing, 1.0, True, time.monotonic())
        self.core.songChanged.emit()
        self.core.refresh_line()
        self.settle()

    def test_widget_never_changes_its_size(self):
        """Кнопки стоят на месте, какой бы длинной ни была строка и что бы ни играло."""
        widget = self.app.widget
        self.core.store.set("widget", True)
        buttons = [b for b in widget.findChildren(desktop.IconButton)]
        for compact in (False, True):
            self.core.store.set("widget_compact", compact)
            self.core.widgetChanged.emit()
            seen = set()

            def look():
                self.settle()
                seen.add((widget.width(), widget.height(), *((b.x(), b.y()) for b in buttons if b.isVisible())))
            for source in ("ru.yandex.desktop.music", "chrome"):
                self.core.track = Track("Paper Lanterns", "Band", "", 200.0, b"", source)
                for kind in KINDS:
                    self.show(kind)
                    look()
                for at in (0.5, 18.0, 19.5, 21.0, 25.0, 30.0, 39.0, 41.0, 44.5, 47.0, 55.0):
                    self.play(at)
                    look()
            self.assertEqual(len(seen), 1, (compact, seen))
        self.core.track = Track("Paper Lanterns", "Band", "", 200.0, b"", "ru.yandex.desktop.music")
        self.core.store.set("widget", False)
        self.core.store.set("widget_compact", False)
        self.core.widgetChanged.emit()

    def test_countdown_before_the_words(self):
        widget = self.app.widget
        self.core.store.set("widget", True)
        for compact in (False, True):
            self.core.store.set("widget_compact", compact)
            self.core.widgetChanged.emit()
            count = widget.ring if compact else widget.verse.countdown
            for at, shown, title in ((0.0, "20", "Сейчас начнётся текст"), (17.0, "3", "Сейчас начнётся текст"), (18.5, "2", "Сейчас начнётся текст"),
                                     (19.5, "1", "Сейчас начнётся текст"), (21.0, "", ""), (30.0, "10", "Проигрыш, скоро продолжение"),
                                     (44.5, "", ""), (55.0, "", "")):  # проигрыш в две секунды и конец песни не отсчитываем
                self.play(at)
                self.assertEqual(count.isVisible(), bool(shown), (compact, at))
                if shown:
                    self.assertEqual((clock(count.left), count.title, count.line), (shown, title, "One" if at < 20 else "Three"))
                    self.check(widget, f"countdown {at} {compact}")
                self.assertFalse(count._timer.isActive())  # на паузе не тратим силы на рисование
            self.play(17.5, playing=True)
            self.assertEqual((count._timer.isActive(), count._timer.interval()), (True, 33))
            left = count.left
            count.left = left - 0.5
            count._step()
            self.assertAlmostEqual(count.left, left - 0.5)  # плеер уточнил секунду: назад не прыгаем
            self.play(5.0, playing=True)
            self.assertEqual(count._timer.interval(), 200)
            widget.hide()
            self.assertFalse(count._timer.isActive())
            widget.show()
            self.play(21.0)  # песня сменилась, а секунда ещё от прежней: отсчёт включится, когда придёт новая
            self.core.line = -1
            self.core.songChanged.emit()
            self.core.playback = Playback(6.0, False, 1.0, True, time.monotonic())
            self.assertFalse(count.isVisible())
            self.core.tick.emit(6.0)
            self.assertEqual((count.isVisible(), clock(count.left)), (True, "14"))
        self.assertEqual([clock(s) for s in (0.0, 0.2, 59.2, 65.0)], ["1", "1", "1:00", "1:05"])
        self.core._clock.stop()
        self.core.store.set("widget", False)
        self.core.store.set("widget_compact", False)
        self.core.widgetChanged.emit()

    def test_flyout(self):
        flyout = self.app.flyout
        for kind in KINDS:
            self.show(kind)
            flyout.refresh()
            flyout.show()
            self.check(flyout, f"flyout {kind}")
        flyout.hide()

    def test_gaps_are_answered(self):
        self.window.open_page("now")
        for kind in ("en", "ko", "ja", "zh"):
            self.show(kind, "gaps")
            focus = self.window.lyrics.focus
            for right in (True, False):
                focus.step(1)
                self.settle()
                options = [b.text() for b in focus.options if b.isVisible()]
                self.assertIn(focus._answer, options, kind)
                focus._choose(next(n for n, o in enumerate(options) if (o == focus._answer) is right))
                self.settle()
                self.assertFalse(focus.choices.isVisible())
                self.assertIn("Верно" if right else "Не угадал", focus.words.text())
            self.assertEqual(list(focus.answers.values()), [True, False])
            self.check(self.window, f"answers {kind}")

    def drill(self, kind: str, song: str = ""):
        """Начать упражнение; задания готовятся сразу, без ожидания."""
        page = self.window.pages["train"]
        self.core.store.set("train_song", song)
        self.window.open_page("train")
        page.home()
        with mock.patch.object(self.core, "background", lambda fn, done=None, failed=None: done(fn())):
            page.start(kind)
        self.settle()
        return page.drill

    def answer(self, drill, right: bool):
        """Ответить на задание так, как это делает человек."""
        task = drill.task
        if task.kind in ("hear", "meaning"):
            drill.option_buttons[next(i for i, o in enumerate(task.options) if (o == task.right) is right)].click()
        elif task.kind == "write":
            drill.input.setText(task.right if right else "nonsense")
            drill._main_action()
        elif task.kind == "build":
            left = list(enumerate(task.options))
            for w in task.right.split() if right else [task.options[0]]:
                n = next(i for i, o in left if o == w)
                left = [(i, o) for i, o in left if i != n]
                drill._tile(n)
            drill._main_action()
        else:
            texts = [b.text() for b in drill.option_buttons]
            if not right:
                word = task.pairs[0][0]
                drill._pair(texts.index(word))
                drill._pair(texts.index(task.pairs[1][1]))
            for word, ru in task.pairs:
                drill._pair(texts.index(ru))
                drill._pair(texts.index(word))

    def test_every_drill(self):
        for width in (860, 1100):
            self.window.resize(width, 640)
            for song in ("en", "ko", "ja", "zh"):
                for kind in (*drills.KINDS, "mix"):
                    drill = self.drill(kind, song)
                    where = f"drill {song} {kind} {width}"
                    if not drill.task:
                        self.assertNotEqual(song, "en", where)
                        self.check(self.window, where + " пусто")
                        continue
                    self.check(self.window, where)
                    first, total = drill.task, drill.total
                    self.answer(drill, False)
                    self.assertEqual((drill.state, drill.right), ("told", 0), where)
                    self.check(self.window, where + " wrong")
                    drill._next()
                    steps = 0
                    while drill.state != "result":
                        self.assertLess(steps := steps + 1, 40, where)
                        self.settle()
                        self.answer(drill, True)
                        self.assertEqual(drill.state, "told", (where, drill.task))
                        if steps == 1:
                            self.check(self.window, where + " right")
                        drill._next()
                    self.assertEqual((drill.right, drill.total), (total - 1, total), where)
                    self.assertTrue(first.again)
                    self.check(self.window, where + " result")
        self.window.pages["train"].home()

    def test_drill_from_the_keyboard(self):
        drill = self.drill("hear", "en")
        with mock.patch.object(self.core, "play_moment", return_value="clip") as play:
            def press(key):
                QT.sendEvent(drill, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))
            press(Qt.Key_Space)
            self.assertEqual(play.call_count, 1)
            right = drill.task.options.index(drill.task.right)
            press(Qt.Key(int(Qt.Key_1) + right))
            self.assertEqual((drill.state, drill.right), ("told", 1))
            press(Qt.Key_Return)
            self.assertEqual(drill.state, "ask")
            drill._skip()
            self.assertEqual((drill.state, drill.right), ("told", 1))
            press(Qt.Key_Escape)
        self.assertEqual(self.window.pages["train"].stack.currentIndex(), 0)

    def test_tiles_can_be_taken_back(self):
        drill = self.drill("build", "en")
        drill._tile(2)
        drill._tile(0)
        self.assertEqual(drill.chosen, [2, 0])
        drill._tile(2)
        self.assertEqual(drill.chosen, [0])
        QT.sendEvent(drill, QKeyEvent(QEvent.KeyPress, Qt.Key_Backspace, Qt.NoModifier))
        self.assertEqual((drill.chosen, drill.main.isEnabled()), ([], False))
        self.window.pages["train"].home()

    def test_training_without_songs(self):
        page = self.window.pages["train"]
        with mock.patch.object(self.core.store, "songs", lambda *_: []):
            self.window.open_page("train")
            page.home()
            self.check(self.window, "train empty")
            self.assertFalse(page.go.isEnabled())
            self.assertFalse(any(m.isEnabled() for m in page.modes.values()))
        page.home()
        self.assertTrue(page.go.isEnabled())

    def test_word_review(self):
        page = self.window.pages["train"]
        self.window.open_page("train")
        page._review()
        for _ in range(10):
            self.check(self.window, f"review {page.review.kind}")
            if page.review.kind == "result":
                break
            page.review.main.click() if page.review.main.isVisible() else page.review.good.click()
        self.assertEqual(page.review.kind, "result")
        page.home()

    def test_hidden_word_does_not_show_in_the_line(self):
        for kind in ("en", "ko", "ja", "zh"):
            song = make_song(kind)
            focus = self.window.lyrics.focus
            for i, line in enumerate(song.lines):
                word = focus._hidden(song, i) if line else ""
                if word:
                    self.assertIn("_____", langs.hide(line, word))

    def test_hotkey_buttons_take_every_key(self):
        self.window.open_page("settings")
        first, second, *_ = self.window.pages["settings"].findChildren(KeyButton)

        def press(b, code, mods, key=0):
            b.click()
            QT.sendEvent(b, QKeyEvent(QEvent.KeyPress, key, mods, 0, code, 0))
        both = Qt.ControlModifier | Qt.AltModifier
        for code, name in ((0xBA, ";"), (0xDE, "'"), (0xDB, "["), (0xDD, "]"), (0x09, "Tab"), (0x20, "Пробел"), (0x26, "↑"), (0x70, "F1")):
            press(first, code, both)
            self.assertEqual((first.text(), self.core.store.get("widget_key")), (f"Ctrl+Alt+{name}", [3, code]))
        press(second, 0x70, both)
        self.assertEqual((second.text(), self.core.store.get("play_key")), ("Ctrl+Alt+F1 занято", None))
        press(second, 0x4B, Qt.NoModifier)
        self.assertEqual(second.text(), "Нужен Ctrl или Alt")
        second.clearFocus()
        press(second, 0x4B, both)
        press(second, 0x2E, Qt.NoModifier)
        self.assertIsNone(self.core.store.get("play_key"))
        press(first, 0x1B, Qt.NoModifier, Qt.Key_Escape)
        self.assertEqual(first.text(), "Ctrl+Alt+F1")

    def test_volume_follows_the_player(self):
        self.window.open_page("now")
        self.show("en")
        bar = self.window.lyrics.volume
        self.core.volume.value = 40
        bar.refresh()
        self.assertEqual(bar.slider.value(), 40)
        bar.mute.click()
        self.assertEqual(self.core.volume.value, 0)
        bar.mute.click()
        self.assertEqual(self.core.volume.value, 40)
        with mock.patch.object(self.core.volume, "get", lambda *_: None):
            bar.refresh()
            self.assertFalse(bar.slider.isEnabled())
        bar.refresh()


if __name__ == "__main__":
    unittest.main()
