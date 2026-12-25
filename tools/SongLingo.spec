# Что входит в собранную программу. Запускается из build.ps1; переменная SONGLINGO_ONEFILE=1 собирает один файл.
import os
import re

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

root = os.path.dirname(SPECPATH)
single = os.environ.get("SONGLINGO_ONEFILE") == "1"

# PyInstaller кладёт Qt с запасом. Окна рисует сам процессор, сеть идёт мимо Qt, а картинок хватает обычных.
UNUSED = re.compile(r"opengl32sw\.dll|qdirect2d|qminimal|qoffscreen|qtuiotouch|qtiff|qicns|qtga|qwbmp|"
                    r"plugins[\\/](tls|networkinformation)[\\/]|PySide6[\\/]translations[\\/]", re.IGNORECASE)

a = Analysis(
    [os.path.join(root, "main.py")],
    datas=[(os.path.join(root, "assets"), "assets")],
    binaries=collect_dynamic_libs("winrt") + collect_dynamic_libs("ctranslate2"),
    hiddenimports=collect_submodules("winrt"),
    excludes=["tkinter", "numpy.random", "numpy.fft", "numpy.f2py", "numpy.testing"],
)
a.binaries = [item for item in a.binaries if not UNUSED.search(item[0])]
a.datas = [item for item in a.datas if not UNUSED.search(item[0])]
pyz = PYZ(a.pure)
look = dict(name="SongLingo", console=False, upx=False, icon=os.path.join(root, "assets", "logo.ico"),
            version=os.path.join(root, "tools", "version.txt"))
if single:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, **look)
else:
    exe = EXE(pyz, a.scripts, exclude_binaries=True, **look)
    COLLECT(exe, a.binaries, a.datas, name="SongLingo", upx=False)
