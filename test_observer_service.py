import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from match_archive import Archive, SegmentWriter
from observer_service import Observer, run_worker
from test_battle import phase


class ServiceTests(unittest.TestCase):
    def test_delete_requires_current_segments_and_protects_active_recording(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "games.sqlite"
            server = Observer(0, path)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            archive = Archive(path)
            try:
                writer = SegmentWriter(archive)
                ids = []
                for stamp in (10, 20, 30):
                    writer.reset()
                    ids.append(writer.append(True, 0x12e, phase(1, 4, 2, [(1, 21)]), stamp)[0])
                first, game, tail = ids
                archive.regroup(tail, True)
                expected = [[p["id"], p["start"], p["last"]] for p in archive.segments(game)]
                base = f"http://127.0.0.1:{server.server_port}"
                def delete(parts):
                    req = Request(f"{base}/api/delete?game={game}", json.dumps({"segments": parts}).encode(),
                                  headers={"Origin": base})
                    with urlopen(req, timeout=5) as response:
                        return json.load(response)
                server.capture.segment = tail
                with self.assertRaises(HTTPError) as active:
                    delete(expected)
                active.exception.close()
                server.capture.segment = None
                with self.assertRaises(HTTPError) as stale:
                    delete(expected[:1])
                stale.exception.close()
                self.assertEqual(len(archive.segments(game)), 2)
                self.assertEqual(delete(expected), {"deleted": game})
                self.assertTrue(list(archive.events(first)))
                self.assertFalse(archive.segments(game))
                writer.append(True, 0x12e, phase(1, 4, 2, [(1, 21)]), 40)
                self.assertEqual(archive.db.execute("SELECT DISTINCT segment FROM packets").fetchall()[0][0], first)
                self.assertEqual(archive.db.execute("SELECT count(*) FROM packets WHERE segment IN (?,?)",
                                                   (game, tail)).fetchone()[0], 0)
                writer.reset()
                self.assertGreater(writer.append(True, 0x12e, phase(1, 4, 1, [(1, 21)]), 50)[0], tail)
            finally:
                archive.db.close()
                server.shutdown()
                thread.join()
                server.server_close()

    def test_worker_lifecycle_without_a_browser(self):
        with TemporaryDirectory() as folder:
            server = Observer(0, Path(folder)/"matches.sqlite")
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            cap = server.capture
            cap.token,cap.state,cap.last = "test-session","starting",time.monotonic()
            def simulate(stop,publish):
                publish("archived",(42,1,None))
                stop.wait(5)
            try:
                with patch("live_capture.listen",simulate):
                    worker = threading.Thread(target=run_worker,args=(server.server_port,cap.token))
                    worker.start()
                    deadline=time.monotonic()+4
                    while cap.snapshot()["segment"]!=42 and time.monotonic()<deadline:
                        time.sleep(0.03)
                    self.assertEqual(cap.snapshot()["segment"],42)
                    cap.stop()
                    worker.join(4)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(cap.snapshot()["state"],"idle")
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_writer_survives_reader_disconnect_and_history_stays_isolated(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "games.sqlite"
            server = Observer(0,path)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            archive = Archive(path)
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                def get(url):
                    with urlopen(base+url,timeout=5) as response:
                        return json.load(response)
                w = SegmentWriter(archive)
                def record(n,stage,stamp):
                    return w.append(True,0x12e,phase(1,stage,n,[(1,21)]),stamp)[0]
                first = record(1,4,1)
                history = get(f"/api/events?game={first}")
                self.assertTrue(history)
                w.reset()
                live = record(2,4,2)
                cursor = get(f"/api/events?game={live}")[-1][0]
                record(2,7,3)
                self.assertEqual(get(f"/api/events?game={first}"),history)
                self.assertEqual(get(f"/api/events?game={live}&after={cursor}")[-1][1][7],7)
                self.assertTrue(get(f"/api/export?game={live}")["coverage"][0]["terminal"])
                with self.assertRaises(HTTPError) as denied:
                    urlopen(Request(base+"/api/start",data=b"{}",headers={"Origin":"http://elsewhere.invalid"}))
                self.assertEqual(denied.exception.code,403)
                denied.exception.close()
                with self.assertRaises(OSError):
                    Observer(server.server_port,path)
            finally:
                archive.db.close()
                server.shutdown()
                thread.join()
                server.server_close()
