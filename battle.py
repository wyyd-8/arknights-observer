"""Round selection, enemy waves and battle settlement in recorded V3_1 phases."""

from collections import Counter
from enum import IntEnum
import re
import struct

SEATS = range(1, 5)
ENEMY = re.compile(rb"enemy_[a-z0-9_]+")
PLAYER_TABLE = re.compile(rb"(?=\x00\x00\x00[\x01-\x04][\x01-\x04])")
RELAY_TABLE = re.compile(rb"(?=\x00\x00\x00\x01)")
RESULT = "战斗结果"
SELECTION = "轮选"


class EnemyKind(IntEnum):
    # Older replay rows store the first two values as a reward boolean.
    NORMAL = 0
    REWARD = 1
    SPAWNED = 2


ENEMY_LABEL = {EnemyKind.NORMAL: "", EnemyKind.REWARD: "奖励怪", EnemyKind.SPAWNED: "衍生物"}


def uint16(body, pos):
    return struct.unpack_from(">H", body, pos)[0]


def player_sections(body):
    """Bound each seat's loadout and profile in the initial player list."""
    headers = []
    for m in re.finditer(rb"\x00([\x01-\x14])([0-9]{1,20})([\x01-\x04])", body):
        if m[1][0] != len(m[2]) or m.end() + 2 > len(body):
            continue
        pos = m.end() + 2
        if uint16(body, m.end()) and not body.startswith(b"chess_", pos + 2):
            continue
        headers.append((m.start(), m[3][0]))
    if not headers or len(headers) != len({seat for _, seat in headers}):
        return
    start = headers[0][0]
    if start < 2 or uint16(body, start - 2) != len(headers):
        return
    for index, (start, seat) in enumerate(headers):
        end = headers[index+1][0] if index+1 < len(headers) else len(body)
        yield seat, start, end


def player_profiles(body, *, include_tag=False):
    names = {}
    for seat, start, end in player_sections(body):
        for band in re.compile(rb"band_[a-z0-9_]+").finditer(body, start, end):
            pos = band.end()
            if uint16(body, band.start()-2) != len(band[0]) or pos + 2 > end:
                continue
            tag = pos + 2 + uint16(body, pos)
            if tag + 6 > end or not re.fullmatch(rb"\x00\x04[0-9]{4}", body[tag:tag+6]):
                continue
            try:
                name = body[pos+2:tag].decode("utf-8")
            except UnicodeDecodeError:
                continue
            if name.strip() and name.isprintable():
                if include_tag:
                    name += "#" + body[tag+2:tag+6].decode("ascii")
                names[seat] = (name, band[0].decode("ascii"))
                break
    return names


def recorded_skill(body, pos, end, diy):
    # The character ID is followed by form, effect, module and skin strings.
    form = None
    for prefix in (b"char_", b"aceffect_", b"uniequip_", b"char_"):
        if pos + 2 > end:
            return form, None
        size = uint16(body, pos)
        pos += 2
        if pos + size > end or (size and not body[pos:pos + size].startswith(prefix)):
            return form, None
        if form is None:
            raw = body[pos:pos + size]
            if raw and not re.fullmatch(rb"char_[0-9]+_[a-z0-9]+", raw):
                return None, None
            form = raw.decode()
        pos += size
    # Loadout kind, potential rank, zero-based skill index, then the bond count.
    kinds = (3,) if diy else (0, 1, 2, 4)
    if pos + 5 > end or body[pos] not in kinds or body[pos + 2] > 2:
        return form, None
    return form, body[pos + 2]


def operator_loadouts(body):
    lineups = {}
    for seat, start, end in player_sections(body):
        slots = {}
        for m in re.compile(rb"chess_char_[1-6]_(?:[0-9]+|diy[1-6])_a").finditer(body, start, end):
            pos = m.end()
            if m.start() < start + 2 or uint16(body, m.start() - 2) != len(m[0]) or pos + 2 > end:
                continue
            size = uint16(body, pos)
            char = body[pos + 2:pos + 2 + size]
            if pos + 2 + size > end or not re.fullmatch(rb"char_[0-9]+_[a-z0-9]+", char):
                continue
            slot = m[0].decode()
            form, index = recorded_skill(body, pos + 2 + size, end, "_diy" in slot)
            pick = {"charId": form or char.decode(), "skillIndex": index}
            if slot not in slots:
                slots[slot] = pick
            elif slots[slot] and slots[slot]["charId"] == pick["charId"]:
                if slots[slot]["skillIndex"] != pick["skillIndex"]:
                    slots[slot]["skillIndex"] = None
            else:
                slots[slot] = None
        lineups[seat] = {k: v for k, v in slots.items() if v}
    return lineups


