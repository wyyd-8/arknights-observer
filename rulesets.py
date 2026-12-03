"""Per-match display and decoding rules. Unscoped live work uses the installed season."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LEGACY_RULESET_VERSION = "act3autochess-v3_1"
RULESET_VERSION = "act3autochess-v3_1_1"
PACKAGES = {
    LEGACY_RULESET_VERSION: "act3autochess-V3_1",
    RULESET_VERSION: "act3autochess-V3_1_1",
}


class Rules:
    def __init__(self, data):
        self.data = data
        self.operators = ops = data["operatorsByIdentifier"]
        base = {r["chessId"]: int(i) for i, r in ops.items() if not r["isGolden"]}
        self.promoted_from = {int(i): base[r["chessId"][:-1] + "a"] for i, r in ops.items() if r["isGolden"]}
        self.equipment_from = {v: int(k) for k, v in data["equipmentUpgrades"].items()}
        self.equipment_tiers = {i: int(t) for t, items in data["baseEquipmentByTier"].items() for i in items}
        self.item_ids = data["itemIds"]
        self.item_keys = {i: key for key, i in self.item_ids.items()}
        self.fusions = {int(i): tuple(parts) for i, parts in data["fusionRecipes"].items()}
        self.fixed_gifts = {int(i): {int(n): t for n, t in rounds.items()} for i, rounds in data["fixedGifts"].items()}
        self.iberia_shop_effect = data["iberiaShopEffect"]
        self.bonds = {int(i): name for i, name in data["bondNamesByIdentifier"].items()}
        self.bond_pools = {len(pool): frozenset(pool) for pool in (self.bonds, *data["reducedBondPools"].values())}
        self.band_names = {int(i): name for i, name in data["bandEffectNames"].items()}
        self.band_stages = {int(i): name for i, name in data["bandEffectStages"].items()}
        self.reward_bonds = data["baseOperatorIdsByRewardBond"]
        self.enemies = data["otherEnemyNames"] | data["seasonEnemyNames"]
        self.extra_enemy_keys = {int(i): key for i, key in data["extraEnemyKeysByIdentifier"].items()}


@lru_cache(maxsize=len(PACKAGES))
def load_rules(version):
    if not isinstance(version, str) or version not in PACKAGES:
        raise ValueError(f"不支持的对局版本 {version}")
    package = PACKAGES[version]
    data = json.loads((ROOT / f"{package}-ids.zh-CN.json").read_bytes())
    if version == LEGACY_RULESET_VERSION:
        data.update(json.loads((ROOT / f"{package}-rules.json").read_bytes()))
    return Rules(data)


_active = ContextVar("match_rules", default=None)


def rules():
    return _active.get() or load_rules(RULESET_VERSION)


@contextmanager
def use_ruleset(version):
    token = _active.set(load_rules(version))
    try:
        yield
    finally:
        _active.reset(token)


def display_art(version, shared_assets, relative):
    supplemental = ROOT / "replay" / version / "art" / relative
    return supplemental if supplemental.is_file() else shared_assets / relative
