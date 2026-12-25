"""Хранилище: слова, фразы, песни, настройки и кэш в одном файле SQLite."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

HOME = Path(os.environ.get("SONGLINGO_HOME") or Path.home() / ".songlingo")
DAY = 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs(
  id INTEGER PRIMARY KEY, key TEXT UNIQUE, artist TEXT, title TEXT, duration REAL,
  lyrics TEXT, offset REAL DEFAULT 0, plays INTEGER DEFAULT 0, last_played REAL);
CREATE TABLE IF NOT EXISTS words(
  id INTEGER PRIMARY KEY, word TEXT UNIQUE, form TEXT, translation TEXT, info TEXT,
  line TEXT, line_ru TEXT, song TEXT, added REAL,
  reps INTEGER DEFAULT 0, interval REAL DEFAULT 0, ease REAL DEFAULT 2.3, due REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS phrases(
  id INTEGER PRIMARY KEY, line TEXT UNIQUE, line_ru TEXT, song TEXT, added REAL);
CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""

# Столбцы, которых не было в первой версии: добавляются в готовую базу, ничего не теряя.
ADDED = (("words", "fav", "INTEGER DEFAULT 0"), ("phrases", "fav", "INTEGER DEFAULT 0"),
         ("songs", "fav", "INTEGER DEFAULT 0"))

DEFAULTS = {
    "theme": "Ночь", "cover_accent": True, "opacity": 92, "scale": 100,
    "widget": False, "widget_mode": "top", "widget_pos": None, "widget_compact": False,
    "widget_place": "magnet", "widget_spot": None, "widget_screen": "",  # или "free": тогда место в widget_pos
    "widget_fade": "dim", "fade_after": 3, "fade_to": 50, "fade_full": False,  # "off", "dim", "hide"; секунды; проценты
    "widget_key": [3, 0x4C], "widget_hint": False, "tray_hint": False,  # Ctrl+Alt+L
    "play_key": None, "repeat_key": None, "save_key": None,  # остальные клавиши человек назначает сам
    "view": "text", "words_view": "useful", "show_sound": True,
    "check_updates": True, "updates_at": 0.0,
    "by_sound": True, "by_words": False,  # узнавать песни по отпечатку; записывать слова на слух
    "clips": False, "train_song": "", "train_days": {},  # запись строк; песня для тренировки: "" — все, "now" — играет
    "any_player": True, "pause_on_word": True, "autostart": False,
}


def next_review(reps: int, interval: float, ease: float, grade: int) -> tuple[int, float, float]:
    """Интервальное повторение (упрощённый SM-2). grade: 0 забыл, 1 с трудом, 2 помню.

    Возвращает (reps, interval в днях, ease). Забытое слово вернётся через 10 минут.
    """
    if grade == 0:
        return 0, 10 / 1440, max(1.3, ease - 0.2)
    if grade == 1:
        return reps + 1, max(1.0, interval * 1.2), max(1.3, ease - 0.1)
    interval = 1.0 if reps == 0 else 3.0 if reps == 1 else max(1.0, interval) * ease
    return reps + 1, min(interval, 365.0), min(2.8, ease + 0.05)


class Store:
    def __init__(self, path: Path | None = None):
        self.path = path = path or HOME / "songlingo.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        for table, column, kind in ADDED:
            if column not in {r["name"] for r in self._db.execute(f"PRAGMA table_info({table})")}:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        self._db.commit()
        self._settings = dict(DEFAULTS)
        for row in self._all("SELECT key, value FROM settings"):
            self._settings[row["key"]] = json.loads(row["value"])

    def _all(self, sql: str, *args) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _one(self, sql: str, *args) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(sql, args).fetchone()

    def _run(self, sql: str, *args) -> int:
        with self._lock, self._db:
            return self._db.execute(sql, args).rowcount

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def backup(self, keep: int = 3) -> None:
        """Раз в день копия словаря рядом с ним: вдруг файл испортится или что-то удалят случайно."""
        folder = self.path.parent / "backups"
        copy = folder / f"songlingo-{time.strftime('%Y-%m-%d')}.db"
        if copy.exists():
            return
        folder.mkdir(exist_ok=True)
        part = copy.with_suffix(".part")
        with self._lock, closing(sqlite3.connect(part)) as out:
            self._db.backup(out)
        part.replace(copy)
        for old in sorted(folder.glob("songlingo-*.db"))[:-keep]:
            old.unlink()

    # --- настройки ---
    def get(self, key: str):
        return self._settings[key]

    def set(self, key: str, value) -> None:
        self._settings[key] = value
        self._run("INSERT OR REPLACE INTO settings VALUES(?,?)", key, json.dumps(value))

    # --- кэш ответов сети ---
    def cached(self, key: str):
        row = self._one("SELECT value FROM cache WHERE key=?", key)
        return json.loads(row["value"]) if row else None

    def remember(self, key: str, value) -> None:
        self._run("INSERT OR REPLACE INTO cache VALUES(?,?)", key, json.dumps(value, ensure_ascii=False))

    # --- песни ---
    def song(self, key: str) -> dict | None:
        row = self._one("SELECT * FROM songs WHERE key=?", key)
        return self._song(row) if row else None

    @staticmethod
    def _song(row) -> dict:
        song = dict(row)
        song["lyrics"] = json.loads(song["lyrics"])
        return song

    def save_song(self, key: str, artist: str, title: str, duration: float, lyrics: dict) -> dict:
        self._run(
            "INSERT INTO songs(key,artist,title,duration,lyrics,last_played) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET lyrics=excluded.lyrics, duration=excluded.duration, "
            "artist=excluded.artist, title=excluded.title",
            key, artist, title, duration, json.dumps(lyrics, ensure_ascii=False), time.time())
        return self.song(key)

    def touch_song(self, key: str) -> None:
        self._run("UPDATE songs SET plays=plays+1, last_played=? WHERE key=?", time.time(), key)

    def set_offset(self, key: str, offset: float) -> None:
        self._run("UPDATE songs SET offset=? WHERE key=?", offset, key)

    def songs(self, query: str = "", fav: bool = False) -> list[dict]:
        like = f"%{query}%"
        return [self._song(r) for r in self._all(
            "SELECT * FROM songs WHERE (artist LIKE ? OR title LIKE ?) AND fav>=? ORDER BY last_played DESC",
            like, like, int(fav))]

    def is_fav_song(self, key: str) -> bool:
        return self._one("SELECT 1 FROM songs WHERE key=? AND fav=1", key) is not None

    def set_fav(self, table: str, row_id, fav: bool) -> None:
        """Звёздочка: table — words, phrases (по id) или songs (по ключу)."""
        assert table in ("words", "phrases", "songs")
        self._run(f"UPDATE {table} SET fav=? WHERE {'key' if table == 'songs' else 'id'}=?", int(fav), row_id)

    def names(self) -> str:
        """Всё, что показывают списки песен, слов и фраз, одной строкой."""
        rows = self._all("SELECT artist || title FROM songs UNION ALL SELECT word || form FROM words UNION ALL SELECT line FROM phrases")
        return " ".join(row[0] or "" for row in rows)

    # --- слова ---
    @staticmethod
    def _word(row) -> dict:
        word = dict(row)
        word["info"] = json.loads(word["info"] or "{}")
        return word

    def add_word(self, word: str, form: str, translation: str, info: dict,
                 line: str, line_ru: str, song: str) -> bool:
        return self._run(
            "INSERT OR IGNORE INTO words(word,form,translation,info,line,line_ru,song,added) "
            "VALUES(?,?,?,?,?,?,?,?)",
            word, form, translation, json.dumps(info, ensure_ascii=False),
            line, line_ru, song, time.time()) > 0

    def has_word(self, word: str) -> bool:
        return self._one("SELECT 1 FROM words WHERE word=? OR form=?", word, word) is not None

    def known(self) -> set[str]:
        return {w for r in self._all("SELECT word, form FROM words") for w in (r["word"], r["form"])}

    def words(self, query: str = "", fav: bool = False) -> list[dict]:
        like = f"%{query}%"
        return [self._word(r) for r in self._all(
            "SELECT * FROM words WHERE (word LIKE ? OR translation LIKE ? OR song LIKE ?) AND fav>=? "
            "ORDER BY added DESC", like, like, like, int(fav))]

    def find_word(self, word: str) -> dict | None:
        row = self._one("SELECT * FROM words WHERE word=? OR form=?", word, word)
        return self._word(row) if row else None

    def random_word(self) -> dict | None:
        row = self._one("SELECT * FROM words ORDER BY RANDOM() LIMIT 1")
        return self._word(row) if row else None

    def delete_word(self, word_id: int) -> None:
        self._run("DELETE FROM words WHERE id=?", word_id)

    def set_translation(self, word_id: int, translation: str) -> None:
        self._run("UPDATE words SET translation=? WHERE id=?", translation, word_id)

    def due(self, limit: int = 20) -> list[dict]:
        return [self._word(r) for r in self._all(
            "SELECT * FROM words WHERE due<=? ORDER BY due, RANDOM() LIMIT ?", time.time(), limit)]

    def due_count(self) -> int:
        return self._one("SELECT COUNT(*) n FROM words WHERE due<=?", time.time())["n"]

    def review(self, word: dict, grade: int) -> None:
        reps, interval, ease = next_review(word["reps"], word["interval"], word["ease"], grade)
        self._run("UPDATE words SET reps=?, interval=?, ease=?, due=? WHERE id=?",
                  reps, interval, ease, time.time() + interval * DAY, word["id"])

    # --- фразы ---
    def add_phrase(self, line: str, line_ru: str, song: str) -> bool:
        return self._run("INSERT OR IGNORE INTO phrases(line,line_ru,song,added) VALUES(?,?,?,?)",
                         line, line_ru, song, time.time()) > 0

    def phrases(self, query: str = "", fav: bool = False) -> list[dict]:
        like = f"%{query}%"
        return [dict(r) for r in self._all(
            "SELECT * FROM phrases WHERE (line LIKE ? OR line_ru LIKE ? OR song LIKE ?) AND fav>=? "
            "ORDER BY added DESC", like, like, like, int(fav))]

    def has_phrase(self, line: str) -> bool:
        return self._one("SELECT 1 FROM phrases WHERE line=?", line) is not None

    def delete_phrase(self, phrase_id: int) -> None:
        self._run("DELETE FROM phrases WHERE id=?", phrase_id)
