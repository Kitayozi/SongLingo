"""Языки песен: какой это язык, где в строке слова и как она читается. Без сети и Qt.

Главный язык программы — английский. Остальные переводятся тоже, а для корейского и китайского
под строкой видно чтение латиницей.
"""
from __future__ import annotations

import ctypes
import re
from functools import lru_cache

from . import text

NAMES = {"en": "Английский", "ko": "Корейский", "ja": "Японский", "zh": "Китайский", "es": "Испанский", "fr": "Французский",
         "de": "Немецкий", "it": "Итальянский"}  # для них есть переводчик на компьютере
UNSPACED = ("ja", "zh", "th")  # слова пишутся слитно
PARTICLES = frozenset("は が に を と の で も へ や か ね よ な から まで だけ".split())  # японские частицы: слово на них кончается

HANGUL = re.compile(r"[\uac00-\ud7a3\u3131-\u318e]")
KANA = re.compile(r"[\u3041-\u30ff]")
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3005]")
ASIAN = re.compile("|".join(r.pattern for r in (HANGUL, KANA, HAN)))
CYRILLIC = re.compile(r"[\u0400-\u052f]")
LATIN = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]")

# Частые короткие слова: по ним видно язык, даже если песня вся без особых букв.
HINTS = {
    "es": "que de no la el y en me mi tu te lo es un una por con para se yo si pero como más quiero cuando está todo amor".split(),
    "fr": "je tu le la les de des et un une que qui dans pas ne mon ma moi toi est c'est j'ai pour sur avec on nous mais suis d'un".split(),
    "de": "ich du und die der das nicht ist mein mir mich dich dir ein eine wir sie es auf mit für wenn was so nur war hab".split(),
    "it": "che di non la il e un una mi ti per con sono è ma come più io tu se nel della questo quando perché amore ho sei".split(),
    "pt": "que de não eu você o a e um uma me te meu minha é com pra por mais se quando no na tudo amor vou foi".split(),
    "tr": "bir ve bu ben sen beni seni için gibi ne var yok çok da de ki bana sana daha kadar her ama değil".split(),
}


def _count(line: str) -> dict[str, int]:
    return {name: len(rule.findall(line)) for name, rule in
            (("ko", HANGUL), ("ja", KANA), ("zh", HAN), ("ru", CYRILLIC), ("en", LATIN))}


def _cyrillic(line: str) -> str:
    line = line.casefold()
    if re.search(r"[әғқңөұүһ]", line):
        return "kk"
    return "uk" if re.search(r"[іїєґ]", line) and not re.search(r"[ыэё]", line) else "ru"


def language(lines: list[str]) -> str:
    """Код языка песни. ru — перевод не нужен, auto — язык определит сам переводчик."""
    whole = " ".join(lines)
    count, letters = _count(whole), max(1, sum(c.isalpha() for c in whole))
    if count["ko"] / letters > 0.12:
        return "ko"
    if count["ja"] / letters > 0.05:
        return "ja"
    if count["zh"] / letters > 0.12:
        return "zh"
    if count["ru"] / letters > 0.4:
        return _cyrillic(whole)
    words = text.words_of(whole)
    share = {code: sum(w in hints for w in words) / max(1, len(words)) for code, hints in HINTS.items()}
    best = max(share, key=share.get)
    english = sum(w in text.ENGLISH_HINTS for w in words) / max(1, len(words))
    if share[best] > 0.12 and share[best] > english:
        return best
    return "en" if text.is_english(lines) else "auto"


def line_language(line: str, song: str) -> str:
    """Язык одной строки: в корейских песнях есть английские строки и наоборот."""
    count = _count(line)
    for code in ("ko", "ja"):
        if count[code]:
            return code
    if count["zh"]:
        return "ja" if song == "ja" else "zh"
    if count["ru"] > count["en"]:
        return song if song in ("kk", "uk") else _cyrillic(line)
    return "en" if song in ("ko", "ja", "zh", "ru", "kk", "uk") and count["en"] else song


# ---------- слова в строке ----------

