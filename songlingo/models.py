"""Большие файлы для работы без сервисов: скачиваются один раз и только с согласия человека."""
from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

import requests

from .store import HOME

FACE = "https://huggingface.co/"


class Idle:
    """Закрывает то, что занимает много памяти, когда им давно не пользовались."""

    def __init__(self, close, seconds: float = 60.0):
        self.close, self.seconds = close, seconds
        self._stamp = 0.0
        self._timer: threading.Timer | None = None

    def touch(self) -> None:
        """Только что пригодилось: отсчёт заново."""
        self._stamp = time.monotonic()
        if self._timer is None:
            self._wait(self.seconds)

    def _wait(self, seconds: float) -> None:
        self._timer = threading.Timer(seconds, self._check)
        self._timer.daemon = True
        self._timer.start()

    def _check(self) -> None:
        left = self._stamp + self.seconds - time.monotonic()
        if left > 0.01:
            self._wait(left)
        else:
            self._timer = None
            self.close()


class Model:
    """Набор файлов в папке models. files: {имя: (адрес, SHA-256)}, самый большой последним."""

    def __init__(self, folder: str, mb: int, files: dict[str, tuple[str, str]]):
        self.folder, self.mb, self.files = HOME / "models" / folder, mb, files
        self.share: float | None = None  # доля скачанного, пока качаем

    def path(self, name: str = "") -> Path:
        return self.folder / (name or list(self.files)[-1])

    def ready(self) -> bool:
        return all(self.path(name).exists() for name in self.files)

    def label(self, title: str) -> str:
        """Надпись для кнопки: сколько весит или сколько уже скачано."""
        if self.share is not None:
            return f"Скачиваю: {round(self.share * 100)}%"
        return title if self.ready() else f"{title} (скачать {self.mb} МБ)"

    def fetch(self, progress) -> None:
        """progress(доля от 0 до 1). Файл появляется на месте только целым и проверенным."""
        self.folder.mkdir(parents=True, exist_ok=True)
        done = 0
        for name, (url, want) in self.files.items():
            if self.path(name).exists():
                continue
            part, digest = self.path(name + ".part"), hashlib.sha256()
            try:
                with requests.get(url, stream=True, timeout=30) as r, open(part, "wb") as out:
                    r.raise_for_status()
                    for block in r.iter_content(262_144):
                        out.write(block)
                        digest.update(block)
                        done += len(block)
                        progress(min(1.0, done / (self.mb * 1_048_576)))
                if digest.hexdigest() != want:
                    raise ValueError(f"{name} скачался с ошибкой")
                part.replace(self.path(name))
            finally:
                part.unlink(missing_ok=True)

    def get(self, core, ready, failed=None) -> None:
        """Скачать в фоне, если ещё нет, и вызвать ready() в главном потоке."""
        if self.ready():
            ready()
            return
        if self.share is not None:
            return
        self.share = 0.0

        def progress(share: float) -> None:
            if share - (self.share or 0) >= 0.01:
                self.share = share
                core.in_main(core.modelChanged.emit)

        def done(_=None) -> None:
            self.share = None
            core.modelChanged.emit()
            ready()

        def broken(_error) -> None:
            self.share = None
            if failed:
                failed()
            core.modelChanged.emit()
            core.notify.emit("Файл не скачался", "Проверь интернет и место на диске, потом нажми ещё раз.")
        core.background(lambda: self.fetch(progress), done, broken)
        core.modelChanged.emit()


# Whisper base.en, MIT: слова песни на слух
SPEECH = Model("", 57, {"ggml-base.en-q5_1.bin": (
    FACE + "ggerganov/whisper.cpp/resolve/main/ggml-base.en-q5_1.bin",
    "4baf70dd0d7c4247ba2b81fafd9c01005ac77c2f9ef064e00dcf195d0e2fdd2f")})


def _opus(pair: str, mb: int, revision: str, source: str, target: str, words: str, model: str) -> Model:
    """Opus-MT, Apache 2.0: перевод с одного языка на другой."""
    address = f"{FACE}ooeoeo/opus-mt-{pair}-ct2-float16/resolve/{revision}/"
    return Model(f"opus-{pair}", mb, {name: (address + name, digest) for name, digest in (
        ("config.json", "8f6496adfc930cbfecbe8281112197705c488fab47d34b4829b06d7f478909af"), ("source.spm", source),
        ("target.spm", target), ("shared_vocabulary.json", words), ("model.bin", model))})


TRANSLATOR = _opus("en-ru", 150, "4b044627da66689ee0e3d28f092c5a56f46af902",
                   "16bebef1389a0b8ab452772c4e35b9e605e5713f8ac7baa71ca701394eaa086d",
                   "745998e51ba5b058e38b7ac7765c25c43ed5c1c39cc92b27163b9b2e323c9d7c",
                   "bf1812383ed402163a2ed1b553e175e7db96a54ed68b6c15566018fdf945ed99",
                   "8a395f62f51d01f9fb78f6bd317267111e114462caf4144c255ca9624a4d135b")
