"""Append-only match segments shared by the live monitor and the replay exporter."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3

from app_updates import portable_root
from rulesets import use_ruleset
from battle import health, player_profiles, player_sections
from battle_review import frame_actions
from protocol import LEGACY_RULESET_VERSION, RULESET_VERSION, Match, ROOT, STAGE, phase_boards, phase_bonds, player_bond_states, reconnect_snapshot, roster, shop, wire_keys

ARCHIVE = (portable_root(ROOT) or ROOT) / "captures" / "对局" / "观察记录.sqlite3"
TZ = timezone(timedelta(hours=8))
BOARD_ACTIONS = ("移动\t", "换位\t", "转向\t", "阵容更新\t")
SEGMENT_COLUMNS = """(id INTEGER PRIMARY KEY AUTOINCREMENT, game INTEGER, start REAL, last REAL,
    first_round INTEGER, last_round INTEGER, terminal INTEGER DEFAULT 0,
    mode TEXT DEFAULT '', signature TEXT, checked INTEGER DEFAULT 0)"""

# Display names from this season's config.modes. Keep the archive usable offline.
MODE_LABELS = {
    b"mode_training_2": "卫戍对局 · 入门协议",
    b"mode_multi_funny": "群体模拟 · 标准模拟",
    b"mode_multi_normal": "群体模拟 · 险境模拟",
    b"mode_multi_hard": "群体模拟 · 绝境模拟",
    b"mode_multi_abyss": "群体模拟 · 终极模拟",
    b"mode_single_funny": "独立模拟 · 极速模拟",
    **{f"mode_single_{n}".encode(): f"独立模拟 · 规程等级{n}" for n in range(1, 21)},
}


def opening_mode(body):
    size = int.from_bytes(body[:2], "big")
    token = body[2:2+size]
    if len(token) != size:
        return ""
    if token in MODE_LABELS:
        return MODE_LABELS[token]
    if token.startswith(b"mode_multi"):
        return "群体模拟"
    if token.startswith((b"mode_single", b"mode_solo")):
        return "独立模拟"
    return ""


def write_sidecars(event, segment_start, folder):
    """Preserve the monitor's standalone movement and bond logs while browsing history."""
    stamp, number, _, _, lines, snap, _, _, _, players, own, by_seat, _ = event
    moment = datetime.fromtimestamp(stamp, TZ).isoformat()
    prefix = datetime.fromtimestamp(segment_start, TZ).strftime("%Y%m%d-%H%M%S-%f")
    def append(label, row):
        with (folder / f"{label}-{prefix}.jsonl").open("a", encoding="utf8") as stream:
            stream.write(json.dumps(row,ensure_ascii=False)+"\n")
    moves = [line for line in lines if line.startswith(BOARD_ACTIONS)]
    if moves:
        append("移动", {"时间":moment,"回合":number,"座位":own,"操作":moves})
    if snap:
        for seat, states in by_seat.items():
            name = players[seat-1] if players else f"{seat} 号位" + ("（我）" if seat==own else "")
            bonds = None if states is None else {n:{"激活":bool(a),"层数":s,"人数":m} for n,(a,s,m) in states.items()}
            append("盟约", {"时间":moment,"回合":snap[0],"阶段":snap[1],"座位":seat,"玩家":name,"盟约":bonds})


def decode_event(match, incoming, kind, body, stamp):
    before = match.display_state()
    lines = match.handle(incoming, kind, body, stamp)
    after = match.display_state()
    if before != after or lines or match.bond_event or match.battle.events or match.review.event:
        return (stamp, *after[:3], lines, match.bond_event, *after[3:5], match.battle.events,
                after[5], match.seat, match.bonds_by_seat, match.review.event)


def fingerprint(body, hp):
    pieces = []
    for seat, entry in phase_boards(body, hp).items():
        if entry:
            state = memoryview(body)[entry[0]:]
            owned = roster(state, shop(state)[3])
            if owned:
                pieces.extend((seat, uid, item) for uid, item in owned[0].items())
    return {"hp": hp, "pieces": pieces}


