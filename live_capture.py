"""Passive IPv4 capture for the local Arknights process on Windows."""

import ctypes as C
from collections import Counter, OrderedDict, deque
from ctypes import wintypes as W
from contextlib import ExitStack, closing
from queue import Empty
import select
import socket
import struct
import time

from battle import player_sections
from protocol import Stream, game_evidence
from match_archive import ARCHIVE, Archive, SegmentWriter, write_sidecars
from packet_monitor import packet_stream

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


def connections(port=None):
    owners = processes()
    if "arknights.exe" not in owners.values():
        return {}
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
        remote_port = int.from_bytes(dport[:2], "big")
        if state not in (3, 4, 5) or pid not in owners or (port is not None and remote_port != port):
            continue
        flow = (local, int.from_bytes(sport[:2], "big"), remote, remote_port)
        (game if owners[pid] == "arknights.exe" else relay).append(flow)
    game_counts = Counter(flow[2:] for flow in game)
    relay_counts = Counter(flow[2:] for flow in relay)
    aliases = {flow[2:]: flow for flow in relay if game_counts[flow[2:]] == relay_counts[flow[2:]] == 1}
    return {flow: [flow, aliases[flow[2:]]] if flow[2:] in aliases else [flow] for flow in game}


def segment(ip):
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
    return (ip[12:16], sport, ip[16:20], dport), seq + bool(ip[start+13] & 2), ip[start + header:length]


def _owned_events(stop, port):
    """Orient TCP payloads using Windows process ownership, including the first table poll."""
    sockets = {}
    paths = {}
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
                    paths = {}
                    for group in table.values():
                        for flow in group:
                            paths[flow] = flow, False
                            paths[flow[2:] + flow[:2]] = flow, True
                    yield "connections", table
                for _ in range(len(pending)):
                    seen, stamp, pkt = pending.popleft()
                    if now - seen > 5:
                        continue
                    if pkt[0] in paths:
                        yield "segment", (*paths[pkt[0]], *pkt[1:], stamp)
                    else:
                        pending.append((seen, stamp, pkt))
                addresses = {flow[0] for group in table.values() for flow in group}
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
                pkt = segment(raw)
                if pkt and pkt[0] in paths:
                    yield "segment", (*paths[pkt[0]], *pkt[1:], time.time())
                elif pkt:
                    pending.append((time.monotonic(), time.time(), pkt))
    finally:
        capture.close()
        for sock in sockets.values():
            sock.close()


class MatchProbe:
    """Hold only a bounded prefix until the server identifies the match."""
    def __init__(self):
        self.prefix = deque()
        self.size = 0
        self.streams = {}

    def add(self, packet):
        flow, incoming, seq, data, stamp = packet
        self.prefix.append(packet)
        self.size += len(data)
        # PktMon can report one packet at several layers on both game and relay paths.
        # A four-player opening alone was over 530 KiB before the first proof arrived.
        while self.size > 2 * 1024 * 1024 or len(self.prefix) > 4096 or stamp - self.prefix[0][-1] > 30:
            self.size -= len(self.prefix.popleft()[3])
        if not incoming:
            return False
        if flow not in self.streams:
            self.streams[flow] = Stream(True)
        stream = self.streams[flow]
        frames = stream.feed(seq, data)
        if sum(map(len, stream.pending.values())) > 262144:
            del self.streams[flow]
        return any(game_evidence(kind, body) for kind, body in frames)


