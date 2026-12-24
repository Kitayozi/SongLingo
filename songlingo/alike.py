"""Слова, которые легко перепутать на слух: другие формы (die → dies, died) и похожие по звучанию (die → tie, lie)."""
from __future__ import annotations

import random
from functools import lru_cache
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"  # в собранном exe папка лежит там же

# Звуки CMU Pronouncing Dictionary → по знаку на звук.
CODES = {"AA": "a", "AE": "A", "AH": "x", "AO": "o", "AW": "W", "AY": "I", "B": "b", "CH": "C", "D": "d", "DH": "D", "EH": "e",
         "ER": "R", "EY": "E", "F": "f", "G": "g", "HH": "h", "IH": "i", "IY": "y", "JH": "J", "K": "k", "L": "l", "M": "m",
         "N": "n", "NG": "N", "OW": "O", "OY": "Y", "P": "p", "R": "r", "S": "s", "SH": "S", "T": "t", "TH": "T", "UH": "u",
         "UW": "U", "V": "v", "W": "w", "Y": "j", "Z": "z", "ZH": "Z"}
VOWELS = set("aAxoWIeREiyOYuU")
CLOSE = [set(g) for g in ("td", "pb", "kg", "sz", "fv", "TD", "SZ", "CJ", "mnN", "iy", "eA", "ax", "ao", "uU", "xu", "eE", "sT", "Tf",
                          "Dd", "vw", "rl", "oO", "xA", "ei", "SC", "Rx")]

IRREGULAR = """
be am is are was were been being|have has had having|do does did done doing|go goes went gone going|say says said saying
get gets got gotten getting|make makes made making|know knows knew known knowing|think thinks thought thinking
take takes took taken taking|see sees saw seen seeing|come comes came coming|find finds found finding|give gives gave given giving
tell tells told telling|feel feels felt feeling|leave leaves left leaving|keep keeps kept keeping|begin begins began begun beginning
hear hears heard hearing|run runs ran running|hold holds held holding|write writes wrote written writing|stand stands stood standing
lose loses lost losing|pay pays paid paying|meet meets met meeting|sit sits sat sitting|speak speaks spoke spoken speaking
lie lies lay lain lying lied|lay lays laid laying|lead leads led leading|grow grows grew grown growing|fall falls fell fallen falling
send sends sent sending|build builds built building|break breaks broke broken breaking|spend spends spent spending
drive drives drove driven driving|buy buys bought buying|wear wears wore worn wearing|choose chooses chose chosen choosing
burn burns burned burnt burning|shine shines shone shining|sing sings sang sung singing|ring rings rang rung ringing
swim swims swam swum swimming|drink drinks drank drunk drinking|sink sinks sank sunk sinking|fly flies flew flown flying
throw throws threw thrown throwing|blow blows blew blown blowing|draw draws drew drawn drawing|catch catches caught catching
teach teaches taught teaching|fight fights fought fighting|bring brings brought bringing|seek seeks sought seeking
sleep sleeps slept sleeping|sweep sweeps swept sweeping|weep weeps wept weeping|dream dreams dreamed dreamt dreaming
mean means meant meaning|win wins won winning|shoot shoots shot shooting|bite bites bit bitten biting|hide hides hid hidden hiding
ride rides rode ridden riding|rise rises rose risen rising|wake wakes woke woken waking|shake shakes shook shaken shaking
steal steals stole stolen stealing|freeze freezes froze frozen freezing|forget forgets forgot forgotten forgetting
forgive forgives forgave forgiven forgiving|eat eats ate eaten eating|bend bends bent bending|lend lends lent lending
light lights lit lighting|slide slides slid sliding|stick sticks stuck sticking|swing swings swung swinging|hang hangs hung hanging
dig digs dug digging|feed feeds fed feeding|bleed bleeds bled bleeding|swear swears swore sworn swearing|tear tears tore torn tearing
sell sells sold selling|bind binds bound binding|wind winds wound winding|deal deals dealt dealing|show shows showed shown showing
man men man's|woman women woman's|child children|foot feet|tooth teeth|life lives|wife wives|knife knives|leaf leaves|half halves
wolf wolves|self selves|good better best|bad worse worst|far further farthest|little less least|many more most|i me my mine myself
you your yours yourself|he him his himself|she her hers herself|we us our ours ourselves|they them their theirs themselves
"""
ENDINGS = ("s", "ed", "ing", "er", "ers", "est", "ly", "y", "ness", "less", "ful")


@lru_cache(maxsize=1)
def sounds() -> dict[str, str]:
    """{слово: звуки} от частых слов к редким."""
    rows = (ASSETS / "sounds.txt").read_text("utf-8").splitlines()
    return dict(row.split() for row in rows if not row.startswith("#"))


