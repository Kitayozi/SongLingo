"""Громкость того, что играет: та же, что в самом плеере.

В микшере Windows у плеера обычно стоит 100%, как бы тихо ни играла музыка: свой ползунок он держит у себя.
Поэтому читаем и двигаем собственный ползунок Яндекс Музыки и YouTube через специальные возможности Windows.
Мышь при этом не двигается, окна не выходят вперёд. Если до ползунка не дотянуться (другой плеер, свёрнутый
браузер, открыта другая вкладка), меняем громкость плеера в микшере.
"""
from __future__ import annotations

import ctypes
import os
import re
import threading
import time
from ctypes import POINTER, wintypes
from pathlib import Path

import comtypes
import comtypes.automation as auto
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

from . import sound
from .media import is_browser, is_yandex
from .sound import COM_ERRORS, IAccessible, same_program

USER = sound.USER
SLIDER = 51
KEY_DOWN, KEY_UP = 0x100, 0x101
ARROW_UP, ARROW_DOWN, KEY_M = (0x26, 0x148), (0x28, 0x150), (0x4D, 0x32)  # клавиша и её место на клавиатуре
YANDEX_STORE = Path(os.environ.get("APPDATA", "")) / "YandexMusic" / "Local Storage" / "leveldb"
YANDEX_VALUE = re.compile(rb'ymPlayerVolume.{0,6}\{"value":([\d.eE-]+)', re.S)


# ---------- поиск по странице браузера ----------
# UI Automation. Chrome открывает содержимое страницы только ему. Описаны лишь нужные методы, остальные — пустые
# места: порядок в таблице должен сохраниться.

CUI_AUTOMATION = GUID("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")
UIA_FOCUSED, UIA_CLASS, UIA_NUMBER, DESCENDANTS = 30008, 30012, 30047, 4
UIA_LEGACY, TAKE_FOCUS = 10018, 1


def _skip(count: int) -> list:
    return [COMMETHOD([], HRESULT, f"skip{count}_{n}") for n in range(count)]


class Legacy(IUnknown):
    _iid_ = GUID("{828055AD-355B-4435-86D5-3B51C14A9B1B}")
    _methods_ = [COMMETHOD([], HRESULT, "select", (["in"], ctypes.c_long, "how"))]


class Element(IUnknown):
    _iid_ = GUID("{D22108AA-8AC5-49A5-837B-37BBB3D7591E}")


Element._methods_ = [
    *_skip(2),
    COMMETHOD([], HRESULT, "find", (["in"], ctypes.c_int, "scope"), (["in"], POINTER(IUnknown), "condition"),
              (["out", "retval"], POINTER(POINTER(Element)), "found")),
    *_skip(4), COMMETHOD([], HRESULT, "get", (["in"], ctypes.c_int, "what"), (["out", "retval"], POINTER(auto.VARIANT), "value")),
    *_skip(5), COMMETHOD([], HRESULT, "pattern", (["in"], ctypes.c_int, "what"), (["out", "retval"], POINTER(POINTER(IUnknown)), "found")),
]


class IUIAutomation(IUnknown):
    _iid_ = GUID("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")
    _methods_ = [
        *_skip(3), COMMETHOD([], HRESULT, "element", (["in"], wintypes.HWND, "window"), (["out", "retval"], POINTER(POINTER(Element)), "found")),
        *_skip(16), COMMETHOD([], HRESULT, "condition", (["in"], ctypes.c_int, "what"), (["in"], auto.VARIANT, "value"),
                              (["out", "retval"], POINTER(POINTER(IUnknown)), "made")),
    ]


# ---------- чужие окна ----------

def windows(source: str, hidden: bool = False) -> list[tuple[int, str]]:
    """Окна плеера и их заголовки: видимые и свёрнутые, а с hidden ещё и спрятанные в трей."""
    import psutil
    found: list[tuple[int, str]] = []

    def look(handle, _):
        name, title, pid = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(400), wintypes.DWORD()
        handle = wintypes.HWND(handle)
        USER.GetClassNameW(handle, name, 64)
        if name.value == "Chrome_WidgetWin_1" and (hidden or USER.IsWindowVisible(handle)):
            USER.GetWindowThreadProcessId(handle, ctypes.byref(pid))
            try:
                if same_program(psutil.Process(pid.value).name(), source):
                    USER.GetWindowTextW(handle, title, 400)
                    found.append((handle.value, title.value))
            except psutil.Error:
                pass
        return True
    USER.EnumWindows(sound._EACH(look), 0)
    return sorted(found, key=lambda w: not w[1])  # окна без заголовка служебные, в них смотрим последними


def page(window: int):
    root = POINTER(IAccessible)()
    code = sound.OLEACC.AccessibleObjectFromWindow(wintypes.HWND(window), sound.OBJID_CLIENT, ctypes.byref(IAccessible._iid_),
                                                   ctypes.byref(root))
    return root if code == 0 and root else None