class _Icu:
    """Разбор слитного письма и чтение: эта библиотека входит в Windows."""
    lib = None
    tried = False
    readers: dict[str, int | None] = {}

    @classmethod
    def load(cls):
        if not cls.tried:
            cls.tried = True
            for name in ("icu", "icuin"):  # в Windows 10 до 1903 она была разделена на две
                try:
                    cls.lib = ctypes.WinDLL(f"{name}.dll")
                    break
                except OSError:
                    continue
            if cls.lib:
                pointer, number, wide = ctypes.c_void_p, ctypes.c_int32, ctypes.c_wchar_p
                for call, result, args in (
                        ("ubrk_open", pointer, [ctypes.c_int, ctypes.c_char_p, wide, number, pointer]),
                        ("ubrk_next", number, [pointer]), ("ubrk_getRuleStatus", number, [pointer]), ("ubrk_close", None, [pointer]),
                        ("utrans_openU", pointer, [wide, number, ctypes.c_int, wide, number, pointer, pointer]),
                        ("utrans_transUChars", None, [pointer, wide, pointer, number, number, pointer, pointer])):
                    try:
                        function = getattr(cls.lib, call)
                    except AttributeError:
                        cls.lib = None
                        break
                    function.restype, function.argtypes = result, args
        return cls.lib

    @classmethod
    def pieces(cls, line: str, code: str) -> list[tuple[str, bool]]:
        """[(кусок строки, слово ли это)]"""
        lib = cls.load()
        if not lib or max(line, default="") > "\uffff":  # знаки вне основной таблицы сбивают счёт
            return [(c, c.isalpha()) for c in line]
        error, buffer = ctypes.c_int(0), ctypes.create_unicode_buffer(line)
        cursor = lib.ubrk_open(1, code.encode(), buffer, len(line), ctypes.byref(error))
        if not cursor or error.value > 0:
            return [(c, c.isalpha()) for c in line]
        out, start = [], 0
        while (end := lib.ubrk_next(cursor)) != -1:
            out.append((line[start:end], lib.ubrk_getRuleStatus(cursor) >= 100))
            start = end
        lib.ubrk_close(cursor)
        return out

    @classmethod
    def read(cls, line: str, rule: str) -> str:
        lib = cls.load()
        if not lib:
            return ""
        error = ctypes.c_int(0)
        if rule not in cls.readers:
            cls.readers[rule] = lib.utrans_openU(rule, -1, 0, None, -1, None, ctypes.byref(error))
        if not cls.readers[rule]:
            return ""
        room = len(line) * 8 + 16
        buffer = ctypes.create_unicode_buffer(line, room)
        length = limit = len(line.encode("utf-16-le")) // 2
        length, limit = ctypes.c_int32(length), ctypes.c_int32(limit)
        error = ctypes.c_int(0)
        lib.utrans_transUChars(cls.readers[rule], buffer, ctypes.byref(length), room, 0, ctypes.byref(limit), ctypes.byref(error))
        return buffer.value if error.value <= 0 else ""


@lru_cache(maxsize=4000)
def tokens(line: str, song: str = "en") -> tuple[tuple[str, str, bool], ...]:
    """Строка по кускам: (как показать, какое слово искать, нужен ли пробел после). В русских строках искать нечего."""
    code = line_language(line, song)
    if code not in UNSPACED:
        out = []
        for shown in line.split():
            match = text.WORD.search(shown) if code != "ru" else None
            out.append((shown, text.normalize(match.group()) if match else "", True))
        return tuple(out)
    out = []
    for piece, is_word in _Icu.pieces(line, code):
        if piece.isspace():
            if out:
                out[-1] = (*out[-1][:2], True)
        elif (code == "ja" and is_word and out and not out[-1][2] and out[-1][0] == out[-1][1] and HAN.match(out[-1][1])
              and re.fullmatch(r"[\u3041-\u309f]+", piece) and piece not in PARTICLES):
            out[-1] = (out[-1][0] + piece, out[-1][1] + piece, False)  # окончание: 歩き + たい
        elif is_word or not out or out[-1][2]:
            out.append((piece, piece.lower() if is_word else "", False))
        else:
            out[-1] = (out[-1][0] + piece, out[-1][1], False)  # знак препинания держится за слово
    return tuple(out)


def song_words(lines: list[str], song: str) -> dict[str, int]:
    """Все разные слова песни по порядку: {слово: номер строки, где оно впервые звучит}."""
    where: dict[str, int] = {}
    for i, line in enumerate(lines):
        for word in line_words(line, song):
            where.setdefault(word, i)
    return where


