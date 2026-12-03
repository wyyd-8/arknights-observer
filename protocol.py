"""Decode observed Stronghold Protocol messages for an external read-only display."""

from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
import json
import re
import struct
import time
from battle import BattleLog, leak_ids, operator_loadouts, player_sections, health
from battle_review import BossReview, boss_lineups, frame_actions

from rulesets import ROOT, LEGACY_RULESET_VERSION, RULESET_VERSION, rules


BOND_ROW = struct.Struct(">BHHBB")
ENEMY = re.compile(rb"enemy_[a-z0-9_]+")
TILE_EFFECTS = {100, 107, 108, 109, 110}
RECRUIT_BOND = {62: "kazimierzShip", 68: "egirShip", 70: "lethaniaShip", 71: "ursusShip"}
UNIT_MARKS = {37: b"eff_band17", 38: b"eff_band18", 91: b"eff_band22",
              101: b"eff_band12", 102: b"eff_band14"}
BAND_KEY = re.compile(rb"aceffect_band_(\d+)")
STAGE = re.compile(rb"act3autochess_m\d\d")
STARTING_BAND = re.compile(rb"band_[a-z0-9_]+")
OBSERVED = {
    1,
    2,
    0x12C,
    0x12E,
    0x132,
    0x136,
    0x137,
    0x13B,
    0x13D,
    0x141,
    0x143,
    0x145,
    0x147,
    0x148,
    0x14C,
    0x14D,
    0x14F,
    0x151,
    0x162,
    0x173,
    0x178,
}

# Frame lengths from the two recorded matches. Use these anchors only when
# joining a stream mid-frame; once aligned, accept other message types too.
ANCHORS = {
    False: {1: 12, 0x13B: 0, 0x13D: 6, 0x141: 0, 0x143: 13, 0x145: 5, 0x147: None,
            0x14D: None, 0x14F: 9, 0x178: None},
    True: {2: 12, 0x12C: None, 0x12E: None, 0x132: None, 0x136: 16, 0x162: None},
}


def anchor_valid(incoming, kind, size, buf, start, active_effect=None):
    lengths = ANCHORS[incoming]
    if kind not in lengths:
        return False
    if lengths[kind] is not None:
        return size == lengths[kind]
    if kind == 0x12C:
        return bool(wire_keys(STARTING_BAND, buf[start:start + size]))
    if kind == 0x14D:
        return size == 1 and buf[start] in (0, 1)
    if kind == 0x178:
        body = bytes(buf[start:start + size])
        if band_target(body) is not None:
            return True
        # For late attachment, validate the argument vector without assigning
        # coordinate semantics to its words. Already aligned frames need no anchor.
        return (active_effect in TILE_EFFECTS and 7 <= size <= 35
                and size == 3 + 4 * int.from_bytes(body[1:3], "big"))
    if kind == 0x147:
        return size >= 3 and size == 3 + 10 * int.from_bytes(
            buf[start + 1 : start + 3], "big"
        )
    if kind == 0x12E:
        return size >= 3 and 1 <= buf[start] <= 4 and buf[start + 1] in (2, 3, 4, 5, 6) and 1 <= buf[start + 2] <= 99
    return shop(buf[start + (7 if kind == 0x162 else 0) : start + size]) is not None


def enemy_list(body):
    phase, round_no = body[1:3]
    counts = Counter()
    seen = set()
    for m in ENEMY.finditer(body):
        start, end = m.span()
        if start < 2 or int.from_bytes(body[start - 2 : start], "big") != end - start:
            continue
        if end + 3 > len(body):
            return None
        group = body[end]
        if phase == 3:
            count = body[end + 1]
            if body[end + 2] != round_no:
                return None
        elif phase == 4:
            if end + 7 > len(body):
                return None
            count = int.from_bytes(body[end + 5 : end + 7], "big")
            if end + 7 + 4 * count > len(body):
                return None
        else:
            return None
        if group in seen or count > 255:
            return None
        seen.add(group)
        counts[m[0].decode()] += count
    return dict(counts) or None


def read_bond_table(body, pos):
    count = int.from_bytes(body[pos:pos+2], "big")
    expected = rules().bond_pools.get(count)
    start = pos + 2
    end = start + count * BOND_ROW.size
    if expected is None or end > len(body):
        return None
    rows = {
        i: (bool(active), stacks, members)
        for active, stacks, _, i, members in BOND_ROW.iter_unpack(body[start:end])
        if active in (0, 1)
    }
    if rows.keys() == expected:
        return {name: rows[i] for i, name in rules().bonds.items() if i in rows}
    return None


def phase_bonds(body):
    """A phase message has variable-length sections. Accept one complete V3_1 table."""
    found = None
    for count in rules().bond_pools:
        marker = count.to_bytes(2, "big")
        pos = body.find(marker, 3)
        while pos >= 0:
            rows = read_bond_table(body, pos)
            if rows is not None:
                if found is not None:
                    return None
                found = rows
            pos = body.find(marker, pos + 1)
    return found


def shop(body):
    if len(body) < 13 or not 1 <= body[0] <= 4 or not 1 <= body[3] <= 99:
        return None
    end = 13 + 5 * body[12]
    if end > len(body) or body[12] > 20:
        return None
    items = {
        slot: ident for slot, _, ident, _ in struct.iter_unpack(">BBHB", body[13:end])
    }
    return body[3], body[5], items, end


def title(kind):
    item = rules().data["shopItemNamesByIdentifier"].get(str(kind))
    if item:
        return item + "（进阶）" if kind in rules().equipment_from else item
    row = rules().operators.get(str(kind), {})
    name = row.get("name") or f"棋子 #{kind}"
    return name + ("（精锐）" if row.get("isGolden") else "")


def roster(state, pos, worn=None):
    """Read the instance/template pairs and positions from an owned-roster snapshot."""
    owned, _ = roster_with_end(state, pos, worn)
    return owned


def board_positions(rows, units=None):
    """Resolve the primary tile of each piece, independently of wire row order."""
    positions = {}
    for uid, row, col, facing, area in rows:
        if units is not None and uid not in units:
            return None
        if area != 3:
            positions.setdefault(uid, {}).setdefault((row, col), set()).add(facing)
    board = {}
    for uid, tiles in positions.items():
        if len(tiles) == 1:
            (coords, facings), = tiles.items()
            board[uid] = (*coords, next(iter(facings)) if len(facings) == 1 else None)
    return board


def roster_with_end(state, pos, worn=None):
    """The bond table immediately follows the last board position."""
    try:
        count = struct.unpack_from(">H", state, pos + 1)[0]
        pos += 3
        units = {}
        for _ in range(count):
            instance, equipped = struct.unpack_from(">IH", state, pos)
            if worn is not None:
                for (item,) in struct.iter_unpack(">I", state[pos+6:pos+6+4*equipped]):
                    worn[item] = instance
            pos += 6 + 4 * equipped
            template = struct.unpack_from(">H", state, pos)[0]
            pos += 5
            if instance in units or str(template) not in rules().operators:
                return None, None
            units[instance] = template
        count = struct.unpack_from(">H", state, pos)[0]
        pos += 2
        for _ in range(count):
            instance, template = struct.unpack_from(">IH", state, pos)
            pos += 6
            if (
                instance in units
                or str(template) not in rules().data["shopItemNamesByIdentifier"]
            ):
                return None, None
            units[instance] = template
        count = struct.unpack_from(">I", state, pos)[0]
        pos += 4
        end = pos + 10 * count
        if end > len(state):
            return (units, None), None
        board = board_positions(struct.iter_unpack(">IhhBB", state[pos:end]), units)
        return (units, board), end
    except struct.error:
        return None, None