def extra_lineups(body):
    return {seat: {slot: pick for slot, pick in slots.items() if "_diy" in slot}
            for seat, slots in operator_loadouts(body).items()}


def player_names(body):
    return {seat: profile[0] for seat, profile in player_profiles(body).items()}


def health(body, pos):
    if pos + 2 > len(body):
        return {}
    count = uint16(body, pos)
    start = pos + 2
    if count not in SEATS or start + 14 * count > len(body):
        return {}
    values = {body[i]: uint16(body, i + 4) for i in range(start, start + 14 * count, 14)}
    return values if len(values) == count and values.keys() <= set(SEATS) else {}


def selection(body, pos):
    if body[pos:pos+4] != b"\0\0\0\1":
        return {}
    try:
        count = uint16(body, pos + 4)
        pos += 6
        options = {}
        if not 1 <= count <= 32:
            return {}
        for _ in range(count):
            size = uint16(body, pos)
            end = pos + 2 + size
            key = body[pos+2:end]
            if not re.fullmatch(rb"(?:enemyeffect|chess_item|allybuff_select)_[a-z0-9_]+", key):
                return {}
            slot = body[end]
            if slot >= count or slot in options or end + 2 > len(body):
                return {}
            options[slot] = key.decode()
            pos = end + 2
        return options
    except (IndexError, struct.error):
        return {}


def preview_wave(body, pos):
    try:
        count = uint16(body, pos)
        pos += 2
        rows = Counter()
        for _ in range(count):
            size = uint16(body, pos + 1)
            end = pos + 3 + size
            key = body[pos+3:end]
            if not ENEMY.fullmatch(key) or body[end+2] != body[2]:
                return None
            rows[None, key.decode(), False] += body[end+1]
            pos = end + 3
        return rows, pos
    except (IndexError, struct.error):
        return None


def preview_rewards(body, pos, shop, roster):
    """The shared wave is followed by individual shops, each with its extra enemy list."""
    player_count = int.from_bytes(body[pos:pos+4], "big")
    if player_count not in SEATS:
        return {}
    start = pos + 4
    pattern = rb"(?=[\x01-\x04].." + re.escape(body[2:3]) + rb"[\x01-\x06])"
    players = {}
    for match in re.compile(pattern, re.S).finditer(body, start):
        at = match.start()
        state = memoryview(body)[at:]
        fields = shop(state)
        if fields and len(fields[2]) == state[12] and roster(state, fields[3]) is not None:
            if state[0] in players:
                return {}
            players[state[0]] = at
    if start >= len(body) or len(players) != player_count or players.get(body[start]) != start or body[0] not in players:
        return {}
    start = players[body[0]]
    end = min((p for p in players.values() if p > start), default=len(body))
    return extra_enemies(body[start:end])


def extra_enemies(state):
    for m in ENEMY.finditer(state):
        pos = m.start() - 8
        if pos < 0 or uint16(state, pos+6) != len(m[0]):
            continue
        count = uint16(state, pos)
        pos += 2
        if not 1 <= count <= 64:
            continue
        rows = Counter()
        for _ in range(count):
            if pos + 6 > len(state):
                break
            end = pos + 6 + uint16(state, pos+4)
            key = state[pos+6:end]
            if end + 6 > len(state) or not ENEMY.fullmatch(key):
                break
            rows[None, key.decode(), True] += state[end]
            pos = end + 6
        else:
            return rows
    return {}


def seat_wave(body, pos, groups):
    units = {}
    for _ in range(groups):
        size = uint16(body, pos)
        end = pos + 2 + size
        key = body[pos+2:end]
        group, effect, n = struct.unpack_from(">BIH", body, end)
        pos = end + 7 + 4*n
        if (key and not ENEMY.fullmatch(key)) or not 1 <= n <= 1024 or pos > len(body):
            return None
        row = (key.decode() or "未识别敌人", group == 255 and effect != 0)
        for (ident,) in struct.iter_unpack(">I", body[end+7:pos]):
            if ident in units:
                return None
            units[ident] = row
    return units, pos


