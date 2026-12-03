import importlib.util
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_mobile_capture import incoming_tcp, pcap
from match_archive import Archive


class FolderSyncTests(unittest.TestCase):
    def test_resume_partial_record_across_restart_preserves_user_edits(self):
        path = Path(__file__).parent / "android/python/mobile_host.py"
        spec = importlib.util.spec_from_file_location("device_workspace", path)
        host = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(host)
        with TemporaryDirectory() as work:
            host.database = Path(work) / "matches.sqlite3"
            a = Archive(host.database)
            self.addCleanup(a.db.close)
            a.db.execute("CREATE TABLE mobile_segments(source,original,segment,copied,PRIMARY KEY(source,original))")
            a.db.execute("CREATE TABLE mobile_files(source PRIMARY KEY,consumed)")
            def phase(number):
                body = bytes([1, 4, number]) + bytes(8) + bytes([0,1,1]) + bytes(13)
                return struct.pack(">II",len(body),0x12e) + body
            first, second = phase(1), phase(2)
            raw = pcap([incoming_tcp(4,100,first), incoming_tcp(4,100+len(first),second)])
            file = Path(work) / "game.pcap"
            def sync():
                host.sync_file(os.open(file, os.O_RDONLY | getattr(os, "O_BINARY", 0)), True)
            try:
                file.write_bytes(raw[:-9])
                with patch("match_archive.RULESET_VERSION", "act3autochess-v3_1"):
                    sync()
                a.rename_game(1,"我的测试")
                host.tail.stage.db.close()
                host.tail = None
                file.write_bytes(raw)
                sync()
                sync()
                row = a.segments(1)[0]
                self.assertEqual(row["version"], "act3autochess-v3_1")
                self.assertEqual(a.export(1, anonymous=True)["version"], "act3autochess-v3_1")
                self.assertEqual((row["display_name"],row["last_round"]),("我的测试",2))
                self.assertEqual(a.db.execute("SELECT count(*) FROM packets").fetchone()[0], 2)
                a.delete_game(1,[[row["id"],row["start"],row["last"]]],None)
                host.tail.stage.db.close()
                host.tail = None
                host.recording(False, True, "")
                sync()
                self.assertFalse(a.segments(1))
            finally:
                if host.tail:
                    host.tail.stage.db.close()
                a.db.close()