def phase_boards(body, hp):
    """Find unambiguous player records by seat, HP, round, roster and adjacent bonds."""
    states = dict.fromkeys(hp)
    for seat, blood in hp.items():
        header = struct.pack(">BHB", seat, blood, body[2])
        for match in re.finditer(re.escape(header) + rb"[\x01-\x06]", body):
            start = match.start()
            state = memoryview(body)[start:]
            fields = shop(state)
            if fields is None or len(fields[2]) != state[12]:
                continue
            _, end = roster_with_end(state, fields[3])
            if end is None:
                continue
            pos = start + end
            bonds = read_bond_table(body, pos)
            if bonds is None:
                continue
            if states[seat] is not None:
                states[seat] = None
                break
            states[seat] = (start, bonds)
    return states


def player_bond_states(body, hp):
    return {seat: record[1] if record else None for seat, record in phase_boards(body, hp).items()}


def reconnect_snapshot(body, sections, own):
    """Locate a unique embedded phase with a matching HP and roster table for every seat."""
    seats = {seat for seat, _, _ in sections}
    found = None
    tail = body[sections[-1][1]:]
    for candidate in re.finditer(rb"(?=[\x01-\x04][\x02-\x06][\x01-\x0f])", tail):
        phase = tail[candidate.start():]
        hp = health(phase, 11)
        if hp.keys() != seats or phase[0] not in seats:
            continue
        boards = phase_boards(phase, hp)
        if not all(boards.values()):
            continue
        if found is not None:
            return None
        start = boards[own][0]
        end = min((pos for pos, _ in boards.values() if pos > start), default=len(phase))
        found = phase, phase[start:end]
    return found


def wire_keys(pattern, body):
    """Only accept complete length-prefixed identifiers, including unknown IDs."""
    return [m for m in pattern.finditer(body) if m.start() >= 2
            and int.from_bytes(body[m.start()-2:m.start()], "big") == len(m[0])]


def band_target(body):
    if body == bytes(3):
        return ("click", None)
    if len(body) == 7 and body[:3] == b"\x02\x00\x01":
        return ("slot", int.from_bytes(body[3:], "big"))
    if len(body) == 7 and body[:3] == b"\x05\x00\x01":
        row, col = struct.unpack_from(">hh", body, 3)
        if row >= 0 and col >= 0:
            return ("tile", f"行 {row}，列 {col}")
    if len(body) == 11 and body[:7] == b"\x01\x00\x02" + bytes(4):
        return ("unit", int.from_bytes(body[7:], "big"))
    return None


def phase_player(body, *, raw=False):
    """Return the addressed player's record, regardless of its slot in the list."""
    hp = health(body, 11)
    if len(hp) > 1:
        boards = phase_boards(body, hp)
        if all(boards.values()) and body[0] in boards:
            start = boards[body[0]][0]
            end = min((row[0] for row in boards.values() if row[0] > start), default=len(body))
            state = body[start:end]
            if raw:
                return memoryview(state)
            _, money, slots, offset = shop(state)
            return ((state[4], money, slots, roster(state, offset)), state)
    found = None
    prefix = rb"\x00\x00\x00[\x01-\x04](?=" + bytes([body[0]]) + b")"
    for m in re.finditer(prefix, body):
        pos = m.end()
        if pos + 13 > len(body) or body[pos+3] != body[2] or not 1 <= body[pos+4] <= 6:
            continue
        state = memoryview(body)[pos:]
        fields = shop(state)
        if fields is None or len(fields[2]) != state[12]:
            continue
        owned = roster(state, fields[3])
        if owned is None or (owned[1] is None and body[pos-1] == 1):
            continue
        if found is not None:
            return None
        # Multiplayer phase packets append other players' equipment, effects and bonds.
        end = len(body)
        if body[pos-1] > 1:
            for other in re.finditer(rb"(?=[\x01-\x04].." + re.escape(bytes([body[2]])) + rb"[\x01-\x06])", body[pos+13:], re.S):
                start = pos + 13 + other.start()
                tail = memoryview(body)[start:]
                if tail[0] == body[0]:
                    continue
                shop_fields = shop(tail)
                if shop_fields and roster(tail, shop_fields[3]) is not None:
                    end = start
                    break
        scoped = body if body[pos-1] == 1 else body[pos:end]
        if len(hp) > 1:
            scoped = b""  # Unverified record boundaries cannot attribute effect keys to this seat.
        found = state[:end-pos] if raw else ((state[4], fields[1], fields[2], owned), scoped)
    return found


def band_options(state):
    effects = wire_keys(BAND_KEY, state)
    marker = state.find(b"\x00\x0eskill_change_2")
    if marker >= 0:
        choices = tuple(int(m[1]) for m in effects if m.start() < marker)
        current = [int(m[1]) for m in effects if m.start() > marker]
        if len(choices) == 2 and current == [72]:
            return 72, choices
        return None, ()
    return (int(effects[0][1]) if len(effects) == 1 else None), ()


def phase_state(body):
    player = phase_player(body) if len(body) >= 3 and 1 <= body[0] <= 4 else None
    return player[0] if player else None


def shelf_line(slots):
    goods = "、".join(title(slots[i]) for i in sorted(slots)) or "空"
    return f"货架\t{goods}"


def effect_line(effect, target):
    return f"分队效果\t{rules().band_names[effect]}\t{target}"


def effect_id(effect):
    stage = rules().band_stages.get(effect)
    return f"〔ID {effect} · {stage}〕" if stage else f"〔ID {effect}〕"


def operator_tier(template):
    chess = rules().operators.get(str(template), {}).get("chessId", "")
    match = re.match(r"chess_char_([1-6])_", chess)
    return int(match[1]) if match else 0


def round_gift(effect, number, level, gained):
    expected = rules().fixed_gifts.get(effect, {}).get(number)
    if expected is not None:
        return expected if gained.count(expected) == 1 and (effect in (18, 19) or len(gained) == 1) else None
    if len(gained) != 1:
        return None
    template = gained[0]
    matches = ((effect == 30 and number >= 4 and number % 2 == 0
                and template in rules().reward_bonds["victoriaShip"] and 0 < operator_tier(template) <= level)
               or (effect == 77 and number in (3, 6, 9, 12, 14)
                   and str(template) in rules().data["shopItemNamesByIdentifier"]))
    return template if matches else None


def acquired_templates(before, after):
    """New base pieces, including the last piece of an immediately completed merge."""
    acquired = []
    consumed = Counter(v for i, v in before.items() if after.get(i) != v)
    for i, template in after.items():
        if before.get(i) == template:
            continue
        if template in rules().promoted_from or template in rules().equipment_from:
            base = rules().promoted_from.get(template, rules().equipment_from.get(template))
            needed = 2 if template in rules().promoted_from else 1
            if consumed[base] == needed:
                acquired.append(base)
                consumed[base] = 0
        elif i not in before:
            acquired.append(template)
    return acquired


def gained_from_shelf(effect, old_slots, slots, gained):
    removed = old_slots.keys() - slots.keys()
    if not slots.items() <= old_slots.items() or not removed:
        return False
    operators = {i for i, template in old_slots.items() if str(template) in rules().operators}
    if not removed <= operators or Counter(gained) != Counter(old_slots[i] for i in removed):
        return False
    if effect == 75:
        return removed == operators
    return len(removed) == min(len(operators), 1 if effect == 54 else 2)


