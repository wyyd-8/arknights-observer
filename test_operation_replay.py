import json
from pathlib import Path
from datetime import datetime, timezone
import struct
from tempfile import TemporaryDirectory
import unittest

from battle import BattleLog, RoundReport, relay_outcomes
from operation_replay import extract, opening_info, replay_messages
from rulesets import LEGACY_RULESET_VERSION, load_rules

BONDS = load_rules(LEGACY_RULESET_VERSION).bonds
from test_battle import phase, string
from test_protocol import state_with_units


class OpeningTests(unittest.TestCase):
    def test_opening_fields_are_bounded_and_ordered(self):
        head = b"".join(map(string, [b"mode_multi_hard", b"act3autochess_m06", b"boss_12", b"boss_10"]))
        body = head + bytes(5) + b"\0\1" + string(b"yanShip") + b"\0\4" + string(b"test")
        tail = b"\0\2" + string(b"INVISIBLE") + string(b"TIMES")
        info = opening_info(body + tail)
        self.assertEqual(info["bosses"], ["boss_12", "boss_10"])
        self.assertEqual(info["bondFilter"], ["yanShip"])
        self.assertEqual(info["enemyTypes"], ["INVISIBLE", "TIMES"])
        self.assertNotIn("enemyTypes", opening_info(body + tail[:-1]))
        self.assertNotIn("bondFilter", opening_info(head))
        self.assertIsNone(opening_info(head[:12]))


class CheckpointTests(unittest.TestCase):
    def test_round_selection_is_one_result_before_prep(self):
        hp = [(1, 20), (2, 18), (3, 0)]
        for key, kind in [(b"enemyeffect_1", "bounty"), (b"chess_item_1", "item"), (b"allybuff_select_1", "tactic")]:
            with self.subTest(kind=kind):
                options = bytes.fromhex("000000010002") + string(key) + bytes([0, 0]) + string(key) + bytes([1, 0])
                start = phase(1, 2, 3, hp, options)
                pick = bytes([2, 1]) + bytes(9)
                packets = [(0x12e, start), (0x14c, pick), (0x14c, pick), (0x12e, start),
                           (0x12e, phase(1, 3, 3, hp)), (0x132, state_with_units(3, 5))]
                game = replay_messages(((True, k, b, datetime.fromtimestamp(i, timezone.utc))
                                        for i, (k, b) in enumerate(packets)), 3, relative_to=0)
                frames = game["frames"]
                self.assertEqual(sum("selection" in f for f in frames), 1)
                result = frames[0]["selection"]
                self.assertEqual([(c["kind"], c["id"]) for c in result["cards"]], [(kind, key.decode())]*2)
                self.assertEqual(result["picks"], {2: 1})
                self.assertEqual(frames[0]["timestamp"], 1)
                self.assertIsNotNone(frames[1]["state"])

    def test_spectator_phase_advances_round_without_importing_peer_actions(self):
        def packet(view, phase_id, rnd, hp):
            return phase(view, phase_id, rnd, [(1, 5 if rnd == 11 else 0), (2, hp)])

        messages = [
            (0x12E, packet(1, 4, 11, 18)), (0x12E, packet(2, 3, 12, 18)),
            (0x132, bytes([2]) + state_with_units(12, 99)[1:]),
            (0x12E, packet(2, 4, 12, 18)), (0x12E, packet(2, 4, 12, 18)),
            (0x137, bytes([12]) + bytes(7)), (0x12E, packet(0, 7, 12, 8)),
        ]
        rows = [{"event": "connect", "path": "client", "link": 1}]
        for i, (kind, body) in enumerate(messages):
            rows.append({"event": "message", "link": 1, "direction": "out" if kind == 0x137 else "in",
                         "kind": hex(kind), "body": body.hex(), "time": f"2026-11-28T00:00:{i:02d}"})
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "spectator.jsonl"
            path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
            game = extract(path, 1, 12)
        self.assertEqual(game["seat"], 1)
        frames = game["frames"]
        self.assertEqual([frames[c["frame"]]["round"] for c in game["checkpoints"]], [11, 12])
        self.assertEqual([f["actions"] for f in frames if f["round"] == 12],
                         [["休整开始"], ["休整结束 · 战前"], ["第 12 回合 · 作战记录"]])
        reports = [f["report"] for f in frames if "report" in f]
        self.assertEqual(reports[0]["players"][1]["after"], 0)
        self.assertEqual(reports[1]["players"][2]["after"], 8)
        self.assertIsNone(reports[1]["players"][1]["leaks"])
        self.assertIsNone(reports[1]["players"][2]["leaks"])

    def test_normal_and_boss_checkpoints_only_at_prep_exit(self):
        def board(seat, number, money):
            uid = 30 + seat
            tiles = b"".join(struct.pack(">IhhBB", uid, r, 4, 1, kind)
                             for r, kind in [(3, 0), (5, 3)])
            raw = state_with_units(number, money, units=[(uid, 196)], board=tiles)
            bonds = struct.pack(">H", len(BONDS)) + b"".join(
                struct.pack(">BHHBB", 0, money if key == 13 else 0, 0, key, 0) for key in BONDS)
            return bytes([seat]) + raw[1:] + bonds

        def packet(stage, number, money):
            payload = b"\0\0" + struct.pack(">I", 2) + board(1, number, money) + board(2, number, money+1)
            return phase(1, stage, number, [(2, 20), (1, 20)], payload)

        packets = [(0x12C, string(b"act3autochess_m06")), (0x12E, packet(3, 1, 5)),
                   (0x12E, packet(4, 1, 2)), (0x12E, packet(5, 1, 8)),
                   (0x12E, packet(3, 14, 9))]
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "capture.jsonl"
            def read():
                rows = [{"event": "connect", "path": "client", "link": 1}]
                rows.extend({"event": "message", "direction": "in", "link": 1, "kind": hex(kind),
                             "body": body.hex(), "time": f"2026-11-28T00:00:{i:02d}"}
                            for i, (kind, body) in enumerate(packets))
                file.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
                return extract(file, 1, 1)
            game = read()
            self.assertEqual(len(game["checkpoints"]), 1)
            c = game["checkpoints"][0]
            frame = game["frames"][c["frame"]]
            self.assertEqual((frame["round"], frame["checkpoint"]), (1, "prepEnd"))
            self.assertEqual((frame["state"]["money"], c["peers"][2]["money"]), (2, 3))
            self.assertEqual(c["peers"][2]["pieces"][0]["pos"], [3, 4, 1])
            self.assertEqual(frame["state"]["pieces"][0]["pos"], [3, 4, 1])
            final = phase(0, 7, 14, [(2, 13), (1, 18)])
            boss = packet(6, 14, 4)
            notice = struct.pack(">BHI", 2, 7, 0)
            packets.extend([(0x12E, boss), (0x12E, boss), (0x16E, notice),
                            (0x16E, struct.pack(">BHI", 1, 16, 0)), (0x12E, final)])
            game = read()
            self.assertEqual(len(game["checkpoints"]), 2)
            frame = game["frames"][game["checkpoints"][-1]["frame"]]
            self.assertEqual(frame["hp"], {2: 20, 1: 20})
            self.assertEqual(frame["state"]["money"], 4)
            reports = [f for f in game["frames"] if "report" in f]
            self.assertEqual([f["round"] for f in reports], [1, 14])
            self.assertIsNone(reports[0]["report"]["players"][1]["after"])
            self.assertTrue(reports[1]["report"]["boss"])
            self.assertEqual(reports[1]["report"]["players"][1]["after"], 18)
            self.assertFalse(reports[1]["report"]["players"][1]["hasPostBonds"])
            review = reports[1]["report"]["bossReview"]
            self.assertEqual([(n["seat"], n["text"]) for n in review["notices"]], [(2, "对领袖伤害超过 20%")])
            self.assertIsNone(review["localDamage"])
            self.assertNotIn("bossReview", reports[0]["report"])
            packets.extend([(0x12E, packet(6, 15, 4)), (0x16E, struct.pack(">BHI", 1, 8, 0))])
            reports = [f["report"]["bossReview"] for f in read()["frames"] if f.get("report", {}).get("boss")]
            self.assertEqual([[n["seat"] for n in r["notices"]] for r in reports], [[2], [1]])
            packets[4:] = [(0x12E, packet(2, 2, 7)), (0x12E, packet(3, 2, 9))]
            result = next(f["report"] for f in read()["frames"] if "report" in f)
            for seat in (1, 2):
                self.assertEqual(result["players"][seat]["bondChanges"],
                                 [{"name": BONDS[13], "before": 1 + seat, "after": 6 + seat}])