OTHERS = {
    "ko": _opus("ko-en", 151, "e4f095af7ac15d3540bf07aa820559eec376f44d",
                "c9496f7c2be9aecb84c751ae9f35a875915dde8e3892f652a5c76811ab2a0f49",
                "f1531ac8576fe64267dfca0dc33950a6e9a2d3fd9e05346558ad7ea5ee0e65bf",
                "598510ee69f4cbdaeed42f5a583f0a1260b175199a277ef79b2504ffac1565de",
                "51fbb28b5dcb5788178e2d105d8985d8e7ef915068678381077f19871dfa69f2"),
    "ja": _opus("ja-en", 147, "19000cf875f2a01f0f23bbf67eb654ab4cc42a96",
                "d0b5c3b10b5959f056ff2c86e2f2356129242ff1fc72d3a4a34d6a8c0eee4e57",
                "35d89c704e270d441fade716a3931d49c43179400682edcca7f180694982a2f6",
                "c6e7f9988e5fe15c59ed331ce2d7c3dd551e70add8efc09f839f5a48168da4d6",
                "fcc505f9a24b43caf3514e5bc3fc1581bbe0b17cbf99d4eff136b7b5af4997e1"),
    "zh": _opus("zh-en", 151, "93868521d2ac56bfc5db11e8d07ddcb3dd9daf24",
                "e27a3a1b539f4959ec72ea60e453f49156289f95d4e6000b29332efc45616203",
                "6a881f4717cd7265f53fea54fd3dc689c767c05338fac7a4590f3088cb2d7855",
                "acbf13516c56af2bb78ebdb770c2e4648fd8232ddd17af75298119cbfa7ee33d",
                "a188bc45bce24635a1eb0cc42ad0b43afdad806b86af9beb3065bba11f3b212c"),
    "es": _opus("es-ru", 151, "71e1ad680e52e32f406b221bcbf36667941f3816",
                "b309d8a58c506172b66c39fdd552a89792f3fb256f09e0e9a3dbfc0faefa636f",
                "581d0ce357f10ff41e4ab32b5771068257470676ec0d555ba73f36e7e7a1c99c",
                "b0c4d6ebdcf8f7d9287c726672dd1d01a782a40a975b70f7b2a5f64d10e8d538",
                "4f876855accd08ce9922278abc31dabcaef8f2960df233c447c0b359f58a2743"),
    "fr": _opus("fr-ru", 152, "5cc701a2c252b482337cf3f114d6efe9d89cea9f",
                "e852342099cfac79243a4ee0184eeb426814a84bb44b0cdf50516795d696e373",
                "50a16a6e7a21936d7a5cd1764c61364660353e2cebb2ed78e55b97bd74e85771",
                "02593f28564d1aa3751c7efa590cec0182ae2f3661a0992357b8e43b12e2fc42",
                "af2084e575d468712e0cfab6a22497606da7237eb743754eaaec39a2d4dda207"),
    "de": _opus("de-en", 144, "7a81892cee99d630f48ccac3b16c220d7270c35c",
                "bbd1f495eea99c8e21ae086d9146e0fa7b096c3dfdd9ba07ab8b631889df5c9b",
                "678f2a1177d8389f67b66299762dcc4fc567e89b07e212ba91b0c56daecf47ce",
                "fa4c8d666c582ad39892a2ae5d4ded1b0ddde4b49dc784a7fcbd73940f9fa13e",
                "3dbafb4ab375ba3a6e9057e0cec4910341e0b8aac57f5784508b474e7738d24a"),
    "it": _opus("it-en", 167, "5ff8662244df6e9f9c560f0a8277cab12ffd1c82",
                "1bd307e2756991d470e4b40172147f7889b46a323b1a9a2150e66274825b1f21",
                "5d0ea845f1daa59c379e797de366607b75594935f7c6d476c933e527bf25e0a8",
                "493ed8b6729325acf56272e0fd96fc2e5db6a098e85b5240e08b6288c5d1d1d4",
                "02f69ee0aa9534f2ad3f7b10cbc2ad5d6c7b824cb870b3b5d051b959af5e49e4"),
}


class Pack:
    """Всё, что нужно для перевода с языка на компьютере. Часть языков переводится через английский: так точнее."""

    def __init__(self, *models: Model):
        self.models = models

    def missing(self) -> list[Model]:
        return [m for m in self.models if not m.ready()]

    def ready(self) -> bool:
        return not self.missing()

    @property
    def busy(self) -> bool:
        return any(m.share is not None for m in self.models)

    def label(self, title: str) -> str:
        now = next((m for m in self.models if m.share is not None), None)
        if now:
            return now.label(title)
        mb = sum(m.mb for m in self.missing())
        return f"{title} (скачать {mb} МБ)" if mb else title

    def get(self, core, ready, failed=None) -> None:
        left = self.missing()
        if left:
            left[0].get(core, lambda: self.get(core, ready, failed), failed)
        else:
            ready()


PACKS = {"en": Pack(TRANSLATOR), **{code: Pack(m) if m.folder.name.endswith("-ru") else Pack(m, TRANSLATOR)
                                    for code, m in OTHERS.items()}}
