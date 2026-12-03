"""Turn an Android observer PCAPdroid recording into ordinary operation replay JSON."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from match_archive import Archive, SegmentWriter
from protocol import Stream


GAME_PORTS = (6101, 6100)


def pcap_format(source):
    formats = {b"\xd4\xc3\xb2\xa1": ("<", 1e6), b"\xa1\xb2\xc3\xd4": (">", 1e6),
               b"\x4d\x3c\xb2\xa1": ("<", 1e9), b"\xa1\xb2\x3c\x4d": (">", 1e9)}
    header = source.read(24)
    if len(header) != 24 or header[:4] not in formats:
        raise ValueError("需要观察台录制的标准 PCAP 文件")
    endian, scale = formats[header[:4]]
    major, minor, _, _, snaplen, link = struct.unpack(endian + "HHIIII", header[4:])
    if (major, minor, link) != (2, 4, 101):
        raise ValueError("需要 PCAPdroid 的原始 IP 格式录制")
    return endian, scale, snaplen


def pcap_records(source, layout):
    endian, scale, snaplen = layout
    while header := source.read(16):
        if len(header) != 16:
            raise ValueError("录制未写完，请停止监控后再导入")
        sec, fraction, size, original = struct.unpack(endian + "IIII", header)
        if size > min(original, snaplen, 1 << 20):
            raise ValueError("录制中的包长度无效")
        data = source.read(size)
        if len(data) != size:
            raise ValueError("录制未写完，请停止监控后再导入")
        yield sec + fraction / scale, data


def packets(source):
    """Read classic PCAP with a raw IP link layer, as requested by the mobile app."""
    return pcap_records(source, pcap_format(source))


def game_tcp(ip, port=None):
    ports = GAME_PORTS if port is None else (port,)
    if not ip:
        return
    version = ip[0] >> 4
    if version == 4 and len(ip) >= 20:
        off = (ip[0] & 15) * 4
        end = int.from_bytes(ip[2:4], "big")
        if off < 20 or ip[9] != 6 or int.from_bytes(ip[6:8], "big") & 0x3fff:
            return
        src, dst = ip[12:16], ip[16:20]
    elif version == 6 and len(ip) >= 40:
        off, proto = 40, ip[6]
        end = 40 + int.from_bytes(ip[4:6], "big")
        while proto in (0, 43, 60) and off + 2 <= min(end, len(ip)):
            proto, off = ip[off], off + (1 + ip[off + 1]) * 8
        if proto != 6:
            return
        src, dst = ip[8:24], ip[24:40]
    else:
        return
    if off + 20 > end or end > len(ip):
        return
    sport, dport, seq = struct.unpack_from(">HHI", ip, off)
    length = (ip[off + 12] >> 4) * 4
    if length < 20 or off + length > end or (sport not in ports and dport not in ports):
        return
    incoming = sport in ports
    flow = (dst, dport, src, sport) if incoming else (src, sport, dst, dport)
    return flow, incoming, seq, ip[off + 13], ip[off + length:end]


def decode(source, archive, port=None):
    return decode_records(packets(source), archive, {}, port)


def decode_records(records, archive, sessions, port=None):
    totals = Counter()
    for stamp, ip in records:
        totals["packets"] += 1
        tcp = game_tcp(ip, port)
        if tcp is None:
            continue
        totals["in" if tcp[1] else "out"] += 1
        decode_tcp(tcp, stamp, archive, sessions)
    return totals


def decode_tcp(tcp, stamp, archive, sessions):
    flow, incoming, seq, flags, data = tcp
    syn = bool(flags & 2)
    if flags & 4:
        sessions.pop(flow, None)
        return
    # Client SYN starts a new incarnation even if the local port was reused.
    if flow not in sessions or (syn and not incoming and sessions[flow][0] != seq):
        sessions[flow] = (seq if syn and not incoming else None, SegmentWriter(archive),
                          (Stream(False), Stream(True)))
    _, writer, streams = sessions[flow]
    for kind, body in streams[incoming].feed(seq + syn, data, writer.match.effect):
        writer.append(incoming, kind, body, stamp)


def convert(path, output, anonymous=False):
    with TemporaryDirectory() as work:
        archive = Archive(Path(work) / "capture.sqlite3")
        with closing(archive.db), path.open("rb") as source:
            totals = decode(source, archive)
            print(f"游戏流量 {totals['packets']} 包，卫戍端口发送 {totals['out']} 包、接收 {totals['in']} 包")
            outputs = []
            for (game,) in archive.db.execute("SELECT DISTINCT game FROM segments ORDER BY game").fetchall():
                replay = archive.export(game, anonymous=anonymous)
                if not replay["frames"]:
                    continue
                output.mkdir(parents=True, exist_ok=True)
                dest = output / f"{path.stem}-{game}{'-匿名' if anonymous else ''}.json"
                with dest.open("x", encoding="utf-8") as file:
                    json.dump(replay, file, ensure_ascii=False, separators=(",", ":"))
                outputs.append(dest)
                print(f"{len(replay['frames'])} 帧，地图 {replay.get('stage') or '未记录'} → {dest}")
            if not outputs:
                print("没有可回放的卫戍对局")
            return outputs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcap", type=Path)
    parser.add_argument("--out", type=Path, default=Path("exports"))
    parser.add_argument("--anonymous", action="store_true", help="用座位号和相对开局时间导出")
    args = parser.parse_args()
    try:
        convert(args.pcap, args.out, args.anonymous)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