def battle_instances(body):
    """Read a complete table of seat → wave groups → instance IDs."""
    for marker in PLAYER_TABLE.finditer(body):
        pos = marker.start() + 4
        players = {}
        try:
            for _ in range(body[pos-1]):
                seat, groups = struct.unpack_from(">BH", body, pos)
                if seat not in SEATS or seat in players or groups > 512:
                    break
                wave = seat_wave(body, pos + 3, groups)
                if wave is None:
                    break
                players[seat], pos = wave
            else:
                if any(players.values()):
                    return players
        except struct.error:
            continue
    return {}


def relay_rows(body, roster):
    for marker in RELAY_TABLE.finditer(body):
        pos = marker.start() + 4
        rows = {}
        try:
            count = uint16(body, pos)
            pos += 2
            if not 1 <= count <= 512:
                continue
            for _ in range(count):
                seat, size = struct.unpack_from(">BH", body, pos)
                end = pos + 3 + size
                key = body[pos+3:end]
                if seat not in SEATS or (key and not ENEMY.fullmatch(key)):
                    break
                ident, _, _ = struct.unpack_from(">IBB", body, end)
                if ident in rows:
                    break
                rows[ident] = (seat, key.decode())
                pos = end + 6
            else:
                if (uint16(body, pos) in (1, 2) and body[pos+2] in SEATS
                        and roster(body, pos+2) is not None):
                    return rows
        except (IndexError, struct.error):
            continue
    return None


def leak_vectors(body):
    if len(body) < 8 or body[1] != 0:
        return None
    n = uint16(body, 2)
    end = 4 + 4*n
    if end + 4 > len(body):
        return None
    # Initial-wave instances and battle-generated instances have separate vectors.
    other = uint16(body, end)
    tail = end + 2 + 4*other
    if tail + 2 > len(body) or tail + 2 + 9*uint16(body, tail) > len(body):
        return None
    wave = tuple(i for (i,) in struct.iter_unpack(">I", body[4:end]))
    spawned = tuple(i for (i,) in struct.iter_unpack(">I", body[end+2:tail]))
    return (wave, spawned) if len(set(wave + spawned)) == n + other else None


def leak_ids(body):
    vectors = leak_vectors(body)
    return None if vectors is None else vectors[0] + vectors[1]


def relay_outcomes(body):
    """Final relay report: escaped instances, then resolved instances with a defender."""
    if len(body) < 6 or body[1] != 0:
        return None
    pos = 2
    result = {}
    try:
        for eliminated in (False, True):
            count = uint16(body, pos)
            pos += 2
            for _ in range(count):
                if eliminated:
                    if body[pos] not in SEATS:
                        return None
                    pos += 1
                source, size = struct.unpack_from(">BH", body, pos)
                pos += 3
                key = body[pos:pos + size]
                if source not in SEATS or (key and not ENEMY.fullmatch(key)):
                    return None
                pos += size
                ident = struct.unpack_from(">I", body, pos)[0]
                pos += 6 if not eliminated else 11
                if pos > len(body) or ident in result:
                    return None
                result[ident] = (source, key.decode(), eliminated)
    except (struct.error, IndexError):
        return None
    return result if pos == len(body) else None