def agrees(left, right):
    if left.get("players") and right.get("players") and left["players"] != right["players"]:
        return False
    a, b = (set(map(tuple, side["pieces"])) for side in (left, right))
    shared = a & b
    required = 4 if left.get("players") and right.get("players") else 8
    return (left["hp"] == right["hp"] and len(shared) >= required
            and len(shared) * 2 >= max(len(a), len(b))
            and (len(left["hp"]) == 1 or len({seat for seat, _, _ in shared}) >= 2))


class Archive:
    def __init__(self, path=ARCHIVE, *, initialize=True):
        if initialize:
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        if not initialize:
            return
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(f"""
            CREATE TABLE IF NOT EXISTS segments{SEGMENT_COLUMNS};
            CREATE TABLE IF NOT EXISTS packets(
                id INTEGER PRIMARY KEY, segment INTEGER, stamp REAL, incoming INTEGER,
                kind INTEGER, body BLOB, event TEXT);
            CREATE INDEX IF NOT EXISTS packet_segment ON packets(segment,id);
            CREATE INDEX IF NOT EXISTS segment_game ON segments(game,id);
            CREATE INDEX IF NOT EXISTS opening_segment ON packets(segment) WHERE incoming=1 AND kind=300;
        """)
        # Shared links and open tabs identify a match by its first segment ID.
        # Older databases could reuse that ID after deleting the newest match.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            schema = self.db.execute("SELECT sql FROM sqlite_master WHERE name='segments'").fetchone()[0]
            if "AUTOINCREMENT" not in schema.upper():
                self.db.execute(f"CREATE TABLE segments_new{SEGMENT_COLUMNS}")
                self.db.execute("INSERT INTO segments_new SELECT * FROM segments")
                self.db.execute("DROP TABLE segments")
                self.db.execute("ALTER TABLE segments_new RENAME TO segments")
                self.db.execute("CREATE INDEX segment_game ON segments(game,id)")
            columns = {r["name"] for r in self.db.execute("PRAGMA table_info(segments)")}
            if "display_name" not in columns:
                self.db.execute("ALTER TABLE segments ADD COLUMN display_name TEXT NOT NULL DEFAULT ''")
            if "version" not in columns:
                self.db.execute(f"ALTER TABLE segments ADD COLUMN version TEXT NOT NULL DEFAULT '{LEGACY_RULESET_VERSION}'")
        # Older recorders kept only the mode family in this column.
        with self.db:
            for segment, body in self.db.execute("""SELECT p.segment,p.body FROM packets p
                    JOIN segments s ON s.id=p.segment WHERE p.incoming=1 AND p.kind=300
                    AND instr(s.mode,' · ')=0 ORDER BY p.segment,p.id""").fetchall():
                label = opening_mode(body)
                if " · " in label:
                    self.db.execute("UPDATE segments SET mode=? WHERE id=?", (label, segment))
        self.repair_bond_snapshots()
        self.repair_terminal_bonds()
        self.repair_boss_reviews()

    def repair_boss_reviews(self):
        """Restore historical R9 reviews and damage sent after the terminal phase."""
        segments = {r[0] for r in self.db.execute("""SELECT DISTINCT segment FROM packets
            WHERE incoming=1 AND kind=302 AND substr(body,2,2)=x'0609'
            AND json_extract(event,'$[12]') IS NULL""")}
        for segment, end_id in self.db.execute("""SELECT segment,id FROM packets
                WHERE incoming=1 AND kind=302 AND substr(body,2,1)=x'07'"""):
            late = self.db.execute("""SELECT body FROM packets WHERE segment=? AND id>?
                AND incoming=0 AND kind=341 AND json_extract(event,'$[12]') IS NULL""", (segment,end_id))
            if any(op == 3 for (body,) in late for op, _ in frame_actions(body, 7)):
                segments.add(segment)
        for segment in segments:
            with use_ruleset(self.read_version(segment)):
                match = Match()
                with self.db:
                    for ident, inc, kind, body, stamp, raw in self.db.execute(
                            "SELECT id,incoming,kind,body,stamp,event FROM packets WHERE segment=? ORDER BY id",
                            (segment,)):
                        event = decode_event(match, inc, kind, body, stamp)
                        if not event or not match.review.event:
                            continue
                        stored = json.loads(raw) if raw else list(event)
                        if raw and stored[12] is not None:
                            continue
                        stored[12] = match.review.event
                        self.db.execute("UPDATE packets SET event=? WHERE id=? AND event IS ?",
                                        (json.dumps(stored, ensure_ascii=False), ident, raw))

    def repair_terminal_bonds(self):
        ends = self.db.execute("""SELECT id,segment,event FROM packets WHERE incoming=1 AND kind=302
            AND substr(body,2,1)=x'07' AND (event IS NULL OR json_type(event,'$[5]')='null')""").fetchall()
        for ident, segment, raw in ends:
            with use_ruleset(self.read_version(segment)):
                match = Match()
                for inc, kind, body, stamp in self.db.execute("""SELECT incoming,kind,body,stamp FROM packets
                        WHERE segment=? AND id<=? ORDER BY id""",
                        (segment, ident)):
                    event = decode_event(match, inc, kind, body, stamp)
                if not event or not match.bond_event:
                    continue
                stored = json.loads(raw) if raw else list(event)
                stored[5], stored[11] = match.bond_event, match.bonds_by_seat
                with self.db:
                    self.db.execute("UPDATE packets SET event=? WHERE id=? AND event IS ?",
                                    (json.dumps(stored, ensure_ascii=False), ident, raw))

    def repair_bond_snapshots(self):
        """Recover missing seat snapshots at the original battle boundaries."""
        missing = self.db.execute("""SELECT id,segment,body,event FROM packets
            WHERE incoming=1 AND kind=302 AND json_type(event,'$[5]')='array'
            AND (json_type(event,'$[5][2]')='null' OR EXISTS
                (SELECT 1 FROM json_each(event,'$[11]') WHERE type='null'))""").fetchall()
        with self.db:
            for ident, segment, body, raw in missing:
                event = json.loads(raw)
                hp = health(body, 11)
                with use_ruleset(self.read_version(segment)):
                    states = player_bond_states(body, hp) if hp else {body[0]: phase_bonds(body)}
                recovered = {str(s): data for s, data in states.items()
                             if data is not None and event[11].get(str(s)) is None}
                local = event[11].get(str(event[10])) or recovered.get(str(event[10]))
                if not recovered and not (event[5][2] is None and local):
                    continue
                event[11].update(recovered)
                if local and event[5][2] is None:
                    event[5][2] = local
                self.db.execute("UPDATE packets SET event=? WHERE id=? AND event=?",
                                (json.dumps(event, ensure_ascii=False), ident, raw))

    def read_version(self, segment):
        row = self.db.execute("SELECT version FROM segments WHERE id=?", (segment,)).fetchone()
        if row is None:
            raise ValueError("找不到这段对局记录")
        return row[0]

    def segments(self, game=None):
        if game is None:
            return self.db.execute("SELECT * FROM segments ORDER BY start,id").fetchall()
        return self.db.execute("SELECT * FROM segments WHERE game=? ORDER BY start,id",(game,)).fetchall()

    def repair_commissions(self, *, mark_upgraded=True):
        """Rebuild confirmed commission rows from retained packets in older databases."""
        changed = 0
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] >= 1:
                return changed
            parts = self.db.execute("""SELECT DISTINCT segment FROM packets
                WHERE incoming=0 AND kind=0x14d""").fetchall()
            for (segment,) in parts:
                with use_ruleset(self.read_version(segment)):
                    match = Match()
                    for ident, inc, kind, body, stamp, raw in self.db.execute(
                            "SELECT id,incoming,kind,body,stamp,event FROM packets WHERE segment=? ORDER BY id",
                            (segment,)):
                        event = decode_event(match, inc, kind, body, stamp)
                        if not event or not any("好多委托！" in line for line in event[4]):
                            continue
                        stored = json.loads(raw) if raw else list(event)
                        if raw and stored[4] == event[4]:
                            continue
                        stored[4] = event[4]
                        self.db.execute("UPDATE packets SET event=? WHERE id=?",
                                        (json.dumps(stored, ensure_ascii=False), ident))
                        changed += 1
            if mark_upgraded:
                self.db.execute("PRAGMA user_version=1")
        return changed

    def regroup(self, segment, previous):
        """Assign a connection to its chronological predecessor, or detach its suffix."""
        with self.db:
            row = self.db.execute("SELECT * FROM segments WHERE id=?", (segment,)).fetchone()
            if not row:
                return
            if previous:
                prior = self.db.execute("SELECT * FROM segments WHERE id<? ORDER BY id DESC LIMIT 1",
                                        (segment,)).fetchone()
                if not prior or prior["game"] == row["game"] or prior["terminal"]:
                    raise ValueError("没有可接续的上一局")
                game = prior["game"]
            else:
                game = segment
            self.db.execute("UPDATE segments SET game=?,checked=2 WHERE game=? AND id>=?",
                            (game, row["game"], segment))

    def events(self, game):
        for row in self.db.execute("""SELECT p.id,event FROM packets p JOIN segments s ON s.id=p.segment
                                  WHERE game=? AND event IS NOT NULL ORDER BY p.id""",(game,)):
            yield row[0], json.loads(row[1])

    def rename_game(self, game, name):
        if not isinstance(name, str):
            raise ValueError("请输入对局名称")
        name = name.strip()
        if len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError("对局名称限一行，最多 80 个字符")
        with self.db:
            changed = self.db.execute("UPDATE segments SET display_name=? WHERE id=? AND game=id", (name, game))
            if not changed.rowcount:
                raise ValueError("对局归属已改变，请重新选择")

    def delete_game(self, game, expected, active_segment):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            parts = self.segments(game)
            if not parts or [[p["id"], p["start"], p["last"]] for p in parts] != expected:
                raise ValueError("对局记录已更新，请刷新后重新选择")
            if any(p["id"] == active_segment for p in parts):
                raise ValueError("这场对局正在采集，请先停止监听")
            self.db.execute("DELETE FROM packets WHERE segment IN (SELECT id FROM segments WHERE game=?)", (game,))
            self.db.execute("DELETE FROM segments WHERE game=?", (game,))

    def poster_replay(self, game, *, segment_starts=None):
        replay = self.export(game, anonymous=True, segment_starts=segment_starts)
        profiles = self.db.execute("""
            SELECT p.body FROM packets p JOIN segments s ON s.id=p.segment
            WHERE s.game=? AND p.incoming=1 AND p.kind=? ORDER BY p.id DESC
        """, (game, 0x12C))
        for (body,) in profiles:
            local = player_profiles(body, include_tag=True).get(replay["seat"])
            if local:
                replay["posterPlayerId"] = local[0]
                break
        return replay

    def export(self, game, *, anonymous=False, segment_starts=None):
        from operation_replay import replay_messages
        self.db.execute("BEGIN")
        try:
            parts = self.segments(game)
            # Reconnecting under a different package preserves the version at match start.
            root = next((p for p in parts if p["id"] == p["game"]), None)
            if root is None:
                raise ValueError("找不到这场对局的起始记录")
            def messages():
                for index, part in enumerate(parts):
                    if index:
                        yield False, 0, b"", datetime.fromtimestamp(part["start"], TZ)
                    login = None
                    for inc,k,b,t in self.db.execute(
                            "SELECT incoming,kind,body,stamp FROM packets WHERE segment=? ORDER BY id",(part["id"],)):
                        stamp = datetime.fromtimestamp(t, TZ)
                        yield bool(inc), k, b, stamp
                        if k == 5:
                            login = b
                        elif inc and k == 0x12c and login:
                            sections = list(player_sections(b))
                            own = [s for s,i,_ in sections if b.startswith(login,i)]
                            resume = reconnect_snapshot(b, sections, own[0]) if len(own)==1 else None
                            if resume:
                                yield True, 0x12e, resume[0], stamp
            result = replay_messages(messages(), parts[0]["first_round"] or 1,
                                     version=root["version"] if "version" in root.keys() else LEGACY_RULESET_VERSION,
                                     relative_to=parts[0]["start"] if anonymous else None,
                                     segment_starts=segment_starts)
            result["coverage"] = [{"from":p["first_round"],"to":p["last_round"],"terminal":bool(p["terminal"])}
                                  for p in parts]
            if not anonymous:
                for coverage, part in zip(result["coverage"], parts):
                    coverage.update(start=part["start"], end=part["last"])
            return result
        finally:
            self.db.rollback()