def seek(node, match, until: float, last_first: bool = False, depth: int = 0):
    """Первый подходящий элемент страницы. last_first — искать снизу вверх."""
    if node is None or time.monotonic() > until or depth > 60:
        return None
    try:
        if match(node):
            return node
        children = sound._children(node)
        for child in reversed(children) if last_first else children:
            if hit := seek(child, match, until, last_first, depth + 1):
                return hit
    except COM_ERRORS:
        pass  # этот кусок страницы только что перерисовали
    return None


# ---------- ползунки самих плееров ----------

class YandexSlider:
    """Двигаем ползунок в окне, а читаем то, что Яндекс Музыка записала сама: значения ползунка она не сообщает."""
    TRUST = 15.0  # записывает она с опозданием до десяти секунд, до тех пор верим себе

    def __init__(self):
        self._stamp, self._stored = None, None
        self._mine, self._until = None, 0.0
        self._slider = None

    def close(self) -> None:
        self._slider = None

    def read(self, _source: str, _title: str) -> int | None:
        if time.monotonic() < self._until:
            return self._mine
        try:
            log = max(YANDEX_STORE.glob("*.log"), key=lambda p: p.stat().st_mtime)
            state = log.stat()
            stamp = (log.name, state.st_size, state.st_mtime)
            if stamp != self._stamp:
                found = YANDEX_VALUE.findall(log.read_bytes())
                self._stored = max(0, min(100, round(float(found[-1]) * 100))) if found else self._stored
                self._stamp = stamp
        except (OSError, ValueError):
            pass  # не установлена, запись идёт прямо сейчас или файл только что сменился
        return self._stored

    def write(self, source: str, _title: str, value: int) -> int | None:
        def match(node) -> bool:
            return node.role(0) == SLIDER and any(n in (node.name(0) or "").casefold() for n in ("громк", "volume"))
        if self._slider is None or not self._alive(match):
            self._slider = next((s for window, _ in windows(source, hidden=True)
                                 if (s := seek(page(window), match, time.monotonic() + 3, last_first=True))), None)
        if self._slider is None:
            return None
        self._slider.put_value(0, f"{value / 100:.2f}")
        self._mine, self._until = value, time.monotonic() + self.TRUST
        return value

    def _alive(self, match) -> bool:
        try:
            return match(self._slider)
        except COM_ERRORS:
            return False


class YouTubeSlider:
    """Ползунок в проигрывателе YouTube. Слушается только клавиш: одна стрелка — 5%."""
    STEP = 5
    AGAIN = 5.0  # не нашли или не ответил — в следующий раз пробуем не сразу
    ANSWER = 1.2  # сколько ждать ответа страницы

    def __init__(self):
        self._finder = None  # создаётся в том потоке, где работает
        self._slider, self._window, self._title, self._next = None, 0, "", 0.0
        self._deaf = 0.0  # до этого времени страница клавиш не слышит: её закрыло другое окно

    def close(self) -> None:
        self._slider = self._finder = None

    @staticmethod
    def percent(slider) -> int | None:
        value = slider.get(UIA_NUMBER)
        return None if value is None else max(0, min(100, round(value)))

    def _find(self, source: str, title: str):
        """Окно, где открыто именно это видео: другая вкладка или другой сайт не подходят."""
        name = " ".join(title.split())
        window = next((w for w, t in windows(source) if name and name in " ".join(t.split()) and "youtube" in t.casefold()), 0)
        if (window, name) != (self._window, self._title):
            self._slider, self._window, self._title, self._next = None, window, name, 0.0
        if self._slider:
            try:
                if self.percent(self._slider) is not None:
                    return self._slider
            except COM_ERRORS:
                pass
            self._slider = None
        if window and time.monotonic() >= self._next:
            self._finder = self._finder or comtypes.CoCreateInstance(CUI_AUTOMATION, IUIAutomation, comtypes.CLSCTX_INPROC_SERVER)
            found = self._finder.element(wintypes.HWND(window)).find(DESCENDANTS, self._finder.condition(UIA_CLASS, "ytp-volume-panel"))
            self._slider = found if found and self.percent(found) is not None else None
            self._next = time.monotonic() + self.AGAIN
        return self._slider

    def read(self, source: str, title: str) -> int | None:
        slider = self._find(source, title)
        return self.percent(slider) if slider else None

    def write(self, source: str, title: str, value: int) -> int | None:
        slider = self._find(source, title)
        if not slider or USER.IsIconic(wintypes.HWND(self._window)) or time.monotonic() < self._deaf:
            return None  # свёрнутая страница клавиш не слышит
        goal, now = self.STEP * round(value / self.STEP), self.percent(slider)
        for _ in range(3):
            presses = round(abs(goal - now) / self.STEP)
            if not presses:
                break
            # не SetFocus: тот поднимает окно браузера поверх остальных
            slider.pattern(UIA_LEGACY).QueryInterface(Legacy).select(TAKE_FOCUS)
            for _ in range(30):
                if slider.get(UIA_FOCUSED):
                    break
                time.sleep(0.03)
            else:
                return None  # фокус не встал: стрелка прокрутила бы страницу
            was = now
            self._press(ARROW_UP if goal > now else ARROW_DOWN, presses)
            until = time.monotonic() + (self.ANSWER if was else 0.5)
            while time.monotonic() < until:
                time.sleep(0.03)
                now = self.percent(slider)
                if now is None or round(abs(goal - now) / self.STEP) == 0:
                    break
            if now is None or now == was != 0:
                self._deaf = time.monotonic() + self.AGAIN
                return None
            if now == was:  # звук выключен в самом YouTube, стрелки его не включают
                self._press(KEY_M)
                time.sleep(0.25)
                now = self.percent(slider)
        return now

    def _press(self, key: tuple[int, int], times: int = 1) -> None:
        code, scan = key
        for _ in range(times):
            for message, flags in ((KEY_DOWN, 1), (KEY_UP, 0xC0000001)):
                USER.PostMessageW(wintypes.HWND(self._window), message, code, wintypes.LPARAM(flags | scan << 16))


