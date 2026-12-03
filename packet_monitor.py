"""Read TCP packets from a private Windows Packet Monitor streaming session."""

import ctypes as C
from contextlib import ExitStack, contextmanager
from queue import Full, Queue
from uuid import uuid4


class Constraint(C.Structure):
    _fields_ = [
        ("name", C.c_wchar * 64),
        ("fields", C.c_uint32),
        ("macs", C.c_ubyte * 12),
        ("vlan", C.c_uint16),
        ("ether", C.c_uint16),
        ("dscp", C.c_uint16),
        ("protocol", C.c_ubyte),
        ("ips", C.c_uint64 * 4),
        ("prefixes", C.c_ubyte * 2),
        ("port1", C.c_uint16),
        ("port2", C.c_uint16),
        ("flags", C.c_ubyte),
        ("encap", C.c_uint32),
        ("vxlan", C.c_uint16),
        ("counts", C.c_uint64 * 2),
    ]


class Descriptor(C.Structure):
    _fields_ = [("data", C.c_void_p)] + [
        (k, C.c_uint32)
        for k in ("size", "metadata", "offset", "length", "missed_write", "missed_read")
    ]


Callback = C.WINFUNCTYPE(None, C.c_void_p, C.POINTER(Descriptor))


class Configuration(C.Structure):
    _fields_ = [
        ("context", C.c_void_p),
        ("event", C.c_void_p),
        ("receive", Callback),
        ("buffers", C.c_uint16),
        ("snaplen", C.c_uint16),
    ]


def ipv4_packet(link, packet):
    if link == 3:  # IP
        return packet
    if link == 1:  # Ethernet, optionally VLAN-tagged
        at = 12
        while packet[at : at + 2] in (b"\x81\x00", b"\x88\xa8"):
            at += 4
        if packet[at : at + 2] == b"\x08\x00":
            return packet[at + 2 :]
    if link == 2 and len(packet) >= 24:  # Native Wi-Fi data, then LLC/SNAP
        fc = int.from_bytes(packet[:2], "little")
        if fc & 0x0C == 8:
            at = 24 + (6 if fc & 0x300 == 0x300 else 0)
            if fc & 0x80:
                at += 2 + (4 if fc & 0x8000 else 0)
            if packet[at : at + 8] == bytes.fromhex("aa aa 03 00 00 00 08 00"):
                return packet[at + 8 :]
    return b""


@contextmanager
def packet_stream(port):
    api = C.WinDLL("pktmonapi.dll", winmode=0x800)
    packets = Queue(maxsize=2048)

    def checked(name, *args):
        result = getattr(api, "PacketMonitor" + name)(*args)
        if result < 0:
            raise OSError(f"PacketMonitor{name} (0x{result & 0xffffffff:08X})")

    @Callback
    def receive(_, ptr):
        desc = ptr.contents
        if (
            not desc.data
            or desc.metadata + 16 > desc.size
            or desc.offset + desc.length > desc.size
            or desc.length > 9000
        ):
            return
        link = C.c_uint16.from_address(desc.data + desc.metadata + 14).value
        packet = ipv4_packet(link, C.string_at(desc.data + desc.offset, desc.length))
        if packet:
            try:
                packets.put_nowait(packet)
            except Full:
                pass

    handle, session, stream = (C.c_void_p() for _ in range(3))
    cfg = Configuration(None, None, receive, 4, 9000)
    with ExitStack() as cleanup:
        checked("Initialize", 0x10000, None, C.byref(handle))
        cleanup.callback(api.PacketMonitorUninitialize, handle)
        checked("CreateLiveSession", handle, f"Arknights-{uuid4()}", C.byref(session))
        cleanup.callback(api.PacketMonitorCloseSessionHandle, session)
        constraints = ((11, "port1"), (12, "port2")) if port is not None else ((None, "TCP"),)
        for bit, field in constraints:
            rule = Constraint(name=field, fields=1 << 5, protocol=6)
            if bit is not None:
                rule.fields |= 1 << bit
                setattr(rule, field, port)
            checked("AddCaptureConstraint", session, C.byref(rule))
        checked("CreateRealtimeStream", handle, C.byref(cfg), C.byref(stream))
        cleanup.callback(api.PacketMonitorCloseRealtimeStream, stream)
        checked("AttachOutputToSession", session, stream)
        checked("SetSessionActive", session, 1)
        cleanup.callback(api.PacketMonitorSetSessionActive, session, 0)
        yield packets