class RoundReport:
    def __init__(self, number, hp, boss):
        self.number = number
        self.before = hp
        self.boss = boss
        self.relay = False
        self.relay_ids = None
        self.leaks = {}
        self.known = set()
        self.results = None

    def record_local(self, seat, body, battle, *, spectating=False):
        vectors = leak_vectors(body)
        if vectors is None:
            return
        if spectating:
            # This upload has no seat field. Require independent evidence for its owner.
            wave, spawned = vectors
            if not (wave or spawned) or any(
                [s for s, enemies in battle.instances.items() if i in enemies] != [seat]
                for i in wave
            ) or any(battle.leaked_enemy(seat, i)[1] != EnemyKind.SPAWNED for i in spawned):
                return
        self.known.add(seat)
        for spawned, ids in enumerate(vectors):
            for ident in ids:
                self.leaks[ident] = (seat, *battle.leaked_enemy(seat, ident, allow_spawned=bool(spawned)))

    def record_perfect(self, body):
        # Normal-battle "完美作战" carries one argument: the originating seat again.
        if len(body) == 11:
            seat, code, argc, source = struct.unpack(">BHII", body)
            if code == 18 and argc == 1 and source == seat and self.before.get(seat, 0) > 0:
                self.known.add(seat)

    def record_relay(self, body, battle, roster):
        self.relay = True
        rows = relay_rows(body, roster)
        if rows is not None:
            self.relay_ids = set(rows)
            self.known.update(self.before)
            self.leaks.update({i: (s, *battle.leaked_enemy(s, i, key)) for i, (s, key) in rows.items()})

    def record_outcomes(self, body, battle):
        rows = relay_outcomes(body)
        if rows is None or not self.leaks.keys() <= rows.keys():
            return
        if self.relay_ids is not None and self.relay_ids != rows.keys():
            return
        for ident, (source, key, _) in rows.items():
            existing = self.leaks.get(ident)
            if existing and (existing[0] != source or (key and existing[1] not in (key, "未识别敌人"))):
                return
        self.known.update(self.before)
        self.leaks.update({i: (s, *battle.leaked_enemy(s, i, key)) for i, (s, key, _) in rows.items()})
        self.results = {i: eliminated for i, (_, _, eliminated) in rows.items()}

    def summary(self, hp, names):
        groups = {seat: {k: Counter() for k in ("leaks", "eliminated", "escaped")} for seat in self.before}
        for ident, (seat, key, kind) in self.leaks.items():
            if seat not in groups:
                continue
            label = names.get(key, key)
            if ENEMY_LABEL[kind]:
                label += f"（{ENEMY_LABEL[kind]}）"
            groups[seat]["leaks"][label] += 1
            if self.results is not None and ident in self.results:
                field = "eliminated" if self.results[ident] else "escaped"
                groups[seat][field][label] += 1
        players = {}
        for seat, counts in groups.items():
            known = seat in self.known
            resolved = self.results is not None or (known and not counts["leaks"])
            players[seat] = {"before": self.before[seat], "after": hp.get(seat),
                             "leaks": counts["leaks"] if known else None,
                             "eliminated": counts["eliminated"] if resolved else None,
                             "escaped": counts["escaped"] if resolved else None}
        return {"boss": self.boss, "relay": self.relay, "players": players}


