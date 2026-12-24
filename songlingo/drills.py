"""Упражнения из строк песен: какие строки годятся и какие из них получаются задания. Без окон и звука."""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from . import alike, langs, local, online, text

COUNT = 10            # заданий в одной тренировке
PER_SONG = 24         # столько строк песни запоминаем на слух
KINDS = {             # вид: (значок, название, пояснение)
    "hear": ("speaker", "Какое слово?", "Звучит строка. Найди слово среди похожих: die, dies, tie"),
    "build": ("lyrics", "Собери строку", "Послушай и поставь слова по порядку"),
    "write": ("pen", "Впиши на слух", "Одно слово пропущено. Напечатай, что услышал"),
    "meaning": ("target", "О чём строка?", "Послушай и выбери перевод"),
    "pairs": ("cards", "Пары", "Соедини слова из песни с переводом"),
}
# Служебные слова в песнях глотают: угадывать их на слух нечестно.
FAINT = frozenset("""a an the and or but so if as at by for from in into of off on out to up with is are was were am be been it its he she
his her him them they we us our you your my me i do does did have has had not no oh ooh yeah hey la na da uh this that these those
there then than what who when where how why will would could should can may just""".split())


@dataclass
class Moment:
    """Строка песни и место, где она звучит."""
    key: str
    name: str
    index: int
    line: str
    ru: str = ""
    begin: float | None = None  # в секундах песни; None — время неизвестно
    end: float = 0.0
    lang: str = "en"            # язык песни


@dataclass
class Task:
    kind: str
    moment: Moment | None = None
    word: str = ""                                          # что спрятано
    right: str = ""                                         # верный ответ
    options: list[str] = field(default_factory=list)
    pairs: list[tuple[str, str]] = field(default_factory=list)
    word_ru: str = ""
    again: bool = False                                     # задание вернулось после ошибки


def moments(key: str, name: str, lines: list[str], times: list[float] | None, ru: list[str], lang: str) -> list[Moment]:
    """Строки, на которых можно тренироваться: не повторы, не крики и не скороговорка."""
    out, seen = [], set()
    for i, line in enumerate(lines):
        words = langs.line_words(line, lang)
        plain = " ".join(words)
        if plain in seen or not 3 <= len(words) <= 12 or len(set(words)) < 3 or len(line) > 90:
            continue
        begin, end = None, 0.0
        if times:
            begin = times[i]
            follow = next((t for t in times[i + 1:] if t > begin + 0.05), begin + 6)
            end = min(follow, begin + max(3.0, 1.5 + 0.6 * len(words)))
            if end - begin < max(1.1, 0.16 * len(words)):
                continue
        seen.add(plain)
        out.append(Moment(key, name, i, line, ru[i] if i < len(ru) else "", begin, end, lang))
    return out


def of_song(row: dict) -> list[Moment]:
    """То же для песни из архива."""
    data = row["lyrics"]
    lang = data.get("lang") or langs.language(data["lines"])
    if not data["lines"] or lang == "ru":
        return []
    return moments(row["key"], f"{row['artist']} — {row['title']}", data["lines"], None if data.get("guide") else data["times"],
                   data.get("ru") or [], lang)


