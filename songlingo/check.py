"""Проверка частей программы на этом компьютере: `SongLingo.exe --check отчёт.txt`. Ничего не меняет и в сеть не ходит."""
from __future__ import annotations

import platform
import time
from pathlib import Path

from . import VERSION


def _translator() -> str:
    from . import local
    from .models import TRANSLATOR
    import ctranslate2
    import sentencepiece
    if not TRANSLATOR.ready():
        return f"ctranslate2 {ctranslate2.__version__}, sentencepiece {sentencepiece.__version__}, модель не скачана"
    return local.translate(["The city is asleep"])[0][0]


def _speech() -> str:
    import _pywhispercpp as whisper
    return whisper.whisper_print_system_info()


def _prints() -> str:
    import shazamio_core
    return shazamio_core.Recognizer.__name__


def _speakers() -> str:
    from .ear import Recorder
    recorder = Recorder()
    recorder.close()
    return f"{recorder.rate} Гц, каналов {recorder.channels}"


def _player() -> str:
    from winrt.windows.media import control
    from winrt.windows.storage import streams
    return f"{control.__name__.split('.')[-1]}, {streams.__name__.split('.')[-1]}"


def _volume() -> str:
    import comtypes
    from pycaw.pycaw import AudioUtilities

    from . import loud
    comtypes.CoCreateInstance(loud.CUI_AUTOMATION, loud.IUIAutomation, comtypes.CLSCTX_INPROC_SERVER).condition(loud.UIA_CLASS, "x")
    return f"программ со звуком: {len(AudioUtilities.GetAllSessions())}"


def _pictures() -> str:
    from PySide6.QtGui import QImageReader
    kinds = {bytes(k).decode() for k in QImageReader.supportedImageFormats()}
    lost = {"jpeg", "png", "webp", "ico", "bmp", "gif"} - kinds
    if lost:
        raise ImportError(f"нет картинок {', '.join(sorted(lost))}")
    return "есть все"


def _network() -> str:
    import certifi
    import ssl
    ssl.create_default_context(cafile=certifi.where())
    return ssl.OPENSSL_VERSION


PARTS = (("Плеер", _player), ("Громкость", _volume), ("Звук колонок", _speakers), ("Узнавание песен", _prints),
         ("Слова на слух", _speech), ("Переводчик", _translator), ("Картинки", _pictures), ("Сеть", _network))


def run(where: str) -> int:
    """0 — всё работает, 1 — что-то нет; подробности в файле."""
    out, bad = [f"SongLingo {VERSION}, Windows {platform.version()}"], 0
    for name, part in PARTS:
        began = time.monotonic()
        try:
            said, mark = part(), "да "
        except Exception as error:  # отчёт нужен именно тогда, когда что-то сломано
            said, mark, bad = f"{type(error).__name__}: {error}", "НЕТ", 1
        out.append(f"{mark} {name}: {said} ({time.monotonic() - began:.1f} с)")
    Path(where).write_text("\n".join(out), "utf-8")
    return bad