def board_changes(before, after, units):
    moves = {
        i: (pos, after[i])
        for i, pos in before.items()
        if i in after and pos != after[i]
    }
    names = {i: title(units[i]) if i in units else f"单位 #{i}" for i in moves}
    paths = {i: (start[:2], end[:2]) for i, (start, end) in moves.items() if start[:2] != end[:2]}
    done = set()
    lines = []
    for i, (start, end) in moves.items():
        if i in done:
            continue
        if i not in paths:
            lines.append(f"转向\t{names[i]} {start} → {end}")
            continue
        src, dst = paths[i]
        partners = [j for j in paths if paths[j] == (dst, src)]
        if (
            len(partners) == 1
            and sum(pair == (src, dst) for pair in paths.values()) == 1
        ):
            j = partners[0]
            a, b = names[i], names[j]
            if a == b:
                a, b = f"{a} #{i}", f"{b} #{j}"
            other_start, other_end = moves[j]
            if start[2] == end[2] and other_start[2] == other_end[2]:
                lines.append(f"换位\t{a} {start} ⇄ {b} {other_start}")
            else:
                lines.append(f"换位\t{a} {start} → {end}；{b} {other_start} → {other_end}")
            done.add(j)
        else:
            lines.append(f"移动\t{names[i]} {start} → {end}")
        done.add(i)
    return lines


def triple_on_purchase(ident, before, after):
    base = rules().operators.get(str(ident))
    if not base or base["isGolden"]:
        return False
    consumed = sum(v == ident and after.get(i) != ident for i, v in before.items())
    if consumed < 2:
        return False
    for i, template in after.items():
        if before.get(i) != template:
            gained = rules().operators.get(str(template))
            if gained and gained["isGolden"] and gained["charId"] == base["charId"]:
                return True
    return False


def substitute_exchange(instance, old_units, units, old_slots, slots):
    sold = old_units.get(instance)
    operator = rules().operators.get(str(sold))
    if not operator or operator["isGolden"] or old_slots.keys() != slots.keys():
        return None
    if units.get(instance) == sold:
        return None
    changed = [i for i in slots if old_slots[i] != slots[i]]
    if len(changed) == 1 and slots[changed[0]] == sold:
        received = old_slots[changed[0]]
    elif not changed and sold in slots.values():
        received = sold  # Same template on both sides; require an instance change.
    else:
        return None
    if str(received) not in rules().operators:
        return None
    retained = {i: v for i, v in old_units.items() if i != instance}
    added = [v for i, v in units.items() if retained.get(i) != v]
    if added.count(received) == 1:
        return f"{title(sold)} → {title(received)}"
    if triple_on_purchase(received, retained, units):
        return f"{title(sold)} → {title(received)}（三连）"
    return None


@dataclass
class PendingSale:
    stamp: float
    instance: int
    round_no: int | None
    effect: int | None
    units: dict
    slots: dict
    balance: int | None
    reported: bool = False


def equipment_line(name, target, result=None):
    line = f"装备效果\t{name}\t{target}"
    return line + "\t" + result if result else line


def combined_equipment(bought, before, after, band_merge):
    # The bought material can be consumed before it ever gets an inventory UID.
    # Count templates, so a replacement UID or a change of wearer is not a consumption.
    prior, current = Counter(before.values()), Counter(after.values())
    if bought is not None:
        prior[bought] += 1
    consumed, gained = prior - current, current - prior
    lines = []
    for product in gained.elements():
        parts = rules().fusions.get(product)
        if parts and all(consumed[p] for p in parts):
            for p in parts:
                consumed[p] -= 1
            lines.append(equipment_line("装备组合", "＋".join(map(title, parts)), title(product)))
        base = rules().equipment_from.get(product)
        if base is None or not consumed[base]:
            continue
        if consumed[base] >= 2:
            consumed[base] -= 2
            if not band_merge:
                lines.append(equipment_line("装备合并", title(base), title(product)))
        else:
            consumed[base] -= 1
            if base == bought and prior[base] - 1 <= current[base]:
                lines.append(equipment_line("买入结果", title(bought), title(product)))
            else:
                lines.append(equipment_line("装备变化", f"{title(base)} −1", f"{title(product)} +1"))
    return lines


class EquipmentLog:
    def __init__(self):
        self.requests = deque(maxlen=16)
        self.reward = None
        self.dice = ()
        self.selected = None
        self.projections = {}
        self.bonds = None

    def boundary(self):
        self.reward = None
        self.dice = ()
        self.selected = None
        self.bonds = None

    def promotions(self, number, units):
        lines = []
        for item, (used_round, target, base) in list(self.projections.items()):
            if number <= used_round:
                continue
            if number == used_round + 1 and item in units and units.get(target) == base:
                continue
            if (number == used_round + 1 and item not in units
                    and rules().promoted_from.get(units.get(target)) == base):
                lines.append(equipment_line(title(rules().item_ids["chess_item_5_04_e_a"]), title(base), "晋升为精锐"))
            del self.projections[item]
        return lines

    def snapshot(self, match, state, stamp, before, slots, funds, worn, bonds):
        while self.requests and stamp - self.requests[0][0] >= 5:
            self.requests.popleft()
        if not self.requests:
            return []
        units = match.units
        for request in self.requests:
            when, target, item = request
            template, operator = before.get(item), before.get(target)
            attached = worn.get(item) == target
            if (when <= stamp and str(template) in rules().data["shopItemNamesByIdentifier"]
                    and str(operator) in rules().operators and (item not in units or attached)):
                break
        else:
            return []
        self.requests.remove(request)
        base = rules().equipment_from.get(template, template)
        name, who = title(template), title(operator)
        action = f"装备\t{name}\t{who}"
        result = None
        item_key = rules().item_keys[template]
        base = rules().item_keys[base]
        if attached and item in units:
            if item_key == 'chess_item_5_04_e_a':
                self.projections[item] = (match.round, target, operator)
            return [action]
        elif base in ('chess_item_1_03_e_a', 'chess_item_3_11_e_a', 'chess_item_3_15_e_a'):
            if funds is not None:
                result = f"资金 {funds} → {match.balance}"
        elif base in ('chess_item_2_05_e_a', 'chess_item_2_07_e_a'):
            if base == 'chess_item_2_05_e_a':
                result = f"之后每回合额外收入 +{2 if item_key == 'chess_item_2_05_e_b' else 1}"
            else:
                result = f"下回合额外收入 +{4 if item_key == 'chess_item_2_07_e_b' else 2}"
        elif base == 'chess_item_1_04_e_a' and bonds and self.bonds:
            changes = [f"{bond} {self.bonds[bond][1]} → {value[1]}"
                       for bond, value in bonds.items() if bond in self.bonds and value[1] != self.bonds[bond][1]]
            result = "、".join(changes)
        elif base in ('chess_item_5_03_e_a', 'chess_item_2_06_e_a', 'chess_item_2_02_e_a'):
            gained = [title(v) for i, v in units.items() if before.get(i) != v and str(v) in rules().operators]
            if gained:
                result = "获得 " + "、".join(gained)
        elif base in ('chess_item_4_01_e_a', 'chess_item_5_02_e_a', 'chess_item_4_15_e_a'):
            count = 2 if item_key == 'chess_item_4_15_e_b' else 1
            if match.slots != slots and match.slots:
                self.reward = (name, count, match.slots.copy())
                result = f"{len(match.slots)} 选 {count}"
                if base == 'chess_item_5_02_e_a' and target not in units:
                    result = "消耗目标，" + result
        elif base == 'chess_item_5_06_e_a':
            marker = state.find(b"\x00\x0eskill_change_1")
            options = tuple(int(m[1]) for m in wire_keys(BAND_KEY, state[:marker])) if marker >= 0 else ()
            if len(options) == 3:
                self.dice = options
                result = "、".join(rules().band_names.get(i, f"指令 #{i}") for i in options)
        elif item_key == 'chess_item_5_04_e_b' and rules().promoted_from.get(units.get(target)) == operator:
            result = "晋升为精锐"
        elif base == 'chess_item_5_09_e_a':
            result = "刷新货架"
        return [f"{action}\t{result}" if result else action]

    def claim(self, ident, old_slots, slots):
        if not self.reward:
            return None
        name, count, expected = self.reward
        self.reward = None
        if ident not in expected.values() or old_slots != expected:
            return None
        if count > 1 and len(slots) == len(expected) - 1 and slots.items() <= expected.items():
            self.reward = (name, count - 1, slots.copy())
        return equipment_line(name, "领取 " + title(ident))


