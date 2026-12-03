"""Passive IPv4 capture for the local Arknights process on Windows."""

import ctypes as C
from collections import deque
from ctypes import wintypes as W
from contextlib import ExitStack
from queue import Empty
import select
import socket
import struct
import time

from battle import player_sections
from protocol import Stream
from match_archive import ARCHIVE, Archive, SegmentWriter, write_sidecars
from packet_monitor import packet_stream

PORT = 6101
KERNEL = C.WinDLL("kernel32", use_last_error=True)
IPHLP = C.WinDLL("iphlpapi")
KERNEL.CreateToolhelp32Snapshot.restype = W.HANDLE


class ProcessEntry(C.Structure):
    _fields_ = [
        ("size", W.DWORD),
        ("usage", W.DWORD),
        ("pid", W.DWORD),
        ("heap", C.c_size_t),
        ("module", W.DWORD),
        ("threads", W.DWORD),
        ("parent", W.DWORD),
        ("priority", W.LONG),
        ("flags", W.DWORD),
        ("exe", W.WCHAR * 260),
    ]


def processes():
    handle = KERNEL.CreateToolhelp32Snapshot(2, 0)
    if handle == C.c_void_p(-1).value:
        raise C.WinError(C.get_last_error())
    result = {}
    entry = ProcessEntry()
    entry.size = C.sizeof(entry)
    try:
        found = KERNEL.Process32FirstW(W.HANDLE(handle), C.byref(entry))
        while found:
            name = entry.exe.lower()
            if name in ("arknights.exe", "sing-box.exe"):
                result[entry.pid] = name
            found = KERNEL.Process32NextW(W.HANDLE(handle), C.byref(entry))
    finally:
        KERNEL.CloseHandle(W.HANDLE(handle))
    return result


def connections(port=PORT):
    owners = processes()
    size = W.ULONG()
    fn = IPHLP.GetExtendedTcpTable
    buf = None
    while True:
        result = fn(buf, C.byref(size), False, socket.AF_INET, 5, 0)
        if result != 122:
            break
        buf = C.create_string_buffer(size.value)
    if result:
        raise C.WinError(result)
    game, relay = [], []
    raw = buf.raw
    for i in range(struct.unpack_from("<I", raw)[0]):
        p = 4 + i * 24
        state, local, sport, remote, dport, pid = struct.unpack_from(
            "<I4s4s4s4sI", raw, p
        )
        if state not in (3, 5) or pid not in owners or int.from_bytes(dport[:2], "big") != port:
            continue
        flow = (local, int.from_bytes(sport[:2], "big"), remote, port)
        (game if owners[pid] == "arknights.exe" else relay).append(flow)
    return {
        flow: [flow]
        + [
            r
            for r in relay
            if r[2:] == flow[2:]
            and sum(g[2:] == r[2:] for g in game) == 1
            and sum(s[2:] == r[2:] for s in relay) == 1
        ]
        for flow in game
    }


def segment(ip, port=PORT):
    if len(ip) < 40 or ip[0] >> 4 != 4 or ip[9] != 6:
        return
    start = (ip[0] & 15) * 4
    length = int.from_bytes(ip[2:4], "big")
    if (
        start < 20
        or start + 20 > length
        or length > len(ip)
        or int.from_bytes(ip[6:8], "big") & 0x3FFF
    ):
        return
    sport, dport, seq = struct.unpack_from(">HHI", ip, start)
    header = (ip[start + 12] >> 4) * 4
    if header < 20 or start + header >= length:
        return
    if dport == port:
        return (
            (ip[12:16], sport, ip[16:20], dport),
            False,
            seq,
            ip[start + header : length],
        )
    if sport == port:
        return (
            (ip[16:20], dport, ip[12:16], sport),
            True,
            seq,
            ip[start + header : length],
        )


