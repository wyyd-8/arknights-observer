from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from match_archive import Archive, SegmentWriter
from protocol import LEGACY_RULESET_VERSION, RULESET_VERSION
from test_battle import phase, string


class ArchiveTests(unittest.TestCase):
    def test_version_survives_upgrade_export_and_regroup(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "matches.sqlite"
            archive = Archive(path)
            writer = SegmentWriter(archive)
            old = writer.append(True, 0x12e, phase(1, 4, 1, [(1, 20)]), 10)[0]
            self.assertEqual(archive.segments(old)[0]["version"], RULESET_VERSION)
            with archive.db:
                archive.db.execute("ALTER TABLE segments DROP COLUMN version")
            archive.db.close()
            future = "act3autochess-v3_1_1"
            with patch("match_archive.RULESET_VERSION", future):
                archive = Archive(path)
                try:
                    writer = SegmentWriter(archive)
                    new = writer.append(True, 0x12e, phase(1, 4, 2, [(1, 20)]), 20)[0]
                    for anonymous in (False, True):
                        self.assertEqual(archive.export(old, anonymous=anonymous)["version"], LEGACY_RULESET_VERSION)
                        self.assertEqual(archive.export(new, anonymous=anonymous)["version"], future)
                    archive.regroup(new, True)
                    self.assertEqual(archive.export(old)["version"], LEGACY_RULESET_VERSION)
                    archive.regroup(new, False)
                    self.assertEqual(archive.export(new)["version"], future)
                finally:
                    archive.db.close()

    def test_anonymous_export_replaces_names_and_uses_one_clock_across_midnight(self):
        from contextlib import closing
        from battle_review import BossReview
        from match_archive import TZ
        start = 1795967999.5
        profile = b"\0\1" + string(b"12345") + b"\1\0\0" + string(b"band_test") + string(b"PrivateName") + string(b"1234")
        with TemporaryDirectory() as tmp:
            archive = Archive(Path(tmp) / "matches.sqlite")
            with closing(archive.db):
                writer = SegmentWriter(archive)
                game = writer.append(True, 0x12c, profile, start)[0]
                writer.append(True, 0x12e, phase(1, 6, 9, [(1, 20)]), start + 3.75)
                writer.append(True, 0x12e, phase(0, 7, 9, [(1, 20)]), start + 60)
                shared = archive.export(game, anonymous=True)
                self.assertEqual(shared["players"][0]["name"], "1 号位")
                self.assertEqual(shared["frames"][0]["time"], "+00:00:03")
                self.assertEqual(shared["frames"][0]["timestamp"], 3.75)
                self.assertEqual(shared["deadlines"][9], 3.75)
                self.assertEqual(set(shared["coverage"][0]), {"from", "to", "terminal"})
                self.assertEqual(archive.export(game)["players"][0]["name"], "PrivateName")
        review = BossReview()
        review.notices = [(start + 4.75, 1, "PrivateName（我）", "对领袖伤害超过 20%")]
        notice, = review.replay_summary(TZ, start)["notices"]
        self.assertEqual((notice["time"], notice["player"]), ("+00:00:04", "1 号位"))

    def test_reconnect_hint_requires_map_and_player_profiles_in_active_segment(self):
        profiles = b"\x00\x01" + string(b"12345") + b"\x01\x00\x00" + string(b"band_test") + string(b"P") + string(b"1234")
        with TemporaryDirectory() as tmp:
            archive = Archive(Path(tmp) / "matches.sqlite")
            try:
                writer = SegmentWriter(archive)
                for opening, missing in [(None, True), (profiles, True), (string(b"act3autochess_m01"), True),
                                         (string(b"act3autochess_m01") + profiles, False)]:
                    writer.reset()
                    if opening:
                        writer.append(True, 0x12c, opening, 1)
                    writer.append(True, 0x12e, phase(1, 4, 4, [(1, 20)]), 2)
                    self.assertEqual(writer.needs_reconnect, missing)
                    writer.append(True, 0x12e, phase(0, 7, 4, [(1, 20)]), 3)
                    self.assertFalse(writer.needs_reconnect)
            finally:
                archive.db.close()

    def test_background_commit_and_reversible_segment_assignment(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "matches.sqlite"
            writer_db, viewer = Archive(path), Archive(path)
            try:
                writer = SegmentWriter(writer_db)
                def packet(stage, rnd, stamp):
                    return writer.append(True, 0x12e, phase(1, stage, rnd, [(1, 21)]), stamp)[0]
                first = packet(4, 4, 1)
                writer.reset()
                second = packet(4, 7, 2)
                self.assertNotEqual(first, second)
                old_events = list(viewer.events(first))
                packet(7, 7, 3)
                self.assertEqual(list(viewer.events(first)), old_events)
                viewer.regroup(second, True)
                game = viewer.export(first)
                self.assertEqual([(s["from"], s["to"]) for s in game["coverage"]], [(4,4),(7,7)])
                self.assertEqual([game["frames"][c["frame"]]["round"] for c in game["checkpoints"]], [4,7])
                viewer.regroup(second, False)
                self.assertEqual(list(viewer.events(first)), old_events)
                self.assertTrue(viewer.export(second)["coverage"][0]["terminal"])
                third = packet(4, 1, 4)
                self.assertNotIn(third, (first,second))
                with self.assertRaises(ValueError):
                    viewer.regroup(third, True)
            finally:
                viewer.db.close()
                writer_db.db.close()