class SegmentWriter:
    def __init__(self, archive):
        self.archive = archive
        self.db = archive.db
        self.reset()

    def reset(self):
        self.segment = None
        self.start = None
        self.login = None
        self.round = None
        self.terminal = False
        self.map_id = None
        self.opening_complete = False
        self.match = Match()

    @property
    def needs_reconnect(self):
        return self.round is not None and not self.terminal and not self.opening_complete

    def append(self, incoming, kind, body, stamp):
        if not incoming and kind == 5:
            n = int.from_bytes(body[:2], "big")
            if 1 <= n <= 20 and len(body)>=2+n and body[2:2+n].isdigit():
                self.login = body[:2+n]
                self.match.handle(False, kind, self.login, stamp)
            return
        if not 0x12c <= kind <= 0x178:
            return
        phase = (body if incoming and kind==0x12e and len(body)>=13 and body[1] in (2,3,4,5,6,7)
                 and 1<=body[2]<=99 and health(body,11) else None)
        if ((self.round and incoming and kind==0x12c and any(player_sections(body)))
                or (phase and phase[2]==1 and phase[1] in (2,3,4) and (self.terminal or (self.round or 0)>1))):
            login = self.login
            self.reset()
            self.login = login
            if login:
                self.match.handle(False, 5, login, stamp)
        event = decode_event(self.match, incoming, kind, body, stamp)
        if not self.segment and not (incoming and kind==0x12c or self.match.round):
            return
        mode = ""
        if incoming and kind == 0x12c:
            mode = opening_mode(body)
            sections = list(player_sections(body))
            maps = wire_keys(STAGE, body)
            self.map_id = maps[0][0].decode() if maps else None
            self.opening_complete = bool(self.map_id and sections and
                                         player_profiles(body).keys() == {s for s, _, _ in sections})
            if self.login and self.match.seat and sections:
                resumed = reconnect_snapshot(body, sections, self.match.seat)
                if resumed:
                    phase = resumed[0]
        number = self.match.battle.number or self.match.round
        terminal = bool(phase and phase[1]==7)
        with self.db:
            if self.segment is None:
                self.start = stamp
                self.segment = self.db.execute("INSERT INTO segments(start,last,version) VALUES(?,?,?)",
                                               (stamp,stamp,RULESET_VERSION)).lastrowid
                self.db.execute("UPDATE segments SET game=id WHERE id=?", (self.segment,))
                if self.login:
                    self.db.execute("INSERT INTO packets(segment,stamp,incoming,kind,body) VALUES(?,?,0,5,?)",
                                    (self.segment,stamp,self.login))
            cursor = self.db.execute("""INSERT INTO packets(segment,stamp,incoming,kind,body,event)
                SELECT id,?,?,?,?,? FROM segments WHERE id=?""",
                (stamp,incoming,kind,body,json.dumps(event,ensure_ascii=False) if event else None,self.segment))
            if not cursor.rowcount:
                return
            self.db.execute("""UPDATE segments SET last=?,first_round=coalesce(first_round,?),
                            last_round=coalesce(?,last_round),terminal=max(terminal,?),
                            mode=CASE WHEN ?='' THEN mode ELSE ? END WHERE id=?""",
                            (stamp,number,number,terminal,mode,mode,self.segment))
            if phase and phase[1] in (2,3,4,6):
                sig = fingerprint(phase, health(phase,11))
                sig["players"] = self.match.battle.nicknames
                if sig["pieces"]:
                    encoded = json.dumps(sig)
                    row = self.db.execute("SELECT checked,first_round FROM segments WHERE id=?", (self.segment,)).fetchone()
                    if not row["checked"]:
                        prev = self.db.execute("SELECT * FROM segments WHERE id<? ORDER BY id DESC LIMIT 1",
                                               (self.segment,)).fetchone()
                        if (prev and prev["last"] <= self.start and not prev["terminal"]
                                and (row["first_round"] or 0)>1 and prev["signature"]
                                and 0 < (prev["last_round"] or 0) <= number
                                and agrees(json.loads(prev["signature"]),json.loads(encoded))):
                            self.db.execute("UPDATE segments SET game=? WHERE id=?", (prev["game"], self.segment))
                    self.db.execute("UPDATE segments SET signature=?,checked=max(checked,1) WHERE id=?", (encoded,self.segment))
        self.round = number
        self.terminal |= terminal
        return self.segment, cursor.lastrowid, event
