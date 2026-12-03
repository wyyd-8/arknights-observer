"""Device workspace. The WebView calls these routes in process; there is no listening HTTP port."""
from collections import OrderedDict
from contextlib import closing, contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import threading
from types import SimpleNamespace
from urllib.parse import urlsplit

lock = threading.RLock()
sync_lock = threading.Lock()
views = OrderedDict()
capture_state = {"state": "idle", "message": "监听未启动", "segment": None, "hint": False}
scanner = threading.local()
recording_name = None
overlay = {}


def init(files, code, art):
    global database
    sys.path.insert(0, str(code))
    os.environ["ARK_REPLAY_ASSETS"] = str(art)
    database = Path(files) / "matches.sqlite3"
    from match_archive import Archive
    a = Archive(database)
    with closing(a.db), a.db:
        a.repair_commissions()
        a.db.execute("""CREATE TABLE IF NOT EXISTS mobile_segments
            (source TEXT, original INTEGER, segment INTEGER, copied INTEGER,
             PRIMARY KEY(source,original))""")
        a.db.execute("CREATE TABLE IF NOT EXISTS mobile_files(source TEXT PRIMARY KEY, consumed INTEGER)")


@contextmanager
def archive():
    from match_archive import Archive
    a = Archive(database, initialize=False)
    with closing(a.db):
        yield a


def recording(active, directory, filename):
    global recording_name
    with lock:
        if recording_name != filename:
            capture_state.update(segment=None, hint=False)
            overlay.clear()
        recording_name = filename
        capture_state["state"] = "running" if active else "idle"
        if not active:
            overlay.clear()
            capture_state.update(message="监听已停止", segment=None, hint=False)
        elif not directory:
            capture_state["message"] = "录制中 · 请连接录制目录以查看实时数据"
        elif not capture_state["segment"]:
            capture_state["message"] = "录制中 · 等待对局"


def enemy_overlay(writer):
    from rulesets import rules
    if not writer:
        return {"status": "等待连接"}
    if writer.terminal:
        return {"status": "已结算"}
    match = writer.match
    number, _, _, rows, phase, _ = match.display_state()
    if not number:
        return {"status": "等待开局"}
    battle = match.battle
    relay = phase == 5
    known = bool(rows) or (phase == 3 and battle.prep_wave_known
                           or phase == 4 and battle.view_seat in battle.instances
                           or relay and battle.report is not None and battle.report.relay_ids is not None)
    names = rules().enemies
    ordered = sorted(rows, key=lambda row: (row[0] or 0, row[3] == 1, -row[2], row[1]))
    return {"status": "建议重连" if writer.needs_reconnect else "录制中", "round": number,
            "relay": relay, "own": match.seat, "total": sum(r[2] for r in rows) if known else None,
            "rows": [[seat, names.get(key, key), count, kind] for seat, key, count, kind in ordered]}


def overlay_json():
    with lock:
        return json.dumps(overlay or {"status": "等待对局"}, ensure_ascii=False)


