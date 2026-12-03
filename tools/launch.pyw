"""Stable entry point shared by Windows portable releases."""
from pathlib import Path
import re
import subprocess
import sys

if __name__ == "__main__":
    base = Path(__file__).resolve().parent
    version = (base / "current.txt").read_text("ascii").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit("无效的安装版本")
    script = base / "versions" / version / "observer_service.py"
    subprocess.Popen([sys.executable, str(script), *(sys.argv[1:] or ["--open"])], cwd=script.parent)
