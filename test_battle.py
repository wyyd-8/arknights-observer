"""Multiplayer round transitions using the V3_1 layouts from the group recording."""

import struct
import unittest

from battle import EnemyKind, extra_lineups, operator_loadouts, leak_ids, player_names
from battle_review import BossReview, OTHER_DAMAGE
from protocol import Match


def phase(seat, stage, number, hp, payload=b""):
    status = b"".join(struct.pack(">B3xH8x", s, h) for s, h in hp)
    return bytes([seat, stage, number]) + bytes(8) + struct.pack(">H", len(hp)) + status + payload


def string(key):
    return struct.pack(">H", len(key)) + key


def group(key, reward, ident):
    return string(key) + struct.pack(">BIHI", 255 if reward else 0, int(reward), 1, ident)


class BossReviewTests(unittest.TestCase):
    def test_damage_sources_deduplication_and_group_confirmation(self):
        review = BossReview()
        review.start(15, 2, {2: 1}, {2: {44: 1, 45: 2}}, {"1", "2"}, {1: "甲", 2: "乙"}.get)
        def hit(amount, source, flag, seat):
            return struct.pack(">BH4I", 3, 4, amount, source, flag, seat)
        report = (struct.pack(">IBH", 73, 2, 3) + hit(900, 44, 1, 2)
                  + hit(100, 0xFFFFFFFF, 0, 2) + hit(500, 17, 1, 3))
        review.report(report[:-1])
        self.assertFalse(review.sent)
        review.report(report)
        review.report(report)
        self.assertEqual(review.event[2:], ((("甲", 900), (OTHER_DAMAGE, 100), ("乙", 0)), 1))
        for group_id in (2, 1):
            review.confirm(struct.pack(">IIHBHIII", 4, 100, 1, 8, 3, 0, group_id, 73))
            self.assertEqual(review.event[-1], int(group_id != 1))
        review.start(15, 2, {}, {}, {}, str)
        self.assertEqual(sum(review.damage.values()), 1000)

    def test_only_boss_battle_broadcasts_enter_review(self):
        m = Match()
        notice = struct.pack(">BHI", 2, 7, 0)
        for number, stage in [(9, 4), (9, 6), (13, 4), (14, 3), (14, 6), (15, 3), (15, 6), (15, 7)]:
            m.handle(True, 0x12E, phase(1, stage, number, [(1, 21), (2, 18)]), 1)
            m.handle(True, 0x16E, notice, 2)
            if stage == 6:
                self.assertEqual(m.review.event[:2], (number, ((2, "2 号位", "对领袖伤害超过 20%"),)))
            else:
                self.assertIsNone(m.review.event)

    def test_boss_notices_only_keep_damage_milestones(self):
        m = Match()
        m.handle(True, 0x12E, phase(1, 6, 15, [(1, 21), (2, 18)]), 1)
        for code in (7, 13, 8, 15, 9, 16, 10, 18, 11, 99, 12):
            m.handle(True, 0x16E, struct.pack(">BHII", 2, code, 1, 42), 2)
        self.assertEqual([n[3] for n in m.review.notices], [
            "对领袖伤害超过 20%", "对领袖伤害超过 50%", "对领袖伤害超过 80%",
            "干员伤害达到 200,000", "干员伤害达到 500,000", "干员伤害达到 1,000,000"])


