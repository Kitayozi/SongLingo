"""Подгонка текста оригинала под кавер или ремикс по услышанным фразам.

Одной фразе верить нельзя: припев повторяется, а модель ошибается. Поэтому помним фразы последних
секунд и выбираем сдвиг, с которым согласны большинство из них. Далёкий прыжок должен быть заслужен.
"""
from __future__ import annotations

import difflib
import math

from . import text

KEEP = 22.0   # сколько секунд помнить услышанное
NEAR = 1.6    # насколько могут расходиться фразы, говорящие об одном сдвиге
STAY = 0.6    # запас в пользу нынешнего сдвига
FAR = 0.02    # цена каждой секунды прыжка, но не больше чем за 30


class Aligner:
    def __init__(self, lines: list[str], times: list[float], offset: float = 0.0):
        self.offset, self.fitted = offset, False
        self._past: list[tuple[float, float, list[tuple[float, float]]]] = []  # когда, вес, [(сдвиг, сходство)]
        self._song: list[tuple[str, float]] = []  # слова текста и примерное время каждого
        for i, line in enumerate(lines):
            words = text.spoken(line)
            after = next((t for t in times[i + 1:] if t > times[i]), times[i] + 4)
            length = min(after - times[i], 0.45 * len(words) + 0.3)
            self._song += [(w, times[i] + length * k / len(words)) for k, w in enumerate(words)]

    def _places(self, at: float, said: list[str]) -> list[tuple[float, float]]:
        """Где в тексте могла прозвучать фраза: [(сдвиг, сходство)], ближние к нынешнему месту первыми."""
        size, have, found = len(said), set(said), []
        if size < 3:
            return []
        for k in range(len(self._song) - 2):
            part = [w for w, _ in self._song[k:k + size]]
            if sum(w in have for w in part) >= max(2.0, size * 0.4):
                found.append((difflib.SequenceMatcher(None, said, part, autojunk=False).ratio(), self._song[k][1] - at))
        best = max(found, default=(0.0, 0.0))[0]
        if best < (0.72 if size == 3 else 0.55):  # короткое легко спутать
            return []
        out: list[tuple[float, float]] = []
        for value, offset in sorted(found, key=lambda f: (-round(f[0], 1), abs(f[1] - self.offset))):
            if value >= max(0.55, best - 0.12) and all(abs(offset - o) > 2.5 for o, _ in out):
                out.append((offset, value))
        return out[:10]

    def hear(self, phrases: list[tuple[float, str]]) -> bool:
        """phrases: [(секунда песни, услышанное)]. True, если сдвиг найден или изменился."""
        for at, line in phrases:
            said = text.spoken(line)
            if spots := self._places(at, said):
                self._past.append((at, min(1.0, len(said) / 6), spots))
        if not self._past:
            return False
        now = self._past[-1][0]
        self._past = [p for p in self._past if 0 <= now - p[0] < KEEP]
        if not self.fitted and sum(weight for _, weight, _ in self._past) < 0.6:
            return False  # одной короткой фразы для начала мало

        def worth(offset: float) -> float:
            jump = abs(offset - self.offset)
            agree = sum(weight * math.exp((at - now) / 10) * max(v * max(0.0, 1 - abs(o - offset) / (2 * NEAR)) for o, v in spots)
                        for at, weight, spots in self._past)
            return agree + (STAY * max(0.0, 1 - jump / NEAR) if self.fitted else 0.0) - min(jump, 30.0) * FAR
        options = [o for _, _, spots in self._past for o, _ in spots] + [self.offset] * self.fitted
        best = max(options, key=worth)
        near = sorted(o for _, _, spots in self._past[-4:] for o, _ in spots if abs(o - best) < NEAR)
        best = near[len(near) // 2] if near else best
        changed = not self.fitted or abs(best - self.offset) > 0.5
        if changed:
            self.offset = best
        self.fitted = True
        return changed

    def forget(self, offset: float) -> None:
        """Человек сам поставил сдвиг, или музыку перемотали: прежние фразы больше не свидетели."""
        self.offset, self.fitted, self._past = offset, True, []