class PortArchive:
    def __init__(self, key):
        from match_archive import Archive
        self.key = key
        self.stage = Archive(Path(":memory:"))
        self.streams = {}
        self.closed_segments = set()

    def publish(self, target):
        # The scratch archive has deterministic, file-local identifiers. Preserve
        # user edits and tombstones when replaying a file after process death.
        game = None
        for row in self.stage.db.execute("SELECT * FROM segments ORDER BY id"):
            original = row["id"]
            known = target.execute("SELECT segment,copied FROM mobile_segments WHERE source=? AND original=?",
                                   (self.key, original)).fetchone()
            if not known:
                cols = ("start","last","first_round","last_round","terminal","mode","signature","version")
                game = target.execute(f"INSERT INTO segments ({','.join(cols)}) VALUES (?,?,?,?,?,?,?,?)",
                                      tuple(row[k] for k in cols)).lastrowid
                root = target.execute("""SELECT s.game FROM mobile_segments m JOIN segments s ON s.id=m.segment
                    WHERE source=? AND original=?""", (self.key, row["game"])).fetchone()
                target.execute("UPDATE segments SET game=? WHERE id=?", (root[0] if root else game, game))
                target.execute("INSERT INTO mobile_segments VALUES (?,?,?,0)", (self.key, original, game))
                copied = 0
            else:
                game, copied = known
                if not target.execute("SELECT 1 FROM segments WHERE id=?", (game,)).fetchone():
                    game = None
                    continue
            rows = self.stage.db.execute("""SELECT id,stamp,incoming,kind,body,event FROM packets
                WHERE segment=? AND id>? ORDER BY id""", (original,copied))
            newest = copied
            for packet in rows:
                newest = packet[0]
                target.execute("INSERT INTO packets(segment,stamp,incoming,kind,body,event) VALUES(?,?,?,?,?,?)",
                               (game, *packet[1:]))
            if newest > copied:
                target.execute("UPDATE mobile_segments SET copied=? WHERE source=? AND original=?",
                               (newest,self.key,original))
                stored = target.execute("SELECT coalesce(checked,0) AS checked FROM segments WHERE id=?", (game,)).fetchone()
                if stored["checked"] < 2 and row["game"] != original:
                    root = target.execute("""SELECT s.game FROM mobile_segments m JOIN segments s ON s.id=m.segment
                        WHERE source=? AND original=?""", (self.key, row["game"])).fetchone()
                    if root:
                        target.execute("UPDATE segments SET game=? WHERE id=?", (root[0],game))
                elif stored["checked"] == 0 and row["checked"] and (row["first_round"] or 0) > 1:
                    self.join_preceding_recording(target, row, game)
                target.execute("""UPDATE segments SET last=?,first_round=?,last_round=?,terminal=?,mode=?,
                    signature=?,checked=max(coalesce(checked,0),?) WHERE id=?""", (*[row[k] for k in
                    ("last","first_round","last_round","terminal","mode","signature","checked")], game))
        return game

    def join_preceding_recording(self, target, row, segment):
        from battle import health
        from match_archive import agrees, fingerprint
        prior = target.execute("""SELECT * FROM segments WHERE id<>? AND last<=?
            ORDER BY last DESC,id DESC LIMIT 1""", (segment,row["start"])).fetchone()
        if not prior or prior["terminal"] or not prior["signature"] or not (0 < (prior["last_round"] or 0) <= row["first_round"]):
            return
        for (body,) in self.stage.db.execute("""SELECT body FROM packets WHERE segment=?
                AND incoming=1 AND kind=302 ORDER BY id""", (row["id"],)):
            if len(body) < 13 or body[1] not in (2,3,4,6):
                continue
            sig = fingerprint(body, health(body,11))
            if sig["pieces"]:
                sig["players"] = json.loads(row["signature"]).get("players")
                if agrees(json.loads(prior["signature"]), json.loads(json.dumps(sig))):
                    target.execute("UPDATE segments SET game=? WHERE id=?", (prior["game"],segment))
                break


class FileTail:
    def __init__(self, source):
        from mobile_capture import GameConnections
        self.connections = GameConnections()
        self.source = source
        self.offset = 24
        self.ports = {}

    def close(self):
        for port in self.ports.values():
            port.stage.db.close()

    def feed(self, stamp, tcp):
        from mobile_capture import decode_tcp
        port = tcp[0][-1]
        if port not in self.ports:
            # Keep the original 6101 packet/segment ordinals, including deleted records.
            key = self.source if port == 6101 else f"{self.source}:{port}"
            self.ports[port] = PortArchive(key)
        archive = self.ports[port]
        decode_tcp(tcp, stamp, archive.stage, archive.streams)
        # A server FIN ends incoming enemy updates. Keep the archived segment,
        # but stop advertising its last round as live while back in the lobby.
        flow, incoming, _, flags, _ = tcp
        if incoming and flags & 1 and flow in archive.streams:
            _, writer, _ = archive.streams[flow]
            if writer.segment:
                archive.closed_segments.add(writer.segment)

    def publish(self, target):
        latest = None
        for archive in self.ports.values():
            segment = archive.publish(target)
            if segment is None:
                continue
            stamp = target.execute("SELECT last FROM segments WHERE id=?", (segment,)).fetchone()[0]
            if latest is None or stamp > latest[0]:
                original = target.execute("SELECT original FROM mobile_segments WHERE source=? AND segment=?",
                                          (archive.key,segment)).fetchone()[0]
                writer = next((w for _,w,_ in archive.streams.values() if w.segment == original), None)
                latest = (stamp, segment, writer, original in archive.closed_segments)
        return latest


