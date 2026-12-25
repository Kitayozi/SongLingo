"""Громкость плеера и перемешивание песен.

Громкость здесь — та, что в микшере Windows: только у плеера, остальные программы звучат как звучали.
Собственные ползунки Яндекс Музыки и YouTube — в loud.py.
Перемешивание Windows умеет не для всех плееров. Яндекс Музыка его не отдаёт, поэтому нажимаем кнопку
в её окне через специальные возможности Windows: мышь не двигается, свёрнутое окно не разворачивается.
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import POINTER, wintypes

import comtypes
import comtypes.automation as auto
from comtypes import COMMETHOD, GUID, HRESULT

from .media import is_yandex

COM_ERRORS = (OSError, comtypes.COMError, ValueError)  # ValueError — плеер закрылся и указатель стал пустым
YANDEX_PROCESS = "яндекс музыка"
PROCESSES = {"308046b0af4a39cb": "firefox"}  # как браузер называет себя в Windows → его программа


# ---------- громкость ----------

def same_program(process: str, source: str) -> bool:
    """Тот ли это плеер: process — имя программы, source — как плеер назвался в панели медиа."""
    process, source = process.casefold().removesuffix(".exe"), source.casefold()
    if is_yandex(source):
        return process == YANDEX_PROCESS
    if source.startswith("yandex"):
        return process == "browser"  # Яндекс Браузер
    return len(process) > 2 and (process in source or PROCESSES.get(source) == process)


class Volume:
    """Громкость звучащего плеера в микшере Windows. Вызывать из одного потока."""
    REFRESH = 3.0  # как часто искать плеер заново, пока он не нашёлся: звук у него появляется не сразу
    KEEP = 15.0    # а нашёлся — проверяем реже: поиск занимает около 20 мс

    def __init__(self):
        self._source, self._stamp, self._found = "", 0.0, []

    def _sessions(self, source: str) -> list:
        if source != self._source or time.monotonic() - self._stamp > (self.KEEP if self._found else self.REFRESH):
            from pycaw.pycaw import AudioUtilities
            self._source, self._stamp, self._found = source, time.monotonic(), []
            try:
                self._found = [s.SimpleAudioVolume for s in AudioUtilities.GetAllSessions()
                               if s.Process and same_program(s.Process.name(), source)]
            except Exception as error:  # нет устройства, процесс закрылся посреди опроса: громкости просто нет
                print(f"[songlingo] громкость: {error}")
        return self._found

    def get(self, source: str) -> int | None:
        """0–100; None, если плеер ещё не звучал. Выключенный звук — это 0."""
        try:
            levels = [0.0 if s.GetMute() else s.GetMasterVolume() for s in self._sessions(source)] if source else []
        except COM_ERRORS:
            self._stamp, levels = 0.0, []
        return round(max(levels) * 100) if levels else None

    def set(self, source: str, value: int) -> None:
        value = max(0, min(100, value))
        try:
            for s in self._sessions(source):
                s.SetMasterVolume(value / 100, None)
                s.SetMute(value == 0, None)
        except COM_ERRORS:
            self._stamp = 0.0


class DemoVolume:
    """Громкость для `--demo`: ничего не звучит, но ползунок живой."""

    def __init__(self):
        self.value = 70

    def get(self, _source: str, _title: str = "") -> int:
        return self.value

    def set(self, _source: str, value: int, _title: str = "") -> None:
        self.value = max(0, min(100, value))

    def close(self) -> None:
        pass


# ---------- кнопка в окне Яндекс Музыки ----------

class IAccessible(comtypes.automation.IDispatch):
    """Элемент чужого окна. Нужны не все методы, но порядок в таблице должен сохраниться."""
    _iid_ = GUID("{618736E0-3C3D-11CF-810C-00AA00389B71}")


def _get(name: str, kind, by_child: bool = True):
    self_ = [(["in"], auto.VARIANT, "child")] if by_child else []
    return COMMETHOD([], HRESULT, name, *self_, (["out", "retval"], POINTER(kind), "value"))


IAccessible._methods_ = [
    _get("parent", POINTER(auto.IDispatch), False), _get("count", ctypes.c_long, False),
    _get("child", POINTER(auto.IDispatch)), _get("name", comtypes.BSTR), _get("value", comtypes.BSTR),
    _get("description", comtypes.BSTR), _get("role", auto.VARIANT), _get("state", auto.VARIANT), _get("help", comtypes.BSTR),
    COMMETHOD([], HRESULT, "topic", (["out"], POINTER(comtypes.BSTR), "file"), (["in"], auto.VARIANT, "child"),
              (["out", "retval"], POINTER(ctypes.c_long), "topic")),
    _get("shortcut", comtypes.BSTR), _get("focus", auto.VARIANT, False), _get("selection", auto.VARIANT, False),
    _get("action", comtypes.BSTR),
    COMMETHOD([], HRESULT, "select", (["in"], ctypes.c_long, "flags"), (["in"], auto.VARIANT, "child")),
    COMMETHOD([], HRESULT, "location", *[(["out"], POINTER(ctypes.c_long), n) for n in ("x", "y", "w", "h")],
              (["in"], auto.VARIANT, "child")),
    COMMETHOD([], HRESULT, "navigate", (["in"], ctypes.c_long, "way"), (["in"], auto.VARIANT, "start"),
              (["out", "retval"], POINTER(auto.VARIANT), "end")),
    COMMETHOD([], HRESULT, "hit", (["in"], ctypes.c_long, "x"), (["in"], ctypes.c_long, "y"),
              (["out", "retval"], POINTER(auto.VARIANT), "child")),
    COMMETHOD([], HRESULT, "press", (["in"], auto.VARIANT, "child")),
    COMMETHOD([], HRESULT, "put_name", (["in"], auto.VARIANT, "child"), (["in"], comtypes.BSTR, "name")),
    COMMETHOD([], HRESULT, "put_value", (["in"], auto.VARIANT, "child"), (["in"], comtypes.BSTR, "value")),
]

USER, OLEACC = ctypes.WinDLL("user32"), ctypes.WinDLL("oleacc")
_EACH = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
OBJID_CLIENT, BUTTONS, PRESSED, CHECKED = 0xFFFFFFFC, (43, 44), 0x8, 0x10
SHUFFLE_NAMES = ("случайном порядке", "перемеш", "shuffle", "random order")


def _yandex_window() -> int | None:
    import psutil
    found: list[int] = []

    def look(handle, _):
        name, pid = ctypes.create_unicode_buffer(64), wintypes.DWORD()
        USER.GetClassNameW(wintypes.HWND(handle), name, 64)
        if name.value == "Chrome_WidgetWin_1":
            USER.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(pid))
            try:
                if psutil.Process(pid.value).name().casefold().removesuffix(".exe") == YANDEX_PROCESS:
                    found.append(handle)
            except psutil.Error:
                pass
        return True
    USER.EnumWindows(_EACH(look), 0)
    return found[0] if found else None


def _children(node) -> list:
    count = node.count()
    if count <= 0:
        return []
    items, got = (auto.VARIANT * count)(), ctypes.c_long()
    OLEACC.AccessibleChildren(node, 0, count, items, ctypes.byref(got))
    return [v.value.QueryInterface(IAccessible) for v in items[:got.value] if v.vt == auto.VT_DISPATCH and v.value]


def _find(node, names: tuple[str, ...], until: float, depth: int = 0):
    """Кнопка с таким именем. Идём с конца: панель плеера внизу страницы, а длинный список песен выше."""
    if time.monotonic() > until or depth > 40:
        return None
    try:
        if node.role(0) in BUTTONS:
            return node if any(n in (node.name(0) or "").casefold() for n in names) else None
        for child in reversed(_children(node)):
            if hit := _find(child, names, until, depth + 1):
                return hit
    except COM_ERRORS:
        pass  # этот кусок страницы только что перерисовали
    return None


class YandexShuffle:
    """Кнопка «В случайном порядке». Ищется секунду-другую, поэтому вызывать в фоне."""
    lock = threading.Lock()

    @classmethod
    def _button(cls):
        window = _yandex_window()
        if not window:
            return None
        until = time.monotonic() + 6
        while time.monotonic() < until:
            root = POINTER(IAccessible)()
            if OLEACC.AccessibleObjectFromWindow(wintypes.HWND(window), OBJID_CLIENT, ctypes.byref(IAccessible._iid_),
                                                 ctypes.byref(root)) == 0 and root:
                if hit := _find(root, SHUFFLE_NAMES, until):
                    return hit
            time.sleep(0.4)  # после первого обращения страница готовит описание не сразу
        return None

    @staticmethod
    def _on(button) -> bool:
        return bool(button.state(0) & (PRESSED | CHECKED))

    @classmethod
    def run(cls, toggle: bool = False) -> bool | None:
        """Включено ли перемешивание (после нажатия, если toggle). None — кнопку не нашли."""
        with cls.lock:
            comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
            try:
                button = cls._button()
                if button is None:
                    return None
                was = cls._on(button)
                if not toggle:
                    return was
                for _ in range(3):  # только что разбуженное окно первое нажатие иногда пропускает
                    button.press(0)
                    for _ in range(12):
                        time.sleep(0.1)
                        if (button := cls._button()) is None:
                            return None
                        if cls._on(button) != was:
                            return not was
                print("[songlingo] перемешивание: кнопка не отозвалась")
                return None
            except COM_ERRORS as error:
                print(f"[songlingo] перемешивание: {error}")
                return None
            finally:
                button = None
                comtypes.CoUninitialize()