def line_words(line: str, song: str) -> list[str]:
    code = line_language(line, song)
    if code == "ru":
        return []
    return [w for _, w, _ in tokens(line, song) if w] if code in UNSPACED else text.words_of(line)


def is_useful(word: str) -> bool:
    """Стоит ли учить. Для английского — свой список простых слов, для остальных судим по длине и письму."""
    if word.isascii():
        return text.is_useful(word)
    if HAN.search(word):
        return word not in "的了在是我你他她它们们不也就都和很有没这那把被让要会能到说着过吗吧呢啊一"
    return len(word) > (1 if HANGUL.search(word) else 2)


def hide(line: str, word: str) -> str:
    """Строка с пропуском на месте слова, сколько бы раз оно ни встретилось."""
    found = [m for m in text.WORD.finditer(line) if text.normalize(m.group()) == word]
    for m in reversed(found):
        line = line[:m.start()] + "_____" + line[m.end():]
    return line if found else line.replace(word, "_____")


# ---------- чтение латиницей ----------

FIRST = "g kk n d tt r m b pp s ss _ j jj ch k t p h".split()
VOWEL = "a ae ya yae eo e yeo ye o wa wae oe yo u wo we wi yu eu ui i".split()
LAST = ["", *"k k k n n n t l k m l l l p l m p p t t ng t t k t p t".split()]
# Чем становится последняя согласная, если дальше гласная: (остаётся, переходит в следующий слог)
MOVES = {1: ("", "g"), 2: ("", "kk"), 3: ("k", "s"), 4: ("", "n"), 5: ("n", "j"), 6: ("", "n"), 7: ("", "d"), 8: ("", "r"), 9: ("l", "g"),
         10: ("l", "m"), 11: ("l", "b"), 12: ("l", "s"), 13: ("l", "t"), 14: ("l", "p"), 15: ("", "r"), 16: ("", "m"), 17: ("", "b"),
         18: ("p", "s"), 19: ("", "s"), 20: ("", "ss"), 21: ("ng", ""), 22: ("", "j"), 23: ("", "ch"), 24: ("", "k"), 25: ("", "t"),
         26: ("", "p"), 27: ("", "")}
SOFTER = {"k": "ng", "t": "n", "p": "m"}  # перед н и м
HARDER = {"g": "k", "d": "t", "j": "ch"}  # рядом с х


def korean(line: str) -> str:
    """Чтение по официальным правилам, со слиянием слогов: 사랑해 → saranghae, 같이 → gachi."""
    out, carry = [], None
    for i, char in enumerate(line):
        code = ord(char) - 0xAC00
        if not 0 <= code < 11172:
            out.append(char)
            carry = None
            continue
        first, vowel, last = FIRST[code // 588], VOWEL[code % 588 // 28], code % 28
        if first == "_":
            first = ""
        if carry is not None:
            first, carry = carry, None
        follow = ord(line[i + 1]) - 0xAC00 if i + 1 < len(line) else -1
        end = LAST[last]
        if last and 0 <= follow < 11172:
            coming, sound = FIRST[follow // 588], VOWEL[follow % 588 // 28]
            if coming == "_":
                end, carry = MOVES[last]
                if sound == "i" and carry in ("d", "t"):
                    carry = "j" if carry == "d" else "ch"
            elif last in (6, 15, 27) and coming in HARDER:  # ㅎ делает следующую согласную резче
                end, carry = {6: "n", 15: "l", 27: ""}[last], HARDER[coming]
            elif coming in ("n", "m"):
                end = SOFTER.get(end, end)
                if end == "l" and coming == "n":
                    carry = "l"
            elif coming == "r":
                if end in ("l", "n"):
                    end, carry = "l", "l"
                elif end:
                    end, carry = SOFTER.get(end, end), "n"
        out.append(first + vowel + end)
    return "".join(out)


def reading(line: str, song: str) -> str:
    """Как читается строка; пусто, если она и так латиницей или чтение неизвестно."""
    code = line_language(line, song)
    if code == "ko":
        return korean(line)
    if code == "zh":
        said = _Icu.read(line, "Han-Latin")
        return "" if HAN.search(said) else said
    if code == "ja" and not HAN.search(line):  # иероглифы Windows по-японски читать не умеет
        said = _Icu.read(line, "Hiragana-Latin; Katakana-Latin")
        return "" if KANA.search(said) else said
    return ""
