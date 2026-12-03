"""Exercise a whole portable update with a local release fixture, without tagging a public release."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request, urlopen
from zipfile import ZipFile

from app_updates import ASSET, RELEASES, VERSION
from tools.package_windows import build


class PortableUpgradeTests(unittest.TestCase):
    def test_install_restarts_new_backend_with_same_match_store(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            # This tests the updater with a working host interpreter. The finished
            # offline archives are exercised separately in tools/test_windows_package.py.
            with patch("tools.package_windows.bundle_runtime"):
                package = build(folder / ASSET)
            body = package.read_bytes()
            latest = json.dumps({"tag_name":"v"+VERSION, "draft":False,"prerelease":False,"body":"fixture",
                "assets":[{"name":ASSET,"browser_download_url":f"{RELEASES}/download/v{VERSION}/{ASSET}",
                           "size":len(body), "digest":"sha256:"+hashlib.sha256(body).hexdigest()}]}).encode()

            class Fixture(BaseHTTPRequestHandler):
                def do_GET(self):
                    content = body if self.path == "/package" else latest
                    self.send_response(200)
                    self.send_header("Content-Length",str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                def log_message(self, *_):
                    pass

            fixture = ThreadingHTTPServer(("127.0.0.1",0), Fixture)
            thread = threading.Thread(target=fixture.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(fixture.server_close)
            self.addCleanup(fixture.shutdown)
            base = folder/"portable"
            with ZipFile(package) as archive:
                archive.extractall(base)
            old = base/"versions"/"0.0.1"
            (base/"versions"/VERSION).rename(old)
            (base/"current.txt").write_text("0.0.1", "ascii")
            config = old/"release.properties"
            config.write_text(config.read_text("ascii").replace("version="+VERSION, "version=0.0.1"), "ascii")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                port=sock.getsockname()[1]
            url=f"http://127.0.0.1:{port}"
            # Replace only the test process's GitHub transport. Production has a fixed origin.
            script = """
import app_updates, observer_service, sys
from urllib.request import urlopen
fixture = sys.argv.pop()
def fetch(req, timeout):
    return urlopen(fixture + ('/package' if isinstance(req,str) else '/release'), timeout=timeout)
app_updates.urlopen = fetch
observer_service.main()
"""
            proc = subprocess.Popen([sys.executable,"-c",script,"--port",str(port),
                                    f"http://127.0.0.1:{fixture.server_port}"],cwd=old)
            def api(path, data=None):
                req=Request(url+path, data=None if data is None else json.dumps(data).encode(),headers={"Origin":url})
                with urlopen(req, timeout=3) as response:
                    return json.load(response)
            def wait_for(check):
                end=time.monotonic()+20
                while time.monotonic()<end:
                    try:
                        if check(): return
                    except (URLError, OSError):
                        pass
                    time.sleep(.1)
                self.fail("update stage timed out")
            try:
                wait_for(lambda: api("/api/update")["current"]=="0.0.1")
                from match_archive import Archive, SegmentWriter
                from test_battle import phase
                store=base/"captures"/"对局"/"观察记录.sqlite3"
                db=Archive(store,initialize=False)
                try:
                    SegmentWriter(db).append(True,0x12e,phase(1,4,1,[(1,20)]),10)
                    db.rename_game(1,"保留对局")
                finally:
                    db.db.close()
                for action,state in (("auto","available"),("download","ready")):
                    api("/api/update", {"action":action})
                    wait_for(lambda: api("/api/update")["state"]==state)
                self.assertEqual(api("/api/update",{"action":"install"})["state"],"applying")
                wait_for(lambda: api("/api/update")["current"]==VERSION)
                self.assertEqual(api("/api/state")["segments"][0]["display_name"],"保留对局")
                self.assertTrue(old.is_dir())
            finally:
                try: api("/api/shutdown",{})
                except OSError: pass
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait()
                # Allow the restarted service to close its SQLite handles before cleanup.
                end=time.monotonic()+5
                while time.monotonic()<end:
                    try: api("/api/health")
                    except OSError: break
                    time.sleep(.1)