def capture_events(stop, port=PORT):
    """Yield connection tables, acquisition status and TCP payloads for game flows."""
    sockets = {}
    candidates = set()
    table = {}
    poll = 0
    capture = ExitStack()
    native = None
    native_error = ""
    retry_native = 0
    # The server can send the player profiles before the next process-table poll.
    pending = deque(maxlen=2048)
    try:
        while not stop.is_set():
            now = time.monotonic()
            if now >= poll:
                poll = now + 0.6
                if native is None and now >= retry_native:
                    try:
                        native = capture.enter_context(packet_stream(port))
                    except (OSError, AttributeError) as exc:
                        native_error = str(exc)
                        retry_native = now + 5
                latest = connections(port)
                if latest != table:
                    table = latest
                    candidates = {flow for group in table.values() for flow in group}
                    yield "connections", table
                for _ in range(len(pending)):
                    seen, pkt = pending.popleft()
                    if now - seen > 5:
                        continue
                    if pkt[0] in candidates:
                        yield "segment", pkt
                    else:
                        pending.append((seen, pkt))
                addresses = {f[0] for f in candidates}
                for ip in set(sockets) - addresses:
                    sockets.pop(ip).close()
                errors = []
                for ip in addresses - set(sockets):
                    sock = None
                    try:
                        sock = socket.socket(
                            socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_IP
                        )
                        sock.bind((socket.inet_ntoa(ip), 0))
                        sock.ioctl(
                            socket.SIO_RCVALL, 3
                        )  # RCVALL_IPLEVEL, non-promiscuous
                        sock.setblocking(False)
                        sockets[ip] = sock
                    except OSError as exc:
                        errors.append(str(exc))
                        if sock:
                            sock.close()
                if not table:
                    source = ("网卡监听已就绪 · 等待对局连接" if native is not None else
                              "网卡监听不可用 · 等待连接后启用套接字")
                elif not sockets and native is None:
                    source = "采集未启动 · " + " / ".join(filter(None, [native_error, *errors]))
                else:
                    source = "网卡" if native is not None else "套接字"
                yield "source", source
            if not sockets and native is None:
                stop.wait(0.2)
                continue
            batch = []
            if native is not None:
                try:
                    batch.append(native.get(timeout=0.05))
                    for _ in range(255):
                        batch.append(native.get_nowait())
                except Empty:
                    pass
            ready = (
                select.select(
                    list(sockets.values()), [], [], 0 if native is not None else 0.15
                )[0]
                if sockets
                else []
            )
            for sock in ready:
                try:
                    for _ in range(64):
                        batch.append(sock.recv(65535))
                except BlockingIOError:
                    pass
            for raw in batch:
                pkt = segment(raw, port)
                if pkt and pkt[0] in candidates:
                    yield "segment", pkt
                elif pkt:
                    pending.append((time.monotonic(), pkt))
    finally:
        capture.close()
        for sock in sockets.values():
            sock.close()


def listen(stop, publish):
    streams = {}
    selected = {}
    active = None
    candidates = []
    packets = [0, 0]
    frames = [0, 0]
    last_status = None
    opening = None
    reconnect_hint = False
    with ExitStack() as cleanup:
        archive = Archive()
        cleanup.callback(archive.db.close)
        writer = SegmentWriter(archive)
        events = capture_events(stop)
        cleanup.callback(events.close)
        for event, value in events:
            if event == "connections":
                game = active if active in value else next(iter(value), None)
                if game != active:
                    writer.reset()
                    opening = None
                    if reconnect_hint:
                        publish("reconnect_hint", False)
                        reconnect_hint = False
                    active = game
                    selected.clear()
                    streams.clear()
                    packets[:] = frames[:] = [0, 0]
                    publish("connection", None)
                candidates = value.get(game, [])
                for key in list(streams):
                    if key[0] not in candidates:
                        del streams[key]
                for direction in list(selected):
                    if selected[direction] not in candidates:
                        del selected[direction]
                        packets[direction] = frames[direction] = 0
            elif event == "source":
                status = value or "等待卫戍协议对局"
                if value in ("网卡", "套接字"):
                    status = f"后台记录中 · R{writer.round}" if writer.round else "已识别对局连接"
                    if writer.map_id:
                        status += f" · 已收到地图 {writer.map_id}"
                    elif writer.round:
                        status += " · 缺少地图记录"
                    else:
                        status += " · 等待开局资料"
                if status != last_status:
                    last_status = status
                    publish("status", status)
            elif event == "segment":
                flow, incoming, seq, data = value
                alternate = incoming in selected and selected[incoming] != flow
                if flow not in candidates or (alternate and (not incoming or writer.opening_complete)):
                    continue
                key = (flow, incoming)
                if not alternate:
                    packets[incoming] += 1
                stream = streams.get(key)
                if stream is None:
                    stream = streams[key] = Stream(incoming)
                for kind, body in stream.feed(seq, data, writer.match.effect):
                    if alternate and kind != 0x12C:
                        continue
                    if incoming and kind == 0x12C:
                        if body == opening:
                            continue
                        if any(player_sections(body)):
                            opening = body
                        elif alternate or opening is not None:
                            continue
                    if incoming not in selected:
                        selected[incoming] = flow
                    frames[incoming] += 1
                    stamp = time.time()
                    previous = writer.segment
                    result = writer.append(incoming, kind, body, stamp)
                    if result and previous != writer.segment and kind != 0x12C:
                        opening = None
                    needs_hint = writer.needs_reconnect
                    if needs_hint != reconnect_hint:
                        publish("reconnect_hint", needs_hint)
                        reconnect_hint = needs_hint
                    if result and (result[2] or previous != writer.segment or kind in (0x12C,0x12E)):
                        if result[2]:
                            try:
                                write_sidecars(result[2], writer.start, ARCHIVE.parent.parent)
                            except OSError as exc:
                                publish("status", f"对局已保存，附加日志写入失败 · {exc}")
                        publish("archived", result)