@lru_cache(maxsize=1)
def _families() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for family in IRREGULAR.replace("\n", "|").split("|"):
        words = family.split()
        for w in words:
            out.setdefault(w, []).extend(o for o in words if o != w and o not in out.get(w, []))
    return out


def _with(stem: str, ending: str) -> set[str]:
    """stop + ing → stopping, make + ing → making, die + ing → dying, cry + s → cries."""
    out = {stem + ending}
    if ending == "s":
        out = {stem + "es"} if stem.endswith(("s", "x", "z", "ch", "sh")) else {stem[:-1] + "ies"} if (
            stem.endswith("y") and stem[-2:-1] not in "aeiou") else {stem + "s"}
    elif ending[0] in "eiy":
        if stem.endswith("ie") and ending[0] == "i":
            out = {stem[:-2] + "y" + ending}
        elif stem.endswith(("ee", "oe", "ye")) and ending[0] == "i":
            pass  # seeing, dyeing
        elif stem.endswith("e"):
            out = {stem[:-1] + ending}
        elif stem.endswith("y") and ending[0] == "e" and stem[-2:-1] not in "aeiou":
            out = {stem[:-1] + "i" + ending}
        elif len(stem) > 2 and stem[-1] not in "aeiouwxy" and stem[-2] in "aeiou" and stem[-3] not in "aeiou":
            out.add(stem + stem[-1] + ending)
    elif stem.endswith("y") and len(stem) > 3 and stem[-2] not in "aeiou":
        out = {stem[:-1] + "i" + ending}
    return out


@lru_cache(maxsize=2000)
def forms(word: str) -> tuple[str, ...]:
    """Другие формы слова, которые действительно существуют."""
    known, own = sounds(), _families().get(word)
    if own:
        return tuple(w for w in own if w in known and known[w] != known.get(word))
    stems = {word}
    for size in range(max(1, len(word) - 4), len(word)):  # dying → die, stopped → stop
        for stem in (word[:size], word[:size] + "e", word[:size] + "y", word[:size] + "ie"):
            if len(stem) > 2 and stem in known and any(word in _with(stem, e) for e in ENDINGS[:6]):
                stems.add(stem)
    out: list[str] = []
    for stem in sorted(stems, key=len):
        out += [stem, *(w for e in ENDINGS for w in sorted(_with(stem, e)))]
    return tuple(w for w in dict.fromkeys(out) if w != word and w in known and known[w] != known.get(word))


@lru_cache(maxsize=4000)
def _swap(a: str, b: str) -> float:
    if a == b:
        return 0.0
    if any(a in group and b in group for group in CLOSE):
        return 0.45
    return 0.8 if (a in VOWELS) == (b in VOWELS) else 1.5


def distance(a: str, b: str) -> float:
    """Насколько по-разному звучат два слова: 0 — одинаково."""
    row = [i * 0.9 for i in range(len(b) + 1)]
    for i, x in enumerate(a, 1):
        left, row[0] = row[0], i * 0.9
        for j, y in enumerate(b, 1):
            left, row[j] = row[j], min(left + _swap(x, y), row[j] + 0.9, row[j - 1] + 0.9)
    return row[-1]


@lru_cache(maxsize=2000)
def near(word: str, count: int = 10) -> tuple[str, ...]:
    """Другие слова, похожие по звучанию, от самых похожих. Одинаково звучащие (die, dye) не годятся: на слух их не различить."""
    known = sounds()
    own = known.get(word)
    if not own:
        return ()
    family, scored = {word, *forms(word)}, []
    for place, (other, sound) in enumerate(known.items()):
        if abs(len(sound) - len(own)) > 1 or other in family or sound == own or len(other) < 2:
            continue
        value = distance(own, sound) + place / 12000  # из похожих лучше то, что встречается чаще
        if value < 0.55 * len(own) + 0.9:
            scored.append((value, other))
    return tuple(w for _, w in sorted(scored)[:count])


def options(word: str, pool: list[str], rng: random.Random, count: int = 6) -> list[str]:
    """Варианты ответа: само слово, его формы, похожие на слух и одно постороннее из песен (pool)."""
    chosen = [word]

    def add(words, limit: int) -> None:
        words = [w for w in words if w not in chosen]
        chosen.extend(rng.sample(words, min(limit, len(words), count - len(chosen))))
    known = sounds()
    others = [w for w in pool if known.get(w, w) != known.get(word)]
    add(forms(word)[:6], 2)
    add(near(word)[:8], count - len(chosen) - 1)
    add(others, count)
    add(near(word), count)
    rng.shuffle(chosen)
    return chosen
