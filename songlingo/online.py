"""Сеть: тексты песен (LRCLIB), перевод и словарь. Всё кэшируется в Store."""
from __future__ import annotations

import ctypes
import difflib
import hashlib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from . import VERSION, langs, local, text
from .models import PACKS
from .store import HOME, Store

LRCLIB = "https://lrclib.net/api"
GOOGLE = "https://translate.googleapis.com/translate_a/single"
MYMEMORY = "https://api.mymemory.translated.net/get"
DICTIONARY = "https://api.dictionaryapi.dev/api/v2/entries/en/"
TTS = "https://translate.google.com/translate_tts"
CHUNK = 1500  # символов за один запрос перевода
MIX_SECONDS = 15 * 60  # ролик длиннее — это сборник, а не песня
YOUTUBE = "https://www.youtube.com/youtubei/v1/"
RELEASES = "https://github.com/Kitayozi/SongLingo/releases/latest"
LATEST = "https://api.github.com/repos/Kitayozi/SongLingo/releases/latest"

http = requests.Session()
http.headers["User-Agent"] = f"SongLingo/{VERSION}"


# ---------- тексты песен ----------

def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.casefold(), b.casefold()).ratio()


def _track_name(result: dict) -> str:
    """Название из базы; туда попадает и «Adele - Hello (Official Video)» целиком."""
    name, artist = text.clean_title(text.clean_video(result["trackName"])), text.plain(result["artistName"])
    parts = text.DASH.split(name, maxsplit=1)
    return parts[1] if len(parts) == 2 and text.plain(parts[0]) == artist else name


def best_match(results: list[dict], artist: str, title: str, duration: float) -> dict | None:
    """Лучший результат поиска: тот же артист и название, близкая длина, лучше с таймкодами."""
    artist, title = text.plain(artist), text.plain(title)

    def names(r: dict) -> tuple[float, float]:
        who, what = text.plain(r["artistName"]), text.plain(_track_name(r))
        same_who = 1.0 if who and artist and (who in artist or artist in who) else _similar(who, artist)
        return same_who, _similar(what, title)

    def score(r: dict) -> float:
        value = sum(names(r)) + (0.5 if r.get("syncedLyrics") else 0)
        if duration:
            value -= min(abs((r.get("duration") or 0) - duration), 30) / 20
        return value

    good = [r for r in results
            if (r.get("syncedLyrics") or r.get("plainLyrics")) and names(r)[0] > 0.7 and names(r)[1] > 0.78]
    return max(good, key=score, default=None)


def _lrclib(path: str, **params):
    """Ответ базы текстов; None, если такого нет. При «слишком часто» ждём, сколько просят, и повторяем раз."""
    for attempt in (1, 2):
        r = http.get(f"{LRCLIB}/{path}", timeout=15, params=params)
        if r.status_code != 429 or attempt == 2:
            break
        wait = r.headers.get("Retry-After", "")
        time.sleep(min(float(wait) if wait.isdigit() else 3.0, 10.0))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def _search(**params) -> list[dict]:
    return _lrclib("search", **params) or []


def _find(artist: str, title: str, duration: float) -> dict | None:
    found = None
    if duration:
        found = _lrclib("get", artist_name=artist, track_name=title, duration=round(duration))
    if not found or not found.get("syncedLyrics"):
        found = best_match(_search(artist_name=artist, track_name=title), artist, title, duration) or found
    return found if found and (found.get("syncedLyrics") or found.get("plainLyrics")) else None


def fetch_lyrics(artist: str, title: str, duration: float, browser: bool = False) -> dict | None:
    """{'times', 'lines', 'english', 'artist', 'title'} или None, если текста нет.

    Для браузера исполнитель и песня угадываются из названия ролика; их имена берём из базы.
    """
    if duration > MIX_SECONDS and browser:
        return None  # сборник: в названии нет ни одной конкретной песни
    if browser:
        # Сначала один общий запрос на все догадки, потом точный поиск по двум самым вероятным.
        guesses = text.video_songs(artist, title)
        results = _search(q=" ".join(dict.fromkeys(guesses[0])))
        found = next(filter(None, (best_match(results, *g, duration) for g in guesses)), None)
        for who, what in guesses[:2]:
            found = found or best_match(_search(artist_name=who, track_name=what), who, what, duration)
    else:
        found = _find(text.first_artist(artist), text.clean_title(title), duration)
    if not found:
        return None
    if browser:
        artist, title = found["artistName"], _track_name(found)
    return _lyrics(found, artist, title)


