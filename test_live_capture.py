from contextlib import nullcontext
from queue import Queue
from threading import Event
import unittest
from unittest.mock import patch

import live_capture


class CaptureStartupTests(unittest.TestCase):
    def test_early_segments_survive_discovery_polls(self):
        game = (b"addr", 32001, b"peer", 6101)
        unrelated = (b"addr", 32002, b"peer", 6101)
        first = (game, True, 10, b"opening")
        second = (game, True, 17, b"phase")
        for delay in [1.5, 7.5]:
            with self.subTest(delay=delay):
                source = Queue()
                for pkt in [first, (unrelated, True, 1, b"other"), second]:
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
                      patch.object(live_capture, "segment", side_effect=lambda raw, port: raw),
                      patch.object(live_capture.socket, "socket", side_effect=OSError("unavailable"))):
                    events = live_capture.capture_events(Event())
                    seen = []
                    try:
                        self.assertEqual(next(events), ("source", "网卡监听已就绪 · 等待对局连接"))
                        for event, value in events:
                            if event == "segment":
                                seen.append(value)
                            if event == "source" and value == "网卡":
                                break
                    finally:
                        events.close()
                    self.assertEqual(seen, [first, second] if delay < 5 else [])
