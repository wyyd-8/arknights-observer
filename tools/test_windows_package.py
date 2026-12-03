"""Exercise Start.cmd from the finished ZIP on Windows, including offline first launch."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.request import Request, urlopen
from zipfile import ZipFile

PACKAGE = Path(__file__).resolve().parents[1] / "dist/ark-observer-windows.zip"


@contextmanager
def running(base, search):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.update(PATH=os.pathsep.join(map(str, search)), PYTHONNOUSERSITE="1",
               HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1")
    url = f"http://127.0.0.1:{port}"
    proc = subprocess.run([os.environ["COMSPEC"], "/d", "/c", "Start.cmd", "--port", str(port)],
                          cwd=base, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    if proc.stderr or proc.returncode:
        raise AssertionError(proc.stderr.decode(errors="replace"))
    try:
        for _ in range(50):
            try:
                with urlopen(url+"/api/health", timeout=1) as response:
                    assert json.load(response)["service"] == "arknights-observer"
                break
            except OSError:
                time.sleep(.1)
        else:
            raise AssertionError("Start.cmd did not start the observer")
        yield
    finally:
        try:
            with urlopen(Request(url+"/api/shutdown", data=b"{}", headers={"Origin":url}), timeout=2):
                pass
        except OSError:
            pass
        for _ in range(50):
            try:
                with socket.create_connection(("127.0.0.1",port),timeout=.2): pass
            except OSError:
                break
            time.sleep(.1)


@unittest.skipUnless(os.name == "nt", "Windows portable package")
class WindowsPackageTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(prefix="观察台 portable ")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.base = self.root / "应用"
        with ZipFile(PACKAGE) as bundle:
            bundle.extractall(self.base)
        version = (self.base / "current.txt").read_text().strip()
        self.app = self.base / "versions" / version
        self.system = Path(os.environ["SystemRoot"]) / "System32"

    def test_existing_python_and_pillow(self):
        (self.app / "offline").rename(self.app / "unused")
        with running(self.base, [Path(sys.executable).parent, self.system]):
            self.assertFalse((self.app / "runtime").exists())

    def test_offline_missing_python_then_reuse(self):
        with running(self.base, [self.system]):
            exe = self.app / "runtime/python.exe"
            script = ("import observer_service, live_capture, sqlite3, ssl; "
                      "from PIL import Image,ImageFont; from io import BytesIO; "
                      "out=BytesIO(); Image.new('RGB',(16,16)).save(out,'PNG'); "
                      "assert out.getvalue().startswith(b'\\x89PNG')")
            subprocess.run([str(exe), "-c", script], cwd=self.root, check=True)
        (self.app / "offline").rename(self.app / "unused")
        with running(self.base, [self.system]):
            self.assertTrue(exe.exists())

    def test_existing_python_without_pillow(self):
        venv = self.root / "venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
        with running(self.base, [venv / "Scripts", self.system]):
            self.assertTrue((self.app / "runtime/pythonw.exe").is_file())
            self.assertFalse((venv / "Lib/site-packages/PIL").exists())

    def test_bad_offline_archive_leaves_no_partial_install(self):
        payload = self.app / "offline/pillow.zip"
        original = payload.read_bytes()
        payload.write_bytes(original[:100])
        with self.assertRaisesRegex(AssertionError, "Invalid offline package: pillow.zip"):
            with running(self.base, [self.system]):
                self.fail("Unexpected service start")
        self.assertFalse((self.app / "runtime").exists())
        payload.write_bytes(original)
        with running(self.base, [self.system]):
            self.assertTrue((self.app / "runtime/pythonw.exe").is_file())


if __name__ == "__main__":
    unittest.main()