def best(found: list[Moment], count: int = PER_SONG) -> list[Moment]:
    """Строки, которые стоит записать: со временем и поровну со всей песни."""
    timed = [m for m in found if m.begin is not None]
    return timed if len(timed) <= count else [timed[i * len(timed) // count] for i in range(count)]


# ---------- задания ----------

def _targets(m: Moment) -> list[str]:
    """Слова, которые можно спрятать, от лучших к худшим."""
    words = [w for w in dict.fromkeys(langs.line_words(m.line, m.lang)) if not text.RUDE.search(w) and "'" not in w]
    if langs.line_language(m.line, m.lang) != "en":
        return [w for w in words if langs.is_useful(w)] or words
    words = [w for w in words if w not in FAINT and w in alike.sounds()]
    return [w for w in words if text.is_useful(w)] or words


def _blank(m: Moment, rng: random.Random, liked: set[str]) -> str:
    found = _targets(m)
    mine = [w for w in found if w in liked]
    return rng.choice(mine or found) if found else ""


def make(kind: str, m: Moment, pool: list[Moment], rng: random.Random, liked: set[str] = frozenset()) -> Task | None:
    """Задание по строке. None, если из этой строки такое не выходит. pool — строки, откуда брать чужие варианты."""
    if kind == "build":
        shown = [s for s, *_ in langs.tokens(m.line, m.lang)]
        if not 3 <= len(shown) <= 10:
            return None
        extra = [w for w in dict.fromkeys(w for o in rng.sample(pool, min(4, len(pool))) for w in _targets(o)) if w not in
                 {text.normalize(s) for s in langs.line_words(m.line, m.lang)}]
        tiles = [bare(s) for s in shown]
        tiles = [t for t in tiles if t]
        options = tiles + rng.sample(extra, min(2, len(extra)))
        while options[:len(tiles)] == tiles and len(set(options)) > 1:
            rng.shuffle(options)
        return Task(kind, m, right=" ".join(tiles), options=options)
    if kind == "meaning":
        others = [o.ru for o in pool if o.ru and text.plain(o.ru) != text.plain(m.ru) and o.line != m.line]
        others = list(dict.fromkeys(others))
        if not m.ru or len(others) < 3:
            return None
        others.sort(key=lambda s: abs(len(s) - len(m.ru)) + rng.random() * 12)  # похожая длина, чтобы ответ не выделялся
        options = [m.ru, *others[:3]]
        rng.shuffle(options)
        return Task(kind, m, right=m.ru, options=options)
    word = _blank(m, rng, liked)
    if not word:
        return None
    if kind == "write":
        return Task(kind, m, word, word)
    others = [w for o in rng.sample(pool, min(20, len(pool))) for w in _targets(o) if w != word]
    if langs.line_language(m.line, m.lang) == "en":
        others = [w for w in others if w in alike.sounds()]
        options = alike.options(word, list(dict.fromkeys(others)), rng)
    else:
        others = list(dict.fromkeys(w for w in others if w.isascii() == word.isascii()))
        options = [word, *rng.sample(others, min(5, len(others)))]
        rng.shuffle(options)
    options = [w for w in options if w == word or w not in langs.line_words(m.line, m.lang)]
    return Task("hear", m, word, word, options) if len(options) >= 3 else None


def bare(token: str) -> str:
    """Слово с плитки: без знаков и заглавных букв, чтобы начало строки не выдавало себя."""
    token = token.strip(" .,!?:;()\"“”…—–-、。！？「」")
    return token if token == "I" or token.startswith(("I'", "I’")) else token.lower()


def same_words(built: list[str], right: str) -> bool:
    return " ".join(built).replace("’", "'").casefold() == right.replace("’", "'").casefold()


def close(typed: str, word: str) -> str:
    """right — верно, almost — верное слово с опечаткой или тем же звучанием, wrong — другое слово."""
    typed = text.normalize(" ".join(typed.split()))
    if typed == word:
        return "right"
    known = alike.sounds()
    if typed in known:  # это другое настоящее слово; простительно, только если звучит так же
        return "almost" if known[typed] == known.get(word) else "wrong"
    return "almost" if len(word) > 4 and _typo(typed, word) else "wrong"


def _typo(a: str, b: str) -> bool:
    """Одна лишняя, пропущенная, чужая или переставленная буква."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return a[i + 1:] == b[i + 1:] or a[i:] == b[i + 1:] or a[i + 1:] == b[i:] or (
        a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])


# ---------- подготовка: вызывать в фоне ----------

def fill_ru(found: list[Moment]) -> None:
    """Перевод строк, которых в базе ещё нет. Сначала на компьютере: это быстро и не тратит норму Google."""
    for lang in {m.lang for m in found if not m.ru}:
        empty = [m for m in found if m.lang == lang and not m.ru]
        lines = [m.line for m in empty]
        try:
            ru = online.backup_lines(lines, lang) if online.offline(lang) else online.translate_lines(lines, lang)
        except (online.requests.RequestException, ValueError, KeyError, IndexError, TypeError) as error:
            print(f"[songlingo] перевод для тренировки: {error}")
            try:
                ru = online.backup_lines(lines, lang)
            except (online.requests.RequestException, ValueError, KeyError, OSError):
                continue
        for m, s in zip(empty, ru):
            m.ru = s


def word_meanings(items: list[tuple[str, Moment]], ready: dict[str, str]) -> dict[str, str]:
    """{слово: перевод} по смыслу строки. ready — то, что уже переведено."""
    out = {w: ready[w] for w, _ in items if ready.get(w)}
    for lang in {m.lang for w, m in items if w not in out}:
        left = [(w, m) for w, m in items if w not in out and m.lang == lang]
        lines, where = [m.line for _, m in left], {w: i for i, (w, _) in enumerate(left)}
        try:
            out.update(local.translate(lines, where, lang)[1] if online.offline(lang) else online.translate_words(lines, where, lang))
        except (online.requests.RequestException, ValueError, KeyError, IndexError, TypeError, OSError) as error:
            print(f"[songlingo] слова для тренировки: {error}")
    return {w: ru for w, ru in out.items() if ru and ru.casefold() != w}


def pairs(found: list[Moment], ready: dict[str, str], rng: random.Random, count: int = 5) -> Task | None:
    """Слова из разных строк и их переводы. Одинаковых переводов в одном задании не бывает."""
    chosen: list[tuple[str, Moment]] = []
    for m in rng.sample(found, len(found)):
        free = [w for w in _targets(m) if w not in {c for c, _ in chosen} and langs.is_useful(w)]
        if free:
            chosen.append((rng.choice(free), m))
        if len(chosen) >= count * 3:
            break
    known, used, out = word_meanings(chosen, ready), set(), []
    for w, _ in chosen:
        ru = known.get(w, "")
        if ru and ru not in used and len(out) < count:
            used.add(ru)
            out.append((w, ru))
    return Task("pairs", pairs=out) if len(out) >= 3 else None


def round_of(kind: str, found: list[Moment], loud, ready: dict[str, str], liked: set[str], rng: random.Random | None = None,
             count: int = COUNT) -> list[Task]:
    """Задания одной тренировки. kind — вид или «mix». loud(moment) — есть ли живой звук: такие строки идут первыми."""
    rng = rng or random.Random()
    found = rng.sample(found, len(found))
    found.sort(key=lambda m: not loud(m))
    if not found:
        return []
    if kind == "pairs":
        tasks = []
        for _ in range(3):
            fresh = {k: v for k, v in ready.items()}
            task = pairs(found, fresh, rng)
            if task and {w for w, _ in task.pairs} not in [{w for w, _ in t.pairs} for t in tasks]:
                tasks.append(task)
        return tasks
    use = found[:count * 3]
    if kind in ("meaning", "mix"):
        fill_ru(use)
    order = ("hear", "build", "hear", "write", "meaning")
    tasks: list[Task] = []
    for m in use:
        if len(tasks) == count:
            break
        wanted = order[len(tasks) % len(order)] if kind == "mix" else kind
        task = make(wanted, m, use, rng, liked) or (make("hear", m, use, rng, liked) if kind == "mix" else None)
        if task:
            tasks.append(task)
    meanings = word_meanings([(t.word, t.moment) for t in tasks if t.word], ready)
    for t in tasks:
        t.word_ru = meanings.get(t.word, "")
    if kind == "mix" and len(tasks) >= 4 and (extra := pairs(found, ready, rng)):
        del tasks[count - 1:]
        tasks.insert(len(tasks) // 2, extra)
    return tasks
