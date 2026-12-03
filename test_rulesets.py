from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from match_archive import Archive, SegmentWriter
from operation_replay import validate_replay
from protocol import round_gift, title
from rulesets import LEGACY_RULESET_VERSION, RULESET_VERSION, use_ruleset
from test_battle import phase
from test_protocol import state_with_units


class ReplayVersionTests(unittest.TestCase):
    def test_archive_and_parallel_exports_use_saved_rules(self):
        # The same two numeric identifiers change meaning across the update.
        key = bytes(4)
        packets = [
            (True, 0x12e, phase(1, 3, 1, [(1, 20)])),
            (True, 0x132, state_with_units(1, 5, [(0, 282), (1, 334)])),
            (False, 0x13d, key + bytes(2)),
            (True, 0x162, key + bytes([0, 0, 1]) + state_with_units(1, 3, [(1, 334)], [(11, 282)])),
        ]
        cases = [(LEGACY_RULESET_VERSION, "安哲拉", "博士投影"), (RULESET_VERSION, "截云", "拟态物质")]
        with TemporaryDirectory() as temp:
            path = Path(temp) / "matches.sqlite3"
            archive = Archive(path)
            games = []
            with closing(archive.db):
                for version, operator, item in cases:
                    with use_ruleset(version), patch("match_archive.RULESET_VERSION", version):
                        writer = SegmentWriter(archive)
                        for stamp, packet in enumerate(packets, 1):
                            writer.append(*packet, stamp)
                        games.append(writer.segment)
                        events = [line for _, event in archive.events(writer.segment) for line in event[4]]
                        self.assertTrue(any(f"货架\t{operator}、{item}" in line for line in events))
            def export(game):
                archive = Archive(path, initialize=False)
                with closing(archive.db):
                    return archive.export(game, anonymous=True)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(export, games))
            for (version, operator, _), game in zip(cases, results):
                self.assertEqual(validate_replay(game)["version"], version)
                self.assertIn(operator, game["frames"][-1]["actions"][0])
            self.assertEqual(title(334), "拟态物质")

    def test_gifts_follow_the_season_and_unknown_versions_fail(self):
        for version, expected in ((LEGACY_RULESET_VERSION, 326), (RULESET_VERSION, 60)):
            with use_ruleset(version):
                self.assertEqual(round_gift(104, 7, 3, [expected]), expected)
                self.assertIsNone(round_gift(104, 6, 3, [expected]))
        with self.assertRaises(ValueError), use_ruleset("unrecognized"):
            self.fail("unsupported version accepted")