class Match:
    def __init__(self):
        self.login_account = None
        self.loadouts = {}
        self.battle = BattleLog(rules().data["roundSelectionOptions"], rules().enemies, rules().extra_enemy_keys)
        self.review = BossReview()
        self.round = None
        self.seat = None
        self.equipment = EquipmentLog()
        self.enemies = {}
        self.balance = None
        self.slots = {}
        self.units = {}
        self.roster_known = False
        self.purchase = {}
        self.sale = None
        self.substitute_round = None
        self.board = {}
        self.board_requests = deque(maxlen=32)
        self.level = None
        self.level_request = None
        self.refresh_requests = deque(maxlen=16)
        self.battle_round = None
        self.last_combat_bonds = None
        self.bond_frames = {}
        self.saw_local_combat = False
        self.bond_event = None
        self.bonds_by_seat = {}
        self.starting_effect = None
        self.band_announced = False
        self.effect = None
        self.last_effect = None
        self.choices = ()
        self.band_requests = deque(maxlen=16)
        self.seen_phases = set()
        self.pepe_refresh = False
        self.promotion_from_opening = False
        self.promotion_seen = set()
        self.last_battle_roster_round = None
        self.victoria_buys = None
        self.sargon_gains = None
        self.siracusa_refreshes = None
        self.pending_shop_gift = None

    def change_round(self, number):
        if number != self.round:
            if self.round is not None:
                self.band_requests.clear()
            if self.round is not None and number != self.round + 1:
                last_level = self.level if number > self.round else None
                seat = self.seat
                nicknames = self.battle.nicknames if number > self.round else {}
                self.__init__()
                self.level = last_level
                self.seat = seat
                self.battle.nicknames = nicknames
            # A round notification can fall between a request and its reply.
            # Balances and shelves change at the boundary; owned instances persist.
            self.purchase = {
                k: v for k, v in self.purchase.items() if v[0] == self.round
            }
            self.round = number
            self.equipment.boundary()
            self.enemies = {}
            self.slots = {}
            self.balance = None
            self.seen_phases.clear()
            self.choices = ()
            self.effect = None
            self.pepe_refresh = False
            self.promotion_seen.clear()
            self.promotion_from_opening = False
            self.siracusa_refreshes = None
            self.pending_shop_gift = None

    def effect_transition(self):
        previous = self.last_effect
        self.last_effect = self.effect
        if (self.effect in rules().band_stages and previous in rules().band_stages and previous != self.effect
                and rules().band_names[previous] == rules().band_names[self.effect]):
            return f"指令状态\t\t\t{rules().band_names[self.effect]} {effect_id(previous)} → {effect_id(self.effect)}"
        return None

    def band_phase(self, body, phase, number, prior_round, stamp, snapshot):
        if phase in self.seen_phases:
            return []
        self.seen_phases.add(phase)
        self.effect, self.choices = band_options(body)
        if self.starting_effect is None and number == 1 and phase == 3:
            self.starting_effect = self.effect
        lines = []
        if not self.band_announced and self.starting_effect in rules().band_names:
            lines.append(f"分队策略\t\t\t{rules().band_names[self.starting_effect]} {effect_id(self.starting_effect)}")
            self.band_announced = True
        elif self.last_effect is None and self.effect in rules().band_names and self.starting_effect is None:
            lines.append(f"当前指令\t\t\t{rules().band_names[self.effect]} {effect_id(self.effect)}")
        transition = self.effect_transition()
        if transition:
            lines.append(transition)
        if snapshot is None:
            return lines
        previous_units = self.units
        had_roster = self.roster_known
        old_level = self.level
        old_slots, old_balance = self.slots, self.balance
        self.level, self.balance, self.slots, owned = snapshot
        self.units, positions = owned
        if positions is not None:
            self.board = positions
        self.roster_known = True
        self.equipment.bonds = phase_bonds(body)
        lines.extend(self.equipment.promotions(number, self.units))
        if phase in (2, 3) and prior_round != number:
            self.promotion_from_opening = True
            self.siracusa_refreshes = 0
            if number == 1 and self.effect == 66:
                self.victoria_buys = 0
            if self.effect == 69:
                if number == 1 or (old_level is not None and self.level != old_level):
                    self.sargon_gains = 0
                if (number == 1 or had_roster) and self.economy_active(body):
                    gains = acquired_templates(previous_units if had_roster else {}, self.units)
                    discount = self.sargon_discount(gains)
                    if discount:
                        lines.append(discount)
        if (phase in (2, 3) and self.sale and prior_round != number
                and 0 <= stamp - self.sale.stamp < 5 and self.sale.instance in self.units):
            self.sale = PendingSale(self.sale.stamp, self.sale.instance, number, self.effect,
                                    self.units.copy(), self.slots, self.balance)
        if phase == 4:
            self.last_battle_roster_round = number
            self.pending_shop_gift = None
        if phase in (2, 3) and self.level_request:
            when, requested_level, funds = self.level_request
            if ((prior_round != number or funds is None) and 0 <= stamp - when < 5
                    and requested_level in (None, self.level)):
                self.level_request = when, self.level, self.balance
        if (self.effect == 8 and phase in (2, 3) and number == 3
                and prior_round == 2 and had_roster):
            gained = [self.units[i] for i in sorted(self.units.keys() - previous_units.keys())]
            chess_ids = [rules().operators.get(str(v), {}).get("chessId", "") for v in gained]
            if (len(gained) == 2 and any(k.startswith("chess_char_2_") for k in chess_ids)
                    and any(k.startswith("chess_char_4_") for k in chess_ids)):
                names = "、".join(title(v) for v in gained)
                lines.append(effect_line(8, names))
        if phase in (2, 3) and number != prior_round:
            gift = None
            if number == 1 and prior_round is None:
                expected = rules().fixed_gifts.get(self.effect, {}).get(1)
                if expected is not None and list(self.units.values()).count(expected) == 1:
                    gift = expected
            elif (self.last_battle_roster_round == prior_round == number - 1 and had_roster
                    and (self.effect in (18, 19) or previous_units.items() <= self.units.items())):
                gained = [self.units[i] for i in self.units.keys() - previous_units.keys()]
                gift = round_gift(self.effect, number, self.level, gained)
            if gift is not None:
                lines.append(effect_line(self.effect, title(gift)))
        if phase in (2, 3) and (old_balance is None or self.slots != old_slots):
            shelf = shelf_line(self.slots)
            if lines:
                lines[-1] += "\n" + shelf
            else:
                lines.append(shelf)
        return lines

    def confirmed_band_action(self, request, state, before, old_slots, old_units, had_roster):
        kind, target = request
        effect = self.effect
        if kind == "tile" and effect in TILE_EFFECTS:
            return effect_line(effect, target)
        if kind == "click" and effect == 74:
            if before is not None and before - self.balance != 1:
                return None
            detail = "货架"
        elif kind == "click" and effect == 78:
            detail = "货架装备"
            if before is not None:
                changed = [i for i in old_slots.keys() | self.slots.keys()
                           if old_slots.get(i) != self.slots.get(i)]
                if before != self.balance or len(changed) != 1:
                    return None
                old, new = old_slots.get(changed[0]), self.slots.get(changed[0])
                equipment = rules().data["shopItemNamesByIdentifier"]
                if str(new) not in equipment or (old is not None and str(old) not in equipment):
                    return None
                detail = title(new) if old is None else f"{title(old)} → {title(new)}"
        elif kind == "slot" and effect == 92 and target in self.slots:
            old = old_slots.get(target)
            if before is not None and (before != self.balance or old == self.slots[target]
                    or any(v != self.slots.get(i) for i, v in old_slots.items() if i != target)
                    or self.slots.keys() != old_slots.keys()):
                return None
            old_name = title(old) if old is not None else "未知"
            detail = f"货位 {target}　{old_name} → {title(self.slots[target])}"
        elif kind == "unit" and effect == 99 and had_roster and self.roster_known:
            old = rules().operators.get(str(old_units.get(target)), {})
            new = rules().operators.get(str(self.units.get(target)), {})
            if not (old and new and not old["isGolden"] and new["isGolden"] and old["charId"] == new["charId"]):
                return None
            detail = f"{old['name']} → {title(self.units[target])}"
        elif kind == "unit" and effect in UNIT_MARKS and self.roster_known and target in self.units:
            tag = UNIT_MARKS[effect]
            if str(self.units[target]) not in rules().operators or (len(tag).to_bytes(2, "big") + tag
                    + target.to_bytes(4, "big")) not in state:
                return None
            detail = title(self.units[target])
        else:
            return None
        return effect_line(effect, detail)

    def inferred_band_action(self, request, before, old_slots, old_units):
        """Require the same active effect on both sides and a compatible state delta."""
        kind, target = request
        effect = self.effect
        delta = self.balance - before
        changed_slots = {i for i in old_slots.keys() | self.slots.keys()
                         if old_slots.get(i) != self.slots.get(i)}
        gained = [self.units[i] for i in sorted(self.units.keys() - old_units.keys())]
        retained = old_units.items() <= self.units.items()
        target_unit = old_units.get(target)
        if kind == "click" and effect in (79, 106):
            price = 1 if effect == 79 else 3
            if delta != -price or not changed_slots or old_units != self.units:
                return None
            detail = "货架"
        elif kind == "click" and effect == 80:
            if not 1 <= delta <= 6 or changed_slots or old_units != self.units:
                return None
            detail = f"资金 +{delta}"
        elif kind == "click" and effect in RECRUIT_BOND:
            if (delta > 0 or (effect == 68 and self.level < 4)
                    or changed_slots or not retained or len(gained) != 1
                    or gained[0] not in rules().reward_bonds[RECRUIT_BOND[effect]]
                    or not 0 < operator_tier(gained[0]) <= self.level):
                return None
            detail = title(gained[0])
        elif kind == "click" and effect in (54, 55, 75):
            if (delta > 0 or (effect != 75 and delta != 0) or not retained
                    or not gained_from_shelf(effect, old_slots, self.slots, gained)):
                return None
            detail = "、".join(map(title, gained))
        elif kind == "slot" and effect in (rules().iberia_shop_effect, 86):
            old = old_slots.get(target)
            if changed_slots != {target} or delta != -1 or old_units != self.units:
                return None
            if effect == 86 and str(old) in rules().data["shopItemNamesByIdentifier"] and target not in self.slots:
                detail = f"货位 {target}　{title(old)}"
            elif effect == rules().iberia_shop_effect and self.slots.get(target) in rules().reward_bonds["iberiaShip"]:
                new = self.slots[target]
                if not 0 < operator_tier(new) <= operator_tier(old):
                    return None
                detail = f"货位 {target}　{title(old)} → {title(new)}"
            else:
                return None
        elif kind == "click" and effect == 73:
            detail = "下一件装备"
        elif kind == "unit" and str(target_unit) in rules().operators:
            name = title(target_unit)
            if effect in (87, 89, 90, 97):
                detail = name
            elif effect == 96 and delta == 0 and retained and gained == [target_unit]:
                detail = name
            elif effect == 105 and delta >= 0 and self.units == {i: v for i, v in old_units.items() if i != target}:
                detail = name
            elif effect in (83, 112):
                others = {i: v for i, v in old_units.items() if i != target}
                if not others.items() <= self.units.items():
                    return None
                replacements = [v for i, v in self.units.items() if i not in others]
                if len(replacements) != 1 or replacements[0] == target_unit:
                    return None
                new = replacements[0]
                old_tier, new_tier = operator_tier(target_unit), operator_tier(new)
                if effect == 83 and not (delta == -1 and new in rules().reward_bonds["yanShip"] and 0 < new_tier <= old_tier):
                    return None
                if effect == 112 and not (delta == 0 and self.round >= 4 and old_tier and new_tier == min(old_tier + 1, 6)):
                    return None
                detail = f"{name} → {title(new)}"
            else:
                return None
        else:
            return None
        return effect_line(effect, detail)

    def promotion_passive(self, before, bought):
        effect = self.effect
        if effect not in (76, 78) or effect in self.promotion_seen:
            return None
        bases = rules().promoted_from if effect == 76 else rules().equipment_from
        consumed = Counter(v for i, v in before.items() if self.units.get(i) != v)
        promoted = []
        for instance, template in self.units.items():
            base = bases.get(template)
            if base is None or before.get(instance) == template:
                continue
            same_operator = effect == 76 and before.get(instance) == base
            needed = 3 if effect == 76 else 2
            if same_operator or consumed[base] + int(bought == base) >= needed:
                promoted.append(title(base))
        if not promoted:
            return None
        self.promotion_seen.add(effect)
        target = "、".join(promoted)
        if not self.promotion_from_opening:
            target += "（待确认）"
        return effect_line(effect, target)

    def economy_active(self, state):
        # Both strategies replace their economic passive at six deployed members.
        faction, bond = ("维多利亚", "victoriaShip") if self.effect == 66 else ("萨尔贡", "sargonShip")
        bonds = phase_bonds(state)
        if bonds is not None:
            return bonds[faction][2] < 6
        deployed = {rules().promoted_from.get(self.units[i], self.units[i])
                    for i, (r, c, _) in self.board.items() if r >= 0 and c >= 0 and i in self.units}
        return len(deployed.intersection(rules().reward_bonds[bond])) < 6

    def sargon_discount(self, gains):
        if self.sargon_gains is None or self.sargon_gains >= 3 or self.level >= 6:
            return None
        self.sargon_gains += sum(v in rules().reward_bonds["sargonShip"] for v in gains)
        if self.sargon_gains >= 3:
            return effect_line(69, f"调配中心 Lv.{self.level} 升本费用 −3")
        return None

    def economy_result(self, state, stamp, before, bought, refreshed):
        effect = self.effect
        if effect not in (66, 69, 82):
            self.pending_shop_gift = None
            return None
        if effect in (66, 69) and not self.economy_active(state):
            self.pending_shop_gift = None
            return None
        if effect == 69:
            if before is None or not self.roster_known:
                self.sargon_gains = None
                return None
            gains = acquired_templates(before, self.units)
            return self.sargon_discount(gains)
        due = False
        if effect == 66 and bought in rules().reward_bonds["victoriaShip"] and self.victoria_buys is not None:
            self.victoria_buys += 1
            due = self.victoria_buys % 3 == 0
        elif effect == 82 and refreshed and self.siracusa_refreshes is not None:
            self.siracusa_refreshes += 1
            due = self.siracusa_refreshes == 4
        if due and before is not None:
            self.pending_shop_gift = (effect, stamp, before)
        if self.pending_shop_gift is None:
            return None
        origin, when, baseline = self.pending_shop_gift
        if origin != effect or not 0 <= stamp - when < 5:
            self.pending_shop_gift = None
            return None
        if not self.roster_known:
            return None
        gained = acquired_templates(baseline, self.units)
        if effect == 66:
            rewards = [v for v in gained if 0 < rules().equipment_tiers.get(v, 0) <= self.level]
        else:
            rewards = [v for v in gained if v in rules().reward_bonds["siracusaShip"]
                       and 0 < operator_tier(v) <= self.level]
        if rewards:
            self.pending_shop_gift = None
            if len(rewards) == 1:
                return effect_line(effect, title(rewards[0]))
        return None

    def sale_result(self, stamp, previous, previous_units, effects):
        sale = self.sale
        if stamp - sale.stamp >= 5:
            self.sale = None
            return None
        if stamp < sale.stamp:
            return None
        instance = sale.instance
        sold = sale.units.get(instance)
        removed = self.roster_known and instance in previous_units and instance not in self.units
        is_substitute = (self.effect == 98 and sale.effect in (None, 98)) or (sale.effect == 98 and not effects)
        if is_substitute and sale.round_no == self.round and self.substitute_round != self.round:
            if self.roster_known:
                swap = substitute_exchange(instance, sale.units, self.units, sale.slots, self.slots)
                if swap:
                    self.substitute_round = self.round
                    self.sale = None
                    return effect_line(98, swap)
            operator = rules().operators.get(str(sold), {})
            if (operator and not operator["isGolden"]
                    and (removed or sale.reported) and sale.balance in (None, self.balance)):
                if not sale.reported:
                    sale.reported = True
                    return effect_line(98, f"{title(sold)} → ？")
                return None
        if (removed or (sale.reported and self.roster_known and instance not in self.units)
                or (not self.roster_known and previous is not None and self.balance > previous)):
            self.sale = None
            template = previous_units.get(instance, sold)
            label = title(template) if template is not None else f"单位 #{instance}"
            self.units.pop(instance, None)
            income = self.balance - previous if previous is not None and self.balance > previous else "—"
            return f"出售\t收入 {income}\t余额 {self.balance}\t{label}"
        return None

    def piece_name(self, seat, ident):
        row = rules().operators.get(str(ident), {})
        if row.get("chessType") == "DIY":
            base = row["chessId"][:-1] + "a"
            pick = self.loadouts.get(seat, {}).get(base)
            if pick:
                char = pick["charId"]
                return rules().data["extraOperatorNames"].get(char, char) + ("（精锐）" if row["isGolden"] else "")
        return title(ident)

    def restore_opening(self, body, stamp):
        sections = list(player_sections(body))
        account = len(self.login_account).to_bytes(2, "big") + self.login_account
        own = [seat for seat, start, _ in sections if body.startswith(account, start)]
        if len(own) != 1:
            return None
        self.seat = own[0]
        resumed = reconnect_snapshot(body, sections, self.seat)
        if not resumed:
            return None
        phase, state = resumed
        # The embedded phase supplies the viewed wave. Use the identified owner's
        # board for the economy baseline even when the view belongs to a teammate.
        self.handle(True, 0x12E, phase, stamp)
        number, money, slots, end = shop(state)
        self.change_round(number)
        self.level, self.balance, self.slots = state[4], money, slots
        owned, board_end = roster_with_end(state, end)
        if owned and owned[1] is not None:
            self.units, self.board = owned
            self.roster_known = True
            self.equipment.bonds = read_bond_table(state, board_end)
        self.enemies = self.battle.counts
        return [f"重连同步\t余额 {money}\t调配中心 Lv.{self.level}\n" + shelf_line(slots)]

    def handle(self, incoming, kind, body, stamp):
        if not incoming and kind == 0x05:
            size = int.from_bytes(body[:2], "big")
            if 1 <= size <= 20 and len(body) >= 2 + size and body[2:2+size].isdigit():
                self.login_account = body[2:2+size]
        if incoming and kind == 0x12C:
            self.loadouts = operator_loadouts(body)
        lines = self._operations(incoming, kind, body, stamp)
        self.bond_event = None
        self.bonds_by_seat = {}
        if incoming and kind == 0x12E and len(body) >= 3 and 1 <= body[2] <= 99 and (
                body[0] in range(1, 5) or body[:2] == b"\x00\x07"):
            self.snapshot_bonds(body)
        elif not incoming and self.last_combat_bonds is not None:
            self.record_combat_bonds(kind, body)
        self.battle.handle(incoming, kind, body, self.seat, shop, roster)
        if incoming and kind == 0x12C and self.login_account is not None and self.round is None:
            sync = self.restore_opening(body, stamp)
            if sync is not None:
                return sync
        self.review.event = None
        if self.battle.phase == 6:
            if incoming and kind == 0x12E and self.review.round != self.battle.number:
                groups, rosters = boss_lineups(body, roster_with_end, read_bond_table)
                self.review = BossReview()
                self.review.start(self.battle.number, self.seat, groups, rosters, rules().operators, title, self.piece_name)
            elif incoming and kind == 0x16E:
                self.review.broadcast(body, stamp, self.battle.player)
            elif not incoming and kind == 0x155:
                self.review.report(body)
            elif incoming and kind == 0x15C:
                self.review.confirm(body)
        elif (self.battle.phase == 7 and self.review.round == self.battle.number
              and not incoming and kind == 0x155):
            self.review.report(body)
        if self.battle.number == self.round:
            self.enemies = self.battle.counts
        if lines and self.loadouts.get(self.seat):
            def fill_slot(match):
                return self.piece_name(self.seat, int(match[1]))
            lines = [re.sub(r"棋子 #(\d+)(?:（精锐）)?", fill_slot, line) for line in lines]
        return lines

    def snapshot_bonds(self, body):
        seat, phase, number = body[:3]
        hp = health(body, 11)
        if phase in (4, 6) and self.battle_round != number:
            self.battle_round = number
            self.bond_frames.clear()
            self.saw_local_combat = False
            stage = "战前"
        elif phase in (2, 3) and self.battle_round == number - 1:
            self.battle_round = None
            number -= 1
            stage = "战后"
        elif phase == 7 and hp and self.battle_round == number:
            self.battle_round = None
            stage = "战后"
        else:
            return
        self.bonds_by_seat = player_bond_states(body, hp) if hp else {seat: phase_bonds(body)}
        if phase == 7 and self.seat in hp and self.bonds_by_seat.get(self.seat) is None and self.saw_local_combat:
            self.bonds_by_seat[self.seat] = self.last_combat_bonds
            stage = "末战记录"
        self.bond_event = (number, stage, self.bonds_by_seat.get(self.seat))
        local = self.bond_event[2]
        self.last_combat_bonds = (local.copy() if stage == "战前" and seat == self.seat
                                  and local is not None and hp.get(seat, 1) > 0 else None)

    def record_combat_bonds(self, kind, body):
        if self.battle.number != self.battle_round or self.battle.view_seat != self.seat:
            return
        if self.battle.phase == 6 and kind == 0x155 and len(body) >= 7 and body[4] == self.seat:
            actions = frame_actions(body, 7)
            if not actions:
                return
            frame = int.from_bytes(body[:4], "big")
            updates = [(args[1], args[4]) for op, args in actions if op == 12 and len(args) == 5
                       and args[0] == self.seat and args[2] == 0]
        elif self.battle.phase == 4 and kind == 0x153 and len(body) >= 8:
            frame, count = struct.unpack_from(">HH", body, 4)
            if not count or len(body) != 8 + 6 * count:
                return
            updates = [(ident, total) for ident, _, total in struct.iter_unpack(">HHH", body[8:])]
        elif self.battle.phase == 4 and kind == 0x137 and body[:1] == bytes([self.battle_round]):
            if leak_ids(body) is not None:
                self.saw_local_combat = True
            return
        else:
            return
        self.saw_local_combat = True
        for ident, total in updates:
            name = rules().bonds.get(ident)
            if name not in self.last_combat_bonds or frame < self.bond_frames.get(ident, -1):
                continue
            active, _, members = self.last_combat_bonds[name]
            self.last_combat_bonds[name] = (active, total, members)
            self.bond_frames[ident] = frame

    def display_state(self):
        players = tuple(self.battle.player(s, self.seat) for s in range(1, 5)) if self.battle.nicknames else ()
        if self.battle.number == self.round:
            return self.round, self.balance, self.enemies, self.battle.rows, self.battle.phase, players
        return self.round, self.balance, self.enemies, (), None, players

    def _operations(self, incoming, kind, body, stamp):
        """Return operation lines; snapshots are replaced in place."""
        if not incoming and kind in (0x13B, 0x13D, 0x141, 0x143, 0x145, 0x147, 0x14D, 0x178):
            self.pending_shop_gift = None
        if incoming and kind == 0x12C:
            bands = {m[0].decode() for m in wire_keys(STARTING_BAND, body)}
            if len(bands) == 1:
                self.starting_effect = rules().data["bandStartingEffects"].get(bands.pop())
        elif incoming and kind == 0x12E and len(body) >= 3 and 1 <= body[2] <= 99:
            phase, number = body[1:3]
            if body[0] and self.seat not in (None, body[0]):
                if health(body, 11).get(self.seat) == 0:
                    self.change_round(number)
                return []
            player = phase_player(body) if body[0] in (1, 2, 3, 4) and phase in (2, 3, 4) else None
            scoped = player[1] if player else body
            if player is None and len(health(body, 11)) > 1:
                scoped = b""
            prior_round = self.round
            self.change_round(number)
            if body[0] in (1, 2, 3, 4):
                self.seat = body[0]
            if body[0] in (1, 2, 3, 4) and phase in (2, 3, 4):
                return self.band_phase(scoped, phase, number, prior_round, stamp, player[0] if player else None)
        elif not incoming and kind == 0x137 and body and 1 <= body[0] <= 99:
            # Joining mid-battle can miss the start marker but see the result report.
            if self.round in (None, body[0]):
                self.battle_round = body[0]
        elif incoming and kind in (0x132, 0x162):
            state = body[7:] if kind == 0x162 else body
            fields = shop(state)
            if not fields:
                return []
            if kind == 0x162 and body[:4] in self.purchase and (self.seat or 1) != state[0]:
                _, slot, _, free_choice = self.purchase[body[:4]]
                nicknames = self.battle.nicknames
                self.__init__()
                self.battle.nicknames = nicknames
                self.seat = state[0]
                self.purchase[body[:4]] = (None, slot, None, free_choice)
            if state[0] != (self.seat or 1):
                return []
            number, money, slots, end = fields
            prior_round, prior_effect = self.round, self.effect
            self.change_round(number)
            if kind == 0x162:
                self.seat = state[0]
            previous = self.balance
            old_slots, old_level = self.slots, self.level
            previous_units = self.units
            had_roster = self.roster_known
            self.balance, self.slots = money, slots
            worn = {}
            owned = roster(state, end, worn)
            if owned is not None:
                self.units, positions = owned
                if positions is not None:
                    self.board = positions
            self.roster_known = owned is not None
            self.level = state[4]
            bonds = phase_bonds(state)
            equipment_lines = self.equipment.promotions(number, self.units) if owned else []
            if kind == 0x132 and had_roster and owned:
                equipment_lines.extend(self.equipment.snapshot(
                    self, state, stamp, previous_units, old_slots, previous, worn, bonds))
            self.equipment.bonds = bonds
            effects = wire_keys(BAND_KEY, state)
            self.effect, self.choices = band_options(state)
            if self.equipment.selected is not None and kind == 0x132:
                if self.equipment.selected == self.effect:
                    equipment_lines.append(equipment_line(title(rules().item_ids["chess_item_5_06_e_a"]), "选择 " + rules().band_names.get(self.effect, f"指令 #{self.effect}")))
                self.equipment.selected = None
            if self.effect == 69 and old_level is not None and self.level != old_level:
                self.sargon_gains = 0
            transition = self.effect_transition()
            level_line = None
            if self.level > (1 if old_level is None else old_level):
                single_upgrade = old_level is not None and self.level == old_level + 1
                action = "升本" if single_upgrade else "等级同步"
                cost = "—"
                if kind == 0x132 and self.level_request and single_upgrade:
                    when, requested_level, funds = self.level_request
                    if (
                        0 <= stamp - when < 5
                        and requested_level == old_level
                        and previous is not None
                        and previous == funds
                        and money <= funds
                    ):
                        cost = funds - money
                start = old_level if old_level is not None else "?"
                level_line = f"{action}\t花费 {cost}\t余额 {money}\t调配中心 Lv.{start} → Lv.{self.level}"
                if self.effect == 29 and single_upgrade and self.level in (2, 4, 6) and cost != "—":
                    self.pepe_refresh = True
            # Only the immediate snapshot can attribute a balance delta to this
            # request. Level changes remain observable on all later snapshots.
            self.level_request = None
            operation = None
            refresh_effect = None
            refreshed = False
            if kind == 0x132 and self.band_requests:
                when, request, expected_effect = self.band_requests.popleft()
                if 0 <= stamp - when < 5 and request[0] == "choice":
                    same_stage_family = (expected_effect in rules().band_stages and self.effect in rules().band_stages
                                         and rules().band_names[expected_effect] == rules().band_names[self.effect])
                    if self.effect in rules().band_names and (self.effect == expected_effect or same_stage_family):
                        operation = effect_line(72, rules().band_names[self.effect])
                elif 0 <= stamp - when < 5 and expected_effect in (None, self.effect):
                    operation = self.confirmed_band_action(
                        request, state, previous, old_slots, previous_units, had_roster
                    )
                    if (operation is None and expected_effect is not None and previous is not None
                            and old_level == self.level and had_roster and self.roster_known):
                        operation = self.inferred_band_action(request, previous, old_slots, previous_units)
            if kind == 0x132 and self.refresh_requests:
                while (
                    self.refresh_requests and stamp - self.refresh_requests[0][0] >= 5
                ):
                    self.refresh_requests.popleft()
                if self.refresh_requests and stamp >= self.refresh_requests[0][0]:
                    when, reported = self.refresh_requests[0]
                    if previous is None and not reported:
                        # The opening shelf and a refresh reply share this kind.
                        operation = f"刷新请求\t花费 —\t余额 {money}\t结果待确认"
                        self.refresh_requests[0] = (when, True)
                    elif (
                        previous is not None
                        and self.level == old_level
                        and money <= previous
                        and (slots != old_slots or money < previous)
                    ):
                        label = "刷新结果" if reported else "刷新"
                        refreshed = True
                        operation = f"{label}\t花费 {previous-money}\t余额 {money}"
                        if self.pepe_refresh and self.effect == 29:
                            refresh_effect = effect_line(29, "货架")
                        self.pepe_refresh = False
                        self.refresh_requests.popleft()
            bought = None
            purchased_slot_item = None
            if kind == 0x162:
                pending = self.purchase.pop(body[:4], None)
                if pending and body[6] == 1:
                    request_round, slot, ident, free_choice = pending
                    if request_round != number or ident is None:
                        ident = old_slots.get(slot)
                    purchased_slot_item = ident
                    if ident is None and had_roster and owned is not None:
                        added = [
                            v for i, v in self.units.items() if i not in previous_units
                        ]
                        if len(added) == 1:
                            if rules().operators.get(str(added[0]), {}).get("isGolden"):
                                consumed = {
                                    v
                                    for i, v in previous_units.items()
                                    if i not in self.units
                                }
                                merged = [
                                    v
                                    for v in consumed
                                    if triple_on_purchase(v, previous_units, self.units)
                                ]
                                if len(merged) == 1:
                                    ident = merged[0]
                            elif added[0] not in rules().equipment_from and added[0] not in rules().fusions:
                                ident = added[0]
                    bought = ident
                    label = title(ident) if ident is not None else f"货位 #{slot}"
                    category = (
                        "干员"
                        if str(ident) in rules().operators
                        else (
                            "装备"
                            if str(ident) in rules().data["shopItemNamesByIdentifier"]
                            else "商品"
                        )
                    )
                    if owned is not None and triple_on_purchase(
                        ident, previous_units, self.units
                    ):
                        label += "（三连）"
                    cost = (
                        f"净支 {previous-money}"
                        if previous is not None and previous >= money
                        else "净支 —"
                    )
                    operation = f"买入{category}\t{cost}\t余额 {money}\t{label}"
                    if free_choice and request_round == number:
                        claimed = self.equipment.claim(ident, old_slots, slots)
                        if claimed:
                            equipment_lines.append(claimed)
            elif not operation and self.sale:
                operation = self.sale_result(stamp, previous, previous_units, effects)
            passive = None
            if not self.roster_known:
                self.promotion_from_opening = False
            elif (prior_round == number and had_roster and prior_effect == self.effect
                  and (kind == 0x132 or body[6] == 1)):
                passive = self.promotion_passive(previous_units, bought)
            if prior_round == number and prior_effect == self.effect and self.effect in (66, 69, 82):
                baseline = previous_units if had_roster else None
                if kind == 0x132 or body[6] == 1:
                    passive = self.economy_result(state, stamp, baseline, bought, refreshed)
            if prior_round == number and had_roster and owned and (kind == 0x132 or body[6] == 1):
                equipment_lines.extend(combined_equipment(
                    purchased_slot_item, previous_units, self.units, band_merge=self.effect == 78 and passive is not None))
            shelf = shelf_line(slots)
            lines = [line for line in (transition, level_line, operation, *equipment_lines, refresh_effect, passive) if line]
            if lines:
                lines[-1] += "\n" + shelf
                return lines
            if previous is None or old_slots != slots:
                return [shelf]
        elif not incoming and kind == 0x143 and len(body) == 13:
            target, item = struct.unpack_from(">II", body)
            self.equipment.requests.append((stamp, target, item))
            self.sale = self.level_request = None
            self.band_requests.clear()
            self.refresh_requests.clear()
        elif not incoming and kind in (0x178, 0x14D):
            self.sale = self.level_request = None
            self.refresh_requests.clear()
            if kind == 0x14D and len(body) == 1 and self.equipment.dice:
                if body[0] < len(self.equipment.dice):
                    self.equipment.selected = self.equipment.dice[body[0]]
                self.equipment.dice = ()
                return []
            request = band_target(body) if kind == 0x178 else None
            if kind == 0x178 and body and self.effect in TILE_EFFECTS:
                self.band_requests.clear()
                target = request[1] if request and request[0] == "tile" else "地块（坐标未知）"
                return [effect_line(self.effect, target)]
            if kind == 0x14D and len(body) == 1 and body[0] < len(self.choices):
                request = ("choice", self.choices[body[0]])
                self.choices = ()
            if request is not None:
                expected_effect = request[1] if request[0] == "choice" else self.effect
                self.band_requests.append((stamp, request, expected_effect))
        elif not incoming and kind == 0x13B and not body:
            self.band_requests.clear()
            self.sale = self.level_request = None
            if self.refresh_requests and self.refresh_requests[0][1]:
                self.refresh_requests.popleft()
            self.refresh_requests.append((stamp, False))
        elif not incoming and kind == 0x13D and len(body) == 6:
            self.band_requests.clear()
            self.refresh_requests.clear()
            self.level_request = None
            self.sale = None
            self.purchase[body[:4]] = self.round, body[4], self.slots.get(body[4]), body[5] == 1
            if len(self.purchase) > 64:
                del self.purchase[next(iter(self.purchase))]
        elif not incoming and kind == 0x145 and len(body) == 5:
            self.band_requests.clear()
            self.refresh_requests.clear()
            self.level_request = None
            self.sale = PendingSale(stamp, int.from_bytes(body[:4], "big"), self.round, self.effect,
                                    self.units.copy() if self.roster_known else {}, self.slots, self.balance)
        elif not incoming and kind == 0x141 and not body:
            self.band_requests.clear()
            self.refresh_requests.clear()
            self.sale = None
            self.level_request = stamp, self.level, self.balance
        elif not incoming and kind == 0x147 and len(body) >= 3:
            if len(body) == 3 + 10 * int.from_bytes(body[1:3], "big"):
                rows = sorted(struct.iter_unpack(">IhhBB", body[3:]))
                self.board_requests.append((self.round, self.board, rows))
        elif incoming and kind == 0x148 and self.board_requests and len(body) >= 3:
            n = int.from_bytes(body[1:3], "big")
            end = 3 + n * 10
            if body[0] != (self.seat or 1) or end > len(body):
                return []
            rows = sorted(struct.iter_unpack(">IhhBB", body[3:end]))
            for index, (number, before, requested) in enumerate(self.board_requests):
                if requested != rows or (number is not None and self.round not in (number, number + 1)):
                    continue
                for _ in range(index + 1):
                    self.board_requests.popleft()
                board = board_positions(rows)
                # Rapid drags may share the same pre-ack snapshot. The next drag
                # then starts from the position just confirmed by the server.
                for i, (rnd, origin, target) in enumerate(self.board_requests):
                    if origin is before:
                        self.board_requests[i] = (rnd, board, target)
                self.board = board
                return board_changes(before, board, self.units) or [f"阵容更新\t{len(board)} 个单位"]
        return []