def _lyrics(found: dict, artist: str, title: str) -> dict | None:
    if found.get("syncedLyrics"):
        pairs = text.parse_lrc(found["syncedLyrics"])
        times, lines = [t for t, _ in pairs], [s for _, s in pairs]
    else:
        times, lines = None, [s.strip() for s in (found.get("plainLyrics") or "").splitlines()]
    if not any(lines):
        return None
    return {"times": times, "lines": lines, "english": text.is_english(lines), "ru": None,
            "artist": artist, "title": title, "duration": found.get("duration") or 0.0}


# ---------- сборники ----------

def is_mix(track) -> bool:
    return bool(track and track.browser and track.duration > MIX_SECONDS)


def _youtube(path: str, **body) -> dict:
    client = {"clientName": "WEB", "clientVersion": "2.20261201.00.00", "hl": "en"}
    r = http.post(YOUTUBE + path, params={"prettyPrint": "false"}, json={"context": {"client": client}, **body}, timeout=15)
    r.raise_for_status()
    return r.json()


def _walk(node, key: str):
    """Все значения с этим ключом, на какой бы глубине ответа они ни лежали."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                yield v
            yield from _walk(v, key)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v, key)


def _said(node) -> str:
    return (node or {}).get("simpleText") or "".join(r.get("text", "") for r in (node or {}).get("runs", []))


def _seconds(clock: str) -> int:
    total = 0
    for part in clock.split(":"):
        total = total * 60 + int(part) if part.strip().isdigit() else 0
    return total


def find_video(channel: str, title: str, duration: float) -> str | None:
    """Windows не говорит адрес ролика, поэтому ищем его по названию, каналу и длине до секунды."""
    best, score = None, 0.0
    for v in _walk(_youtube("search", query=f"{title} {channel}"), "videoRenderer"):
        if abs(_seconds(_said(v.get("lengthText"))) - duration) > 2:
            continue
        same_title = _similar(text.plain(_said(v.get("title"))), text.plain(title))
        same_channel = _similar(text.plain(_said(v.get("ownerText"))), text.plain(channel))
        if (same_title > 0.75 or same_channel > 0.85) and same_title + same_channel > score:
            best, score = v["videoId"], same_title + same_channel
    return best


def _tracks_key(channel: str, title: str, duration: float) -> str:
    return f"mix:{channel}:{title}:{round(duration / 3)}"


def keep_tracks(store: Store, channel: str, title: str, duration: float, tracks: list[dict]) -> None:
    store.remember(_tracks_key(channel, title, duration), tracks)


def video_tracks(store: Store, channel: str, title: str, duration: float) -> list[dict]:
    """Песни длинного ролика с временем начала: из глав или из описания. Пусто, если списка нет."""
    if hit := store.cached(_tracks_key(channel, title, duration)):
        return hit
    video = find_video(channel, title, duration)
    if not video:
        return []
    page = _youtube("next", videoId=video)
    chapters = {_seconds(_said(c.get("timeDescription"))): _said(c.get("title"))
                for c in _walk(page, "macroMarkersListItemRenderer")}
    described = [a["content"] for key in ("attributedDescription", "attributedDescriptionBodyText")
                 for a in _walk(page, key) if isinstance(a, dict) and a.get("content")]
    lists = [sorted((float(t), name) for t, name in chapters.items())] + [text.parse_tracklist(d) for d in described]
    tracks = max((text.tracks_of(m, channel, duration) for m in lists), key=len)
    if tracks:
        keep_tracks(store, channel, title, duration, tracks)
    return tracks


def mix_lyrics(artist: str, title: str, duration: float) -> dict | None:
    """Текст песни из сборника: ищем саму запись по любому из исполнителей, потом текст оригинала."""
    title = text.clean_title(title)
    pairs = [(name, title) for name in text.artists(artist)[:3]] + [(text.first_artist(title), text.clean_title(artist))]
    for who, what in pairs:
        own = [r for r in _search(artist_name=who, track_name=what)
               if (r.get("syncedLyrics") or r.get("plainLyrics")) and text.plain(who) in text.plain(r["artistName"])
               and _similar(text.plain(_track_name(r)), text.plain(what)) > 0.78]
        if own:
            best = min(own, key=lambda r: (not r.get("syncedLyrics"),
                                           abs((r.get("duration") or 0) - duration) if duration else 0))
            return _lyrics(best, artist, title)
    return original_lyrics(title, [])


def original_lyrics(title: str, heard: list[str]) -> dict | None:
    """Текст песни с таким же названием у другого исполнителя: для каверов и ремиксов.

    Одинаково называются разные песни. Если что-то уже услышано, выбираем по словам, иначе берём текст,
    который встречается у большинства. Время у кавера своё, поэтому таймкоды отдаём отдельно, в guide.
    """
    groups: list[list[tuple[dict, set[str]]]] = []
    for r in _search(track_name=title):
        if _similar(text.plain(_track_name(r)), text.plain(title)) < 0.85:
            continue
        words = set(text.words_of(text.STAMP.sub(" ", r.get("syncedLyrics") or r.get("plainLyrics") or "")))
        if len(words) < 15:
            continue
        for group in groups:
            if len(words & group[0][1]) / len(words | group[0][1]) > 0.5:
                group.append((r, words))
                break
        else:
            groups.append([(r, words)])
    if not groups:
        return None
    if heard:
        def score(group) -> float:
            found = _lyrics(group[0][0], "", title)
            lines = found["lines"] if found else []
            times = [0.0] * len(lines)
            return sum(text.find_line(lines, times, h, 0.0) >= 0 for h in heard) / len(heard)
        group = max(groups, key=score)
        if score(group) < 0.4:
            return None
    else:
        group = max(groups, key=len)
        if len(group) < 3 or len(group) < sum(map(len, groups)) * 0.6:
            return None
    names = [text.plain(text.first_artist(r["artistName"])) for r, _ in group]
    best = max(group, key=lambda g: (bool(g[0].get("syncedLyrics")),
                                     names.count(text.plain(text.first_artist(g[0]["artistName"])))))[0]
    lyrics = _lyrics(best, best["artistName"], title)
    if not lyrics or not lyrics["english"]:
        return None
    lyrics["guide"], lyrics["times"] = lyrics["times"], None
    lyrics["note"] = f"Это текст оригинала ({lyrics.pop('artist')}): у этой версии слова могут немного отличаться."
    lyrics.pop("title"), lyrics.pop("duration")
    return lyrics


# ---------- перевод ----------

class TranslatorBusy(requests.RequestException):
    """Google просит подождать. До конца паузы новых запросов к нему не шлём."""


class _Pause:
    until = 0.0
    length = 60.0
    backup_until = 0.0  # у запасного переводчика норма на сутки

    @classmethod
    def left(cls) -> float:
        return max(0.0, cls.until - time.monotonic())

    @classmethod
    def start(cls) -> None:
        if not cls.left():  # несколько отказов подряд от одной песни — это одна пауза
            cls.until = time.monotonic() + cls.length
            cls.length = min(cls.length * 2, 3600.0)


def translator_pause() -> float:
    """Сколько секунд ещё ждать Google; 0 — можно спрашивать."""
    return _Pause.left()


def _google(query: str, *parts: str, source: str = "en", target: str = "ru") -> list:
    if _Pause.left():
        raise TranslatorBusy("переводчик на паузе")
    params = [("client", "gtx"), ("sl", source), ("tl", target)] + [("dt", p) for p in ("t", *parts)]
    r = http.post(GOOGLE, params=params, data={"q": query}, timeout=15)
    if r.status_code == 429:
        _Pause.start()
        raise TranslatorBusy("слишком много запросов")
    r.raise_for_status()
    _Pause.length = 60.0
    return r.json()


def trouble(error: Exception) -> str:
    """Почему нет перевода — словами для человека."""
    if isinstance(error, TranslatorBusy):
        return "Переводчики просят подождать: слишком много запросов. Включи запасной переводчик в настройках, он работает без интернета."
    return "Перевод не загрузился. Проверь интернет."


def _mymemory(query: str, source: str = "en") -> str:
    if time.monotonic() < _Pause.backup_until:
        raise TranslatorBusy("запасной переводчик исчерпан")
    r = http.get(MYMEMORY, params={"q": query, "langpair": f"{'Autodetect' if source == 'auto' else source}|ru"}, timeout=12)
    data = r.json() if r.status_code in (200, 429) else r.raise_for_status() or {}
    if data.get("quotaFinished") or str(data.get("responseStatus")) != "200":
        _Pause.backup_until = time.monotonic() + 3600
        raise TranslatorBusy("запасной переводчик исчерпан на сегодня")
    return data["responseData"]["translatedText"]


def _groups(lines: list[str], song: str) -> dict[str, list[str]]:
    """Разные строки песни по языкам: {язык: строки}. Припевы — один раз, русское переводить незачем."""
    out: dict[str, list[str]] = {}
    for s in dict.fromkeys(filter(None, lines)):
        if (code := langs.line_language(s, song)) != "ru":
            out.setdefault(code, []).append(s)
    return out


def _blocks(items: list, size, limit: int) -> list[list]:
    out, total = [[]], 0
    for item in items:
        if total + size(item) > limit and out[-1]:
            out.append([])
            total = 0
        out[-1].append(item)
        total += size(item) + 1
    return [block for block in out if block]


def offline(code: str) -> bool:
    """Можно ли переводить с этого языка на самом компьютере."""
    return code in PACKS and PACKS[code].ready()


def backup_lines(lines: list[str], song: str = "en") -> list[str]:
    """Черновой перевод, пока Google на паузе: на самом компьютере, а без модели через MyMemory (до 500 байт за запрос)."""
    ru: dict[str, str] = {}
    busy = None
    for code, group in _groups(lines, song).items():
        if offline(code):
            ru.update(zip(group, local.translate(group, None, song)[0]))
            continue
        try:
            for block in _blocks(group, lambda s: len(s.encode()), 480):
                out = [s.strip() for s in _mymemory("\n".join(block), code).split("\n")]
                if len(out) == len(block):  # склеенный кусок лучше пропустить, чем показать не под той строкой
                    ru.update(zip(block, out))
        except TranslatorBusy as error:
            busy = error  # остальные языки песни ещё можно перевести на компьютере
    if busy and not ru:
        raise busy
    return [ru.get(s, "") for s in lines]


def backup_words(lines: list[str], words: dict[str, int], song: str = "en") -> dict[str, str]:
    """То же для слов песни. MyMemory переводит их сами по себе, поэтому спрашиваем только главные."""
    out = local.translate(lines, words, song)[1]
    if out or offline(song):
        return out
    useful = [w for w in words if langs.is_useful(w)][:60]
    return {w: ru.lower() for w, ru in zip(useful, backup_lines(useful, song)) if ru}


def _translate_block(block: list[str], source: str = "en") -> list[str]:
    data = _google("\n".join(block), source=source)
    out = "".join(seg[0] for seg in data[0] or [] if seg and seg[0]).split("\n")
    if len(out) == len(block):
        return [s.strip() for s in out]
    if len(block) == 1:
        return [" ".join(out).strip()]
    middle = len(block) // 2  # переводчик склеил строки — делим пополам
    return _translate_block(block[:middle], source) + _translate_block(block[middle:], source)


def translate_lines(lines: list[str], song: str = "en") -> list[str]:
    ru: dict[str, str] = {}
    for code, group in _groups(lines, song).items():
        for block in _blocks(group, len, CHUNK):
            ru.update(zip(block, _translate_block(block, code)))
    return [ru.get(s, "") for s in lines]


def translate_title(title: str, song: str = "en") -> str:
    """Название песни; ЗАГЛАВНЫЕ приводим к обычным, иначе переводчик их пропускает."""
    code = langs.line_language(title, song)
    if code == "ru":
        return ""
    ru = _translate_block([title.capitalize() if title.isupper() else title], code)[0]
    return "" if text.plain(ru) == text.plain(title) else ru


def translate_words(lines: list[str], words: dict[str, int], song: str = "en") -> dict[str, str]:
    """{слово: перевод именно в этой строке}. Все слова песни за несколько запросов."""
    items: dict[str, list[tuple[str, str]]] = {}
    for w, i in words.items():
        items.setdefault(langs.line_language(lines[i], song), []).append((w, text.mark_word(lines[i], w)))
    blocks = [(code, block) for code, group in items.items() for block in _blocks(group, lambda item: len(item[1]), CHUNK)]

    def run(job: tuple[str, list[tuple[str, str]]]) -> dict[str, str]:
        code, block = job
        return {w: text.marked(s) for (w, _line), s in zip(block, _translate_block([line for _w, line in block], code))}

    out: dict[str, str] = {}
    with ThreadPoolExecutor(3) as pool:
        for part in pool.map(run, blocks):
            out.update(part)
    for code, group in items.items():
        missed = [w for w, _ in group if not out.get(w)]  # метка потерялась: переводим слово само по себе
        if missed:
            out.update(zip(missed, (s.strip(" .!?").lower() for s in _translate_block(missed, code))))
    return out


def translate_heard(new: list[str], lines: list[str], words: dict[str, int]) -> tuple[list[str], dict[str, str]]:
    """Новые строки и их новые слова одним запросом: строки приходят каждые несколько секунд."""
    marked = [text.mark_word(lines[i], w) for w, i in words.items()]
    out = _translate_block(new + marked)
    return out[:len(new)], {w: ru for w, ru in zip(words, map(text.marked, out[len(new):])) if ru}


def _item(data: list, index: int) -> list:
    return (data[index] if len(data) > index else None) or []


def parse_google_word(word: str, data: list) -> dict:
    """Ответ переводчика → карточка слова."""
    variants, base = [], word
    for entry in _item(data, 1):
        variants.append([entry[0], entry[1][:5]])
        if len(entry) > 3 and entry[3]:
            base = entry[3].lower()
    definitions = [
        [group[0], d[0], d[2] if len(d) > 2 and isinstance(d[2], str) else ""]
        for group in _item(data, 12) for d in group[1][:2]
    ]
    examples = [re.sub(r"</?b>", "", e[0]) for e in (_item(data, 13) or [[]])[0][:3]]
    translation = "".join(s[0] for s in _item(data, 0) if s and s[0]).strip().lower()
    return {"word": word, "base": base, "translation": translation, "variants": variants,
            "definitions": definitions[:4], "examples": examples, "phonetic": "", "audio": ""}


def _phonetics(word: str) -> tuple[str, str]:
    try:
        r = http.get(DICTIONARY + word, timeout=5)
        if not r.ok:
            return "", ""
        entries = r.json()
    except (requests.RequestException, ValueError):
        return "", ""
    items = [p for e in entries for p in e.get("phonetics", [])]
    ipa = next((p["text"] for p in items if p.get("text")), "") or entries[0].get("phonetic", "")
    audio = sorted((p["audio"] for p in items if p.get("audio")), key=lambda a: "-us" not in a)
    return ipa, audio[0] if audio else ""


def lookup(store: Store, word: str, lang: str = "en") -> dict:
    """Карточка слова: перевод, варианты, определения, примеры, транскрипция."""
    key = f"word:{word}" if lang == "en" else f"word:{lang}:{word}"
    if hit := store.cached(key):
        return hit
    with ThreadPoolExecutor(2) as pool:
        phonetics = pool.submit(_phonetics, word) if lang == "en" and " " not in word else pool.submit(lambda: (langs.reading(word, lang), ""))
        try:
            card = parse_google_word(word, _google(word, "bd", "md", "ex", source=lang))
        except (requests.RequestException, ValueError):
            card = parse_google_word(word, [[[backup_lines([word], lang)[0]]]])
            card["draft"] = True  # бедная карточка: в кэш не кладём, потом спросим снова
        card["phonetic"], card["audio"] = phonetics.result()
        card["lang"] = lang
    if not card.get("draft"):
        store.remember(key, card)
    return card


def russian_base(store: Store, word: str) -> str:
    """«смелости» → «смелость»: начальную форму подсказывает русско-английский словарь."""
    key = f"base:{word}"
    if (hit := store.cached(key)) is None:
        entries = _item(_google(word, "bd", source="ru", target="en"), 1)
        hit = next((e[3].lower() for e in entries if len(e) > 3 and e[3]), word)
        store.remember(key, hit)
    return hit


def in_line(store: Store, word: str, line: str, lang: str = "en") -> str:
    """Что слово значит в этой строке."""
    key = f"line:{word}:{line}"
    if (hit := store.cached(key)) is None:
        try:
            hit = text.marked(_translate_block([text.mark_word(line, word)], lang)[0])
        except requests.RequestException:
            if not offline(lang):
                raise
            return local.translate([line], {word: 0}, lang)[1].get(word, "")
        store.remember(key, hit)
    return hit


# ---------- произношение ----------

_speech = 0  # номер последней просьбы произнести: прежняя, увидев новый, замолкает


def hush() -> None:
    """Прервать диктора."""
    global _speech
    _speech += 1


def _windows_voice(phrase: str, lang: str, slow: bool, turn: int) -> bool:
    """Голос, который уже есть в Windows. False, если для этого языка его нет."""
    code = {"en": "409", "de": "407", "fr": "40C", "es": "C0A", "it": "410", "ja": "411", "ko": "412", "zh": "804"}.get(lang)
    if not code:
        return False
    import comtypes.client
    comtypes.CoInitialize()
    try:
        voice = comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True)
        found = voice.GetVoices(f"Language={code}")
        if not found.Count:
            return False
        voice.Voice, voice.Rate = found.Item(0), -5 if slow else -1
        voice.Speak(phrase, 1)  # не ждать конца
        while not voice.WaitUntilDone(50):
            if turn != _speech:
                voice.Speak("", 3)  # забыть недосказанное
        return True
    except (OSError, comtypes.COMError, AttributeError) as error:
        print(f"[songlingo] голос Windows: {error}")
        return False
    finally:
        voice = found = None
        comtypes.CoUninitialize()


def speak(phrase: str, audio: str = "", lang: str = "en", slow: bool = False) -> None:
    """Произнести: mp3 из сети (скачивается один раз), а без неё голосом Windows. Вызывать в фоне."""
    hush()
    turn = _speech
    name = re.sub(r"[^a-z0-9]+", "-", phrase.lower())[:60].strip("-")
    if lang != "en" or len(phrase) > 60:  # иначе разные фразы попали бы в один файл
        name = f"{lang}-{hashlib.sha256(phrase.encode()).hexdigest()[:20]}"
    path: Path = HOME / "audio" / f"{name}{'-slow' if slow else ''}.mp3"
    if not path.exists():
        try:
            r = http.get(audio, timeout=8) if audio and not slow else None
            if r is None or not r.ok:
                r = http.get(TTS, timeout=10, params={"ie": "UTF-8", "client": "tw-ob", "tl": "en" if lang == "auto" else lang,
                                                      "q": phrase[:200], "ttsspeed": "0.24" if slow else "1"})
            r.raise_for_status()
        except requests.RequestException:
            if not _windows_voice(phrase, lang, slow, turn):
                raise
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
    if turn != _speech:
        return  # пока скачивали, попросили другое
    mci, name = ctypes.windll.winmm.mciSendStringW, f"songlingo{turn}"
    if mci(f'open "{path}" type mpegvideo alias {name}', None, 0, None) == 0:
        mci(f"play {name}", None, 0, None)
        mode = ctypes.create_unicode_buffer(32)
        while turn == _speech and mci(f"status {name} mode", mode, 32, None) == 0 and mode.value == "playing":
            time.sleep(0.05)
        mci(f"close {name}", None, 0, None)


# ---------- новые версии ----------

def newer_version() -> str:
    """Номер версии на GitHub, если она новее этой, иначе пусто."""
    r = http.get(LATEST, timeout=15)
    r.raise_for_status()
    latest = r.json()["tag_name"].lstrip("v")

    def parts(version: str) -> list[int]:
        return [int(n) for n in re.findall(r"\d+", version)]
    return latest if parts(latest) > parts(VERSION) else ""
