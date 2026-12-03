"""Pinned, unmodified upstream archives shipped inside the Windows distribution."""
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
from zipfile import ZIP_STORED

PYTHON = "https://www.python.org/ftp/python/3.14.10/python-3.14.10-embed-amd64.zip"
PILLOW = ("https://files.pythonhosted.org/packages/50/e2/7ad17747517e4c813dca78257d6bb593466f8231baf1384bc98d92745edb/"
          "pillow-13.0.0-cp314-cp314-win_amd64.whl")
ARCHIVES = {
    "python.zip": (PYTHON, "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"),
    "pillow.zip": (PILLOW, "f7cbb7a64e7ec664775195e4f81923bc8a93d9451b963f844e59118f63147a7a"),
}


def verified_file(cache, url, digest):
    dest = cache / url.rsplit("/", 1)[1]
    if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == digest:
        return dest
    with NamedTemporaryFile(dir=cache, delete=False) as temp:
        path = Path(temp.name)
    try:
        with urlopen(url, timeout=60) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"发行依赖 SHA-256 不匹配：{dest.name}")
        path.write_bytes(data)
        path.replace(dest)
        return dest
    finally:
        path.unlink(missing_ok=True)


def bundle_runtime(bundle, prefix):
    cache = Path(__file__).resolve().parents[1] / "dist/runtime-cache"
    cache.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for name, (url, digest) in ARCHIVES.items():
        bundle.write(verified_file(cache, url, digest), prefix+name, compress_type=ZIP_STORED)
        manifest[name] = digest
    bundle.writestr(prefix+"hashes.json", json.dumps(manifest))
