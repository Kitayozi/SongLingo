"""Большие файлы для работы без сервисов: скачиваются один раз и только с согласия человека."""
from __future__ import annotations

import hashlib
from pathlib import Path

import requests

from .store import HOME

FACE = "https://huggingface.co/"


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


_OPUS = FACE + "ooeoeo/opus-mt-en-ru-ct2-float16/resolve/4b044627da66689ee0e3d28f092c5a56f46af902/"

# Whisper base.en, MIT: слова песни на слух
SPEECH = Model("", 57, {"ggml-base.en-q5_1.bin": (
    FACE + "ggerganov/whisper.cpp/resolve/main/ggml-base.en-q5_1.bin",
    "4baf70dd0d7c4247ba2b81fafd9c01005ac77c2f9ef064e00dcf195d0e2fdd2f")})

# Opus-MT, Apache 2.0: перевод с английского на русский
TRANSLATOR = Model("opus-en-ru", 150, {name: (_OPUS + name, digest) for name, digest in (
    ("config.json", "8f6496adfc930cbfecbe8281112197705c488fab47d34b4829b06d7f478909af"),
    ("source.spm", "16bebef1389a0b8ab452772c4e35b9e605e5713f8ac7baa71ca701394eaa086d"),
    ("target.spm", "745998e51ba5b058e38b7ac7765c25c43ed5c1c39cc92b27163b9b2e323c9d7c"),
    ("shared_vocabulary.json", "bf1812383ed402163a2ed1b553e175e7db96a54ed68b6c15566018fdf945ed99"),
    ("model.bin", "8a395f62f51d01f9fb78f6bd317267111e114462caf4144c255ca9624a4d135b"))})
