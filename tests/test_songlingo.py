"""Запуск: python -m unittest discover tests"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["SONGLINGO_HOME"] = tempfile.mkdtemp(prefix="songlingo-test-")  # словарь и модели человека не трогаем
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from songlingo import align, finder, langs, local, loud, media, models, online, sound, text  # noqa: E402
from songlingo.core import Core, Song  # noqa: E402
from songlingo import VERSION  # noqa: E402
from songlingo.desktop import SERVICE_KEYS, key_name  # noqa: E402
from songlingo.store import Store, next_review  # noqa: E402
from songlingo.train import gap_line, same_answer  # noqa: E402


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
        words = langs.song_words(lines, "en")
        self.assertEqual(list(words), ["i", "love", "the", "harbor", "restless", "and", "shitty", "tide"])
        self.assertEqual(words["tide"], 2)
        self.assertEqual([w for w in words if langs.is_useful(w)], ["harbor", "restless", "tide"])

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
        def fake(query, *_, **_kw):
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

    def test_spent_backup_translator_is_not_asked_again(self):
        spent = SimpleNamespace(status_code=429, json=lambda: {"responseStatus": 429, "quotaFinished": None})
        with mock.patch.object(online._Pause, "backup_until", 0.0), mock.patch.object(online.http, "get", return_value=spent) as get:
            for _ in range(2):
                with self.assertRaises(online.TranslatorBusy) as caught:
                    online._mymemory("x")
            self.assertEqual(get.call_count, 1)
        self.assertIn("подождать", online.trouble(caught.exception))
        self.assertIn("интернет", online.trouble(ValueError()))

    def test_backup_translator_keeps_lines_in_place(self):
        asked = []

        def fake(query, _source="en"):
            asked.append(query)
            return query.upper() if len(asked) == 1 else "склеено"
        lines = ["a" * 300, "", "b" * 300, "a" * 300]
        with mock.patch.object(online, "_mymemory", fake):
            self.assertEqual(online.backup_lines(lines), ["A" * 300, "", "склеено", "A" * 300])
            self.assertEqual(online.backup_lines(["x", "y"]), ["", ""])
        self.assertTrue(all(len(q.encode()) <= 480 for q in asked))

    def test_words_are_translated_inside_their_lines(self):
        def fake(block, _source="en"):
            return ["<a>смелость</a> есть" if "<a>guts</a>" in s else "без метки" if "<a>" in s else "само" for s in block]
        with mock.patch.object(online, "_translate_block", fake):
            self.assertEqual(online.translate_words(["the guts"], {"the": 0, "guts": 0}), {"the": "само", "guts": "смелость"})

    def test_sparse_word_answer(self):
        card = online.parse_google_word("xyz", [[["Икс"]]])
        self.assertEqual((card["base"], card["translation"], card["variants"]), ("xyz", "икс", []))


class MixTest(unittest.TestCase):
    DESCRIPTION = """Подпишись! Премьера 18:30
    00:00 - One, Two - Harbor Lights
    02:14 Some Band – Paper Tide (Official Audio)
    [4:51] Third & Fourth - Silver
    1:02:03 Last One - Goodnight"""

    def test_tracklist_from_description(self):
        moments = text.parse_tracklist(self.DESCRIPTION.split("\n", 1)[1])
        self.assertEqual([m[0] for m in moments], [0, 134, 291, 3723])
        tracks = text.tracks_of(moments[:3], "Channel", 420)
        self.assertEqual([(t["start"], t["end"], t["artist"], t["title"]) for t in tracks],
                         [(0, 134, "One, Two", "Harbor Lights"), (134, 291, "Some Band", "Paper Tide"),
                          (291, 420, "Third & Fourth", "Silver")])

    def test_numbered_list_and_stamp_at_the_end(self):
        self.assertEqual(text.parse_tracklist("1. A - B 0:00\n2) C - D (3:05)\n03. E - F 6:10"),
                         [(0, "A - B"), (185, "C - D"), (370, "E - F")])

    def test_lecture_chapters_are_not_songs(self):
        chapters = [(0.0, "Intro"), (700.0, "Theory"), (1500.0, "Questions"), (2300.0, "Bye")]
        self.assertEqual(text.tracks_of(chapters, "School", 3000), [])

    def test_artists(self):
        self.assertEqual(text.artists("A, B & C feat. D"), ["A", "B", "C", "D"])
        self.assertEqual(text.artists("Maxx"), ["Maxx"])

    def test_video_is_chosen_by_length_and_name(self):
        def video(vid, title, owner, length):
            return {"videoRenderer": {"videoId": vid, "title": {"runs": [{"text": title}]},
                                      "ownerText": {"runs": [{"text": owner}]}, "lengthText": {"simpleText": length}}}
        answer = {"a": [video("other", "Best songs", "Channel", "41:29"), video("right", "Best songs", "Channel", "39:12"),
                        video("alien", "Cooking", "Chef", "39:12")]}
        with mock.patch.object(online, "_youtube", return_value=answer):
            self.assertEqual(online.find_video("Channel", "Best songs", 2351.6), "right")
            self.assertIsNone(online.find_video("Nobody", "Nothing", 2351.6))

    def test_cover_is_found_by_any_artist(self):
        hit = {"artistName": "Two", "trackName": "Tide", "duration": 150, "syncedLyrics": "[00:01.00]the tide and you"}
        asked = []

        def search(**params):
            asked.append(params["artist_name"])
            return [hit] if params["artist_name"] == "Two" else []
        with mock.patch.object(online, "_search", search):
            self.assertEqual(online.mix_lyrics("One, Two", "Tide", 151)["times"], [1.0])
        self.assertEqual(asked, ["One", "Two"])

    def test_original_is_chosen_by_heard_words(self):
        def song(artist, words):
            lines = "\n".join(f"[00:{i:02}.00]{w}" for i, w in enumerate(words))
            return {"artistName": artist, "trackName": "Tide", "duration": 200, "syncedLyrics": lines}
        first = song("A", ["the harbor is quiet and you are far", "I wait for the silver morning light", "all my letters are paper boats"])
        second = song("B", ["we dance until the engine starts to burn", "you and me against the city noise", "never let the music slow it down"])
        with mock.patch.object(online, "_search", return_value=[first, second]):
            self.assertIsNone(online.original_lyrics("Tide", []))  # спор один на один: не угадываем
            found = online.original_lyrics("Tide", ["you and me against the city noise"])
        self.assertEqual((found["guide"], found["times"]), ([0.0, 1.0, 2.0], None))
        self.assertIn("(B)", found["note"])

    def test_heard_text_is_cleaned(self):
        self.assertEqual([s for _, s in text.heard_lines(" ♪ With you, with you ♪")], ["With you, with you"])
        for junk in ("[Music]", " Thanks for watching!", "♪♪", "(upbeat music)", " you"):
            self.assertEqual(text.heard_lines(junk), [])
        parts = text.heard_lines("I don't know what you've been told But time is running out, so spending like it's gold")
        self.assertEqual([s for _, s in parts][:2], ["I don't know what you've been told", "But time is running out"])
        self.assertEqual(sorted(t for t, _ in parts), [t for t, _ in parts])
        self.assertTrue(text.is_foreign_mark("[speaking in foreign language]"))

    def test_heard_line_is_found_in_lyrics(self):
        lines = ["I got my head out the sunroof", "I'm blasting our favorite tunes", "", "I got my head out the sunroof"]
        times = [10.0, 14.0, 18.0, 90.0]
        self.assertEqual(text.find_line(lines, times, "I got my head out the sun roof", 12), 0)
        self.assertEqual(text.find_line(lines, times, "I got my head out the sunroof", 88), 3)
        self.assertEqual(text.find_line(lines, times, "I'm passing out favorite tunes", 12), 1)
        self.assertEqual(text.find_line(lines, times, "something else entirely here", 12), -1)
        self.assertEqual(text.find_line(["we run", "I ain't worried 'bout it"], [0.0, 5.0], "I'm worried about it", 5), 1)


class FakeCore:
    """Core без окон, сети и базы — ровно то, чем пользуется Finder."""

    def __init__(self, tracks=(), by_words=False):
        self.Song, self.listed = Song, list(tracks)
        self.store = SimpleNamespace(get={"by_sound": True, "by_words": by_words}.get, set=lambda *_: None)
        self.playback = SimpleNamespace(now=lambda: self.at, playing=True, can_seek=True)
        self.media = SimpleNamespace(command=lambda *a: self.sent.append(a))
        self.songChanged = self.modelChanged = SimpleNamespace(emit=lambda: None)
        self.notify = SimpleNamespace(emit=lambda *a: self.told.append(a))
        self.at, self.song, self.track, self.sent, self.told, self.shown = 0.0, None, None, [], [], []
        self.watched = lambda: False  # слух не включаем

    def background(self, _fn, done=None, _failed=None):
        done(self.listed)

    def new_song(self, artist, title, start=0.0, duration=0.0, stage=""):
        return self.Song(f"{artist}\n{title}".casefold(), artist, title, duration, browser=True, mix=True, start=start, stage=stage)

    def show_song(self, song, load=True):
        self.song = song
        self.shown.append(song.title)

    def refresh_line(self):
        pass


class FinderTest(unittest.TestCase):
    TRACK = media.Track("Best songs", "Channel", duration=2400, source="Chrome")
    LIST = [{"start": 0.0, "end": 100.0, "artist": "A", "title": "One"}, {"start": 100.0, "end": 200.0, "artist": "B", "title": "Two"}]

    def test_song_follows_the_video(self):
        core = FakeCore([dict(t) for t in self.LIST])
        guide = finder.Finder(core)
        guide.open(self.TRACK)
        core.at = 150
        guide.follow(150)
        guide.follow(151)
        self.assertEqual(core.shown, ["Best songs", "One", "Two"])
        self.assertEqual(core.song.start, 100)
        self.assertTrue(guide.step(-1))   # с середины песни — к её началу
        self.assertEqual(core.sent[0], ("seek", 100.1))
        self.assertFalse(guide.step(1))   # последняя: решает плеер

    def test_start_is_corrected_by_print(self):
        core = FakeCore([dict(t) for t in self.LIST])
        guide = finder.Finder(core)
        guide.open(self.TRACK)
        guide._matched({"artist": "A", "title": "One", "offset": 20.0}, 21.4)
        self.assertAlmostEqual(core.song.start, 1.4)
        guide._matched({"artist": "A", "title": "One", "offset": 20.0}, 90.0)  # ошибка отпечатка: не верим
        self.assertAlmostEqual(core.song.start, 1.4)

    def test_without_list_songs_are_recognised_one_after_another(self):
        core = FakeCore()
        guide = finder.Finder(core)
        guide.open(self.TRACK)
        guide._matched({"artist": "A", "title": "One", "offset": 30.0}, 40.0)
        self.assertEqual((core.song.title, core.song.start), ("One", 10.0))
        core.song.state = "ready"
        guide._matched({"artist": "B", "title": "Two", "offset": 5.0}, 215.0)
        guide._matched({"artist": "A", "title": "One", "offset": 30.0}, 41.0)  # отмотали назад
        self.assertEqual((core.song.title, core.song.start), ("One", 11.0))

    def test_unknown_song_is_reported_once(self):
        core = FakeCore()
        guide = finder.Finder(core)
        guide.open(self.TRACK)
        for _ in range(4):
            guide._matched(None, 10.0)
        self.assertEqual((core.song.state, len(core.told)), ("missing", 1))

    def test_busy_service_is_not_a_miss_and_seek_starts_over(self):
        core = FakeCore()
        guide = finder.Finder(core)
        guide.open(self.TRACK)
        guide._matched(None, 10.0, False)
        self.assertEqual((guide._misses, core.song.state), (0, "loading"))  # один отказ ничего не значит
        self.assertLess(guide._next, time.monotonic() + 10)
        for _ in range(2):
            guide._matched(None, 10.0, False)
        self.assertEqual((guide._misses, core.song.state), (0, "missing"))
        self.assertGreater(guide._next, time.monotonic() + 50)
        guide.follow(5.0)
        guide.follow(900.0)
        self.assertLess(guide._next, time.monotonic() + 1)

    def test_heard_words_become_lines_without_repeats(self):
        core = FakeCore()
        guide = finder.Finder(core)
        guide.open(self.TRACK)
        guide._write_down(core.song)
        with mock.patch.object(guide, "_translate"):
            guide._heard([(5.0, "I wait for the morning", .9), (8.0, "[Music]", .9), (9.0, "gravel moon and seventy", .4)])
            guide._heard([(4.0, "old line again", .9), (12.0, "and the harbor sleeps", .9)])
        self.assertEqual(core.song.lines, ["I wait for the morning", "and the harbor sleeps"])
        self.assertEqual((core.song.state, core.song.times, len(core.song.ru)), ("ready", [5.0, 12.0], 2))

    def test_heard_lines_are_translated_after_the_pause(self):
        core = FakeCore()
        guide = finder.Finder(core)
        guide.open(self.TRACK)
        song, asked = core.song, []
        guide._write_down(song)
        core.retry_later = lambda s: setattr(s, "waiting", True)
        core.background = lambda fn, done=None, failed=None: (asked.append(1), failed(online.TranslatorBusy()))
        with mock.patch.object(guide, "_guess"):
            guide._heard([(5.0, "I wait for the morning", .9)])
            guide._heard([(12.0, "and the harbor sleeps", .9)])  # на паузе новых запросов нет
        self.assertEqual((len(asked), song.waiting, song.ru), (1, True, ["", ""]))
        song.waiting = False
        core.background = lambda fn, done=None, failed=None: done(fn())
        with mock.patch.object(online, "translate_heard", side_effect=lambda new, lines, words: (["ru " + s for s in new], {w: "x" for w in words})):
            guide.catch_up(song)
        self.assertEqual(song.ru, ["ru I wait for the morning", "ru and the harbor sleeps"])
        self.assertIn("harbor", song.words_ru)

    def test_original_text_is_tied_to_the_heard_line(self):
        core = FakeCore([dict(t) for t in self.LIST])
        guide = finder.Finder(core)
        guide.open(self.TRACK)
        song = core.song
        song.state, song.lines, song.guide = "ready", ["the harbor is quiet tonight", "I wait for the morning light"], [10.0, 20.0]
        guide._heard([(26.0, "I wait for the morning light", .9)])
        self.assertEqual((song.times, song.offset), ([10.0, 20.0], -6.0))

    def test_one_repeated_line_does_not_throw_the_text_far_away(self):
        lines = ["the harbor is quiet tonight", "we run until the morning comes", "paper boats are on the water",
                 "we run until the morning comes", "nobody knows where they are going", "leave the lights on for the sailors"]
        fit = align.Aligner(lines, [10.0, 20.0, 30.0, 60.0, 70.0, 76.0])
        fit.hear([(12.0, "the harbor is quiet tonight"), (22.0, "we run until the morning")])
        self.assertAlmostEqual(fit.offset, -2.0)
        self.assertFalse(fit.hear([(24.0, "until the morning comes")]))      # припев есть и дальше, но мы здесь
        self.assertTrue(fit.hear([(33.0, "nobody knows where they are going"), (39.0, "leave the lights on for the sailors")]))
        self.assertAlmostEqual(fit.offset, 37.0)                                 # кусок вырезан: согласны две фразы

    def test_broken_model_file_is_not_kept(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value = SimpleNamespace(raise_for_status=lambda: None, headers={}, iter_content=lambda _n: [b"junk"])
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(models.requests, "get", return_value=answer):
            model = models.Model("", 1, {"m.bin": ("https://example.com/m.bin", "0" * 64)})
            model.folder = Path(folder)
            self.assertRaises(ValueError, model.fetch, lambda _s: None)
            self.assertEqual(list(Path(folder).iterdir()), [])
            self.assertFalse(model.ready())
            self.assertEqual(model.label("Включить"), "Включить (скачать 1 МБ)")


class LocalTranslatorTest(unittest.TestCase):
    def test_word_takes_its_meaning_from_the_line(self):
        def run(lines, _model=None):
            known = {"Do you have the guts": ("У тебя есть смелость?", ["Do", "you", "have", "the", "guts"],
                                              [("У", .7), ("тебя", .8), ("есть", .7), ("есть", .3), ("смелость?", .9)]),
                     "the": ("The", [], []), "do": ("делать", [], [])}
            return [known[s] for s in lines]
        with mock.patch.object(local, "_run", run), mock.patch.object(models.Model, "ready", lambda _m: True):
            ru, words = local.translate(["Do you have the guts", ""], {"do": 0, "the": 0, "guts": 0})
        self.assertEqual(ru, ["У тебя есть смелость?", ""])
        self.assertEqual(words, {"do": "у", "guts": "смелость"})  # у артикля перевода нет

    def test_two_sentences_in_a_line_are_translated_apart(self):
        self.assertEqual(local._sentences("Don't stop. Keep dancing."), ["Don't stop.", "Keep dancing."])
        self.assertEqual(local._sentences("Mr... well"), ["Mr...", "well"])
        self.assertEqual(local._sentences("行くよ。待って"), ["行くよ。", "待って"])
        self.assertEqual(local._sentences("..."), ["..."])

    def test_line_without_a_model_stays_empty(self):
        self.assertEqual(local.translate(["Tere hommikust", ""], {"tere": 0}, "et"), (["", ""], {}))

    def test_song_spelling_is_made_plain(self):
        self.assertEqual(local._simple("I AIN'T DONE"), "I ain't done")
        self.assertEqual(local._simple("Singin’ 'bout the rain"), "Singing about the rain")
        self.assertEqual(local._word_at("Oh, (hold me) tight", "hold"), 1)
        self.assertEqual(local._groups(["▁Pa", "per", "▁moon", "</s>"]), [[0, 1], [2]])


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

    def test_daily_copy(self):
        self.add()
        self.store.backup()
        self.store.backup()
        copies = list((Path(self.dir.name) / "backups").iterdir())
        self.assertEqual(len(copies), 1)
        copy = Store(copies[0])
        self.assertEqual([w["word"] for w in copy.words()], ["lantern"])
        copy.close()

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

    def test_length_of_the_previous_song_is_not_believed(self):
        seen = []
        player = media.SystemMedia(seen.append, lambda _pb: None)
        now = SimpleNamespace(title="One", artist="A", album_title="", thumbnail=None)

        async def props():
            return now
        line = SimpleNamespace(end_time=timedelta(seconds=100), position=timedelta(0), last_updated_time=datetime.now(timezone.utc))
        info = SimpleNamespace(playback_status=5, playback_rate=1.0, controls=None)
        session = SimpleNamespace(source_app_user_model_id="Chrome", try_get_media_properties_async=props,
                                  get_timeline_properties=lambda: line, get_playback_info=lambda: info)
        manager = SimpleNamespace(get_sessions=lambda: [session])

        def poll(times=1):
            for _ in range(times):
                asyncio.run(player._poll(manager, 4))
            return [(t.title, t.duration) for t in seen]
        poll()
        now.title = "Two"
        self.assertEqual(poll(2), [("One", 100.0)])                       # ждём новую длину
        self.assertEqual(poll(4)[1:], [("Two", 0.0)])                     # не дождались: длина неизвестна
        line.end_time = timedelta(seconds=250)
        self.assertEqual(poll(3)[2:], [("Two", 250.0)])

    def test_yandex_browser_is_a_browser(self):
        self.assertTrue(media.is_browser("Yandex.ABCDEF"))
        self.assertFalse(media.is_browser("ru.yandex.desktop.music"))
        self.assertFalse(media.is_browser("SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"))


class KeyTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual([key_name(k) for k in ([3, 0x4C], [6, 0x74], None)], ["Ctrl+Alt+L", "Ctrl+Shift+F5", "не задано"])

    def test_punctuation_keys_have_names(self):
        self.assertEqual([key_name([3, code])[9:] for code in (0xBA, 0xDE, 0xDB, 0xDD, 0x20, 0x61)], [";", "'", "[", "]", "Пробел", "Num 1"])
        self.assertFalse(SERVICE_KEYS & {0xBA, 0xDE, 0xDB, 0xDD, *range(0x30, 0x5B), *range(0x70, 0x88)})


class LanguageTest(unittest.TestCase):
    SONGS = {
        "en": ["Paper lanterns over the harbor", "and I wait for you"], "ru": ["Я жду тебя под дождём"], "uk": ["Я чекаю на тебе під дощем"],
        "ko": ["오늘 밤 너와 함께 걷고 싶어", "Dance with me tonight"], "ja": ["今夜君と一緒に歩きたい"], "zh": ["今晚我想和你一起散步"],
        "es": ["Esta noche quiero caminar contigo"], "fr": ["Je t'attends dans la rue sous la pluie"],
        "de": ["Ich warte auf dich im Regen"], "it": ["Ti aspetto sotto la pioggia", "Il mio cuore è ancora in inverno"]}

    def test_language_of_the_song(self):
        for code, lines in self.SONGS.items():
            self.assertEqual(langs.language(lines), code)
        self.assertEqual(langs.language([]), "auto")

    def test_line_in_another_language(self):
        self.assertEqual([langs.line_language(s, "ko") for s in self.SONGS["ko"]], ["ko", "en"])
        self.assertEqual(langs.line_language("今夜", "ja"), "ja")
        self.assertEqual(langs.line_language("Привет", "en"), "ru")

    def test_tokens_give_the_line_back(self):
        for code, lines in self.SONGS.items():
            for line in lines + ["", "—", "🎵 la la", "「君」、と！"]:
                shown = "".join(s + " " * gap for s, _, gap in langs.tokens(line, code))
                self.assertEqual(shown.strip(), line.strip(), code)

    def test_korean_reading(self):
        for line, want in (("사랑해", "saranghae"), ("같이", "gachi"), ("한국말", "hangungmal"), ("괜찮아", "gwaenchana"),
                           ("설날", "seollal"), ("좋아 oh", "joa oh")):
            self.assertEqual(langs.reading(line, "ko"), want)

    def test_hidden_word(self):
        self.assertEqual(langs.hide("Paper lanterns, lanterns", "lanterns"), "Paper _____, _____")
        self.assertEqual(langs.hide("今夜君と", "君"), "今夜_____と")

    def test_word_of_an_unspaced_line_is_marked(self):
        self.assertEqual(text.mark_word("今夜君と", "君"), "今夜<a>君</a>と")

    def test_each_language_is_asked_on_its_own(self):
        asked = []

        def fake(block, source="en"):
            asked.append(source)
            return ["ru " + s for s in block]
        with mock.patch.object(online, "_translate_block", fake):
            out = online.translate_lines(["너와 함께", "Dance with me", "", "Привет"], "ko")
        self.assertEqual((asked, out), (["ko", "en"], ["ru 너와 함께", "ru Dance with me", "", ""]))


class RoughTimeTest(unittest.TestCase):
    """Текст есть, а времени строк нет: прикидываем его по длине песни."""
    LINES = ["Бумажные фонарики плывут над гаванью", "Я шепчу", "", "Сегодня светится чуть ярче"]

    def song(self, times=None, lang="ru", **fields):
        song = Song("k", "A", "B", 200.0)
        for name, value in fields.items():
            setattr(song, name, value)
        song.fill({"artist": "A", "title": "B", "offset": 1.5, "duration": 190.0,
                   "lyrics": {"lines": self.LINES, "times": times, "lang": lang, "guide": fields.get("guide")}})
        return song

    def test_spread(self):
        times = text.spread(self.LINES, 200.0)
        self.assertEqual(times, sorted(times))
        self.assertGreater(times[1] - times[0], times[2] - times[1])  # длинная строка звучит дольше
        self.assertTrue(5 < times[0] < 20 and times[-1] < 195)
        self.assertEqual(times[2], times[3])  # пустая строка — граница куплета, а не проигрыш
        self.assertEqual((text.spread([], 100), text.spread([""], 100)), ([], [4.0]))

    def test_only_when_there_is_no_real_time(self):
        rough = self.song()
        self.assertEqual((rough.rough, len(rough.times), rough.offset), (True, 4, 1.5))
        self.assertIsNone(rough.data()["times"])  # в базу догадка не попадает
        exact = self.song([1.0, 2.0, 3.0, 4.0])
        self.assertEqual((exact.rough, exact.data()["times"]), (False, [1.0, 2.0, 3.0, 4.0]))
        self.assertIsNone(self.song(placed=False).times)  # неизвестно, когда песня началась
        self.assertIsNone(self.song(duration=0.5).times)

    def test_cover_in_russian_goes_by_the_original(self):
        guide = [1.0, 9.0, 12.0, 15.0]
        self.assertEqual(self.song(guide=guide).times, guide)
        self.assertIsNone(self.song(guide=guide, lang="en").times)  # здесь время точнее найдёт слух

    def test_original_in_russian_is_not_thrown_away(self):
        words = "[00:01.00] " + " ".join("бумажные фонарики плывут над тихой гаванью я шепчу твоё имя ночному приливу и жду рассвета до утра".split())
        found = [{"trackName": "Прилив", "artistName": name, "syncedLyrics": words, "duration": 100} for name in ("Один", "Два", "Три")]
        with mock.patch.object(online, "_search", return_value=found):
            self.assertEqual(online.original_lyrics("Прилив", [])["guide"], [1.0])


class SoundTest(unittest.TestCase):
    def test_player_and_its_program(self):
        for process, source, want in (("Яндекс Музыка.exe", "ru.yandex.desktop.music", True), ("chrome.exe", "Chrome", True),
                                      ("browser.exe", "Yandex.ABC", True), ("Spotify.exe", "SpotifyAB.SpotifyMusic_z!Spotify", True),
                                      ("chrome.exe", "ru.yandex.desktop.music", False), ("steam.exe", "Chrome", False)):
            self.assertEqual(sound.same_program(process, source), want, process)

    def loudness(self, yandex=None, youtube=None, level=100):
        """Громкость с поддельными плеерами: own — ползунок самого плеера, None — до него не дотянуться."""
        class Mixer:
            def get(self, _source):
                return self.level

            def set(self, _source, value):
                self.level = max(0, min(100, value))

        class Player:
            def __init__(self, own):
                self.own, self.open = own, own is not None

            def read(self, *_):
                return self.own if self.open else None

            def write(self, _source, _title, value):
                if self.open:
                    self.own = value
                return self.own if self.open else None
        mixer = Mixer()
        mixer.level = level
        return loud.Loudness(mixer, Player(yandex), Player(youtube), threaded=False)

    def test_volume_is_the_one_in_the_player(self):
        for source, name in (("ru.yandex.desktop.music", "yandex"), ("Chrome", "youtube")):
            volume = self.loudness(**{name: 28})
            self.assertEqual(volume.get(source, "Song"), 28)
            volume.set(source, 60, "Song")
            self.assertEqual((getattr(volume, name).own, volume.mixer.level, volume.get(source, "Song")), (60, 100, 60))
            volume.mixer.level = 50  # приглушён ещё и в микшере: слышно половину
            self.assertEqual(volume.get(source, "Song"), 30)
            volume.set(source, 40, "Song")
            self.assertEqual((getattr(volume, name).own, volume.mixer.level), (40, 100))

    def test_volume_when_the_slider_is_out_of_reach(self):
        volume = self.loudness(youtube=40)
        self.assertEqual(volume.get("Chrome", "Song"), 40)
        volume.youtube.open = False  # браузер свернули
        self.assertEqual(volume.get("Chrome", "Song"), 40)
        volume.set("Chrome", 20, "Song")
        self.assertEqual((volume.youtube.own, volume.mixer.level, volume.get("Chrome", "Song")), (40, 50, 20))
        volume.set("Chrome", 90, "Song")
        self.assertEqual((volume.mixer.level, volume.get("Chrome", "Song")), (100, 40))  # громче самого YouTube не сделать
        volume.youtube.open = True
        volume.set("Chrome", 90, "Song")
        self.assertEqual((volume.youtube.own, volume.get("Chrome", "Song")), (90, 90))
        volume.youtube.open = False
        self.assertEqual(volume.get("Chrome", "Another"), 100)  # про другую страницу ничего не известно
        self.assertEqual(self.loudness(level=70).get("Spotify.exe", "Song"), 70)
        self.assertIsNone(self.loudness(level=None).get("Spotify.exe", "Song"))
        self.assertEqual(self.loudness(level=None, yandex=28).get("ru.yandex.desktop.music", "Song"), 28)

    def test_a_late_answer_does_not_make_it_twice_as_quiet(self):
        volume = self.loudness(youtube=100)
        volume.get("Chrome", "Song")
        with mock.patch.object(volume.youtube, "write", lambda *_: None):
            volume.set("Chrome", 60, "Song")
        self.assertEqual((volume.mixer.level, volume.get("Chrome", "Song")), (60, 60))
        volume.youtube.own = 60  # страница очнулась и выполнила просьбу
        self.assertEqual((volume.get("Chrome", "Song"), volume.mixer.level), (60, 100))
        volume.youtube.own = 30  # а это уже человек в самом YouTube
        self.assertEqual((volume.get("Chrome", "Song"), volume.mixer.level), (30, 100))

    def test_yandex_volume_from_its_own_records(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(loud, "YANDEX_STORE", Path(folder)):
            slider = loud.YandexSlider()
            self.assertIsNone(slider.read("", ""))
            log = Path(folder) / "000003.log"
            log.write_bytes(b'\0ymPlayerVolumeB\x01{"value":0.5,"expires":"x"}\0\1ymPlayerPrevVolume\1{"value":0.9}ymPlayerVolumeB\1{"value":0.2799999999999999}')
            self.assertEqual(slider.read("", ""), 28)
            log.write_bytes(b'ymPlayerVolumeB\1{"value":0}')
            self.assertEqual(slider.read("", ""), 0)
            (Path(folder) / "000005.log").write_bytes(b"\0")
            os.utime(log, (1, 1))
            self.assertEqual(slider.read("", ""), 0)  # начат новый файл, громкости в нём ещё нет

    def test_youtube_is_looked_up_by_the_title(self):
        slider = loud.YouTubeSlider()
        slider._finder = mock.Mock()
        found = slider._finder.element.return_value.find.return_value
        found.get.return_value = 35.0
        tabs = [(1, "Mail - Google Chrome"), (2, "Harbor  Song (Live) - YouTube - Google Chrome"), (3, "Harbor Song - Vimeo")]
        with mock.patch.object(loud, "windows", lambda _s: tabs):
            self.assertEqual((slider.read("Chrome", "Harbor Song (Live)"), slider._window), (35, 2))
            self.assertIsNone(slider.read("Chrome", "Another Song"))
            self.assertIsNone(slider.read("Chrome", ""))
        slider._finder.element.assert_called_once()

    def test_silent_player_has_no_volume(self):
        volume = sound.Volume()
        with mock.patch.object(volume, "_sessions", return_value=[]):
            self.assertIsNone(volume.get("Chrome"))
            volume.set("Chrome", 50)


class CoreTest(unittest.TestCase):
    """Ядро без плеера и сети: фоновые дела копятся в jobs, их выполняем сами в нужном порядке."""
    LYRICS = {"lines": ["one line", "two line"], "times": [10.0, 20.0]}

    def setUp(self):
        self.core = Core(demo=True)
        self.core.demo, self.jobs, self.sent = False, [], []
        self.core.background = lambda fn, done=None, failed=None: self.jobs.append((fn, done, failed))
        self.core.media.command = lambda name, seconds=0.0: self.sent.append((name, seconds))
        self.core.retry_later = lambda _song: None

    def tearDown(self):
        self.core.store.close()

    def play(self, title, duration):
        self.core._on_track(media.Track(title, "Band", "", duration, b"", "Chrome"))
        return self.jobs.pop(0)

    def test_late_answer_for_the_old_length_is_dropped(self):
        first = self.play("Late", 100.0)
        self.jobs.clear()
        second = self.play("Late", 200.0)
        second[1](dict(self.LYRICS))
        first[1]({"lines": ["wrong"], "times": [1.0]})
        self.assertEqual((self.core.song.lines, self.core.song.duration), (self.LYRICS["lines"], 200.0))
        self.assertEqual(self.core.store.song(self.core.song.key)["duration"], 200.0)

    def test_text_saved_for_another_length_is_checked(self):
        self.core.store.save_song(media.Track("Old", "Band").key, "Band", "Old", 100.0,
                                  dict(self.LYRICS, ru=["раз", "два"], title_ru="", words_ru={"one": "раз"}))
        job = self.play("Old", 200.0)
        self.assertEqual((self.core.song.state, self.core.song.ru), ("ready", ["раз", "два"]))
        job[1]({"lines": ["two line", "one line"], "times": [5.0, 9.0]})
        self.assertEqual((self.core.song.times, self.core.song.ru), ([5.0, 9.0], ["два", "раз"]))

    def test_translation_of_a_replaced_text_is_dropped(self):
        self.play("Swap", 100.0)[1](dict(self.LYRICS))
        lines_ready = self.jobs[0][1]
        self.core.take_lyrics(self.core.song, {"lines": ["other"], "times": [1.0]})
        lines_ready(["раз", "два"])
        self.assertEqual(self.core.song.ru, [""])

    def test_line_is_repeated_until_released(self):
        self.play("Loop", 100.0)[1](dict(self.LYRICS))
        core = self.core
        core.playback = media.Playback(12.0, True, 1.0, True, time.monotonic())
        core.toggle_loop(core.song, 0)
        self.assertEqual(self.sent, [("seek", 10.0), ("play", 0.0)])
        core._keep_loop(20.5)                       # плеер ещё не перешёл
        core._looped -= 5
        core._keep_loop(15.0)
        self.assertEqual(len(self.sent), 2)
        core._keep_loop(20.0)
        self.assertEqual(self.sent[2:], [("seek", 10.0)])
        core._looped -= 5
        core._keep_loop(60.0)                       # человек перемотал
        self.assertIsNone(core.loop)

    def test_yandex_shuffle_goes_through_its_window(self):
        core = self.core
        core.track = media.Track("X", "Band", "", 100.0, b"", "ru.yandex.desktop.music")
        core.playback = media.Playback()
        core.toggle_shuffle()
        core.toggle_shuffle()                       # второе нажатие, пока идёт первое, лишнее
        self.assertEqual(len(self.jobs), 1)
        self.jobs[0][1](True)
        self.assertTrue(core.shuffle)
        core.track = media.Track("X", "Band", "", 100.0, b"", "Chrome")
        self.assertFalse(core.can_shuffle())

    def test_russian_song_is_not_translated(self):
        self.play("Наша", 100.0)[1]({"lines": ["Я жду тебя под дождём"], "times": [1.0]})
        self.assertEqual((self.jobs, self.core.song.lang), ([], "ru"))


class UpdateTest(unittest.TestCase):
    def test_versions_are_compared_as_numbers(self):
        for tag, want in (("v99.0.0", "99.0.0"), ("v1.2.9", ""), (f"v{VERSION}", "")):
            answer = SimpleNamespace(raise_for_status=lambda: None, json=lambda tag=tag: {"tag_name": tag})
            with mock.patch.object(online.http, "get", return_value=answer):
                self.assertEqual(online.newer_version(), want)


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
