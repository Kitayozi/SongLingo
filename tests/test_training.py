"""Тренировки: похожие слова, задания из строк, запись моментов песен.

Запуск: python -m unittest tests.test_training
"""
import math
import os
import random
import struct
import sys
import tempfile
import time
import unittest
from array import array
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("SONGLINGO_HOME", tempfile.mkdtemp(prefix="songlingo-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from songlingo import alike, clips, drills, langs, online  # noqa: E402
from songlingo.core import DEMO_LYRICS, Core  # noqa: E402
from songlingo.media import Playback, Track  # noqa: E402

LINES, TIMES, RU = [s for _, s, _ in DEMO_LYRICS], [t for t, _, _ in DEMO_LYRICS], [r for _, _, r in DEMO_LYRICS]
KOREAN = ["종이 등불이 항구 위로 떠가네", "나는 너의 이름을 속삭여", "Dance with me tonight", "오늘 밤 너와 함께 걷고 싶어", "작은 별이 하늘에서 빛나고 있어"]


def tone(seconds: float, rate: int = 48000, channels: int = 2, loud: float = 0.2) -> bytes:
    values = (int(32767 * loud * math.sin(2 * math.pi * 330 * i / rate)) for i in range(int(seconds * rate)))
    return b"".join(struct.pack("<h", v) * channels for v in values)


class AlikeTest(unittest.TestCase):
    def test_forms(self):
        for word, some in (("die", {"dies", "died", "dying"}), ("dying", {"die", "dies", "died"}), ("stopped", {"stop", "stops", "stopping"}),
                           ("cried", {"cry", "crying"}), ("broke", {"break", "broken"}), ("kiss", {"kisses", "kissed", "kissing"}),
                           ("dancing", {"dance", "dances"}), ("agree", {"agrees", "agreed", "agreeing"}), ("light", {"lights", "lit"})):
            self.assertLessEqual(some, set(alike.forms(word)), word)
            self.assertNotIn(word, alike.forms(word))

    def test_similar_words_never_sound_the_same(self):
        known = alike.sounds()
        for word in ("die", "night", "heart", "see", "right", "knows"):
            for other in (*alike.near(word), *alike.forms(word)):
                self.assertNotEqual(known[other], known[word], f"{word} и {other} на слух не различить")

    def test_similar_words_are_close(self):
        self.assertIn("tie", alike.near("die"))
        self.assertIn("light", alike.near("night"))
        self.assertIn("hard", alike.near("heart"))
        self.assertEqual(alike.near("qwrtz"), ())

    def test_options(self):
        for seed in range(30):
            got = alike.options("die", ["harbor", "silver"], random.Random(seed))
            self.assertEqual((len(got), len(set(got)), got.count("die")), (6, 6, 1))
            self.assertTrue(set(got) & {"dies", "died", "dying"})
        self.assertGreaterEqual(len(alike.options("rhythm", [], random.Random(1))), 4)


class DrillsTest(unittest.TestCase):
    def setUp(self):
        self.found = drills.moments("k", "A — B", LINES, TIMES, RU, "en")

    def test_moments(self):
        lines = [m.line for m in self.found]
        self.assertEqual(len(lines), len(set(lines)))
        self.assertNotIn("", lines)
        first = self.found[0]
        self.assertEqual((first.begin, first.ru), (0.0, RU[0]))
        self.assertTrue(all(1 <= m.end - m.begin <= 10 for m in self.found))
        self.assertEqual(drills.moments("k", "n", ["Oh oh oh oh", "Hey", "la la la"], None, [], "en"), [])

    def test_fast_lines_are_skipped(self):
        self.assertEqual(drills.moments("k", "n", ["Paper lanterns over the harbor", "Next line is here now"], [1.0, 1.5], [], "en")[0].index, 1)

    def test_no_time_for_guides(self):
        row = {"key": "k", "artist": "A", "title": "B", "lyrics": {"lines": LINES, "times": TIMES, "guide": True, "ru": None, "lang": "en"}}
        self.assertTrue(all(m.begin is None for m in drills.of_song(row)))
        row["lyrics"] = {"lines": ["Бумажные фонарики плывут над гаванью"] * 4, "times": None, "lang": "ru"}
        self.assertEqual(drills.of_song(row), [])

    def test_best_is_spread_over_the_song(self):
        many = [drills.Moment("k", "n", i, f"line {i}", begin=float(i)) for i in range(100)]
        chosen = drills.best(many)
        self.assertEqual(len(chosen), drills.PER_SONG)
        self.assertGreater(chosen[-1].index, 90)

    def test_every_kind(self):
        for seed in range(40):
            rng = random.Random(seed)
            for m in self.found:
                for kind in ("hear", "write", "build", "meaning"):
                    task = drills.make(kind, m, self.found, rng)
                    self.assertIsNotNone(task, (kind, m.line))
                    if kind in ("hear", "meaning"):
                        self.assertEqual(task.options.count(task.right), 1)
                        self.assertEqual(len(task.options), len(set(task.options)))
                    if kind in ("hear", "write"):
                        self.assertIn("_____", langs.hide(m.line, task.word))
                        self.assertNotIn(task.word, langs.hide(m.line, task.word).lower().split())
                    if kind == "build":
                        self.assertLessEqual(set(task.right.split()), set(task.options))
                        self.assertNotEqual(task.options[:len(task.right.split())], task.right.split())

    def test_other_words_of_the_line_are_not_options(self):
        m = drills.Moment("k", "n", 0, "I tie my heart and die by day")
        for seed in range(40):
            task = drills.make("hear", m, self.found, random.Random(seed))
            others = set(langs.line_words(m.line, "en")) - {task.word}
            self.assertFalse(others & set(task.options))

    def test_saved_words_come_first(self):
        words = {drills.make("hear", self.found[0], self.found, random.Random(s), {"harbor"}).word for s in range(10)}
        self.assertEqual(words, {"harbor"})

    def test_korean(self):
        found = drills.moments("k", "n", KOREAN, None, ["перевод %d" % i for i in range(5)], "ko")
        self.assertGreaterEqual(len(found), 4)
        for m in found:
            for kind in ("hear", "build", "write", "meaning"):
                task = drills.make(kind, m, found, random.Random(3))
                if task and kind == "build":
                    self.assertTrue(drills.same_words(task.right.split(), task.right))

    def test_round(self):
        with mock.patch.object(online.http, "get", side_effect=online.requests.ConnectionError), \
                mock.patch.object(online.http, "post", side_effect=online.requests.ConnectionError):
            ready = {"harbor": "гавань", "lanterns": "фонарики", "tide": "прилив", "silver": "серебро", "thunder": "гром", "embers": "угли",
                     "promise": "обещание", "brighter": "ярче", "current": "течение", "shallow": "мелкий", "whisper": "шептать"}
            for kind in (*drills.KINDS, "mix"):
                tasks = drills.round_of(kind, self.found, lambda m: m.index == 5, ready, set(), random.Random(2))
                self.assertTrue(tasks, kind)
                self.assertLessEqual(len(tasks), drills.COUNT)
                if kind == "mix":
                    self.assertGreaterEqual(len({t.kind for t in tasks}), 4)
                elif kind != "pairs":
                    self.assertEqual({t.kind for t in tasks}, {kind})
                    self.assertEqual(tasks[0].moment.index, 5)  # со звуком — первыми
            self.assertEqual(drills.round_of("mix", [], lambda m: True, {}, set()), [])

    def test_pairs_have_different_translations(self):
        with mock.patch.object(drills, "word_meanings", lambda items, ready: {w: "одно и то же" for w, _ in items}):
            self.assertIsNone(drills.pairs(self.found, {}, random.Random(1)))

    def test_typed_answer(self):
        for typed, word, result in (("Lanterns", "lanterns", "right"), ("  harbor ", "harbor", "right"), ("harbour", "harbor", "almost"),
                                    ("lantrens", "lanterns", "almost"), ("dies", "die", "wrong"), ("dye", "die", "almost"),
                                    ("light", "night", "wrong"), ("night's", "night", "right"), ("tid", "tide", "wrong")):
            self.assertEqual(drills.close(typed, word), result, (typed, word))

    def test_tiles_ignore_marks(self):
        self.assertEqual([drills.bare(s) for s in ("Hello,", "I", "I'm", "(Yeah)", "Tonight!")], ["hello", "I", "I'm", "yeah", "tonight"])
        self.assertTrue(drills.same_words(["don’t", "go"], "don't go"))


class ClipsTest(unittest.TestCase):
    def setUp(self):
        self.clips = clips.Clips(Path(tempfile.mkdtemp(prefix="songlingo-test-")))

    def test_save_and_forget(self):
        self.assertTrue(self.clips.save("song", "a line", tone(2), 48000, 2))
        self.assertTrue(self.clips.has("song", "A Line"))
        self.assertFalse(self.clips.has("other", "a line"))
        self.assertGreater(self.clips.megabytes(), 0.05)
        with mock.patch.object(clips.winsound, "PlaySound") as play:
            self.assertAlmostEqual(self.clips.play("song", "a line"), 2, delta=0.05)
            self.assertAlmostEqual(self.clips.play("song", "a line", slow=True), 2 / clips.SLOW, delta=0.25)
            self.assertTrue(play.called)
            self.clips.clear()
        self.assertEqual(self.clips.files(), [])

    def test_silence_is_not_saved(self):
        self.assertFalse(self.clips.save("song", "quiet", bytes(48000 * 4 * 2), 48000, 2))
        self.assertFalse(self.clips.save("song", "short", tone(0.2), 48000, 2))

    def test_other_rates(self):
        for rate, channels in ((44100, 2), (96000, 6), (24000, 1)):
            sound = clips.tidy(tone(1, rate, channels), rate, channels)
            self.assertAlmostEqual(sound.size / clips.RATE, 1, delta=0.01)
            self.assertAlmostEqual(float(abs(sound).max()), 0.85, delta=0.02)

    def test_slow_keeps_the_pitch(self):
        import numpy as np
        sound = clips.tidy(tone(2), 48000, 2)
        slow = clips.stretch(sound, 0.7)[clips.RATE // 2:clips.RATE * 2]
        peak = np.argmax(np.abs(np.fft.rfft(slow))) * clips.RATE / slow.size
        self.assertAlmostEqual(peak, 330, delta=6)

    def test_old_songs_are_forgotten_first(self):
        for i, name in enumerate(("old", "new")):
            self.clips.save(name, "line", tone(1), 48000, 2)
            folder = self.clips.path(name, "line").parent
            os.utime(folder, (1000 + i, 1000 + i))
        with mock.patch.object(clips, "LIMIT_MB", 0.06):
            self.clips.prune()
        self.assertEqual((self.clips.has("old", "line"), self.clips.has("new", "line")), (False, True))

    def test_cutting(self):
        """Вырезается именно то место, где поётся строка."""
        rate, saved = 1000, {}
        samples = array("h", range(20000))  # значение отсчёта — его номер: видно, откуда вырезано

        class Recorder:
            seconds, channels = 20.0, 1

            def last(self, seconds):
                return samples[len(samples) - round(seconds * rate):].tobytes()
        recorder = Recorder()
        recorder.rate = rate
        keep = SimpleNamespace(has=lambda song, line: line in saved,
                               save=lambda song, line, raw, *_: saved.__setitem__(line, array("h", raw)) or True)
        plan = [("early", 5.0, 8.0), ("good", 15.0, 18.0), ("now", 27.0, 29.0), ("later", 40.0, 43.0)]
        catcher = clips.Catcher(keep, None, lambda song: None)
        catcher._cut(recorder, "song", plan, 30.0, set())  # записаны секунды 10…30
        self.assertEqual(sorted(saved), ["good", "now"])
        catcher._cut(recorder, "song", [("live", 26.0, 29.8), ("before", 20.0, 24.0)], 30.0, set(), 25.7)  # включили с 25.7
        self.assertEqual(sorted(saved), ["good", "live", "now"])
        del saved["live"]
        self.assertAlmostEqual(saved["good"][0], 4700, delta=2)
        self.assertAlmostEqual(len(saved["good"]), 3600, delta=2)


class CatcherTest(unittest.TestCase):
    def test_moments_do_not_mix(self):
        """После куска из тренировки в буфере лежит звук разных мест: остальные строки из него вырезать нельзя."""
        cleared, cuts = [], []

        class Recorder:
            seconds, rate, channels, fresh = 20.0, 1000, 1, float("inf")

            def clear(self):
                cleared.append(len(cuts))

            def close(self):
                pass
        begun = time.monotonic()

        def at():
            return 30 + time.monotonic() - begun
        steps = [lambda: ("song", ["moment"], at(), 25.0), lambda: ("song", ["all"], at(), None), lambda: ("song", ["all"], at(), None)]

        def state():
            if not steps:
                catcher.stop()
                return None
            return steps.pop(0)()
        catcher = clips.Catcher(None, state, None)
        catcher._cut = lambda _r, _s, plan, *_: cuts.append(plan[0])
        with mock.patch("songlingo.ear.Recorder", Recorder):
            catcher.run()
        self.assertEqual((cuts, cleared), (["moment", "all", "all"], [1]))


class MomentTest(unittest.TestCase):
    """Проигрывание куска прямо в плеере и возврат музыки на место."""

    def setUp(self):
        self.core = Core(demo=True)
        self.addCleanup(self.core.store.close)
        self.sent = []
        self.core.command = lambda name, seconds=0.0: self.sent.append((name, seconds))
        self.core.background = lambda *_a, **_k: None
        self.core.track = Track("Paper Lanterns", "Band", "", 60.0, b"", "demo")
        self.song = SimpleNamespace(key="song", name="A — B", times=TIMES, lines=LINES, lang="en", start=0.0, offset=0.5, state="ready",
                                    guide=False, heard=False, foreign=True, rough=False)
        self.core.song = self.song
        self.moment = drills.Moment("song", "A — B", 2, LINES[2], "", 8.0, 12.0)
        self.core.playback = Playback(33.0, True, 1.0, True, time.monotonic())

    def test_live(self):
        self.assertEqual(self.core.sound_of(self.moment), "live")
        self.core.enter_training()
        self.assertEqual(self.core.play_moment(self.moment), "live")
        self.assertEqual([n for n, _ in self.sent][-2:], ["seek", "play"])
        self.assertAlmostEqual(self.sent[-2][1], 8.0 - 0.5 - clips.PAD)
        begin, end, _, moment = self.core._moment
        self.core._end_moment(end + 0.1)  # плеер ещё не сообщил о перемотке: секунда старая
        self.assertIsNotNone(self.core._moment)
        self.assertIsNone(self.core._to_catch())
        self.core._moment = (begin, end, time.monotonic() - 5, moment)
        self.core.playback = Playback(end - 0.2, True, 1.0, True, time.monotonic())
        self.assertEqual(self.core._to_catch()[1::2], ([(moment.line, 8.0, 12.0)], 8.0 - clips.PAD))
        self.core._end_moment(end - 1)
        self.assertNotEqual(self.sent[-1][0], "pause")
        self.core._end_moment(end + 0.1)
        self.assertEqual((self.sent[-1][0], self.core._moment), ("pause", None))
        self.core.playback = Playback(12.0, False, 1.0, True, time.monotonic())
        with mock.patch("songlingo.core.QTimer.singleShot", lambda _ms, fn: fn()):
            self.core.leave_training()
        self.assertEqual([n for n, _ in self.sent][-2:], ["seek", "play"])
        self.assertAlmostEqual(self.sent[-2][1], 33.0, delta=0.5)

    def test_leaving_at_once_returns_the_song(self):
        """Плеер ещё не сообщил о перемотке, а человек уже вышел."""
        self.core.playback = Playback(33.0, False, 1.0, True, time.monotonic())
        self.core.enter_training()
        self.core.play_moment(self.moment)
        with mock.patch("songlingo.core.QTimer.singleShot", lambda _ms, fn: fn()):
            self.core.leave_training()
        self.assertEqual(self.sent[-3:], [("pause", 0.0), ("seek", 33.0), ("pause", 0.0)])

    def test_paused_music_stays_paused(self):
        self.core.playback = Playback(5.0, False, 1.0, True, time.monotonic())
        self.core.enter_training()
        self.core.leave_training()
        self.assertEqual(self.sent, [])

    def test_another_song_is_not_moved(self):
        self.core.enter_training()
        self.core.track = Track("Other", "Band", "", 60.0, b"", "demo")
        self.sent.clear()
        self.core.playback = Playback(1.0, False, 1.0, True, time.monotonic())
        self.core.leave_training()
        self.assertEqual(self.sent, [])

    def test_voice_and_clip(self):
        self.core.song = None
        self.assertEqual(self.core.play_moment(self.moment), "voice")
        self.core.clips.save("song", self.moment.line, tone(2), 48000, 2)
        self.addCleanup(self.core.clips.clear)
        with mock.patch.object(clips.winsound, "PlaySound"):
            self.assertEqual(self.core.play_moment(self.moment), "clip")
            self.core.clips.path("song", self.moment.line).write_bytes(b"broken")
            self.assertEqual(self.core.play_moment(self.moment), "voice")
        self.assertFalse(self.core.clips.has("song", self.moment.line))

    def test_what_to_catch(self):
        self.assertAlmostEqual(self.core._to_catch()[2], 33.5, delta=0.2)
        self.core._voice = time.monotonic() + 5
        self.assertIsNone(self.core._to_catch())
        self.core._voice = 0
        for name, value in (("heard", True), ("guide", True), ("rough", True), ("times", None), ("foreign", False)):
            with mock.patch.object(self.song, name, value):
                self.assertIsNone(self.core._to_catch(), name)

    def test_day_count(self):
        self.core.store.set("train_days", {f"2026-01-{d:02}": [1, 1] for d in range(1, 20)})
        self.core.count_answer(True)
        self.core.count_answer(False)
        days = self.core.store.get("train_days")
        self.assertEqual((len(days), days[time.strftime("%Y-%m-%d")]), (14, [2, 1]))


if __name__ == "__main__":
    unittest.main()