def capture_events(stop, port=None):
    """Expose only process-owned paths confirmed by a valid game opening or phase."""
    owners = {}
    groups = {}
    confirmed = {}
    probes = OrderedDict()
    with closing(_owned_events(stop, port)) as events:
        for event, value in events:
            if event == "connections":
                groups = value
                owners = {flow: game for game, paths in groups.items() for flow in paths}
                for game in list(probes):
                    if game not in groups:
                        del probes[game]
                    else:
                        probe = probes[game]
                        for path in probe.streams.keys() - set(groups[game]):
                            del probe.streams[path]
                        if any(owners.get(pkt[0]) != game for pkt in probe.prefix):
                            probe.prefix = deque(pkt for pkt in probe.prefix if owners.get(pkt[0]) == game)
                            probe.size = sum(len(pkt[3]) for pkt in probe.prefix)
                latest = {game: groups[game] for game in confirmed if game in groups}
                if confirmed != latest:
                    confirmed = latest
                    yield "connections", dict(confirmed)
            elif event == "source":
                if value in ("网卡", "套接字") and not confirmed:
                    value += "监听已就绪 · 等待卫戍对局消息"
                yield event, value
            else:
                game = owners[value[0]]
                if game in confirmed:
                    yield event, value
                    continue
                if game not in probes:
                    probes[game] = MatchProbe()
                    if len(probes) > 64:
                        probes.popitem(last=False)
                probes.move_to_end(game)
                probe = probes[game]
                if probe.add(value):
                    confirmed[game] = groups[game]
                    yield "connections", dict(confirmed)
                    yield "server_path", value[0]
                    yield from (("segment", packet) for packet in probe.prefix)
                    del probes[game]


class MatchSession:
    def __init__(self, archive):
        self.writer = SegmentWriter(archive)
        self.streams = {}
        self.selected = {}
        self.opening = None

    def update_paths(self, paths):
        self.streams = {key: stream for key, stream in self.streams.items() if key[0] in paths}
        self.selected = {direction: path for direction, path in self.selected.items() if path in paths}

    def append(self, flow, incoming, seq, data, stamp):
        writer = self.writer
        alternate = incoming in self.selected and self.selected[incoming] != flow
        if alternate and (not incoming or writer.opening_complete):
            return
        key = flow, incoming
        if key not in self.streams:
            self.streams[key] = Stream(incoming)
        for kind, body in self.streams[key].feed(seq, data, writer.match.effect):
            if not (0x12C <= kind <= 0x178 or (not incoming and kind == 5)):
                continue
            if alternate and kind != 0x12C:
                continue
            if incoming and kind == 0x12C:
                if body == self.opening:
                    continue
                if any(player_sections(body)):
                    self.opening = body
                elif alternate or self.opening is not None:
                    continue
            self.selected.setdefault(incoming, flow)
            previous = writer.segment
            result = writer.append(incoming, kind, body, stamp)
            if result and previous != writer.segment and kind != 0x12C:
                self.opening = None
            if result and (result[2] or previous != writer.segment or kind in (0x12C, 0x12E)):
                yield result


def listen(stop, publish):
    sessions = {}
    owners = {}
    active = None
    last_status = None
    reconnect_hint = False
    archive = Archive()
    with closing(archive.db), closing(capture_events(stop)) as events:
        for event, value in events:
            if event == "connections":
                owners = {flow: game for game, paths in value.items() for flow in paths}
                for game in sessions.keys() - value.keys():
                    del sessions[game]
                for game, paths in value.items():
                    if game not in sessions:
                        sessions[game] = MatchSession(archive)
                    sessions[game].update_paths(paths)
                # The newest verified connection drives the live window during handover.
                latest = next(reversed(value), None)
                if latest != active:
                    active = latest
                    publish("connection", None)
                    if active is not None and sessions[active].writer.segment:
                        publish("archived", (sessions[active].writer.segment, None, None))
            elif event == "server_path":
                sessions[owners[value]].selected[True] = value
            elif event == "source":
                status = value
                if active is not None and value in ("网卡", "套接字"):
                    writer = sessions[active].writer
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
            else:
                game = owners[value[0]]
                session = sessions[game]
                for result in session.append(*value):
                    if result[2]:
                        try:
                            write_sidecars(result[2], session.writer.start, ARCHIVE.parent.parent)
                        except OSError as exc:
                            publish("status", f"对局已保存，附加日志写入失败 · {exc}")
                    if game == active:
                        publish("archived", result)
            needs_hint = active is not None and sessions[active].writer.needs_reconnect
            if needs_hint != reconnect_hint:
                publish("reconnect_hint", needs_hint)
                reconnect_hint = needs_hint
