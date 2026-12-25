"""Программа не должна занимать лишнего: память, шрифты, забытые модели."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("SONGLINGO_HOME", tempfile.mkdtemp(prefix="songlingo-test-"))
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from songlingo import ear, local  # noqa: E402
from songlingo.models import Idle  # noqa: E402


def alone(code: str) -> str:
    """Выполнить в чистом процессе: в этом библиотеки уже загружены другими тестами."""
    env = dict(os.environ, SONGLINGO_HOME=tempfile.mkdtemp(prefix="songlingo-test-"))
    env.pop("OPENBLAS_NUM_THREADS", None)
    env.pop("CT2_USE_MKL", None)
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True).stdout.strip()


class IdleTest(unittest.TestCase):
    def test_closes_once_after_the_last_use(self):
        closed = []
        idle = Idle(lambda: closed.append(time.monotonic()), 0.3)
        for _ in range(4):
            idle.touch()
            time.sleep(0.15)
        self.assertEqual(closed, [])
        time.sleep(0.5)
        self.assertEqual(len(closed), 1)
        idle.touch()  # снова понадобилась и снова закрылась
        time.sleep(0.5)
        self.assertEqual(len(closed), 2)

    def test_models_are_closed(self):
        with mock.patch.dict(local._Engine.opened, {"opus": object()}):
            local._Engine.close()
            self.assertEqual(local._Engine.opened, {})
        whisper = mock.Mock()
        with mock.patch.dict(sys.modules, {"_pywhispercpp": whisper}), mock.patch.object(ear._Whisper, "context", "модель"):
            ear._Whisper.close()
            ear._Whisper.close()
            self.assertIsNone(ear._Whisper.context)
        whisper.whisper_free.assert_called_once_with("модель")


class MemoryTest(unittest.TestCase):
    def test_numpy_does_not_reserve_memory_for_every_thread(self):
        grown = alone("import songlingo, psutil; p = psutil.Process(); a = p.memory_info().private; import numpy;"
                      "print((p.memory_info().private - a) // 2**20)")
        self.assertLess(int(grown), 80)

    def test_asian_fonts_wait_for_asian_text(self):
        said = alone("from songlingo import style; n = len(style.families()); a = style.meet('Hello, мир ♪ é'); m = len(style.families());"
                     "b = style.meet('사랑해'); print(n, a, m, b, len(style.families()), style.meet('紙の灯り'), style.sheet().count('Malgun'))")
        self.assertEqual(said, "1 False 1 True 4 False 1")


if __name__ == "__main__":
    unittest.main()
