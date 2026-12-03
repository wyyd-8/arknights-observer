"""Boss-round broadcasts and damage reported by the local player's client."""

from collections import Counter
from datetime import datetime
import re
import struct


def elapsed_clock(seconds):
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return f"+{hours:02d}:{minutes:02d}:{seconds:02d}"


BOSS_ROUNDS = (14, 15)
OTHER_DAMAGE = "其他来源伤害"
DAMAGE_NOTICES = {
    7: "对领袖伤害超过 20%", 8: "对领袖伤害超过 50%", 9: "对领袖伤害超过 80%",
    10: "干员伤害达到 200,000", 11: "干员伤害达到 500,000", 12: "干员伤害达到 1,000,000",
}


def boss_lineups(body, roster_with_end, read_bond_table):
    """After the boss ID and group membership, deployed rosters precede their bond tables."""
    for boss in re.finditer(rb"boss_[0-9]+", body):
        if boss.start() < 2 or int.from_bytes(body[boss.start()-2:boss.start()], "big") != len(boss[0]):
            continue
        pos = boss.end() + 2
        groups = {}
        try:
            count = struct.unpack_from(">H", body, pos)[0]
            pos += 2
            if not 1 <= count <= 2:
                continue
            for _ in range(count):
                group, n = struct.unpack_from(">BH", body, pos)
                pos += 3
                if not 1 <= group <= 2 or not 1 <= n <= 4 or pos+n > len(body):
                    break
                for seat in body[pos:pos+n]:
                    if seat not in range(1, 5) or seat in groups:
                        return {}, {}
                    groups[seat] = group
                pos += n
            else:
                break
        except struct.error:
            continue
    else:
        return {}, {}

    rosters = {}
    for m in re.compile(rb"(?=[\x01-\x04]\x00[\x00-\x20])").finditer(body, pos):
        start = m.start()
        seat = body[start]
        if seat not in groups:
            continue
        owned, end = roster_with_end(body, start)
        if end is not None and read_bond_table(body, end) is not None:
            # Ambiguous records cannot identify an individual damage source reliably.
            rosters[seat] = owned[0] if seat not in rosters else {}
    return groups, rosters


def frame_actions(body, header_size):
    """Validate the entire action vector before applying any part of the frame."""
    if len(body) < header_size:
        return ()
    count = int.from_bytes(body[header_size-2:header_size], "big")
    pos = header_size
    actions = []
    for _ in range(count):
        if pos + 3 > len(body):
            return ()
        op, n = struct.unpack_from(">BH", body, pos)
        pos += 3
        if pos + 4*n > len(body):
            return ()
        args = struct.unpack_from(f">{n}I", body, pos)
        actions.append((op, args))
        pos += 4*n
    return actions if pos == len(body) else ()


class BossReview:
    def __init__(self):
        self.round = None
        self.seat = None
        self.group = None
        self.units = {}
        self.damage = Counter()
        self.sent = set()
        self.confirmed = set()
        self.notices = []
        self.event = None

    def start(self, number, seat, groups, rosters, operators, title, seat_title=None):
        if self.round == number:
            return
        self.__init__()
        self.round = number
        self.seat = seat
        self.group = groups.get(seat)
        self.units = {s: {i: seat_title(s, v) if seat_title else title(v)
                          for i, v in units.items() if str(v) in operators}
                      for s, units in rosters.items()}
        self.damage.update({name: 0 for name in self.units.get(seat, {}).values()})
        self.publish()

    def ranking(self):
        return sorted(self.damage.items(), key=lambda pair: (-pair[1], pair[0]))

    def publish(self):
        notices = tuple((stamp, name, text) for stamp, seat, name, text in self.notices)
        self.event = (self.round, notices, tuple(self.ranking()), len(self.sent - self.confirmed))

    def replay_summary(self, tz, relative_to=None):
        return {"notices": [{"time": datetime.fromtimestamp(stamp, tz).strftime("%H:%M:%S") if relative_to is None
                             else elapsed_clock(max(0, round(stamp-relative_to, 6))),
                             "seat": seat, "player": name if relative_to is None else f"{seat} 号位", "text": text}
                            for stamp, seat, name, text in self.notices],
                "localDamage": {"seat": self.seat, "ranking": self.ranking()} if self.sent else None}

    def report(self, body):
        if len(body) < 7 or body[4] != self.seat:
            return
        frame = int.from_bytes(body[:4], "big")
        if frame in self.sent:
            return
        additions = Counter()
        for op, args in frame_actions(body, 7):
            if op != 3 or len(args) != 4:
                continue
            value, ident, has_source, seat = args
            if seat != self.seat or not value:
                continue
            if not has_source or ident == 0xFFFFFFFF:
                name = OTHER_DAMAGE
            else:
                name = self.units.get(seat, {}).get(ident, f"未识别来源 #{ident}")
            additions[name] += value
        if additions:
            self.sent.add(frame)
            self.damage.update(additions)
            self.publish()

    def confirm(self, body):
        changed = False
        for op, args in frame_actions(body, 10):
            if op == 8 and len(args) >= 3 and args[1] == self.group:
                new = set(args[2:]) - self.confirmed
                changed |= bool(new & self.sent)
                self.confirmed.update(new)
        if changed:
            self.publish()

    def broadcast(self, body, stamp, player):
        if len(body) < 7:
            return
        seat, code, n = struct.unpack_from(">BHI", body)
        if code not in DAMAGE_NOTICES or seat not in range(1, 5) or len(body) != 7 + 4*n:
            return
        self.notices.append((stamp, seat, player(seat, self.seat), DAMAGE_NOTICES[code]))
        self.publish()
