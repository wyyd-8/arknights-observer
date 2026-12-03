from contextlib import nullcontext
from io import StringIO
import json
from pathlib import Path
import struct
from queue import Queue
from threading import Event
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import live_capture
from match_archive import Archive
from record_match import Recorder
from test_battle import phase, string
from test_mobile_capture import incoming_tcp


class CaptureStartupTests(unittest.TestCase):
    def test_early_segments_survive_discovery_polls(self):
        game = (b"addr", 32001, b"peer", 6101)
        unrelated = (b"addr", 32002, b"peer", 6101)
        first = (game[2:] + game[:2], 10, b"opening")
        second = (game, 17, b"phase")
        for delay in [1.5, 7.5]:
            with self.subTest(delay=delay):
                source = Queue()
                for pkt in [first, (unrelated, 1, b"other"), second]:
                    source.put(pkt)
                now = [0.]

                def discover(port):
                    return {game: [game]} if now[0] >= delay else {}

                get_packet = source.get
                def read(block=True, timeout=None):
                    if timeout and source.empty():
                        now[0] += .75
                    return get_packet(block=False)

                with (patch.object(live_capture, "packet_stream", return_value=nullcontext(source)),
                      patch.object(live_capture, "connections", side_effect=discover),
                      patch.object(source, "get", side_effect=read),
                      patch.object(live_capture.time, "monotonic", side_effect=lambda: now[0]),
                      patch.object(live_capture, "segment", side_effect=lambda raw: raw),
                      patch.object(live_capture.socket, "socket", side_effect=OSError("unavailable"))):
                    events = live_capture._owned_events(Event(), None)
                    seen = []
                    try:
                        self.assertEqual(next(events), ("source", "网卡监听已就绪 · 等待对局连接"))
                        for event, value in events:
                            if event == "segment":
                                seen.append(value[:4])
                            if event == "source" and value == "网卡":
                                break
                    finally:
                        events.close()
                    self.assertEqual(seen, [(game, True, *first[1:]), (game, False, *second[1:])] if delay < 5 else [])

    def test_auto_discovery_with_overlapping_game_and_proxy_paths(self):
        def frame(kind, body):
            return struct.pack(">II", len(body), kind) + body

        lobby = (b"addr", 32001, b"peer", 443)
        game = (b"addr", 32002, b"peer", 52348)
        relay = (b"addr", 32003, b"peer", 52348)
        next_game = (b"addr", 32004, b"peer", 6100)
        profile = (string(b"act3autochess_m01") + bytes([0, 1]) + string(b"12345") + bytes([1, 0, 0])
                   + string(b"band_test") + string(b"P") + string(b"1234"))
        opening = frame(0x12c, profile)
        first = frame(0x12e, phase(1, 3, 1, [(1, 24)]))
        midgame = frame(0x12e, phase(1, 3, 2, [(1, 22)]))
        login = frame(1, bytes(12)) + frame(5, string(b"12345"))
        self.assertEqual(live_capture.segment(incoming_tcp(4, 101, first, game[-1]))[1:], (101, first))
        table = {lobby: [lobby], game: [game, relay], next_game: [next_game]}
        events = [
            ("connections", table),
            ("segment", (lobby, True, 0, frame(0x12e, bytes([1, 3, 1]) + bytes(12)), 0)),
            ("source", "网卡"),
            ("segment", (game, False, 8, login, 1)),
            ("segment", (relay, True, 10, opening[:5], 2)),
            ("segment", (relay, True, 15, opening[5:], 3)),
            ("segment", (game, True, 100, opening, 3.1)),
            ("segment", (relay, True, 10 + len(opening), first, 4)),
            ("segment", (next_game, True, 15, midgame, 5)),
            ("segment", (relay, True, 10 + len(opening) + len(first), midgame, 6)),
            ("connections", {lobby: [lobby], next_game: [next_game]}),
            ("source", "套接字"),
        ]
        def replay():
            yield from events
        with patch.object(live_capture, "_owned_events", side_effect=lambda *args: replay()):
            verified = list(live_capture.capture_events(Event()))
            self.assertEqual(verified[0], ("source", "网卡监听已就绪 · 等待卫戍对局消息"))
            self.assertEqual([list(v) for e, v in verified if e == "connections"],
                             [[game], [game, next_game], [next_game]])
            output = StringIO()
            recorder = Recorder(output)
            for event, value in verified:
                if event == "connections":
                    recorder.connections(value)
                elif event == "segment":
                    recorder.segment(*value)
            lines = [json.loads(s) for s in output.getvalue().splitlines()]
            self.assertEqual([r["remote_port"] for r in lines if r["event"] == "connect"], [52348, 52348, 6100])
            self.assertEqual([r["kind"] for r in lines if r["event"] == "message"].count("0x12c"), 2)
            with TemporaryDirectory() as tmp:
                db = Path(tmp) / "matches.sqlite"
                with (patch.object(live_capture, "Archive", return_value=Archive(db)),
                      patch.object(live_capture, "write_sidecars")):
                    live_capture.listen(Event(), lambda *args: None)
                archive = Archive(db)
                try:
                    rows = archive.db.execute("SELECT segment,kind,stamp FROM packets ORDER BY id").fetchall()
                finally:
                    archive.db.close()
            # No duplicate opening from the proxy, timestamps survive discovery, and the
            # old socket's late round belongs to its own game after a newer one is found.
            separate = [tuple(r) for r in rows]
            self.assertEqual(separate, [(1, 5, 3), (1, 0x12c, 3), (1, 0x12e, 4),
                                        (2, 0x12e, 5), (1, 0x12e, 6)])