# ---------- всё вместе ----------

class Loudness:
    """Громкость для ползунка в программе. Окна ждать нельзя, поэтому вся работа в своём потоке, а get отвечает сразу."""
    EVERY, IDLE = 1.0, 4.0

    def __init__(self, mixer=None, yandex=None, youtube=None, threaded: bool = True):
        self.mixer, self.yandex, self.youtube = mixer or sound.Volume(), yandex or YandexSlider(), youtube or YouTubeSlider()
        self._threaded, self._thread = threaded, None
        self._lock, self._wake = threading.Lock(), threading.Event()
        self._target: tuple[str, str] = ("", "")
        self._want: int | None = None
        self._shown: int | None = None
        self._own: dict[tuple[str, str], int] = {}  # что стояло в самом плеере, пока до него было видно
        self._late = (0, 0.0)  # чего просили у молчавшего плеера и до какого времени он ещё может это выполнить
        self._asked, self._stop = 0.0, False

    # --- из окна ---
    def get(self, source: str, title: str = "") -> int | None:
        """0–100; None, если громкость этого плеера узнать неоткуда."""
        self._aim(source, title)
        self._run()
        return self._shown if self._want is None else self._want

    def set(self, source: str, value: int, title: str = "") -> None:
        self._aim(source, title)
        with self._lock:
            self._want = max(0, min(100, value))
        self._run(at_once=True)

    def close(self) -> None:
        self._stop = True
        self._wake.set()
        if self._thread:
            self._thread.join(2)

    def _aim(self, source: str, title: str) -> None:
        self._asked = time.monotonic()
        with self._lock:
            if (source, title) != self._target:
                if source != self._target[0]:
                    self._shown = None
                self._target, self._want = (source, title), None
                self._wake.set()

    def _run(self, at_once: bool = False) -> None:
        if not self._threaded:
            self.step()
            return
        if at_once:
            self._wake.set()
        if self._thread is None and not self._stop:
            self._thread = threading.Thread(target=self._loop, name="loudness", daemon=True)
            self._thread.start()

    # --- свой поток ---
    def _loop(self) -> None:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        try:
            while not self._stop:
                self._wake.wait(self.EVERY)
                self._wake.clear()
                if self._stop or time.monotonic() - self._asked > self.IDLE and self._want is None:
                    continue  # ползунка на экране нет: чужие окна зря не трогаем
                try:
                    self.step()
                except Exception as error:  # noqa: BLE001 — плеер мог закрыться на любом шаге
                    print(f"[songlingo] громкость: {error}")
        finally:
            self.youtube.close()
            self.yandex.close()
            comtypes.CoUninitialize()

    def step(self) -> None:
        with self._lock:
            (source, title), want = self._target, self._want
        if not source:
            return
        player = self.yandex if is_yandex(source) else self.youtube if is_browser(source) else None
        key = (source, "" if player is self.yandex else title)
        if want is not None:
            self._write(player, source, title, key, want)
        level = self.mixer.get(source)
        own = self._ask(player, "read", source, title)
        if own is not None:
            goal, until = self._late
            if own != self._own.get(key) and abs(own - goal) <= 2 and time.monotonic() < until:
                self.mixer.set(source, 100)  # ответил с опозданием, а мы уже убавили в микшере: дважды тише не нужно
                level, self._late = 100, (0, 0.0)
            self._own = {key: own}
        own = self._own.get(key)
        total = level if own is None else round(own * (100 if level is None else level) / 100)
        with self._lock:
            if self._target == (source, title):
                self._shown = total
                if self._want == want:  # пока двигали, могли попросить другое
                    self._want = None
                else:
                    self._wake.set()

    @staticmethod
    def _ask(player, what: str, *args) -> int | None:
        try:
            return getattr(player, what)(*args) if player else None
        except COM_ERRORS:
            return None  # окно закрыли или страница сменилась

    def _write(self, player, source: str, title: str, key, want: int) -> None:
        done = self._ask(player, "write", source, title, want)
        if done is not None:
            self._own = {key: done}
            if self.mixer.get(source) not in (None, 100):  # иначе плеер так и остался бы приглушён дважды
                self.mixer.set(source, 100)
            return
        own = self._own.get(key, 100)
        self._late = (want, time.monotonic() + 6)
        if own:
            self.mixer.set(source, round(want * 100 / own))