class ReportTests(unittest.TestCase):
    def test_spectated_leak_report_needs_matching_enemy_instances(self):
        report = RoundReport(12, {1: 0, 2: 18, 3: 15}, False)
        battle = BattleLog({}, {}, {})
        battle.instances = {2: {50: ("enemy_test", False)}, 3: {60: ("enemy_other", False)}}
        packet = bytes.fromhex("0c0000010000003200000000")
        report.record_local(3, packet, battle, spectating=True)
        self.assertFalse(report.known)
        report.record_local(2, packet, battle, spectating=True)
        rows = report.summary({}, {})["players"]
        self.assertEqual(rows[2]["leaks"], {"enemy_test": 1})
        self.assertIsNone(rows[1]["leaks"])

    def test_relay_tracks_origin_and_uses_actual_hp(self):
        key = b"enemy_1007_slime"
        def enemy(seat, ident):
            return bytes([seat]) + string(key) + struct.pack(">IBB", ident, 0, 0)
        packet = (b"\x03\0\0\x01" + enemy(2, 130) + b"\0\x01" + bytes([4]) +
                  enemy(1, 140) + struct.pack(">IB", 120, 1))
        report = RoundReport(3, {1: 5, 2: 1, 4: 10}, False)
        battle = BattleLog({}, {}, {})
        battle.instances = {1: {140: (key.decode(), True)}}
        report.relay = True
        report.relay_ids = {130, 140}
        self.assertIsNone(relay_outcomes(packet[:-1]))
        self.assertIsNone(relay_outcomes(packet + b"\0"))
        self.assertIsNone(relay_outcomes(packet.replace(struct.pack(">I", 140), struct.pack(">I", 130))))
        report.record_outcomes(packet, battle)
        report.record_outcomes(packet, battle)
        rows = report.summary({1: 5, 2: 0, 4: 10}, {key.decode(): "源石虫"})["players"]
        self.assertEqual(rows[1]["eliminated"], {"源石虫（奖励怪）": 1})
        self.assertEqual(rows[2]["escaped"], {"源石虫": 1})
        self.assertEqual(rows[4]["leaks"], {})
        self.assertEqual((rows[2]["before"], rows[2]["after"]), (1, 0))

    def test_partial_record_does_not_infer_eliminations_from_hp(self):
        report = RoundReport(8, {1: 20, 2: 20}, False)
        report.record_local(1, bytes.fromhex("080000010000000500000000"), BattleLog({}, {}, {}))
        rows = report.summary({1: 20}, {})["players"]
        self.assertEqual(rows[1]["leaks"], {"未识别敌人": 1})
        self.assertIsNone(rows[1]["eliminated"])
        self.assertIsNone(rows[2]["leaks"])
        self.assertIsNone(rows[2]["after"])