def sync_file(fd, live=False):
    """Resume at complete PCAP records; persist the packet rows and cursor together."""
    from mobile_capture import pcap_format, pcap_records
    with os.fdopen(fd, "rb") as source, sync_lock, archive() as dest:
        size = os.fstat(source.fileno()).st_size
        if live and size < 40:
            return "等待首个数据包"
        layout = pcap_format(source)
        try:
            next(pcap_records(source, layout))
        except (ValueError, StopIteration):
            if live:
                return "等待首个完整数据包"
            raise ValueError("录制中没有完整数据包")
        first_end = source.tell()
        source.seek(0)
        key = hashlib.sha256(source.read(first_end)).hexdigest()
        # Earlier cursors covered only fixed ports; rerun discovery once for old files.
        cursor_key = key + ":protocol-v1"
        previous = dest.db.execute("SELECT consumed FROM mobile_files WHERE source=?", (cursor_key,)).fetchone()
        tail = getattr(scanner, "tail", None)
        if previous and previous[0] == size and (not live or (tail and tail.source == key and tail.offset == size
                                                               and capture_state["segment"])):
            return "此录制已同步"
        if tail is None or tail.source != key or tail.offset > size:
            if tail:
                tail.close()
            scanner.tail = tail = FileTail(key)
        source.seek(tail.offset)
        try:
            records = pcap_records(source, layout)
            while source.tell() < size:
                try:
                    stamp, ip = next(records)
                except (ValueError, StopIteration):
                    if live:
                        break
                    raise
                for seen, tcp in tail.connections.feed(source, layout, tail.offset, stamp, ip):
                    tail.feed(seen, tcp)
                tail.offset = source.tell()
            with dest.db:
                dest.db.execute("BEGIN IMMEDIATE")
                latest = tail.publish(dest.db)
                dest.db.execute("INSERT OR REPLACE INTO mobile_files VALUES(?,?)", (cursor_key,tail.offset))
        except Exception:
            tail.close()
            scanner.tail = None
            raise
        if live and latest:
            _, segment, writer, closed = latest
            with lock:
                overlay.clear()
                overlay.update(enemy_overlay(None if closed and writer and not writer.terminal else writer))
                capture_state.update(segment=segment, hint=bool(writer and writer.needs_reconnect),
                    message=f"录制中 · 第 {writer.round} 回合" if writer and writer.round else "录制中 · 已收到开局资料")
        return "对局已同步" if latest else "尚未识别到卫戍对局"


def open_replay(game):
    from operation_replay import replay_routes
    key = hashlib.sha256(json.dumps(game, ensure_ascii=False).encode()).hexdigest()[:24]
    with lock:
        if key not in views:
            views[key] = replay_routes(game)
        views.move_to_end(key)
        while len(views) > 3:
            views.popitem(last=False)
    return f"https://{key}.replay.invalid/"


class Reply:
    def reply(self, value, mime="application/json", status=200, filename=None):
        from observer_service import json_bytes
        self.result = (status, mime, value if isinstance(value, bytes) else json_bytes(value))

    def send_bytes(self, data, mime):
        self.reply(data, mime)

    def send_error(self, status, *args):
        self.reply(b"", "text/plain", status)


def request(host, path, method="GET", body=""):
    from observer_service import Handler
    from operation_replay import ReplayServer
    call = Reply()
    call.path = path
    call.headers = {"Host":"127.0.0.1:0", "Origin":"http://127.0.0.1:0"}
    try:
        if host == "observer.invalid":
            if urlsplit(path).path in {"/api/start","/api/stop","/api/shutdown","/api/worker","/api/update"}:
                raise ValueError("此操作需由 Android 应用处理")
            capture = SimpleNamespace(snapshot=lambda: capture_state.copy())
            call.server = SimpleNamespace(server_port=0, archive=archive, capture=capture, open_replay=open_replay)
            data = body.encode()
            call.rfile = io.BytesIO(data)
            call.headers["Content-Length"] = str(len(data))
            Handler.dispatch(call, method == "POST")
        elif host.endswith(".replay.invalid") and method == "GET":
            with lock:
                call.routes = views[host.split(".")[0]]
            call.server = SimpleNamespace(server_port=0)
            ReplayServer.do_GET(call)
        else:
            call.send_error(403)
    except Exception as exc:
        call.reply({"error": str(exc)}, status=400)
    return call.result