class BattleTests(unittest.TestCase):
    def test_regular_skills_resolve_by_player_and_character_form(self):
        slot = b"chess_char_5_26_a"
        def player(seat, kind, skill, char, form=b""):
            return (string(b"12345") + struct.pack(">BH", seat, 1) + string(slot) + string(char)
                    + string(form) + string(b"") + string(b"") + string(b"")
                    + bytes([kind, 2, skill, 0, 0]))
        body = (b"\0\4" + player(1, 0, 0, b"char_002_amiya", b"char_1037_amiya3")
                + player(2, 2, 2, b"char_002_amiya") + player(3, 1, 1, b"char_604_ccast")
                + player(4, 4, 9, b"char_002_amiya"))
        result = operator_loadouts(body)
        self.assertEqual([result[s][slot.decode()]["skillIndex"] for s in (1, 2, 3, 4)], [0, 2, 1, None])
        self.assertEqual(result[1][slot.decode()]["charId"], "char_1037_amiya3")
        self.assertEqual(result[3][slot.decode()]["charId"], "char_604_ccast")
        self.assertFalse(any(extra_lineups(body).values()))

    def test_extra_skill_zero_third_missing_and_conflicting(self):
        slot = b"chess_char_6_diy1_a"
        char = b"char_4217_makoto"
        head = string(slot) + string(char)
        fields = string(b"") + string(b"aceffect_char_4") + string(b"uniequip_002_makoto") + string(char + b"#2")
        def row(index):
            return head + fields + bytes([3, 4, index, 0, 1]) + string(b"emptyShip")
        def player(seat, *rows):
            return string(b"12345") + struct.pack(">BH", seat, len(rows)) + b"".join(rows)
        body = b"\0\4" + player(3, row(0)) + player(2, row(1), row(2)) + player(1, row(2)) + player(4, head)
        picks = extra_lineups(body)
        self.assertEqual([picks[s][slot.decode()]["skillIndex"] for s in (1, 2, 3, 4)], [2, None, 0, None])
        for invalid in (row(3), head + fields[:-1], head + fields + bytes([3, 1])):
            self.assertIsNone(extra_lineups(b"\0\1" + player(1, invalid))[1][slot.decode()]["skillIndex"])

    def test_extra_operator_names_follow_seat_and_promoted_slot(self):
        def profile(seat, char):
            return (string(b"12345") + struct.pack(">BH", seat, 1) +
                    string(b"chess_char_6_diy1_a") + string(char))
        from rulesets import LEGACY_RULESET_VERSION, RULESET_VERSION, use_ruleset
        for version, base, promoted in ((LEGACY_RULESET_VERSION, 292, 304), (RULESET_VERSION, 294, 306)):
            with self.subTest(version=version), use_ruleset(version):
                match = Match()
                match.handle(True, 0x12C, b"\0\2" + profile(2, b"char_1035_wisdel") +
                             profile(1, b"char_4217_makoto"), 0)
                self.assertEqual(match.piece_name(1, base), "结城理")
                self.assertEqual(match.piece_name(2, promoted), "维什戴尔（精锐）")
                self.assertEqual(match.piece_name(3, base), f"棋子 #{base}")
                match.handle(True, 0x12C, b"", 1)
                self.assertEqual(match.piece_name(1, base), f"棋子 #{base}")

    def test_profiles_bind_names_to_explicit_seats_and_reject_broken_nicknames(self):
        def profile(seat, name):
            return (string(b"123456789") + struct.pack(">BH", seat, 1) + string(b"chess_char_1_01_a")
                    + string(b"band_random") + string(name) + string(b"0123") + string(b"ICON"))

        body = b"\x00\x03" + profile(3, b"echo") + profile(1, b"bad\nname") + profile(2, "夜雪".encode())
        self.assertEqual(player_names(body), {2: "夜雪", 3: "echo"})
        self.assertFalse(player_names(body[:15]))
        self.assertFalse(player_names(b"\x00\x02" + profile(1, b"A") + profile(1, b"B")))

        m = Match()
        m.handle(True, 0x12C, b"\x00\x02" + profile(3, b"echo") + profile(2, b"echo"), 1)
        m.handle(True, 0x12E, phase(3, 4, 3, [(2, 10), (3, 20)]), 2)
        self.assertEqual(m.display_state()[-1][2], "echo（3 号位）（我）")
        m.handle(False, 0x137, b"\x03" + bytes(7), 3)
        self.assertIn("echo（3 号位）（我）", m.battle.events[0][2])
        m.handle(True, 0x12C, b"", 4)
        self.assertFalse(m.display_state()[-1])

    def test_choice_broadcast_uses_slot_and_ignores_repeats(self):
        m = Match()
        keys = [b"chess_item_5_03_e_a", b"chess_item_5_03_e_a", b"enemyeffect_13_4"]
        options = b"".join(string(key) + bytes([i, 0]) for i, key in enumerate(keys))
        body = phase(2, 2, 3, [(1, 10), (2, 20)], struct.pack(">IH", 1, 3) + options)
        m.handle(True, 0x12E, body, 1)
        for seat, slot in [(1, 1), (2, 2)]:
            ack = bytes([seat, slot]) + bytes(9)
            m.handle(True, 0x14C, ack, 2)
            event, = m.battle.events
            self.assertEqual(event[:2], (3, "轮选"))
            self.assertIn("装备选择\t1 号位\t第 2 项" if seat == 1 else
                          "奖励怪选择\t2 号位（我）\t第 3 项 · 悬赏·持续I", event[2])
            m.handle(True, 0x14C, ack, 3)
            self.assertFalse(m.battle.events)

    def test_reward_identity_relay_sources_and_round_of_settlement(self):
        m = Match()
        key = b"enemy_10045_parrot"
        hp = [(2, 20), (1, 18)]
        waves = (struct.pack(">IBH", 2, 1, 2) + group(key, False, 70) + group(key, True, 71)
                 + struct.pack(">BH", 2, 1) + group(key, False, 72))
        m.handle(True, 0x12E, phase(1, 4, 3, hp, waves), 1)
        self.assertEqual(m.battle.rows, ((None, key.decode(), 1, False), (None, key.decode(), 1, True)))
        report = struct.pack(">BBHIHH", 3, 0, 1, 71, 0, 0)
        m.handle(False, 0x137, report, 2)
        self.assertEqual(m.battle.events, [(3, "战斗结果", "联防前漏怪\t我\t吉兆飞鳞（奖励怪） ×1")])
        m.handle(False, 0x137, report, 3)
        self.assertFalse(m.battle.events)
        relay = struct.pack(">IH", 1, 2)
        for seat, name, ident in [(2, key, 72), (1, b"", 71)]:
            relay += bytes([seat]) + string(name) + struct.pack(">IBB", ident, 0, 0)
        relay += struct.pack(">HB8x", 1, 2)
        m.handle(True, 0x12E, phase(1, 5, 3, hp, relay), 4)
        self.assertEqual(m.battle.rows, ((1, key.decode(), 1, True), (2, key.decode(), 1, False)))
        self.assertEqual(m.battle.events, [(3, "战斗结果", "联防前漏怪\t2 号位\t吉兆飞鳞 ×1")])
        m.handle(True, 0x12E, phase(1, 5, 3, hp, relay), 4)
        self.assertFalse(m.battle.events)
        m.handle(True, 0x12E, phase(1, 3, 4, [(1, 18), (2, 0)]), 5)
        self.assertEqual(m.battle.events, [(3, "战斗结果", "联防后扣血\t2 号位\t−20（20 → 0）")])
        self.assertEqual(m.enemies, {})

    def test_secondary_leaks_are_counted_and_incomplete_report_is_ignored(self):
        report = struct.pack(">BBHIHIH", 8, 0, 1, 177, 1, 655618, 0)
        self.assertEqual(leak_ids(report), (177, 655618))
        self.assertIsNone(leak_ids(report[:-1]))

    def test_spawned_report_checks_vector_type_and_seat(self):
        m = Match()
        m.handle(True, 0x12E, phase(2, 4, 8, [(2, 10)]), 1)
        primary = (10 << 16) | 2
        spawned = (10 << 16) | 0x102
        wrong_seat = (10 << 16) | 0x103
        unknown_type = (500 << 16) | 2
        report = struct.pack(">BBHIHIIIH", 8, 0, 1, primary, 3, spawned, wrong_seat, unknown_type, 0)
        m.handle(False, 0x137, report, 2)
        self.assertEqual(m.battle.events, [(8, "战斗结果",
                         "联防前漏怪\t我\t未识别敌人 ×3、小说卷轴（衍生物） ×1")])

    def test_relay_uses_source_seat_even_without_opening_wave(self):
        m = Match()
        relay = struct.pack(">IH", 1, 3)
        for seat, name, ident in [(2, b"", (10 << 16) | 2),
                                  (1, b"", (20 << 16) | 1),
                                  (1, b"enemy_10045_parrot", (20 << 16) | 0x101)]:
            relay += bytes([seat]) + string(name) + struct.pack(">IBB", ident, 0, 0)
        relay += struct.pack(">HB8x", 1, 2)
        m.handle(True, 0x12E, phase(2, 5, 3, [(1, 10), (2, 20)], relay), 1)
        self.assertCountEqual(m.battle.rows, [
            (1, "enemy_1221_dzomg", 1, EnemyKind.SPAWNED),
            (2, "enemy_1198_msfshu", 1, EnemyKind.SPAWNED),
            (1, "enemy_10045_parrot", 1, EnemyKind.NORMAL),
        ])
        self.assertEqual(m.battle.events, [
            (3, "战斗结果", "联防前漏怪\t1 号位\t大君之赐（衍生物） ×1、吉兆飞鳞 ×1"),
            (3, "战斗结果", "联防前漏怪\t我\t小说卷轴（衍生物） ×1")])

    def test_no_relay_distinguishes_perfect_unknown_and_eliminated(self):
        m = Match()
        hp = [(1, 20), (2, 10), (3, 5), (4, 0)]
        m.handle(True, 0x12E, phase(1, 4, 1, hp), 0)
        for code, argc, seat, target in [(18, 1, 2, 3), (16, 1, 2, 2), (18, 0, 2, 2)]:
            m.handle(True, 0x16E, struct.pack(">BHII", seat, code, argc, target), 1)
            self.assertFalse(m.battle.events)
        for seat in (2, 1):
            m.handle(True, 0x16E, struct.pack(">BHII", seat, 18, 1, seat), 1)
            who = "我" if seat == 1 else "2 号位"
            self.assertEqual(m.battle.events, [(1, "战斗结果", f"联防前漏怪\t{who}\t0 只")])
        m.handle(False, 0x137, bytes([1]) + bytes(7), 2)
        self.assertFalse(m.battle.events)
        m.handle(True, 0x12E, phase(1, 3, 2, hp), 3)
        self.assertEqual(m.battle.events, [(1, "战斗结果", "联防前漏怪\t3 号位\t未收到漏怪数据"),
                                          (1, "战斗结果", "联防前漏怪\t4 号位\t已淘汰")])

    def test_missing_relay_list_recovers_peer_leaks_from_final_report(self):
        m = Match()
        m.handle(True, 0x12E, phase(1, 5, 3, [(1, 20), (2, 15)]), 0)
        enemy = bytes([2]) + string(b"enemy_10045_parrot") + struct.pack(">IBB", 80, 0, 0)
        packet = bytes([3, 0, 0, 1]) + enemy + bytes(2)
        m.handle(False, 0x139, packet[:-1], 1)
        self.assertFalse(m.battle.events)
        m.handle(False, 0x139, packet, 2)
        self.assertEqual(m.battle.events, [(3, "战斗结果", "联防前漏怪\t我\t0 只"),
                                          (3, "战斗结果", "联防前漏怪\t2 号位\t吉兆飞鳞 ×1")])

    def test_spectated_battle_is_not_local(self):
        m = Match()
        m.handle(True, 0x12E, phase(2, 3, 4, [(2, 2), (3, 8)]), 1)
        m.handle(True, 0x12E, phase(3, 4, 5, [(2, 0), (3, 8)]), 2)
        m.handle(False, 0x137, bytes([5]) + bytes(7), 3)
        self.assertFalse(m.battle.events)
