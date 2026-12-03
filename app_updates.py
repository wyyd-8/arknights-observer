"""Read-only public release lookup and opt-in installation for the Windows portable layout."""
import hashlib
import json
import ntpath
import os
from http.client import HTTPException
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile, BadZipFile

HERE = Path(__file__).resolve().parent
CONFIG = dict(line.split("=", 1) for line in (HERE / "release.properties").read_text("ascii").splitlines() if line)
VERSION = CONFIG["version"]
REPO = CONFIG["repository"]
RELEASES = f"https://github.com/{REPO}/releases"
ASSET = "ark-observer-windows.zip"


def version_tuple(text):
    if not isinstance(text, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,7})(?:\.(?:0|[1-9]\d{0,7})){2}", text):
        raise ValueError("发行版本号无效")
    return tuple(map(int, text.split(".")))


def portable_root(app):
    base = app.parent.parent
    if app.parent.name == "versions" and (base / "launch.pyw").is_file() and (base / "current.txt").is_file():
        return base
    return None


def reserved_component(part):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def latest_release():
    url = f"https://api.github.com/repos/{REPO}/releases/latest"
    req = Request(url, headers={"Accept":"application/vnd.github+json", "User-Agent":"ArknightsObserver/"+VERSION})
    try:
        with urlopen(req, timeout=10) as response:
            metadata = json.loads(response.read(2_000_000))
    except HTTPError as exc:
        if exc.code == 404:
            exc.close()
            return None
        raise
    tag = metadata["tag_name"]
    if metadata.get("prerelease") or metadata.get("draft"):
        return None
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ValueError("发行信息无效")
    version = tag[1:]
    if version_tuple(version) <= version_tuple(VERSION):
        return None
    asset = next((a for a in metadata["assets"] if a["name"] == ASSET), None)
    if not asset:
        return None
    expected = f"{RELEASES}/download/{tag}/{ASSET}"
    digest = asset.get("digest") or ""
    if (asset.get("browser_download_url") != expected or not re.fullmatch("sha256:[0-9a-f]{64}", digest)
            or not 0 < asset["size"] <= 1_000_000_000):
        raise ValueError("Windows 安装包缺少有效的校验信息")
    return dict(version=version, notes=(metadata.get("body") or "")[:8000], size=asset["size"],
                page=f"{RELEASES}/tag/{tag}", url=expected, sha256=digest[7:])


def stage_release(base, release):
    version = release["version"]
    version_tuple(version)
    versions = base / "versions"
    target = versions / version
    receipt = target / ".update-sha256"
    if receipt.is_file() and receipt.read_text("ascii") == release["sha256"]:
        return
    if target.exists():
        raise ValueError("目标版本目录已存在且校验记录不同")
    with tempfile.TemporaryDirectory(dir=versions, prefix=".download-") as work:
        archive = Path(work) / "download.zip"
        digest = hashlib.sha256()
        received = 0
        with urlopen(release["url"], timeout=45) as source, archive.open("wb") as out:
            while chunk := source.read(1024 * 1024):
                received += len(chunk)
                if received > release["size"]:
                    raise ValueError("下载大小不符")
                digest.update(chunk)
                out.write(chunk)
        if received != release["size"] or digest.hexdigest() != release["sha256"]:
            raise ValueError("下载校验失败，请重试")
        staged = Path(work) / "app"
        staged.mkdir()
        prefix = f"versions/{version}/"
        with ZipFile(archive) as bundle:
            if sum(e.file_size for e in bundle.infolist()) > 2_000_000_000:
                raise ValueError("安装包解压大小异常")
            for entry in bundle.infolist():
                if entry.is_dir() or not entry.filename.startswith(prefix):
                    continue
                name = entry.filename[len(prefix):]
                parts = PurePosixPath(name).parts
                if (not parts or name.startswith("/") or re.search(r'[\\:<>|"?*]', name)
                        or any(p in (".","..") or p.endswith((" ", ".")) or reserved_component(p) for p in parts)):
                    raise ValueError("安装包路径无效")
                dest = staged.joinpath(*parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(entry) as src, dest.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
        for required in ("observer_service.py", "observer/index.html", "release.properties"):
            if not (staged / required).is_file():
                raise ValueError("安装包不完整")
        if f"version={version}" not in (staged / "release.properties").read_text("ascii").splitlines():
            raise ValueError("安装包版本不一致")
        (staged / receipt.name).write_text(release["sha256"], "ascii")
        staged.rename(target)


class Updates:
    def __init__(self, base):
        self.base = base
        self.lock = threading.RLock()
        self.state = "idle"
        self.last = 0
        self.release = None
        self.error = ""

    def snapshot(self):
        with self.lock:
            info = {k:v for k,v in (self.release or {}).items() if k not in ("url","sha256")}
            return dict(current=VERSION, portable=bool(self.base), state=self.state, error=self.error, **info)

    def start(self, action):
        with self.lock:
            if self.state in ("checking", "downloading", "applying"):
                return
            if action == "download":
                if not self.base or not self.release:
                    raise ValueError("此安装方式无法应用更新")
                task, self.state = self.download, "downloading"
            elif action in ("auto", "check"):
                if self.state == "ready" or (action == "auto" and self.last and time.monotonic()-self.last < 300):
                    return
                task, self.state = self.check, "checking"
            else:
                raise ValueError("未知更新操作")
            self.error = ""
            threading.Thread(target=self.run, args=(task,), daemon=True).start()

    def run(self, task):
        try:
            task()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException, BadZipFile, EOFError) as exc:
            with self.lock:
                self.error = f"更新失败 · {exc}"
                self.state = "available" if self.release else "error"

    def check(self):
        result = latest_release()
        with self.lock:
            self.release = result
            self.last = time.monotonic()
            self.state = "available" if result else "current"

    def download(self):
        stage_release(self.base, self.release)
        with self.lock:
            self.state = "ready"

    def activate(self):
        with self.lock:
            if self.state != "ready" or not self.base:
                raise ValueError("请先完成更新下载")
            version = self.release["version"]
            marker = self.base / "current.txt"
            temp = marker.with_suffix(".tmp")
            temp.write_text(version+"\n", encoding="ascii")
            os.replace(temp, marker)
            self.state = "applying"
