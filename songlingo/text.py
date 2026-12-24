"""Разбор текста: LRC, слова в строке, отбор слов для изучения. Без сети и Qt."""
from __future__ import annotations

import re

WORD = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*['’]?")
STAMP = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
NOISE = re.compile(
    r"\s*[\(\[][^\)\]]*(?:feat|ft\.|with|remaster|version|live|remix|edit|from|официал)[^\)\]]*[\)\]]"
    r"|\s+-\s+(?:.*remaster.*|.*version.*|single|live.*|.*edit)$"
    r"|\s+(?:feat\.|ft\.)\s.*$",
    re.IGNORECASE,
)

# Приписки в названиях роликов: (Official Video), [Lyrics], (4K Upgrade)…
VIDEO_WORDS = (r"official|video|audio|lyrics?|visuali[sz]er|\bhd\b|\bhq\b|\b4k\b|\bmv\b|\bm/v\b|explicit|clean|"
               r"color coded|\bsubs?\b|subtit|karaoke|sped up|slowed|reverb|nightcore|tiktok|"
               r"текст|перевод|клип|официал|субтитр|премьера")
VIDEO_NOISE = re.compile(rf"\s*[\(\[【][^\)\]】]*(?:{VIDEO_WORDS})[^\)\]】]*[\)\]】]", re.IGNORECASE)
VIDEO_TAIL = re.compile(
    r"\s*[-–—:]?\s*\b(?:official\s+(?:music\s+|lyrics?\s+)?(?:video|audio)|music video|lyrics?(?: video)?|"
    r"visuali[sz]er|m/v|4k|hd|hq)\s*$", re.IGNORECASE)
DASH = re.compile(r"\s+[-–—~]\s+|\s*[–—]\s*|:\s+")

# Слова, которые почти наверняка уже знакомы, — не предлагаем их учить.
BASIC = frozenset("""
a about after again all always am an and another any are aren't around as ask at away baby back bad be because
been before being best better big black blue boy but buy by bye call came can can't car cause come could couldn't
day days did didn't do does doesn't doing don't done door down each eat eight end even ever every everybody
everyone everything eye eyes far feel find first five for found four friend from fun gave get gets getting girl give
go goes going gone gonna good got gotta great had hand hands happy hard has have he he's hear heart hello help her
here hers hey hi high him his hit home hot house how i i'd i'll i'm i've if in into is isn't it it's its just keep
kind know la last leave left let let's life light like line little live long look looking lot love low made make
makes making man many may maybe me mean men mind mine money more morning most mother move much music must my name
need never new next nice night nine no nobody not nothing now of off oh ok okay old on once one only open or other
our out over own part party people place play please put read ready real really red rest right room run said same
saw say says see seen she she's should show sing sit six sky sleep slow so some somebody someone something song
soon sorry start stay still stop street sun sure take talk tell ten than that that's the their them then there
there's these they they're thing things think this those three through till time to today together tomorrow
tonight too took top try turn two uh um under until up us very wait walk wanna want was wasn't watch water way we
we'll we're we've well went were what what's when where which white who why will win with without woman won't
word words work world would wouldn't yeah yes yesterday yet you you'd you'll you're you've young your yours
outta lotta ooh whoa ah na da hey mm mmm woah ay yo ya em ain't cuz coz 'cause bout
""".split())

RUDE = re.compile(r"fuck|shit|bitch|nigg|cunt|whore|pussy|asshole")  # не предлагаем, но перевести по нажатию можно

ENGLISH_HINTS = frozenset(
    "the and you i to a it's in my me of that is your on for i'm we be with this all so but don't".split())


def parse_lrc(lrc: str) -> list[tuple[float, str]]:
    """[(секунда, строка)], повторяющиеся метки разворачиваются, порядок по времени."""
    out: list[tuple[float, str]] = []
    for raw in lrc.splitlines():
        stamps = STAMP.findall(raw)
        if stamps:
            text = STAMP.sub("", raw).strip()
            out += [(int(m) * 60 + float(s), text) for m, s in stamps]
    return sorted(out, key=lambda item: item[0])


def line_at(times: list[float], position: float) -> int:
    """Номер строки, которая звучит в этот момент; -1 до начала текста."""
    lo, hi = 0, len(times)
    while lo < hi:
        mid = (lo + hi) // 2
        if times[mid] <= position:
            lo = mid + 1
        else:
            hi = mid
    return lo - 1


def clean_title(title: str) -> str:
    return NOISE.sub("", title).strip() or title


def clean_channel(name: str) -> str:
    """Имя канала → исполнитель: «Adele - Topic», «AdeleVEVO», «Queen Official»."""
    name = re.sub(r"\s+-\s+topic$|\s*vevo$|\s+(?:official(?: channel)?|music|tv)$", "", name.strip(), flags=re.IGNORECASE)
    return re.sub(r"(?<=[a-z])(?=[A-Z][a-z])", " ", name) if " " not in name else name


def clean_video(title: str) -> str:
    title = VIDEO_NOISE.sub("", title.replace("\u200b", ""))
    title = re.split(r"\s+[|•]\s+|\s+//\s+", title)[0]
    previous = None
    while previous != title:
        previous, title = title, VIDEO_TAIL.sub("", title).strip()
    return title.strip(" \"'“”«»-–—")


def video_songs(channel: str, title: str) -> list[tuple[str, str]]:
    """Название ролика → варианты (исполнитель, песня), самые вероятные первыми."""
    channel, title = clean_channel(channel), clean_video(title)
    out: list[tuple[str, str]] = []
    parts = [p.strip(" \"'“”«»") for p in DASH.split(title, maxsplit=1)]
    if len(parts) == 2 and all(parts):
        left, right = parts
        pairs = [(left, right), (right, left)]
        if right.casefold().startswith(channel.casefold()):
            pairs.reverse()  # «Numb – Linkin Park» на канале Linkin Park
        out += pairs
    quoted = re.search(r"^(.+?)\s+[\"“«']([^\"”»']{2,})[\"”»']?$", title)
    if quoted:
        out.append((quoted[1], quoted[2]))
    out.append((channel, title))
    return [(first_artist(a), clean_title(t)) for a, t in dict.fromkeys(out)]


def plain(value: str) -> str:
    """Для сравнения названий: без регистра, знаков и артикля."""
    value = re.sub(r"[^\w\s]", "", value.casefold().replace("&", "and").replace("’", "'"))
    return re.sub(r"^the\s+|\s+", lambda m: " " if m.group().isspace() else "", value).strip()


def first_artist(artist: str) -> str:
    return re.split(r"\s*(?:,|;|\bfeat\.|\bft\.|\s&\s|\sx\s)\s*", artist, maxsplit=1)[0].strip() or artist


def normalize(word: str) -> str:
    """Слово в том виде, в каком его ищем: singin' → singing, ’ → '."""
    word = word.replace("’", "'").lower()
    if len(word) > 4 and word.endswith("in'"):
        return word[:-1] + "g"
    word = word.rstrip("'")
    return word[:-2] if word.endswith("'s") and word not in BASIC else word


def words_of(line: str) -> list[str]:
    return [normalize(m.group()) for m in WORD.finditer(line)]


def is_english(lines: list[str]) -> bool:
    text = " ".join(lines)
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    latin = sum(c.isascii() for c in letters) / len(letters)
    words = words_of(text)
    hints = sum(w in ENGLISH_HINTS for w in words) / max(1, len(words))
    return latin > 0.6 and hints > 0.06


def song_words(lines: list[str]) -> dict[str, int]:
    """Все разные слова песни по порядку: {слово: номер строки, где оно впервые звучит}."""
    where: dict[str, int] = {}
    for i, line in enumerate(lines):
        for w in words_of(line):
            where.setdefault(w, i)
    return where


def is_useful(word: str) -> bool:
    """Стоит ли учить: не самое простое, не междометие и не ругательство."""
    return len(word) > 2 and word not in BASIC and not RUDE.search(word) and not re.fullmatch(r"(.)\1+|(\w\w)\2+", word)


def mark_word(line: str, word: str) -> str:
    """Обвести слово меткой, чтобы переводчик показал, чем оно стало в переводе строки."""
    for m in WORD.finditer(line):
        if normalize(m.group()) == word:
            return f"{line[:m.start()]}<a>{m.group()}</a>{line[m.end():]}"
    return f"<a>{word}</a>"


def marked(translation: str) -> str:
    found = re.search(r"<a>\s*(.*?)\s*</a>", translation, re.IGNORECASE)
    return re.sub(r"<[^>]*>", "", found[1]).strip(" .,!?:;«»\"—-…").lower() if found else ""


def dictionary_form(in_line: str, variants: list) -> str:
    """«смелости» из строки → «смелость» из словаря, если такой вариант там есть."""
    best, size = "", 0
    for _pos, words in variants:
        for w in words:
            common = next((i for i, (a, b) in enumerate(zip(in_line, w.lower())) if a != b), min(len(in_line), len(w)))
            if common > size and common >= max(3, 0.6 * min(len(in_line), len(w))) and " " not in in_line:
                best, size = w, common
    return best or in_line