class BattleLog:
    def __init__(self, choices, names, extra_enemy_keys):
        self.choices = choices
        self.names = names
        self.extra_enemy_keys = extra_enemy_keys
        self.nicknames = {}
        self.number = None
        self.phase = None
        self.view_seat = None
        self.prep_wave_known = False
        self.options = {}
        self.picked = {}
        self.instances = {}
        self.report = None
        self.logged_leaks = {}
        self.rows = ()
        self.counts = {}
        self.events = []

    def set_wave(self, rows):
        self.rows = tuple((seat, key, n, kind) for (seat, key, kind), n in rows.items() if n)
        totals = Counter()
        for _, key, n, _ in self.rows:
            totals[key] += n
        self.counts = dict(totals)

    def player(self, seat, own):
        name = self.nicknames.get(seat)
        if name and list(self.nicknames.values()).count(name) > 1:
            name += f"（{seat} 号位）"
        return (name or f"{seat} 号位") + ("（我）" if seat == own else "")

    def choice(self, seat, slot, own):
        key = self.options.get(slot)
        if seat not in SEATS or key is None or seat in self.picked:
            return
        self.picked[seat] = slot
        info = self.choices.get(key, [key])
        if key.startswith("enemyeffect_"):
            kind = "奖励怪选择"
        elif key.startswith("chess_item_"):
            kind = "装备选择"
        else:
            kind = "增益选择"
        name = info[0]
        if len(info) > 1:
            enemy = info[1]
            name += f"（{self.names.get(enemy, enemy)}）"
        self.events.append((self.number, SELECTION, f"{kind}\t{self.player(seat, own)}\t第 {slot+1} 项 · {name}"))

    def leaked_enemy(self, seat, ident, key="", allow_spawned=True):
        wave = self.instances.get(seat, {})
        if ident in wave:
            name, reward = wave[ident]
            return key or name, EnemyKind.REWARD if reward else EnemyKind.NORMAL
        # High word is extraEnemyIdentifier; low byte is the originating seat.
        if allow_spawned and (ident & 0xFF) == seat:
            derived = self.extra_enemy_keys.get(ident >> 16)
            if derived and (not key or key == derived):
                return derived, EnemyKind.SPAWNED
        return key or "未识别敌人", EnemyKind.NORMAL

    def publish_leaks(self, own, final=False):
        players = self.report.summary({}, self.names)["players"]
        for seat, row in sorted(players.items()):
            counts = row["leaks"]
            if row["before"] == 0:
                if not final and self.report.relay_ids is None:
                    continue
                detail = "已淘汰"
            elif counts is not None:
                detail = "、".join(f"{name} ×{n}" for name, n in counts.items()) or "0 只"
            elif final:
                detail = "未收到漏怪数据"
            else:
                continue
            if self.logged_leaks.get(seat) == detail:
                continue
            self.logged_leaks[seat] = detail
            who = "我" if seat == own and seat not in self.nicknames else self.player(seat, own)
            self.events.append((self.number, RESULT, f"联防前漏怪\t{who}\t{detail}"))

    def settle(self, hp, own):
        self.publish_leaks(own, final=True)
        for seat in sorted(self.report.before.keys() & hp.keys()):
            before, after = self.report.before[seat], hp[seat]
            if before > after:
                stage = "联防后扣血" if self.phase == 5 else "战后扣血"
                self.events.append((self.number, RESULT,
                                    f"{stage}\t{self.player(seat, own)}\t−{before-after}（{before} → {after}）"))
        self.report = None

    def handle(self, incoming, kind, body, own, shop, roster):
        self.events = []
        if incoming and kind == 0x12C:
            self.nicknames = player_names(body)
        if incoming and kind in (0x132, 0x162) and self.phase == 3:
            state = body[7:] if kind == 0x162 else body
            if len(state) >= 13 and state[0] == self.view_seat and state[3] == self.number:
                extras = extra_enemies(state)
                if extras:
                    rows = Counter({(s, k, False): n for s, k, n, reward in self.rows if not reward})
                    rows.update(extras)
                    self.set_wave(rows)
        if incoming and kind == 0x14C and len(body) == 11 and self.phase == 2:
            self.choice(body[0], body[1], own)
        if self.report and self.phase == 4 and incoming and kind == 0x16E:
            self.report.record_perfect(body)
            self.publish_leaks(own)
        if self.report and not incoming and body[:1] == bytes([self.number]):
            if self.phase == 4 and kind == 0x137 and self.report.before.get(self.view_seat, 0) > 0:
                self.report.record_local(self.view_seat, body, self, spectating=self.view_seat != own)
                self.publish_leaks(own)
            elif self.phase == 5 and kind == 0x139:
                self.report.record_outcomes(body, self)
                self.publish_leaks(own)
        if not incoming or kind != 0x12E or len(body) < 13:
            return
        seat, phase, number = body[:3]
        hp = health(body, 11)
        if not hp or not 1 <= number <= 99:
            return
        if (number == self.number or number == (self.number or 0) + 1) and self.report:
            if phase == 7 or number != self.number:
                self.settle(hp, own)
        if number != self.number:
            self.options.clear()
            self.picked.clear()
            self.instances.clear()
            self.report = None
            self.logged_leaks.clear()
            self.set_wave({})
        self.number, self.phase, self.view_seat = number, phase, seat
        self.prep_wave_known = False
        pos = 13 + 14*len(hp)
        if phase == 2:
            options = selection(body, pos)
            if options and not self.options:
                self.options = options
                self.events.append((number, SELECTION, ""))
        elif phase == 3:
            preview = preview_wave(body, pos)
            if preview is not None:
                rows, player_table = preview
                rows.update(preview_rewards(body, player_table, shop, roster))
                self.set_wave(rows)
                self.prep_wave_known = True
        if phase in (4, 5) and self.report is None:
            self.report = RoundReport(number, hp, False)
        if phase == 4:
            self.instances = battle_instances(body)
            if seat in self.instances:
                rows = Counter((None, k, reward) for k, reward in self.instances[seat].values())
                self.set_wave(rows)
        elif phase == 5:
            self.report.record_relay(body, self, roster)
            self.publish_leaks(own)
            rows = Counter(self.report.leaks[i] for i in self.report.relay_ids or ())
            self.set_wave(dict(sorted(rows.items())))
