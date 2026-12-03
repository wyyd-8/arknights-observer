"""Stable entry point shared by Windows portable releases."""
from pathlib import Path
import os
import re
import subprocess
import sys

if __name__ == "__main__":
    base = Path(__file__).resolve().parent
    version = (base / "current.txt").read_text("ascii").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit("无效的安装版本")
    script = base / "versions" / version / "observer_service.py"
    args = sys.argv[1:] or ["--open"]
    bootstrap = script.with_name("start-observer.ps1")
    if sys.platform == "win32" and bootstrap.is_file():
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.Popen([str(shell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(bootstrap), *args],
                         cwd=script.parent, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        subprocess.Popen([sys.executable, str(script), *args], cwd=script.parent)
