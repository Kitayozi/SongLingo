"""SongLingo — английский по песням, которые играют прямо сейчас.

python main.py           обычный запуск
python main.py --quiet   сразу в трей, без окна
python main.py --demo    вымышленная песня, чтобы посмотреть без музыки
python main.py --quit    закрыть уже открытую программу (так делает установщик)
python main.py --check файл.txt   проверить, все ли части программы работают на этом компьютере
"""
from __future__ import annotations

import ctypes
import os
import sys
import tempfile

DEMO = "--demo" in sys.argv
if DEMO:
    os.environ.setdefault("SONGLINGO_HOME", os.path.join(tempfile.gettempdir(), "songlingo-demo"))

from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from songlingo import style  # noqa: E402
from songlingo.core import Core  # noqa: E402
from songlingo.desktop import DesktopWidget, Flyout, Hotkeys, Tray  # noqa: E402
from songlingo.parts import WordCard  # noqa: E402
from songlingo.window import MainWindow  # noqa: E402

CHANNEL = "songlingo-demo" if DEMO else "songlingo"
CHANNEL_MUTEX = "SongLingo.Demo" if DEMO else "SongLingo.App"


class App:
    def __init__(self, qt: QApplication):
        self.qt = qt
        self.core = Core(demo=DEMO)
        self._cover: tuple[bytes, object] = (b"", None)
        self._sheet = ""
        self.apply_theme()
        self.core.styleChanged.connect(self.apply_theme)  # первым: окна перекрашиваются уже по новым цветам
        self.core.songChanged.connect(self._fonts)
        self.card = WordCard(self.core)
        core = self.core
        self.hotkeys = Hotkeys({"widget_key": core.toggle_widget, "play_key": lambda: core.command("toggle"),
                                "repeat_key": core.repeat_current, "save_key": core.save_current})
        self.window = MainWindow(self.core, self.card, self.hotkeys)
        self.widget = DesktopWidget(self.core, self.card, lambda: self.window.open_page("now"))
        self.window.pages["settings"].placeChosen.connect(self.widget.set_place)
        self.flyout = Flyout(self.core, self.card, self.window.open_page)
        self.tray = Tray(self.core, self.flyout, self.window.open_page, self.quit)

        self.core.watched = lambda: self.widget.isVisible() or (self.window.isVisible() and not self.window.isMinimized())

    def apply_theme(self) -> None:
        store, track = self.core.store, self.core.track
        color = None
        if store.get("cover_accent") and track and track.cover:
            if track.cover != self._cover[0]:
                self._cover = (track.cover, style.cover_color(track.cover))
            color = self._cover[1]
        style.P.apply(store.get("theme"), color)
        sheet = style.sheet()
        if sheet != self._sheet:  # перерасчёт стилей дорогой, зря не трогаем
            self._sheet = sheet
            self.qt.setStyleSheet(sheet)

    def _fonts(self) -> None:
        song = self.core.song
        if song and style.meet(" ".join([song.name, *song.lines])):
            self.core.styleChanged.emit()

    def start(self) -> None:
        self.tray.show()
        for busy in self.hotkeys.assign_all(self.core.store):
            print(f"[songlingo] {busy} занято другой программой", file=sys.stderr)
        self.core.widgetChanged.emit()
        if "--quiet" not in sys.argv:
            self.window.open_page("now")
        if self.core.store.get("autostart"):
            self.core.make_shortcut("Startup")  # папку могли перенести
        self.core.start()

    def quit(self) -> None:
        self.tray.hide()
        self.hotkeys.release()
        self.core.shutdown()
        self.qt.exit(0)  # не quit(): тот просит окна закрыться, а наше в ответ прячется в трей


def already_running() -> bool:
    socket = QLocalSocket()
    socket.connectToServer(CHANNEL)
    if socket.waitForConnected(300):
        socket.write(b"quit" if "--quit" in sys.argv else b"show")
        socket.waitForBytesWritten(300)
        return True
    return False


def main() -> int:
    if "--check" in sys.argv:
        from songlingo import check
        return check.run(sys.argv[-1])
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SongLingo.App")
    qt = QApplication(sys.argv)
    qt.setApplicationName("SongLingo")
    qt.setQuitOnLastWindowClosed(False)
    if already_running() or "--quit" in sys.argv:
        return 0
    ctypes.windll.kernel32.CreateMutexW(None, False, CHANNEL_MUTEX)  # по нему установщик видит, что программа открыта
    QLocalServer.removeServer(CHANNEL)
    server = QLocalServer()
    server.listen(CHANNEL)
    app = App(qt)

    def visitor() -> None:  # вторую копию просили открыть окно или закрыть программу
        socket = server.nextPendingConnection()
        socket.waitForReadyRead(300)
        app.quit() if bytes(socket.readAll()) == b"quit" else app.window.open_page("now")
    server.newConnection.connect(visitor)
    app.start()
    code = qt.exec()
    sys.stdout and sys.stdout.flush()
    os._exit(code)  # всё уже закрыто; WinRT иногда вешает процесс при обычном выходе


if __name__ == "__main__":
    sys.exit(main())