def game_evidence(kind, body):
    """Only complete, structured server messages identify a match connection."""
    if kind == 0x12C:
        return bool((wire_keys(STAGE, body) or wire_keys(STARTING_BAND, body)) and any(player_sections(body)))
    return (kind == 0x12E and len(body) >= 13 and 1 <= body[0] <= 4 and 2 <= body[1] <= 7
            and 1 <= body[2] <= 99 and bool(health(body, 11)))


class Stream:
    """Incremental TCP reassembly with bounded reordering and late-attach resync."""

    def __init__(self, incoming=None):
        self.incoming = incoming
        self.seq = None
        self.pending = {}
        self.buffer = bytearray()
        self.synced = False
        self.gap_since = None

    def feed(self, seq, data, active_effect=None):
        if not data:
            return []
        if self.seq is None:
            self.seq = seq
        # Normalize sequence numbers across the 32-bit wrap.
        seq = self.seq + ((seq - self.seq + 0x80000000) % 0x100000000) - 0x80000000
        if seq + len(data) <= self.seq:
            return []
        if seq > self.seq:
            now = time.monotonic()
            if self.gap_since is None:
                self.gap_since = now
            if (
                len(self.pending) < 128
                and seq - self.seq < 262144
                and now - self.gap_since < 2
            ):
                if len(data) > len(self.pending.get(seq, b"")):
                    self.pending[seq] = data
                return []
            self.buffer.clear()
            self.synced = False
            self.seq = min(self.pending, default=seq)
            self.gap_since = None
        self.pending[seq] = data
        for pos in sorted(self.pending):
            if pos > self.seq:
                break
            piece = self.pending.pop(pos)
            if pos + len(piece) > self.seq:
                self.buffer.extend(piece[self.seq - pos :])
                self.seq = pos + len(piece)
        if not self.pending:
            self.gap_since = None
        out = []
        offset = 0
        partial = None
        while len(self.buffer) - offset >= 8:
            size, kind = struct.unpack_from(">II", self.buffer, offset)
            if (
                size > 131072
                or kind > 0x1000
                or kind == 0
                or (not self.synced and kind not in OBSERVED)
            ):
                self.synced = False
                offset += 1
                continue
            if len(self.buffer) - offset < 8 + size:
                if self.synced or self.incoming is None:
                    break
                expected = ANCHORS[self.incoming]
                if (
                    partial is None
                    and kind in expected
                    and expected[kind] in (size, None)
                ):
                    partial = offset
                offset += 1
                continue
            if (
                not self.synced
                and self.incoming is not None
                and not anchor_valid(self.incoming, kind, size, self.buffer, offset + 8, active_effect)
            ):
                offset += 1
                continue
            body = bytes(self.buffer[offset + 8 : offset + 8 + size])
            out.append((kind, body))
            self.synced = True
            partial = None
            offset += 8 + size
        if partial is not None:
            offset = partial
        del self.buffer[:offset]
        return out
