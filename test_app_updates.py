import hashlib
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import app_updates as updates


def metadata(version="0.10.0"):
    return {"draft":False,"prerelease":False,"tag_name":"v"+version,"body":"修复记录",
            "assets":[{"name":updates.ASSET, "size":100, "digest":"sha256:"+"a"*64,
                       "browser_download_url":f"{updates.RELEASES}/download/v{version}/{updates.ASSET}"}]}


class UpdateTests(unittest.TestCase):
    def lookup(self, meta):
        with patch("app_updates.urlopen", return_value=BytesIO(json.dumps(meta).encode())):
            return updates.latest_release()

    def test_numeric_version_and_exact_release_asset(self):
        self.assertEqual(self.lookup(metadata())["version"], "0.10.0")
        for version in (updates.VERSION, "0.0.1"):
            self.assertIsNone(self.lookup(metadata(version)))
        for flag in ("prerelease","draft"):
            self.assertIsNone(self.lookup(dict(metadata(), **{flag:True})))
        self.assertIsNone(self.lookup(dict(metadata(),assets=[])))
        for key, value in (("digest",""),("browser_download_url","https://example.org/a.zip")):
            meta=metadata()
            meta["assets"][0][key]=value
            with self.assertRaises(ValueError):
                self.lookup(meta)
        with self.assertRaises(ValueError):
            self.lookup(metadata("../app"))

    def test_stage_and_activate_leave_history_and_last_program_intact(self):
        with TemporaryDirectory() as work:
            base=Path(work)
            (base/"versions"/updates.VERSION).mkdir(parents=True)
            marker=base/"current.txt"
            marker.write_text(updates.VERSION)
            history=base/"captures"/"history"
            history.parent.mkdir()
            history.write_bytes(b"private session")
            ver="0.10.1"
            for bad_path, corrupt in (("../outside",False),(None,True),(None,False)):
                stream=BytesIO()
                with ZipFile(stream,"w") as archive:
                    prefix=f"versions/{ver}/"
                    archive.writestr(prefix+"release.properties", "version="+ver)
                    archive.writestr(prefix+"observer_service.py", "# fixture")
                    archive.writestr(prefix+"observer/index.html","test")
                    if bad_path: archive.writestr(prefix+bad_path,"x")
                raw=stream.getvalue()
                release=dict(version=ver, size=len(raw),url="https://example.org/package",
                             sha256="0"*64 if corrupt else hashlib.sha256(raw).hexdigest())
                with patch("app_updates.urlopen",return_value=BytesIO(raw)):
                    if bad_path or corrupt:
                        with self.assertRaises(ValueError): updates.stage_release(base, release)
                        self.assertFalse((base/"versions"/ver).exists())
                    else:
                        updates.stage_release(base, release)
                        updates.stage_release(base, release)
                self.assertEqual(marker.read_text(),updates.VERSION)
            updater=updates.Updates(base)
            updater.release,updater.state=release,"ready"
            updater.activate()
            self.assertEqual(marker.read_text().strip(),ver)
            self.assertEqual(history.read_bytes(),b"private session")
            self.assertTrue((base/"versions"/updates.VERSION).is_dir())
            self.assertFalse((base/"versions"/"outside").exists())
            self.assertFalse(list((base/"versions").glob(".download-*")))

    def test_recording_rejects_install_and_source_checkout_cannot_download(self):
        from types import SimpleNamespace
        from observer_service import Handler, Capture
        cap=Capture()
        cap.state="running"
        update=updates.Updates(None)
        update.release=dict(version="0.10.0")
        with self.assertRaises(ValueError):
            update.start("download")
        request=SimpleNamespace(path="/api/update",headers={"Host":"127.0.0.1:99","Origin":"http://127.0.0.1:99",
                    "Content-Length":"20"},rfile=BytesIO(b'{"action":"install"}'),
                    server=SimpleNamespace(server_port=99,updates=update,capture=cap,lifecycle=threading.Lock()))
        with self.assertRaisesRegex(ValueError,"停止监听"):
            Handler.dispatch(request,True)
