"""Перевод прямо на компьютере: выручает, когда онлайн-переводчики просят подождать или нет сети.

Модель Opus-MT переводит строку и заодно показывает, на какое русское слово она смотрела,
когда переводила каждое слово песни. Так узнаём его значение именно в этой строке.
"""
from __future__ import annotations

import os
import re
import threading

from . import langs, text
from .models import PACKS, TRANSLATOR, Idle, Model

EDGES = " .,!?:;«»\"'()[]—-…"
RUSSIAN = re.compile(r"[а-яё]", re.IGNORECASE)
SURE = 0.45  # слабее связь слов — берём перевод слова самого по себе
SMALL = set("а без бы в весь во все всё вся вы да для до его ее её если же за и из или им их к как ко ли меня мне мы на не него нет ни но о об "
            "он она они от по при с со так то ты тебя тебе у уж что это я".split())


Found = tuple[str, list[str], list[tuple[str, float]]]  # перевод, слова строки и русские пары к ним


class _Engine:
    """Одна модель. Занимает больше 100 МБ памяти, поэтому открыта, только пока нужна."""
    lock = threading.Lock()
    opened: dict[str, "_Engine"] = {}

    def __init__(self, files: Model):
        try:
            import ctranslate2
            import sentencepiece
            self.source = sentencepiece.SentencePieceProcessor(model_file=str(files.path("source.spm")))
            self.target = sentencepiece.SentencePieceProcessor(model_file=str(files.path("target.spm")))
            self.model = ctranslate2.Translator(str(files.folder), device="cpu", compute_type="int8", inter_threads=1,
                                                intra_threads=max(1, min(4, (os.cpu_count() or 2) // 2)))
        except (ImportError, RuntimeError, ValueError) as error:
            raise OSError(f"переводчик на компьютере не открылся: {error}") from error
        self.ready: dict[str, Found] = {}

    @classmethod
    def of(cls, files: Model) -> "_Engine":
        name = files.folder.name
        if name not in cls.opened:
            cls.opened[name] = cls(files)
        return cls.opened[name]

    @classmethod
    def close(cls) -> None:
        with cls.lock:
            cls.opened.clear()


_idle = Idle(_Engine.close)


def _groups(pieces: list[str]) -> list[list[int]]:
    """Модель делит слова на кусочки; собираем номера кусочков каждого слова."""
    out: list[list[int]] = []
    for i, piece in enumerate(pieces):
        if piece == "</s>":
            continue
        if piece.startswith("▁") or not out:
            out.append([])
        out[-1].append(i)
    return out


def _simple(line: str) -> str:
    """Песенное написание модель понимает хуже обычного: ЗАГЛАВНЫЕ, singin', 'bout."""
    line = line.replace("’", "'").strip()
    if line.isupper():
        line = line.capitalize()
    line = re.sub(r"(?<=\w)in'(?!\w)", "ing", line)
    return re.sub(r"(?<!\w)'?(bout|cause)(?!\w)", lambda m: {"bout": "about", "cause": "because"}[m[1].lower()], line,
                  flags=re.IGNORECASE)


def _sentences(line: str) -> list[str]:
    """Две фразы в одной строке модель сливает и первую теряет, поэтому переводим их по отдельности."""
    return [s for s in re.split(r"(?<=[.!?…])\s+(?=[^\W\d_])|(?<=[。！？])", line) if s.strip()] or [line]


def _run(lines: list[str], files: Model = TRANSLATOR) -> list[Found]:
    """Перевод подготовленных строк одной моделью."""
    with _Engine.lock:
        engine = _Engine.of(files)
        parts = {s: _sentences(s) for s in lines}
        wanted = [p for s in parts.values() for p in s]
        new = [p for p in dict.fromkeys(wanted) if p not in engine.ready]
        if len(engine.ready) > 3000:
            engine.ready = {p: engine.ready[p] for p in wanted if p in engine.ready}
        pieces = [engine.source.encode(p, out_type=str) + ["</s>"] for p in new]
        # строго по одной строке: в пачке ctranslate2 путает, на какие слова смотрел перевод, и у первого слова выходит чужое значение
        results = engine.model.translate_batch(pieces, beam_size=4, max_batch_size=1, return_attention=True,
                                               max_decoding_length=120, no_repeat_ngram_size=4) if new else []
        for p, a, r in zip(new, pieces, results):
            b, attention = r.hypotheses[0], r.attention[0]
            ours, theirs = _groups(a), _groups(b)
            names = [engine.target.decode([b[i] for i in g]) for g in theirs]
            pairs = []
            for g in ours:
                score = [max(sum(attention[j][i] for i in g) for j in t) for t in theirs]
                best = max(range(len(score)), key=score.__getitem__, default=-1)
                pairs.append((names[best], score[best]) if best >= 0 else ("", 0.0))
            engine.ready[p] = (engine.target.decode(b), [engine.source.decode([a[i] for i in g]) for g in ours], pairs)
        out = []
        for s in lines:
            found = [engine.ready[p] for p in parts[s]]
            out.append((" ".join(f[0] for f in found), sum((f[1] for f in found), []), sum((f[2] for f in found), [])))
        _idle.touch()
        return out


def _direct(code: str) -> Model:
    """Модель, которая сразу даёт русский, или английская, если язык переводится через английский."""
    files = PACKS[code].models[0]
    return files if len(PACKS[code].models) == 1 else TRANSLATOR


def _to_source(lines: list[str], code: str) -> list[str]:
    """Строки в том виде, в каком их возьмёт последняя модель: для корейского это английский перевод."""
    if len(PACKS[code].models) == 1:
        return [_simple(s) for s in lines] if code == "en" else [s.strip() for s in lines]
    return [s for s, *_ in _run(lines, PACKS[code].models[0])]


def _word_at(line: str, word: str) -> int:
    """Каким по счёту в строке стоит слово; -1, если его там нет."""
    before, mark, _after = text.mark_word(line, word).partition("<a>")
    if not mark or not before and not line.lower().startswith(word[:1]):
        return -1
    return len(before.split()) - (bool(before) and not before[-1].isspace())


def alone(words: list[str], code: str = "en") -> list[str]:
    """Перевод слов самих по себе."""
    found = [ru.strip(EDGES).lower() for ru, *_ in _run(_to_source(words, code), _direct(code))] if words else []
    return [ru if RUSSIAN.search(ru) else "" for ru in found]


def translate(lines: list[str], words: dict[str, int] | None = None, song: str = "en") -> tuple[list[str], dict[str, str]]:
    """Перевод строк и слов: words — {слово: номер строки, где оно звучит}. Строки языков без модели остаются пустыми."""
    codes = [langs.line_language(s, song) if s else "" for s in lines]
    ru, out = [""] * len(lines), {}
    for code in dict.fromkeys(codes):
        if code not in PACKS or not PACKS[code].ready():
            continue
        where = [i for i, c in enumerate(codes) if c == code]
        source = _to_source([lines[i] for i in where], code)
        known = dict(zip(where, zip(source, _run(source, _direct(code)))))
        for i, (_source, found) in known.items():
            ru[i] = found[0]
        here = [w for w, i in (words or {}).items() if i in known]
        for word in here if len(PACKS[code].models) == 1 else ():  # через английский пары слов теряются
            simple, (_ru, heard, pairs) = known[words[word]]
            at = _word_at(simple, word)
            if 0 <= at < len(pairs) and word[:3] in heard[at].lower():
                own, sure = pairs[at][0].strip(EDGES).lower(), pairs[at][1]
                if sure >= SURE and RUSSIAN.search(own) and (own not in SMALL or not langs.is_useful(word)):
                    out[word] = own
        missed = [w for w in here if w not in out]
        out.update((w, own) for w, own in zip(missed, alone(missed, code)) if own)
    return ru, out
