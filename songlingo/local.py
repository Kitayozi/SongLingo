"""Перевод прямо на компьютере: выручает, когда онлайн-переводчики просят подождать или нет сети.

Модель Opus-MT переводит строку и заодно показывает, на какое русское слово она смотрела,
когда переводила каждое английское. Так узнаём значение слова именно в этой строке.
"""
from __future__ import annotations

import os
import re
import threading

from . import text
from .models import TRANSLATOR

EDGES = " .,!?:;«»\"'()[]—-…"
RUSSIAN = re.compile(r"[а-яё]", re.IGNORECASE)
SURE = 0.45  # слабее связь слов — берём перевод слова самого по себе
SMALL = set("а без бы в весь во все всё вся вы да для до его ее её если же за и из или им их к как ко ли меня мне мы на не него нет ни но о об "
            "он она они от по при с со так то ты тебя тебе у уж что это я".split())


class _Engine:
    lock = threading.Lock()
    model = source = target = None
    ready: dict[str, tuple[str, list[str], list[tuple[str, float]]]] = {}  # строка → перевод и слова с их парами

    @classmethod
    def load(cls) -> None:
        try:
            import ctranslate2
            import sentencepiece
            folder = str(TRANSLATOR.folder)
            cls.source = sentencepiece.SentencePieceProcessor(model_file=str(TRANSLATOR.path("source.spm")))
            cls.target = sentencepiece.SentencePieceProcessor(model_file=str(TRANSLATOR.path("target.spm")))
            cls.model = ctranslate2.Translator(folder, device="cpu", compute_type="int8", inter_threads=1,
                                               intra_threads=max(1, min(4, (os.cpu_count() or 2) // 2)))
        except (ImportError, RuntimeError, ValueError) as error:
            raise OSError(f"переводчик на компьютере не открылся: {error}") from error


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


def _run(lines: list[str]) -> list[tuple[str, list[str], list[tuple[str, float]]]]:
    """[(перевод, английские слова, [(русское слово, уверенность)])] для подготовленных строк."""
    with _Engine.lock:
        if _Engine.model is None:
            _Engine.load()
        new = [s for s in dict.fromkeys(lines) if s not in _Engine.ready]
        if len(_Engine.ready) > 3000:
            _Engine.ready = {s: _Engine.ready[s] for s in lines if s in _Engine.ready}
        pieces = [_Engine.source.encode(s, out_type=str) + ["</s>"] for s in new]
        results = _Engine.model.translate_batch(pieces, beam_size=4, max_batch_size=16, return_attention=True,
                                                max_decoding_length=120, no_repeat_ngram_size=4) if new else []
        for s, a, r in zip(new, pieces, results):
            b, attention = r.hypotheses[0], r.attention[0]
            ours, theirs = _groups(a), _groups(b)
            names = [_Engine.target.decode([b[i] for i in g]) for g in theirs]
            pairs = []
            for g in ours:
                score = [max(sum(attention[j][i] for i in g) for j in t) for t in theirs]
                best = max(range(len(score)), key=score.__getitem__, default=-1)
                pairs.append((names[best], score[best]) if best >= 0 else ("", 0.0))
            _Engine.ready[s] = (_Engine.target.decode(b), [_Engine.source.decode([a[i] for i in g]) for g in ours], pairs)
        return [_Engine.ready[s] for s in lines]


def _word_at(line: str, word: str) -> int:
    """Каким по счёту в строке стоит слово; -1, если его там нет."""
    before, mark, _after = text.mark_word(line, word).partition("<a>")
    if not mark or not before and not line.lower().startswith(word[:1]):
        return -1
    return len(before.split()) - (bool(before) and not before[-1].isspace())


def alone(words: list[str]) -> list[str]:
    """Перевод слов самих по себе."""
    found = [ru.strip(EDGES).lower() for ru, *_ in _run(words)] if words else []
    return [ru if RUSSIAN.search(ru) else "" for ru in found]


def translate(lines: list[str], words: dict[str, int] | None = None) -> tuple[list[str], dict[str, str]]:
    """Перевод строк и слов: words — {слово: номер строки, где оно звучит}."""
    simple = [_simple(s) for s in lines]
    known = dict(zip(filter(None, simple), _run([s for s in simple if s])))
    out: dict[str, str] = {}
    for word, i in (words or {}).items():
        if not simple[i]:
            continue
        _ru, english, pairs = known[simple[i]]
        at = _word_at(simple[i], word)
        if 0 <= at < len(pairs) and word[:3] in english[at].lower():
            ru, sure = pairs[at][0].strip(EDGES).lower(), pairs[at][1]
            if sure >= SURE and RUSSIAN.search(ru) and (ru not in SMALL or not text.is_useful(word)):
                out[word] = ru
    missed = [w for w in words or {} if w not in out]
    out.update((w, ru) for w, ru in zip(missed, alone(missed)) if ru)
    return [known[s][0] if s else "" for s in simple], out
