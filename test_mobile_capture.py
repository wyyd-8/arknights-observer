from contextlib import closing
from io import BytesIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from match_archive import Archive
from mobile_capture import GameConnections, decode, packets, pcap_format, pcap_records


def pcap(records):
    data = struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 101)
    for index, record in enumerate(records):
        data += struct.pack("<IIII", 1700000000, index * 1000, len(record), len(record)) + record
    return data


def incoming_tcp(version, seq, payload, port=6101):
    tcp = struct.pack(">HHIIBBHHH", port, 32001, seq, 0, 5 << 4, 16, 10000, 0, 0) + payload
    if version == 6:
        # Destination options before the TCP header.
        return struct.pack(">IHBB32x", 6 << 28, len(tcp) + 8, 60, 64) + bytes([6]) + bytes(7) + tcp
    return struct.pack(">BBHHHBBH8x", 0x45, 0, 20 + len(tcp), 0, 0, 64, 6, 0) + tcp


class MobileCaptureTests(unittest.TestCase):
    def test_strong_phase_only_and_replay_both_directions_from_file(self):
        body = bytes([1, 3, 1]) + bytes(8) + bytes([0, 1, 1]) + bytes(13)
        frame = struct.pack(">II",len(body),0x12e)+body
        # A lookalike phase on a second connection has no valid player health list.
        bad = struct.pack(">II",3,0x12e) + body[:3]
        client = bytearray(incoming_tcp(4,888,b"early request",49155))
        client[20:24] = client[22:24]+client[20:22]
        records = [incoming_tcp(4,20,bad,6101), bytes(client),
                   incoming_tcp(4,100,frame[:6],49155), incoming_tcp(4,106,frame[6:],49155)]
        source = BytesIO(pcap(records))
        layout = pcap_format(source)
        detector = GameConnections()
        reader = pcap_records(source,layout)
        seen = []
        for i in range(len(records)):
            offset = source.tell()
            stamp, ip = next(reader)
            end = source.tell()
            seen.extend(detector.feed(source,layout,offset,stamp,ip))
            self.assertEqual(source.tell(),end)
            if i < 3:
                self.assertFalse(seen)
        self.assertEqual([tcp[0][-1] for _,tcp in seen],[49155]*3)
        self.assertEqual([tcp[1] for _,tcp in seen],[False,True,True])
        self.assertEqual(seen[0][1][-1],b"early request")
        self.assertLess(seen[0][0],seen[-1][0])

    def test_same_local_socket_and_sequence_on_three_unrelated_ports(self):
        body = bytes([1, 3, 1]) + bytes(8) + bytes([0, 1, 1]) + bytes(13)
        frame = struct.pack(">II", len(body), 0x12e) + body
        raw = pcap([incoming_tcp(6, seq, data, port) for seq,data in ((100,frame[:6]),(106,frame[6:]))
                    for port in (443,8917,32002)])
        archive = Archive(Path(":memory:"))
        with closing(archive.db):
            self.assertEqual(decode(BytesIO(raw), archive)["in"], 6)
            self.assertEqual(archive.db.execute("SELECT count(*) FROM segments").fetchone()[0], 3)

    def test_truncated_record_is_not_a_successful_import(self):
        with self.assertRaisesRegex(ValueError, "未写完"):
            list(packets(BytesIO(pcap([bytes(60)])[:-1])))

    def test_phase_split_across_packets_and_retransmitted(self):
        body = bytes([1, 3, 1]) + bytes(8) + bytes([0, 1, 1]) + bytes(13)
        frame = struct.pack(">II", len(body), 0x12e) + body
        for version in (4, 6):
            with self.subTest(version=version), TemporaryDirectory() as temp:
                capture = pcap([incoming_tcp(version, 100, frame[:6]),
                                incoming_tcp(version, 100, frame[:6]),
                                incoming_tcp(version, 106, frame[6:])])
                archive = Archive(Path(temp) / "sample.sqlite3")
                with closing(archive.db):
                    counts = decode(BytesIO(capture), archive)
                    self.assertEqual(counts["in"], 3)
                    row = archive.db.execute("SELECT count(*),body FROM packets").fetchone()
                    self.assertEqual(tuple(row), (1, body))
