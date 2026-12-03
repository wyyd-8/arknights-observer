import struct
import unittest

from protocol import Match, Stream, combined_equipment, title
from rulesets import LEGACY_RULESET_VERSION, load_rules, use_ruleset

# The recorded wire fixtures in this module are from the first half.
legacy = load_rules(LEGACY_RULESET_VERSION)
BONDS, EQUIPMENT_FROM, FUSIONS = legacy.bonds, legacy.equipment_from, legacy.fusions


def setUpModule():
    fixture_rules = use_ruleset(LEGACY_RULESET_VERSION)
    fixture_rules.__enter__()
    unittest.addModuleCleanup(fixture_rules.__exit__, None, None, None)


def shop_state(round_no, level, balance):
    # Empty shelf and roster. The level and balance are in the shop header.
    return bytes([1, 0, 20, round_no, level, balance] + [0] * 16)


def state_with_units(number, money, slots=(), units=(), board=b""):
    header = shop_state(number, 4, money)[:12] + bytes([len(slots)])
    shelf = b"".join(
        struct.pack(">BBHB", slot, 2, template, 0) for slot, template in slots
    )
    roster = b"".join(
        struct.pack(">IHH3x", instance, 0, template) for instance, template in units
    )
    return (
        header
        + shelf
        + struct.pack(">BH", 0, len(units))
        + roster
        + struct.pack(">HI", 0, len(board) // 10)
        + board
    )


class RoundBoundaryTests(unittest.TestCase):
    boundary = bytes([1, 3, 4])
    key = bytes([0, 0, 0, 7])

    def test_reconnect_uses_own_board_while_spectating(self):
        from test_battle import phase, string

        def player(account, seat):
            return string(account) + bytes([seat, 0, 0]) + string(b"band_test") + string(b"P") + string(b"1234")

        def state(seat, hp, money):
            raw = state_with_units(11, money, units=[(seat * 10, 196)])
            bonds = struct.pack(">H", len(BONDS)) + b"".join(
                struct.pack(">BHHBB", 0, 0, 0, key, 0) for key in BONDS)
            return struct.pack(">BH", seat, hp) + raw[3:] + bonds

        profiles = b"\0\2" + player(b"11111", 1) + player(b"22222", 2)
        resume = phase(2, 3, 11, [(1, 0), (2, 12)],
                       struct.pack(">I", 2) + state(2, 12, 9) + state(1, 0, 4))
        m = Match()
        m.handle(False, 5, string(b"11111"), 1)
        lines = m.handle(True, 0x12C, profiles + resume, 2)
        self.assertEqual((m.seat, m.battle.view_seat, m.round, m.balance), (1, 2, 11, 4))
        self.assertEqual(m.units, {10: 196})
        self.assertTrue(lines[0].startswith("重连同步"))
        self.assertEqual(m.handle(True, 0x12C, profiles + resume, 3), [])

    def test_purchase_uses_matching_id_and_new_round_roster(self):
        m = Match()
        m.handle(True, 0x132, state_with_units(3, 8, [(0, 46)]), 1)
        m.handle(False, 0x13D, self.key + bytes(2), 2)
        m.handle(True, 0x12E, self.boundary, 3)
        state = state_with_units(4, 1, units=[(31, 196)])
        ack = self.key + bytes([0, 0, 1]) + state
        self.assertEqual(
            m.handle(True, 0x162, ack, 9), ["买入干员\t净支 —\t余额 1\t夏栎\n货架\t空"]
        )
        self.assertEqual(m.handle(True, 0x162, ack, 10), [])

    def test_new_round_opening_shelf_can_resolve_pending_slot(self):
        m = Match()
        m.handle(True, 0x132, state_with_units(3, 8, [(0, 46)]), 1)
        m.handle(False, 0x13D, self.key + bytes(2), 2)
        m.handle(True, 0x132, state_with_units(4, 5, [(0, 196)]), 3)
        result = m.handle(
            True, 0x162, self.key + bytes([0, 0, 1]) + shop_state(4, 4, 3), 4
        )
        self.assertIn("净支 2\t余额 3\t夏栎", result[0])

    def test_refresh_does_not_price_the_opening_shelf(self):
        m = Match()
        m.handle(True, 0x132, shop_state(3, 4, 8), 1)
        m.handle(False, 0x13B, b"", 2)
        m.handle(True, 0x12E, self.boundary, 3)
        state = shop_state(4, 4, 2)
        self.assertEqual(
            m.handle(True, 0x132, state, 4),
            ["刷新请求\t花费 —\t余额 2\t结果待确认\n货架\t空"],
        )
        self.assertEqual(m.handle(True, 0x132, state, 5), [])
        settled = shop_state(4, 4, 1)
        self.assertEqual(
            m.handle(True, 0x132, settled, 6), ["刷新结果\t花费 1\t余额 1\n货架\t空"]
        )
        self.assertEqual(m.handle(True, 0x132, settled, 6.1), [])

    def test_sale_uses_instance_removal(self):
        m = Match()
        initial = state_with_units(3, 8, units=[(31, 196)])
        m.handle(True, 0x132, initial, 1)
        m.handle(False, 0x145, struct.pack(">IB", 31, 0), 2)
        result = m.handle(True, 0x132, state_with_units(4, 2), 3)
        self.assertIn("出售\t收入 —\t余额 2\t夏栎", result[0])

    def test_named_swap_waits_for_matching_positions(self):
        m = Match()

        def rows(x1, x2):
            return b"".join(
                struct.pack(">IhhBB", i, x, 1, facing, 0)
                for i, x, facing in ((31, x1, 3), (32, x2, 0))
            )

        initial, swapped = rows(2, 3), rows(3, 2)
        m.handle(
            True,
            0x132,
            state_with_units(3, 8, units=[(31, 196), (32, 46)], board=initial),
            1,
        )
        m.handle(False, 0x147, bytes([5, 0, 2]) + swapped, 2)
        m.handle(True, 0x12E, self.boundary, 3)
        self.assertEqual(m.handle(True, 0x148, bytes([1, 0, 2]) + initial, 4), [])
        self.assertEqual(
            m.handle(True, 0x148, bytes([1, 0, 2]) + swapped, 5),
            ["换位\t夏栎 (2, 1, 3) ⇄ 艾丝黛尔 (3, 1, 0)"],
        )

    def test_turn_in_place_requires_matching_facing(self):
        match = Match()
        old = struct.pack(">IhhBB", 31, 2, 6, 3, 0)
        new = struct.pack(">IhhBB", 31, 2, 6, 0, 0)
        match.handle(True, 0x132, state_with_units(3, 8, units=[(31, 196)], board=old), 1)
        match.handle(False, 0x147, bytes([5, 0, 1]) + new, 2)
        self.assertEqual(match.handle(True, 0x148, bytes([1, 0, 1]) + old, 3), [])
        self.assertEqual(match.handle(True, 0x148, bytes([1, 0, 1]) + new, 4),
                         ["转向\t夏栎 (2, 6, 3) → (2, 6, 0)"])
        self.assertEqual(match.board[31], (2, 6, 0))

    def test_board_moves_with_secondary_tiles_and_overlapping_requests(self):
        m = Match()
        def row(x, area):
            return struct.pack(">IhhBB", 31, x, 6, 1, area)
        def message(seat, *rows):
            return struct.pack(">BH", seat, len(rows)) + b"".join(rows)
        extra = row(5, 3)
        m.handle(True, 0x132, state_with_units(3, 8, units=[(31, 196)], board=row(1, 0) + extra), 1)
        m.handle(False, 0x147, message(5, extra, row(2, 0)), 2)
        m.handle(False, 0x147, message(5, extra, row(3, 0)), 2.1)
        for invalid in (message(2, row(2, 0), extra), message(1, row(2, 0), row(4, 3))):
            self.assertEqual(m.handle(True, 0x148, invalid, 3), [])
        for x in (2, 3):
            ack = message(1, row(x, 0), extra)
            self.assertEqual(m.handle(True, 0x148, ack, 10),
                             [f"移动\t夏栎 ({x-1}, 6, 1) → ({x}, 6, 1)"])
            self.assertEqual(m.handle(True, 0x148, ack, 10), [])


def wire_string(value):
    data = value.encode("ascii")
    return struct.pack(">H", len(data)) + data


def band_state(number, level, money, slots, units, effect):
    state = bytearray(state_with_units(number, money, slots, units))
    state[4] = level
    return bytes(state) + wire_string(f"aceffect_band_{effect}")


def solo_phase(phase, number, state):
    return bytes((1, phase, number)) + struct.pack(">I", 1) + state


class EquipmentTests(unittest.TestCase):
    def test_equipment_recipes_consume_distinct_materials(self):
        for product, (first, second) in FUSIONS.items():
            with self.subTest(product=product):
                expected = [f"装备效果\t装备组合\t{title(first)}＋{title(second)}\t{title(product)}"]
                self.assertEqual(combined_equipment(first, {7: second}, {8: product}, False), expected)
                self.assertEqual(combined_equipment(None, {7: first, 8: second}, {7: product}, False), expected)
                self.assertEqual(combined_equipment(None, {7: first}, {7: product}, False), [])
        for product, base in EQUIPMENT_FROM.items():
            with self.subTest(product=product):
                expected = [f"装备效果\t装备合并\t{title(base)}\t{title(product)}"]
                self.assertEqual(combined_equipment(base, {7: base}, {8: product}, False), expected)
                self.assertEqual(combined_equipment(None, {7: base, 8: base}, {8: product}, False), expected)
                self.assertEqual(combined_equipment(product, {7: base}, {8: product}, False), [])
                self.assertEqual(combined_equipment(base, {}, {8: product}, False),
                                 [f"装备效果\t买入结果\t{title(base)}\t{title(product)}"])

    def test_one_missing_material_and_inventory_resync(self):
        m = Match()
        m.handle(True, 0x132, self.snapshot([], [(81, 327)], seat=1), 1)
        advanced = self.snapshot([], [(84, 366)], seat=1)
        lines = m.handle(True, 0x132, advanced, 2)
        self.assertEqual([s.split("\n")[0] for s in lines],
                         ["装备效果\t装备变化\t精准狙击镜 −1\t精准狙击镜（进阶） +1"])
        self.assertEqual(m.handle(True, 0x132, advanced, 3), [])
        self.assertEqual(m.handle(True, 0x132, self.snapshot([], [(86, 366)], seat=1), 4), [])

    def snapshot(self, slots, items, seat=2):
        state = bytearray(state_with_units(13, 4, slots, [(31, 196)]))
        state[0] = seat
        pos = 16 + 5 * len(slots) + 11
        state[pos:pos+2] = struct.pack(">H", len(items)) + b"".join(
            struct.pack(">IH", i, template) for i, template in items)
        return bytes(state)

    def test_two_free_claims_ignore_teammate_snapshot_and_duplicate_ack(self):
        match = Match()
        match.handle(True, 0x12E, bytes([2, 3, 13]), 1)
        normal = [(0, 46)]
        choices = list(enumerate((392, 396, 347, 384, 338, 393)))
        match.handle(True, 0x132, self.snapshot(normal, [(81, 422)]), 2)
        match.handle(False, 0x143, struct.pack(">IIBi", 31, 81, 0, -1), 3)
        self.assertFalse(match.handle(True, 0x132, self.snapshot([], [], seat=1), 3.1))
        lines = match.handle(True, 0x132, self.snapshot(choices, []), 3.2)
        self.assertEqual([s.partition("\n")[0] for s in lines],
                         ["装备\t一次性促销券（进阶）\t夏栎\t6 选 2"])
        for key, slot, shelf, owned, name in [
            (1, 5, choices[:-1], [(82, 393)], "投机骰子"),
            (2, 1, normal, [(82, 393), (83, 396)], "人事部记录"),
        ]:
            token = struct.pack(">I", key)
            match.handle(False, 0x13D, token + bytes([slot, 1]), 10 * key)
            ack = token + bytes([0, 0, 1]) + self.snapshot(shelf, owned)
            lines = match.handle(True, 0x162, ack, 10 * key + 1)
            self.assertIn("净支 0", lines[0])
            self.assertIn("领取 " + name, lines[1])
            self.assertFalse(match.handle(True, 0x162, ack, 10 * key + 2))
        self.assertEqual(match.slots, dict(normal))
        self.assertIsNone(match.equipment.reward)

    def test_deposit_requires_removal_even_when_money_does_not_change(self):
        match = Match()
        initial = self.snapshot([], [(81, 389)], seat=1)
        match.handle(True, 0x132, initial, 1)
        match.handle(False, 0x143, struct.pack(">IIBi", 31, 81, 0, -1), 2)
        self.assertFalse(match.handle(True, 0x132, initial, 2.1))
        lines = match.handle(True, 0x132, self.snapshot([], [], seat=1), 2.2)
        self.assertEqual([s.partition("\n")[0] for s in lines],
                         ["装备\t定期存折\t夏栎\t资金 4 → 4"])

    def test_base_projection_logs_equip_then_confirmed_promotion(self):
        match = Match()
        initial = self.snapshot([], [(81, 334)], seat=1)
        match.handle(True, 0x132, initial, 1)
        match.handle(False, 0x143, struct.pack(">IIBi", 31, 81, 0, -1), 2)
        attached = initial.replace(struct.pack(">IHH", 31, 0, 196),
                                   struct.pack(">IHIH", 31, 1, 81, 196), 1)
        lines = match.handle(True, 0x132, attached, 3)
        self.assertEqual([s.partition("\n")[0] for s in lines], ["装备\t博士投影\t夏栎"])
        self.assertFalse(match.handle(True, 0x132, attached, 4))
        promoted = state_with_units(14, 8, units=[(31, 197)])
        phase = solo_phase(3, 14, promoted)
        lines = match.handle(True, 0x12E, phase, 5)
        self.assertEqual(lines[0].partition("\n")[0], "装备效果\t博士投影\t夏栎\t晋升为精锐")
        self.assertFalse(match.handle(True, 0x132, promoted, 6))


class EconomyBandTests(unittest.TestCase):
    def state(self, effect, number, level=3, money=8, slots=(), units=(), items=()):
        state = band_state(number, level, money, slots, units, effect)
        offset = 16 + 5 * len(slots) + 11 * len(units)
        inventory = b"".join(struct.pack(">IH", i, v) for i, v in items)
        return state[:offset] + struct.pack(">H", len(items)) + inventory + state[offset+2:]

    def effects(self, lines):
        return [line.split("\n")[0] for line in lines if line.startswith("分队效果\t")]

    def test_jessica_and_fang_only_on_item_grant(self):
        for effect, rounds, item, expected in [
            (18, (4, 7, 10, 13), 336, "分队效果\t集结指示\t寻呼模块"),
            (19, (8, 10, 12, 14), 337, "分队效果\t协力共进\t信标")]:
            for n in (*rounds, 9):
                with self.subTest(effect=effect, number=n):
                    m = Match()
                    m.handle(True, 0x12E, solo_phase(4, n-1, self.state(effect, n-1)), 1)
                    opening = self.state(effect, n, items=[(80, 329), (81, item)])
                    frame = solo_phase(3, n, opening)
                    self.assertEqual(self.effects(m.handle(True, 0x12E, frame, 2)),
                                     [expected] if n in rounds else [])
                    self.assertEqual(m.handle(True, 0x12E, frame, 2.1), [])
                    self.assertEqual(self.effects(m.handle(True, 0x132, self.state(effect, n), 3)), [])

    def test_rockrock_third_confirmed_purchase_across_rounds_then_gift(self):
        m = Match()
        units = []
        for idx, template in enumerate([120, 198, 120, 120], 1):
            n = 1 if idx <= 2 else 2
            state = self.state(66, n, slots=[(0, template)], units=units)
            if idx in (1, 3):
                m.handle(True, 0x12E, solo_phase(3, n, state), 10*idx)
            else:
                m.handle(True, 0x132, state, 10*idx)
            key = idx.to_bytes(4, "big")
            m.handle(False, 0x13D, key + bytes(2), 10*idx+1)
            units.append((idx, template))
            ack = key + bytes([0, 0, 1]) + self.state(66, n, units=units)
            self.assertEqual(self.effects(m.handle(True, 0x162, ack, 10*idx+2)), [])
            self.assertEqual(self.effects(m.handle(True, 0x162, ack, 10*idx+2.1)), [])
        gift = self.state(66, 2, units=units, items=[(99, 329)])
        self.assertEqual(self.effects(m.handle(True, 0x132, gift, 43)), ["分队效果\t自发制造\t盟约之币"])
        self.assertEqual(self.effects(m.handle(True, 0x132, gift, 44)), [])

    def test_chiave_four_confirmed_manual_refreshes_per_round(self):
        m = Match()
        units = []
        for n in (4, 5):
            opening = self.state(82, n, slots=[(0, 120)], units=units)
            m.handle(True, 0x12E, solo_phase(3, n, opening), 20*n)
            for i in range(1, 6):
                m.handle(False, 0x13B, b"", 20*n+2*i)
                if i == 4:
                    units.append((n, 268))
                result = self.state(82, n, money=8-i, slots=[(0, 198)], units=units)
                lines = m.handle(True, 0x132, result, 20*n+2*i+1)
                self.assertEqual(self.effects(lines), ["分队效果\t团伙行动\t拉普兰德"] if i == 4 else [])
                self.assertEqual(self.effects(m.handle(True, 0x132, result, 20*n+2*i+1.1)), [])

    def test_narantuya_counts_free_units_and_merges_once_per_level(self):
        m = Match()
        start = self.state(69, 1, units=[(1, 46)])
        m.handle(True, 0x12E, solo_phase(3, 1, start), 0)
        second = self.state(69, 1, units=[(1, 46), (2, 46)])
        self.assertEqual(self.effects(m.handle(True, 0x132, second, 1)), [])
        merged = self.state(69, 1, units=[(1, 47)])
        self.assertEqual(self.effects(m.handle(True, 0x132, merged, 2)),
                         ["分队效果\t沙洲梦魇\t调配中心 Lv.3 升本费用 −3"])
        self.assertEqual(self.effects(m.handle(True, 0x132, merged, 3)), [])
        old = [(1, 47), (4, 48)]
        self.assertEqual(self.effects(m.handle(True, 0x132, self.state(69, 2, units=old), 4)), [])
        self.assertEqual(self.effects(m.handle(True, 0x132, self.state(69, 2, 4, units=old), 5)), [])
        extra = self.state(69, 2, 4, units=old+[(5, 50), (6, 52), (7, 54)])
        self.assertEqual(self.effects(m.handle(True, 0x132, extra, 6)),
                         ["分队效果\t沙洲梦魇\t调配中心 Lv.4 升本费用 −3"])

    def test_six_deployed_sargon_members_replace_discount(self):
        m = Match()
        units = [(i, v) for i, v in enumerate((6, 46, 48, 50, 52, 54), 1)]
        board = b"".join(struct.pack(">IhhBB", i, 2, i, 0, 0) for i, _ in units)
        state = state_with_units(1, 8, units=units, board=board) + wire_string("aceffect_band_69")
        self.assertEqual(self.effects(m.handle(True, 0x12E, solo_phase(3, 1, state), 1)), [])
        extra = state_with_units(1, 8, units=units + [(7, 46), (8, 48), (9, 50)], board=board)
        self.assertEqual(self.effects(m.handle(True, 0x132, extra + wire_string("aceffect_band_69"), 2)), [])

    def test_late_attach_does_not_invent_discount_progress(self):
        m = Match()
        m.handle(True, 0x132, self.state(69, 7), 1)
        units = [(1, 6), (2, 46), (3, 48)]
        self.assertEqual(self.effects(m.handle(True, 0x132, self.state(69, 7, units=units), 2)), [])


class BandTests(unittest.TestCase):
    def test_first_upgrade_from_four_to_five_uses_new_round_balance(self):
        m = Match()
        m.handle(True, 0x132, band_state(6, 4, 2, [], [], 8), 1)
        m.handle(False, 0x141, b"", 2)
        opening = solo_phase(3, 7, band_state(7, 4, 11, [], [], 8))
        m.handle(True, 0x12E, opening, 3)
        result = m.handle(True, 0x132, band_state(7, 5, 3, [], [], 8), 4)
        self.assertEqual(result, ["升本\t花费 8\t余额 3\t调配中心 Lv.4 → Lv.5\n货架\t空"])

    def test_opening_grants_then_first_upgrade(self):
        m = Match()
        before = band_state(2, 1, 0, [(0, 144)], [], 8)
        m.handle(True, 0x12E, solo_phase(4, 2, before), 0)
        roster = [(36, 120), (37, 40)]
        opening = solo_phase(3, 3, band_state(3, 1, 15, [(0, 144)], roster, 8))
        lines = m.handle(True, 0x12E, opening, 1)
        self.assertIn("分队效果\t得闲饮茶\tMiss.Christine、余", lines[0])
        self.assertEqual(m.handle(True, 0x12E, opening, 2), [])
        m.handle(False, 0x141, b"", 3)
        lines = m.handle(True, 0x132, band_state(3, 2, 12, [(0, 144)], roster, 8), 4)
        self.assertIn("升本\t花费 3\t余额 12\t调配中心 Lv.1 → Lv.2", lines[0])
        self.assertEqual(m.handle(True, 0x12E, opening, 5), [])
        self.assertEqual(m.balance, 12)

    def test_first_purchase_and_promotion_on_same_instance(self):
        m = Match()
        s = band_state(1, 1, 4, [(0, 268)], [], 99)
        m.handle(True, 0x12E, solo_phase(3, 1, s), 1)
        key = bytes(4)
        m.handle(False, 0x13D, key + bytes(2), 2)
        normal = band_state(1, 1, 2, [], [(22, 268)], 99)
        lines = m.handle(True, 0x162, key + bytes((0, 0, 1)) + normal, 3)
        self.assertIn("买入干员\t净支 2\t余额 2\t拉普兰德", lines[0])
        promoted = band_state(1, 1, 2, [], [(22, 269)], 99)
        m.handle(False, 0x178, bytes.fromhex("0100020000000000000016"), 4)
        lines = m.handle(True, 0x132, promoted, 5)
        self.assertIn("分队效果\t至纯凝结\t拉普兰德 → 拉普兰德（精锐）", lines[0])
        self.assertEqual(m.handle(True, 0x132, promoted, 6), [])

    def test_choices_require_matching_confirmation(self):
        m = Match()
        options = b"".join(wire_string(s) for s in
                           ("aceffect_band_101", "aceffect_band_74", "skill_change_2"))
        s = band_state(1, 1, 4, [(0, 144)], [], 72)
        active = wire_string("aceffect_band_72")
        opening = solo_phase(3, 1, s[:-len(active)] + options + active)
        lines = m.handle(True, 0x12E, opening, 1)
        self.assertEqual(m.balance, 4)
        self.assertNotIn("人才锁定", str(lines))
        m.handle(False, 0x14D, bytes([1]), 2)
        confirmed = band_state(1, 1, 4, [(0, 144)], [], 74)
        self.assertIn("分队效果\t好多委托！\t人才锁定", m.handle(True, 0x132, confirmed, 3)[0])
        m.handle(False, 0x178, bytes(3), 4)
        new = band_state(1, 1, 3, [(0, 196)], [], 74)
        self.assertIn("分队效果\t人才锁定\t货架", m.handle(True, 0x132, new, 5)[0])
        m.handle(False, 0x13B, b"", 6)
        lines = m.handle(True, 0x132, band_state(1, 1, 2, [(0, 144)], [], 74), 7)
        self.assertTrue(lines[0].startswith("刷新\t"))

        m = Match()
        m.handle(True, 0x12E, opening, 1)
        m.handle(False, 0x14D, bytes([0]), 2)
        self.assertFalse(m.handle(True, 0x132, confirmed, 3))

    def test_multiplayer_commission_from_own_record_and_tiered_confirmation(self):
        from test_battle import phase
        bonds = struct.pack(">H", len(BONDS)) + b"".join(
            struct.pack(">BHHBB", 0, 0, 0, key, 0) for key in BONDS)

        def player(seat, effects):
            state = state_with_units(1, 5)
            return bytes([seat]) + state[1:] + bonds + b"".join(wire_string(s) for s in effects)

        own = player(2, ["aceffect_band_31", "aceffect_band_78", "skill_change_2", "aceffect_band_72"])
        peer = player(1, ["aceffect_band_76"])
        reply = bytes([2]) + band_state(1, 4, 5, (), (), 32)[1:]
        for records in [own + peer, peer + own]:
            m = Match()
            m.handle(True, 0x12E, phase(2, 3, 1, [(1,20),(2,20)], struct.pack(">I",2) + records), 1)
            self.assertEqual((m.effect, m.choices), (72, (31,78)))
            m.handle(False, 0x14D, bytes([0]), 2)
            self.assertEqual([line.splitlines()[0] for line in m.handle(True, 0x132, reply, 3)],
                             ["分队效果\t好多委托！\t重点监护"])
            self.assertEqual(m.handle(True, 0x132, reply, 4), [])

    def test_click_needs_matching_effect_and_equipment_change(self):
        DATA = legacy.data
        items = list(DATA["shopItemNamesByIdentifier"])
        first, second = map(int, items[:2])
        def snapshot(item, effect):
            return band_state(1, 1, 4, [(0, 144), (3, item)], [], effect)
        m = Match()
        m.handle(True, 0x12E, solo_phase(3, 1, snapshot(first, 78)), 1)
        for tick, item, effect, expected in [(2, first, 78, False), (4, second, 78, True),
                                             (6, first, 74, False)]:
            m.handle(False, 0x178, bytes(3), tick)
            log = m.handle(True, 0x132, snapshot(item, effect), tick + 1)
            self.assertEqual(any(s.startswith("分队效果") for s in log), expected)
            if expected:
                self.assertIn(f"{DATA['shopItemNamesByIdentifier'][str(first)]} → "
                              f"{DATA['shopItemNamesByIdentifier'][str(second)]}", log[0])

    def test_mechanist_second_click_after_claiming_merge_reward(self):
        m = Match()
        operators = [(0, 46), (1, 196), (2, 198), (3, 198)]
        def state(shelf, inventory, funds):
            empty = band_state(8, 4, funds, shelf, [], 78)
            offset = 16 + 5 * len(shelf)
            equipment = b"".join(struct.pack(">IH", i, item) for i, item in inventory)
            return empty[:offset] + struct.pack(">H", len(inventory)) + equipment + empty[offset+2:]

        pack = [(10, 346)]
        m.handle(True, 0x12E, solo_phase(3, 8, state(operators + [(4, 311)], pack, 3)), 1)
        m.handle(False, 0x178, bytes(3), 2)
        lines = m.handle(True, 0x132, state(operators + [(4, 346)], pack, 3), 3)
        self.assertIn(" → 驮兽储蓄罐", lines[0])
        key = bytes.fromhex("00000001")
        m.handle(False, 0x13D, key + bytes([4, 0]), 4)
        merged = [(10, 378)]
        reward = state([(0, 396), (1, 347), (2, 329)], merged, 0)
        lines = m.handle(True, 0x162, key + bytes([0, 0, 1]) + reward, 5)
        self.assertIn("分队效果\t精巧设计\t驮兽储蓄罐\n", lines[1])
        key = bytes.fromhex("00000002")
        m.handle(False, 0x13D, key + bytes(2), 6)
        claimed = merged + [(11, 396)]
        lines = m.handle(True, 0x162, key + bytes([0, 0, 1]) + state(operators, claimed, 0), 7)
        self.assertTrue(lines[0].startswith("买入装备\t净支 0"))
        m.handle(False, 0x178, bytes(3), 8)
        filled = state(operators + [(4, 323)], claimed, 0)
        lines = m.handle(True, 0x132, filled, 9)
        self.assertEqual(lines[0].split("\n")[0], "分队效果\t精巧设计\t伪装服")
        self.assertEqual(m.handle(True, 0x132, filled, 10), [])
        m.handle(True, 0x132, state(operators, claimed, 0), 11)
        self.assertTrue(m.handle(True, 0x132, filled, 12)[0].startswith("货架\t"))

    def test_late_attach_slot_and_unconfirmed_request(self):
        payload = bytes.fromhex("02000100000000")
        stream = Stream(False)
        self.assertEqual(stream.feed(100, struct.pack(">II", 7, 0x178) + payload), [(0x178, payload)])
        m = Match()
        m.handle(False, 0x178, payload, 1)
        new = band_state(1, 1, 4, [(0, 162)], [], 92)
        self.assertIn("货位 0　未知 → 卡达", m.handle(True, 0x132, new, 2)[0])
        m.handle(False, 0x178, payload, 3)
        self.assertEqual(m.handle(True, 0x132, new, 20), [])

    def test_pepe_refresh_is_separate_and_consumed_once(self):
        m = Match()
        initial = band_state(2, 1, 5, [(0, 196)], [], 29)
        m.handle(True, 0x12E, solo_phase(3, 2, initial), 1)
        m.handle(False, 0x141, b"", 2)
        lines = m.handle(True, 0x132, band_state(2, 2, 1, [(0, 196)], [], 29), 3)
        self.assertNotIn("刷新", str(lines))
        m.handle(False, 0x13B, b"", 4)
        lines = m.handle(True, 0x132, band_state(2, 2, 0, [(0, 144)], [], 29), 5)
        self.assertEqual(lines[1].split("\n")[0], "分队效果\t博学多通\t货架")
        self.assertFalse(m.pepe_refresh)


class InferredBandTests(unittest.TestCase):
    def test_observed_map_tiles_on_late_attach_and_active_skill(self):
        m = Match()
        stream = Stream(False)
        seq = 1
        for tick, raw, expected in [(1, "05000100040007", "行 4，列 7"),
                                    (3, "05000100020003", "行 2，列 3")]:
            payload = bytes.fromhex(raw)
            frame = struct.pack(">II", len(payload), 0x178) + payload
            self.assertEqual(stream.feed(seq, frame), [(0x178, payload)])
            seq += len(frame)
            lines = m.handle(False, 0x178, payload, tick)
            state = band_state(10, 4, 12, [], [], 109)
            lines += m.handle(True, 0x132, state, tick + 0.05)
            self.assertEqual([s.split("\n")[0] for s in lines if s.startswith("分队效果")],
                             [f"分队效果\t溃心领域\t{expected}"])

    def test_encore_triple_plus_only_one_extra_reward_per_round(self):
        m = Match()
        key = bytes.fromhex("00000017")
        for number in (4, 5):
            before = [(15, 196), (16, 196), (20, 198)]
            opening = band_state(number, 4, 6, [(0, 196)], before, 76)
            m.handle(True, 0x12E, solo_phase(3, number, opening), 1)
            m.handle(False, 0x13D, key + bytes(2), 2)
            state = band_state(number, 4, 4, [(0, 46)], [(22, 197), (20, 198)], 76)
            ack = key + bytes([0, 0, 1]) + state
            logs = m.handle(True, 0x162, ack, 3)
            self.assertIn("夏栎（三连）", logs[0])
            self.assertEqual(logs[1].split("\n")[0], "分队效果\t二重奏\t夏栎")
            self.assertTrue(logs[1].endswith("\n货架\t艾丝黛尔"))
            self.assertEqual(m.handle(True, 0x162, ack, 3.1), [])
            second = band_state(number, 4, 4, [(0, 46)], [(22, 197), (20, 199)], 76)
            self.assertEqual(m.handle(True, 0x132, second, 4), [])

    def test_encore_late_attach_and_direct_elite_gain(self):
        m = Match()
        initial = band_state(4, 4, 6, [], [(15, 196)], 76)
        m.handle(True, 0x132, initial, 1)
        gain = band_state(4, 4, 6, [], [(15, 196), (30, 199)], 76)
        self.assertEqual(m.handle(True, 0x132, gain, 2), [])
        promoted = band_state(4, 4, 6, [], [(15, 197), (30, 199)], 76)
        self.assertIn("夏栎（待确认）", m.handle(True, 0x132, promoted, 3)[0])

    def test_mechanist_equipment_merge_is_separate_from_click(self):
        def state(items, shelf=()):
            empty = band_state(4, 4, 6, shelf, [], 78)
            offset = 16 + 5 * len(shelf)
            inventory = struct.pack(">H", len(items)) + b"".join(
                struct.pack(">IH", i, v) for i, v in items)
            return empty[:offset] + inventory + empty[offset+2:]
        m = Match()
        m.handle(True, 0x12E, solo_phase(3, 4, state([(9, 329), (10, 329)])), 1)
        result = state([(9, 368)], [(0, 311), (1, 312), (2, 313)])
        lines = m.handle(True, 0x132, result, 2)
        self.assertEqual(lines[0].split("\n")[0], "分队效果\t精巧设计\t盟约之币")
        self.assertEqual(m.handle(True, 0x132, result, 3), [])

    def test_substitute_exchange_and_later_normal_sale(self):
        m = Match()
        request = struct.pack(">IB", 31, 0)
        shelf = [(0, 154), (1, 196), (2, 88), (3, 341)]
        changed = [(0, 154), (1, 198), (2, 88), (3, 341)]
        for number in (5, 6):
            initial = band_state(number, 4, 6, shelf, [(31, 198)], 98)
            m.handle(True, 0x12E, solo_phase(3, number, initial), 10)
            m.handle(False, 0x145, request, 11)
            exchanged = band_state(number, 4, 6, changed, [(50, 196)], 98)
            lines = m.handle(True, 0x132, exchanged, 12)
            self.assertEqual(lines, ["分队效果\t替身娃娃\t杰克 → 夏栎"
                                     "\n货架\t云迹、杰克、砾、紧急调度券"])
            self.assertEqual(m.handle(True, 0x132, exchanged, 13), [])
            m.handle(False, 0x145, struct.pack(">IB", 50, 0), 14)
            normal = band_state(number, 4, 7, changed, [], 98)
            self.assertIn("出售\t收入 1\t余额 7\t夏栎", m.handle(True, 0x132, normal, 15)[0])

    def test_substitute_split_snapshots_and_unrelated_sale(self):
        for effect in (98, 74):
            m = Match()
            shelf = [(1, 196)]
            m.handle(True, 0x132, band_state(5, 4, 6, shelf, [(31, 198)], effect), 1)
            m.handle(False, 0x145, struct.pack(">IB", 31, 0), 2)
            partial = band_state(5, 4, 6, shelf, [], effect)
            lines = m.handle(True, 0x132, partial, 3)
            self.assertIn("杰克 → ？" if effect == 98 else "出售\t", lines[0])
            self.assertEqual(m.handle(True, 0x132, partial, 3.1), [])
            final = band_state(5, 4, 6, [(1, 198)], [(31, 196)], effect)
            self.assertEqual("杰克 → 夏栎" in str(m.handle(True, 0x132, final, 4)), effect == 98)

    def test_substitute_same_template_or_triple(self):
        for partner, before, after, expected in [
            (198, [], [(42, 198)], "杰克 → 杰克"),
            (196, [(32, 196), (33, 196)], [(42, 197)], "杰克 → 夏栎（三连）"),
        ]:
            m = Match()
            m.handle(True, 0x132, band_state(5, 4, 6, [(1, partner)], [(31, 198), *before], 98), 1)
            m.handle(False, 0x145, struct.pack(">IB", 31, 0), 2)
            lines = m.handle(True, 0x132, band_state(5, 4, 6, [(1, 198)], after, 98), 3)
            self.assertIn(expected, lines[0])

    def test_tile_request_is_logged_before_reply_without_claiming_coordinates(self):
        # Synthetic opaque parameters; their word order is deliberately not decoded.
        payload = bytes.fromhex("0900020000000400000002")
        for effect in (100, 107, 108, 109, 110):
            with self.subTest(effect=effect):
                m = Match()
                state = band_state(4, 4, 8, [], [], effect)
                m.handle(True, 0x12E, solo_phase(3, 4, state), 1)
                lines = m.handle(False, 0x178, payload, 2)
                self.assertEqual(len(lines), 1)
                self.assertEqual(lines[0].split("\t"), ["分队效果", "宝藏探机" if effect == 100 else "溃心领域", "地块（坐标未知）"])
                self.assertEqual(m.handle(True, 0x132, state, 3), [])
        for effect in (None, 74):
            m = Match()
            m.effect = effect
            self.assertEqual(m.handle(False, 0x178, payload, 1), [])

    def test_tile_frame_anchor_is_scoped_and_retransmits_only_once(self):
        body = bytes.fromhex("0900020000000400000002")
        frame = struct.pack(">II", len(body), 0x178) + body
        self.assertEqual(Stream(False).feed(1, frame), [])
        s = Stream(False)
        self.assertEqual(s.feed(1, frame[:10], 107), [])
        self.assertEqual(s.feed(11, frame[10:], 107), [(0x178, body)])
        self.assertEqual(s.feed(1, frame, 107), [])

    def test_effect_id_reports_stage_change_without_triggering_skill(self):
        m = Match()
        old = band_state(6, 4, 4, [], [(5, 196)], 37)
        lines = m.handle(True, 0x12E, solo_phase(4, 6, old), 1)
        self.assertIn("药枚实验 〔ID 37 · 1级〕", lines[0])
        new = band_state(7, 4, 7, [], [(5, 196)], 38)
        changes = m.handle(True, 0x12E, solo_phase(3, 7, new), 2)
        self.assertIn("〔ID 37 · 1级〕 → 〔ID 38 · 2级〕", changes[0])
        self.assertNotIn("使用指令", str(changes))
        self.assertEqual(m.handle(True, 0x132, new, 3), [])

    def use(self, effect, kind, old_slots=(), new_slots=(), old_units=(), new_units=(),
            delta=0, mark=b"", reply_effect=None):
        m = Match()
        initial = band_state(4, 4, 10, old_slots, old_units, effect)
        m.handle(True, 0x12E, solo_phase(3, 4, initial), 1)
        request = {"unit": bytes.fromhex("01000200000000") + struct.pack(">I", 5),
                   "slot": bytes.fromhex("02000100000000"), "click": bytes(3)}[kind]
        m.handle(False, 0x178, request, 2)
        reply = band_state(4, 4, 10 + delta, new_slots, new_units, reply_effect or effect) + mark
        lines = m.handle(True, 0x132, reply, 3)
        self.assertEqual(m.handle(True, 0x132, reply, 4), [])
        return "\n".join(lines)

    def test_click_results_and_exclusions(self):
        for effect, cost in [(79, 1), (106, 3)]:
            with self.subTest(effect=effect):
                args = (effect, "click", [(0, 196)], [(0, 46)])
                self.assertIn("\t货架", self.use(*args, delta=-cost))
                self.assertNotIn("分队效果", self.use(*args))
        for effect, unit in [(62, 88), (68, 70), (70, 0), (71, 12)]:
            with self.subTest(effect=effect):
                self.assertIn(title(unit), self.use(effect, "click", new_units=[(11, unit)], delta=-2))
                self.assertNotIn("分队效果", self.use(effect, "click", new_units=[(11, 196)]))
        self.assertIn("资金 +4", self.use(80, "click", delta=4))
        self.assertNotIn("分队效果", self.use(80, "click", delta=7))
        self.assertIn("下一件装备", self.use(73, "click"))
        self.assertNotIn("分队效果", self.use(73, "click", reply_effect=80, delta=1))

    def test_shelf_and_roster_must_agree(self):
        slots = [(0, 46), (1, 196), (2, 329)]
        for effect, count in [(54, 1), (55, 2), (75, 2)]:
            args = (effect, "click", slots, slots[count:])
            with self.subTest(effect=effect):
                self.assertIn("、".join(title(v) for _, v in slots[:count]), self.use(*args, new_units=slots[:count]))
                self.assertNotIn("分队效果", self.use(*args, new_units=[(7, 12)]))
        self.assertNotIn("分队效果", self.use(53, "click", slots, slots[1:], new_units=slots[:1]))
        self.assertIn("蓝毒", self.use(85, "slot", [(0, 38)], [(0, 22)], delta=-1))
        self.assertNotIn("分队效果", self.use(85, "slot", [(0, 12)], [(0, 22)], delta=-1))
        self.assertIn("货位 0　盟约之币", self.use(86, "slot", [(0, 329)], [], delta=-1))

    def test_marks_unit_requests_and_transformations(self):
        base = [(5, 196)]
        for effect, tag in [(37, "eff_band17"), (38, "eff_band18"), (91, "eff_band22"), (102, "eff_band14")]:
            with self.subTest(effect=effect):
                args = dict(old_units=base, new_units=base)
                self.assertIn("\t夏栎", self.use(effect, "unit", **args, mark=wire_string(tag) + struct.pack(">I", 5)))
                self.assertNotIn("分队效果", self.use(effect, "unit", **args, mark=wire_string(tag) + struct.pack(">I", 6)))
        for effect in (87, 89, 90, 97):
            self.assertIn("\t夏栎", self.use(effect, "unit", old_units=base, new_units=base))
        self.assertNotIn("分队效果", self.use(88, "unit", old_units=base, new_units=base))
        self.assertIn("幻画为真\t夏栎", self.use(96, "unit", old_units=base, new_units=base + [(8, 196)]))
        self.assertIn("东之极道\t夏栎", self.use(105, "unit", old_units=base, delta=1))
        self.assertIn("夏栎 → 蓝毒", self.use(112, "unit", old_units=base, new_units=[(5, 22)]))
        self.assertIn("烛煌 → 风絮", self.use(83, "unit", old_units=[(5, 44)], new_units=[(8, 38)], delta=-1))

    def test_round_rewards_with_full_phase_snapshots(self):
        for effect, number, template in [(14, 1, 218), (103, 1, 220), (30, 4, 120),
                                         (13, 5, 335), (77, 6, 329), (104, 7, 326)]:
            with self.subTest(effect=effect):
                m = Match()
                if number > 1:
                    start = band_state(number - 1, 4, 0, [], [], effect)
                    m.handle(True, 0x12E, solo_phase(4, number - 1, start), 1)
                state = band_state(number, 4, 10, [], [(12, template)], effect)
                if template >= 300:
                    # Inventory entries have no operator equipment-reference section.
                    state = (state[:14] + struct.pack(">HHIH", 0, 1, 12, template)
                             + bytes(4) + wire_string(f"aceffect_band_{effect}"))
                opening = solo_phase(3, number, state)
                self.assertIn("分队效果", str(m.handle(True, 0x12E, opening, 2)))
                self.assertEqual(m.handle(True, 0x12E, opening, 3), [])
                if number > 1:
                    self.assertNotIn("分队效果", str(Match().handle(True, 0x12E, opening, 2)))

    def test_higher_level_pepe_requires_separate_refresh(self):
        for level in (4, 5, 6):
            m = Match()
            m.handle(True, 0x12E, solo_phase(3, 8, band_state(8, level - 1, 12, [], [], 29)), 1)
            m.handle(False, 0x141, b"", 2)
            self.assertNotIn("博学多通", str(m.handle(True, 0x132, band_state(8, level, 2, [], [], 29), 3)))
            m.handle(False, 0x13B, b"", 4)
            lines = m.handle(True, 0x132, band_state(8, level, 1, [(0, 12)], [], 29), 5)
            self.assertEqual(any("博学多通" in line for line in lines), level in (4, 6))


class BondSnapshotTests(unittest.TestCase):
    def test_terminal_layers_retain_baseline_and_take_last_local_absolute_value(self):
        from test_battle import phase
        hp = [(1, 20)]
        table = self.phase(6, 9, 7)[3:]
        before = phase(1, 6, 9, hp, struct.pack(">I", 1) + state_with_units(9, 4) + table)
        m = Match()
        m.handle(True, 0x12e, before, 0)
        baseline = m.bond_event[2]
        def update(frame, seat, flag, total):
            return struct.pack(">IBHBH5I", frame, 1, 1, 12, 5, seat, 11, flag, 4, total)
        for args in [(10, 1, 0, 224), (10, 1, 0, 224), (9, 1, 0, 220),
                     (11, 2, 0, 300), (12, 1, 1, 50)]:
            m.handle(False, 0x155, update(*args), 1)
        m.handle(True, 0x12e, phase(0, 7, 9, hp), 2)
        number, source, final = m.bond_event
        self.assertEqual((number, source), (9, "末战记录"))
        self.assertEqual(final, baseline | {"精准": (False, 224, 0)})
        self.assertEqual(baseline["精准"][1], 0)
        self.assertEqual(final["灵巧"], (True, 7, 2))

    def test_terminal_normal_round_without_changes_keeps_previous_layers(self):
        from test_battle import phase
        hp = [(1, 20)]
        table = self.phase(4, 3, 7)[3:]
        m = Match()
        m.handle(True, 0x12e, phase(1, 4, 3, hp, struct.pack(">I", 1) + state_with_units(3, 4) + table), 0)
        before = m.bond_event[2]
        m.handle(False, 0x137, bytes([3]) + bytes(12), 1)
        m.handle(True, 0x12e, phase(0, 7, 3, [(1, 0)]), 2)
        self.assertEqual(m.bond_event, (3, "末战记录", before))

    def test_reduced_bond_pools_at_solo_battle_boundaries(self):
        from protocol import read_bond_table
        BOND_POOLS = legacy.bond_pools
        from test_battle import phase
        for count in (18, 22):
            ids = sorted(BOND_POOLS[count])
            def table(stacks, entries):
                return struct.pack(">H", count) + b"".join(
                    struct.pack(">BHHBB", int(i == 11), stacks if i == 11 else 0, 0, i, 3 if i == 11 else 0)
                    for i in entries)
            m = Match()
            for stage, rnd, stacks, label in [(4, 4, 10, "战前"), (3, 5, 38, "战后")]:
                state = state_with_units(rnd, 4) + table(stacks, ids)
                m.handle(True, 0x12E, phase(1, stage, rnd, [(1,20)], struct.pack(">I",1) + state), rnd)
                self.assertEqual(m.bond_event[:2], (4, label))
                self.assertEqual(m.bonds_by_seat[1]["精准"], (True, stacks, 3))
                self.assertEqual(len(m.bond_event[2]), count)
            self.assertIsNone(read_bond_table(table(10, ids[:-1]), 0))
            self.assertIsNone(read_bond_table(table(10, ids[:-1]+[ids[0]]), 0))
            outside = next(i for i in BONDS if i not in ids)
            self.assertIsNone(read_bond_table(table(10, ids[:-1]+[outside]), 0))

    def phase(self, phase, number, stacks=0):
        table = b"".join(
            struct.pack(
                ">BHHBB",
                int(i == 13),
                stacks if i == 13 else 0,
                0,
                i,
                2 if i == 13 else 0,
            )
            for i in reversed(BONDS)
        )
        return bytes([1, phase, number, 0, len(BONDS)]) + table

    def test_phase_boundaries_are_once_per_battle(self):
        m = Match()
        m.handle(True, 0x12E, self.phase(4, 6), 1)
        self.assertEqual(m.bond_event[:2], (6, "战前"))
        self.assertEqual(m.bond_event[2]["灵巧"], (True, 0, 2))
        m.handle(True, 0x12E, self.phase(4, 6), 2)
        self.assertIsNone(m.bond_event)
        m.handle(True, 0x12E, self.phase(2, 7, 3), 3)
        self.assertEqual(m.bond_event[:2], (6, "战后"))
        self.assertEqual(m.bond_event[2]["灵巧"], (True, 3, 2))
        m.handle(True, 0x12E, self.phase(3, 7, 9), 4)
        self.assertIsNone(m.bond_event)

    def test_team_bonds_follow_seats_even_when_order_changes(self):
        def packet(stage, number, players):
            hp = b"".join(struct.pack(">B3xH8x", seat, 20) for seat in (1, 2))
            states = []
            for seat, stacks in players:
                state = bytes([seat]) + state_with_units(number, 4)[1:]
                table = self.phase(stage, number, stacks)[3:] if stacks is not None else b""
                states.append(state + table)
            return (bytes([2, stage, number]) + bytes(8) + struct.pack(">H", 2) + hp
                    + struct.pack(">I", 2) + b"".join(states))

        m = Match()
        m.handle(True, 0x12E, packet(4, 3, [(1, 7), (2, 12)]), 1)
        self.assertEqual(m.bonds_by_seat[1]["灵巧"][1], 7)
        self.assertEqual(m.bond_event[2]["灵巧"][1], 12)
        m.handle(True, 0x12E, packet(3, 4, [(2, 18), (1, None)]), 2)
        self.assertEqual(m.bond_event[:2], (3, "战后"))
        self.assertEqual(m.bonds_by_seat[2]["灵巧"][1], 18)
        self.assertIsNone(m.bonds_by_seat[1])

    def test_late_attach_and_incomplete_or_ambiguous_tables(self):
        for body in (self.phase(3, 7)[:-1], self.phase(3, 7) + self.phase(3, 7)[3:]):
            m = Match()
            m.handle(False, 0x137, bytes([6]) + bytes(30), 1)
            m.handle(True, 0x12E, body, 2)
            self.assertEqual(m.bond_event, (6, "战后", None))

    def test_no_post_snapshot_inferred_from_shop_on_round_change(self):
        m = Match()
        m.handle(True, 0x12E, self.phase(4, 6), 1)
        m.handle(True, 0x132, shop_state(7, 3, 9), 2)
        self.assertIsNone(m.bond_event)


class ShopLevelTests(unittest.TestCase):
    def test_first_action_across_round_boundary(self):
        match = Match()
        match.handle(True, 0x132, shop_state(3, 4, 2), 1)
        match.handle(False, 0x141, b"", 2)
        match.handle(True, 0x12E, bytes([1, 3, 4]), 3)
        state = shop_state(4, 5, 6)
        self.assertEqual(
            match.handle(True, 0x132, state, 4),
            ["升本\t花费 —\t余额 6\t调配中心 Lv.4 → Lv.5\n货架\t空"],
        )
        self.assertEqual(match.handle(True, 0x132, state, 5), [])

    def test_level_and_purchase_in_same_snapshot(self):
        match = Match()
        match.handle(True, 0x132, shop_state(4, 4, 10), 1)
        key = bytes([0, 0, 0, 7])
        match.handle(False, 0x13D, key + bytes(2), 2)
        result = match.handle(
            True, 0x162, key + bytes([0, 0, 1]) + shop_state(4, 5, 4), 3
        )
        self.assertTrue(
            result[0].startswith("升本\t花费 —\t余额 4\t调配中心 Lv.4 → Lv.5")
        )
        self.assertTrue(result[1].startswith("买入"))
        self.assertEqual(sum(line.count("货架") for line in result), 1)

    def test_delayed_and_direct_confirmations(self):
        for delayed in (False, True):
            with self.subTest(delayed=delayed):
                match = Match()
                state = shop_state(4, 4, 13)
                match.handle(True, 0x132, state, 1)
                match.handle(False, 0x141, b"", 2)
                if delayed:
                    match.handle(True, 0x132, state, 3)
                result = match.handle(
                    True, 0x132, shop_state(4, 5, 2), 10 if delayed else 3
                )
                self.assertIn("Lv.4 → Lv.5", result[0])
                self.assertEqual("花费 11" in result[0], not delayed)

    def test_first_snapshot_only_synchronizes_current_level(self):
        match = Match()
        state = shop_state(5, 6, 1)
        result = match.handle(True, 0x132, state, 1)
        self.assertEqual(
            result, ["等级同步\t花费 —\t余额 1\t调配中心 Lv.? → Lv.6\n货架\t空"]
        )
        self.assertEqual(match.handle(True, 0x132, state, 2), [])

    def test_sync_uses_last_observed_level_when_intermediate_levels_are_missing(self):
        match = Match()
        match.handle(True, 0x132, shop_state(4, 4, 8), 1)
        result = match.handle(True, 0x132, shop_state(5, 6, 1), 2)
        self.assertEqual(
            result, ["等级同步\t花费 —\t余额 1\t调配中心 Lv.4 → Lv.6\n货架\t空"]
        )
