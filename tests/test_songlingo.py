"""Запуск: python -m unittest discover tests"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from songlingo import media, online, text  # noqa: E402
from songlingo.desktop import key_name  # noqa: E402
from songlingo.store import Store, next_review  # noqa: E402
from songlingo.window import gap_line, same_answer  # noqa: E402


class TextTest(unittest.TestCase):
    def test_lrc_with_repeated_stamps_is_sorted(self):
        lrc = "[ar:X]\n[00:10.50][00:30.00]chorus\n[00:20.00]verse\n[01:02.25]"
        self.assertEqual(text.parse_lrc(lrc), [(10.5, "chorus"), (20.0, "verse"), (30.0, "chorus"), (62.25, "")])

    def test_line_at(self):
        times = [1.0, 5.0, 9.0]
        self.assertEqual([text.line_at(times, t) for t in (0, 1, 4.9, 5, 100)], [-1, 0, 0, 1, 2])

    def test_titles_and_artists(self):
        self.assertEqual(text.clean_title("Song (feat. Someone) [2011 Remaster]"), "Song")
        self.assertEqual(text.clean_title("Song - Radio Edit"), "Song")
        self.assertEqual(text.clean_title("(Sittin' On) The Dock"), "(Sittin' On) The Dock")
        self.assertEqual(text.first_artist("One, Two"), "One")
        self.assertEqual(text.first_artist("Maxx Fixx"), "Maxx Fixx")

    def test_normalize(self):
        for raw, want in (("Singin’", "singing"), ("Lantern's", "lantern"), ("Don’t", "don't"), ("it's", "it's")):
            self.assertEqual(text.normalize(raw), want)

    def test_language(self):
        self.assertTrue(text.is_english(["Paper lanterns drifting over the harbor", "I whisper your name to the tide"]))
        self.assertFalse(text.is_english(["Бумажные фонарики", "плывут над гаванью"]))
        self.assertFalse(text.is_english(["Les lanternes dansent sur le port", "je murmure ton nom"]))

    def test_every_word_of_the_song_is_listed_once_in_order(self):
        lines = ["I love the harbor", "", "the restless harbor and the shitty tide"]
        words = text.song_words(lines)
        self.assertEqual(list(words), ["i", "love", "the", "harbor", "restless", "and", "shitty", "tide"])
        self.assertEqual(words["tide"], 2)
        self.assertEqual([w for w in words if text.is_useful(w)], ["harbor", "restless", "tide"])

    def test_word_meaning_is_cut_from_the_translated_line(self):
        self.assertEqual(text.mark_word("Don’t lose your Guts, now", "guts"), "Don’t lose your <a>Guts</a>, now")
        self.assertEqual(text.marked("Не теряй <a> смелости,</a> сейчас"), "смелости")
        self.assertEqual(text.marked("Метка пропала"), "")
        self.assertEqual(text.dictionary_form("обещания", [["noun", ["клятва", "обещание"]]]), "обещание")
        self.assertEqual(text.dictionary_form("смелости", [["noun", ["кишки"]]]), "смелости")

    def test_video_titles(self):
        for channel, title, want in (
            ("AdeleVEVO", "Adele - Hello (Official Music Video)", ("Adele", "Hello")),
            ("Linkin Park", "Numb (Official Music Video) [4K UPGRADE] – Linkin Park", ("Linkin Park", "Numb")),
            ("Queen Official", "Queen – Bohemian Rhapsody (Official Video Remastered)", ("Queen", "Bohemian Rhapsody")),
            ("Imagine Dragons - Topic", "Believer", ("Imagine Dragons", "Believer")),
            ("Lyrics 7", "Some Band ft. Guest - Harbor Lights | Lyrics", ("Some Band", "Harbor Lights")),
            ("X", 'Some Band "Harbor Lights" Official Video', ("Some Band", "Harbor Lights")),
        ):
            self.assertEqual(text.video_songs(channel, title)[0], want)


class OnlineTest(unittest.TestCase):
    def test_merged_lines_are_split_until_they_match(self):
        def fake(query, *_):
            lines = query.split("\n")
            return [[["|".join(lines)]]] if len(lines) > 1 else [[[lines[0].upper()]]]
        with mock.patch.object(online, "_google", fake):
            self.assertEqual(online.translate_lines(["a", "", "b", "a"]), ["A", "", "B", "A"])

    def test_foreign_song_is_rejected(self):
        hit = {"artistName": "Right Band", "trackName": "Harbor", "duration": 200, "syncedLyrics": "[00:01.00]x"}
        cover = dict(hit, artistName="Other People")
        longer = dict(hit, duration=290)
        self.assertIs(online.best_match([cover, longer, hit], "Right Band", "Harbor", 200), hit)
        self.assertIsNone(online.best_match([cover], "Right Band", "Harbor", 200))

    def test_longer_title_is_another_song(self):
        hit = {"artistName": "Right Band", "trackName": "Harbor Again Tomorrow", "duration": 200, "plainLyrics": "x"}
        self.assertIsNone(online.best_match([hit], "Right Band", "Harbor", 200))
        full = dict(hit, trackName="Right Band - Harbor (Official Video)")
        self.assertIs(online.best_match([full], "Right Band", "Harbor", 200), full)

    def test_mix_is_not_searched(self):
        with mock.patch.object(online, "_lrclib", side_effect=AssertionError("лишний запрос")):
            self.assertIsNone(online.fetch_lyrics("Channel", "Best songs 2020", 2400, browser=True))

    def test_too_many_requests_waits_and_repeats(self):
        busy = SimpleNamespace(status_code=429, headers={"Retry-After": "1"})
        good = SimpleNamespace(status_code=200, headers={}, json=lambda: [1], raise_for_status=lambda: None)
        with mock.patch.object(online.http, "get", side_effect=[busy, good]), mock.patch.object(online.time, "sleep") as nap:
            self.assertEqual(online._search(q="x"), [1])
        nap.assert_called_once_with(1.0)

    def test_busy_translator_is_left_alone_until_the_pause_ends(self):
        busy = SimpleNamespace(status_code=429)
        with mock.patch.object(online._Pause, "until", 0.0), mock.patch.object(online._Pause, "length", 60.0), \
                mock.patch.object(online.http, "post", return_value=busy) as post:
            for _ in range(3):
                self.assertRaises(online.TranslatorBusy, online._google, "x")
            self.assertEqual(post.call_count, 1)
            self.assertGreater(online.translator_pause(), 50)

    def test_backup_translator_keeps_lines_in_place(self):
        asked = []

        def fake(query):
            asked.append(query)
            return query.upper() if len(asked) == 1 else "склеено"
        lines = ["a" * 300, "", "b" * 300, "a" * 300]
        with mock.patch.object(online, "_mymemory", fake):
            self.assertEqual(online.backup_lines(lines), ["A" * 300, "", "склеено", "A" * 300])
            self.assertEqual(online.backup_lines(["x", "y"]), ["", ""])
        self.assertTrue(all(len(q.encode()) <= 480 for q in asked))

    def test_words_are_translated_inside_their_lines(self):
        def fake(block):
            return ["<a>смелость</a> есть" if "<a>guts</a>" in s else "без метки" if "<a>" in s else "само" for s in block]
        with mock.patch.object(online, "_translate_block", fake):
            self.assertEqual(online.translate_words(["the guts"], {"the": 0, "guts": 0}), {"the": "само", "guts": "смелость"})

    def test_sparse_word_answer(self):
        card = online.parse_google_word("xyz", [[["Икс"]]])
        self.assertEqual((card["base"], card["translation"], card["variants"]), ("xyz", "икс", []))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "t.db")

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()

    def add(self, word="lantern", form="lanterns"):
        return self.store.add_word(word, form, "фонарь", {"phonetic": "x"}, "Paper lanterns", "Фонарики", "A — B")

    def test_word_is_saved_once_and_known_by_both_forms(self):
        self.assertTrue(self.add())
        self.assertFalse(self.add())
        self.assertTrue(self.store.has_word("lanterns"))
        self.assertEqual(self.store.known(), {"lantern", "lanterns"})
        self.assertEqual(self.store.words("фон")[0]["info"], {"phonetic": "x"})

    def test_review_moves_due_date(self):
        self.add()
        word = self.store.due()[0]
        self.store.review(word, 2)
        self.assertEqual(self.store.due_count(), 0)
        self.assertGreater(self.store.words()[0]["due"], time.time() + 80000)

    def test_settings_and_songs_survive_restart(self):
        self.store.set("theme", "Лес")
        self.store.save_song("k", "A", "B", 10, {"lines": ["x"], "times": None, "english": True, "ru": None})
        self.store.set_offset("k", 0.5)
        self.store.close()
        self.store = Store(Path(self.dir.name) / "t.db")
        self.assertEqual(self.store.get("theme"), "Лес")
        self.assertEqual(self.store.song("k")["offset"], 0.5)

    def test_favourites(self):
        self.add()
        self.store.set_fav("words", self.store.words()[0]["id"], True)
        self.assertEqual([w["word"] for w in self.store.words(fav=True)], ["lantern"])
        self.assertEqual(self.store.words("нет такого", fav=True), [])
        self.store.save_song("k", "A", "B", 10, {"lines": [], "times": None, "english": False})
        self.assertEqual(self.store.songs(fav=True), [])
        self.store.set_fav("songs", "k", True)
        self.store.save_song("k", "A", "C", 10, {"lines": ["x"], "times": None, "english": True})
        self.assertEqual([s["title"] for s in self.store.songs(fav=True)], ["C"])  # обновление не снимает звёздочку

    def test_first_version_database_is_upgraded_without_losses(self):
        import sqlite3
        path = Path(self.dir.name) / "old.db"
        db = sqlite3.connect(path)
        db.executescript("CREATE TABLE words(id INTEGER PRIMARY KEY, word TEXT UNIQUE, form TEXT, translation TEXT,"
                         "info TEXT, line TEXT, line_ru TEXT, song TEXT, added REAL, reps INTEGER DEFAULT 0,"
                         "interval REAL DEFAULT 0, ease REAL DEFAULT 2.3, due REAL DEFAULT 0);"
                         "INSERT INTO words(word, form, translation) VALUES('tide', 'tide', 'прилив');")
        db.close()
        old = Store(path)
        self.assertEqual([(w["word"], w["translation"], w["fav"]) for w in old.words()], [("tide", "прилив", 0)])
        old.close()

    def test_intervals_grow_and_reset(self):
        reps, interval, ease, seen = 0, 0.0, 2.3, []
        for _ in range(4):
            reps, interval, ease = next_review(reps, interval, ease, 2)
            seen.append(interval)
        self.assertEqual(seen, sorted(seen))
        self.assertLess(next_review(reps, interval, ease, 0)[1], 0.01)


class MediaTest(unittest.TestCase):
    @staticmethod
    def session(source, status):
        return SimpleNamespace(source_app_user_model_id=source,
                               get_playback_info=lambda: SimpleNamespace(playback_status=status))

    def test_playing_player_wins(self):
        name = "ru.yandex.desktop.music"
        for chrome, yandex, current, want in ((4, 5, name, "Chrome"), (5, 4, "Chrome", name), (4, 4, "", name),
                                              (4, 4, "Chrome", "Chrome"), (5, 5, "Chrome", "Chrome"), (5, 5, "", name)):
            pair = [self.session("Chrome", chrome), self.session(name, yandex)]
            self.assertEqual(media.pick_session(pair, True, 4, current).source_app_user_model_id, want)
        self.assertIsNone(media.pick_session([self.session("Chrome", 4)], False, 4))

    def test_yandex_browser_is_a_browser(self):
        self.assertTrue(media.is_browser("Yandex.ABCDEF"))
        self.assertFalse(media.is_browser("ru.yandex.desktop.music"))
        self.assertFalse(media.is_browser("SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"))


class KeyTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual([key_name(k) for k in ([3, 0x4C], [6, 0x74], None)], ["Ctrl+Alt+L", "Ctrl+Shift+F5", "не задано"])


class TrainTest(unittest.TestCase):
    WORD = {"word": "lantern", "form": "lanterns"}

    def test_gap(self):
        self.assertEqual(gap_line("Paper lanterns, drifting", self.WORD), "Paper _____, drifting")
        self.assertIsNone(gap_line("Nothing here", self.WORD))

    def test_answer(self):
        self.assertTrue(same_answer(" Lantern ", self.WORD))
        self.assertFalse(same_answer("lamp", self.WORD))


if __name__ == "__main__":
    unittest.main()
