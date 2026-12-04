"""Build the offline mobile workspace from the desktop application and its pinned art."""
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
sys.path.insert(0, str(ROOT))
from operation_replay import prepare_vendor, upstream
from replay_art import PIECE_DIR, prepare_art
from rulesets import LEGACY_RULESET_VERSION, PACKAGES


def pack(name, files):
    target = BASE / "build/mobile-assets" / (name + ".zip")
    target.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(files, key=lambda pair: str(pair[1]))
    signature = hashlib.sha256()
    for path, entry in files:
        stat = path.stat()
        signature.update(f"{entry}:{stat.st_size}:{stat.st_mtime_ns}\n".encode())
    state = target.parent.parent / (name + ".inputs")
    if target.exists() and state.exists() and state.read_text() == signature.hexdigest():
        return
    with ZipFile(target.with_suffix(".tmp"), "w", ZIP_DEFLATED, compresslevel=1) as bundle:
        for path, entry in files:
            bundle.write(path, entry)
    target.with_suffix(".tmp").replace(target)
    with target.open("rb") as file:
        target.with_suffix(".sha256").write_text(hashlib.file_digest(file, "sha256").hexdigest())
    state.write_text(signature.hexdigest())


def prepare():
    modules = ("app_updates.py", "release.properties", "protocol.py", "battle.py", "battle_review.py", "match_archive.py", "mobile_capture.py",
               "observer_service.py", "operation_replay.py", "replay_art.py", "stats_poster.py",
               "route_poster.py", "boss_poster.py", "rulesets.py", "act3autochess-V3_1-rules.json")
    core = [(ROOT / name, name) for name in modules]
    core.extend((ROOT / (p + "-ids.zh-CN.json"), p + "-ids.zh-CN.json") for p in PACKAGES.values())
    for name in ("observer", "replay"):
        core += [(p, p.relative_to(ROOT)) for p in (ROOT / name).rglob("*")
                 if p.is_file() and p.suffix in (".html", ".css", ".js")]
    core.append((ROOT / "replay/extra-skills.json", "replay/extra-skills.json"))
    core.extend((p, p.relative_to(ROOT)) for p in (ROOT / "replay/extra-avatars").glob("*.webp"))
    for version in PACKAGES:
        core.extend((p, p.relative_to(ROOT)) for p in (ROOT / "replay" / version / "art").rglob("*.png"))
    pack("workspace", core)
    dep = upstream()
    prepare_vendor(dep)
    art = []
    for version in PACKAGES:
        source = upstream(version)
        season = source / "data/versions" / version
        def table(name):
            return json.loads((season / (name + ".json")).read_bytes())
        units = list(table("chess").values())
        state = {"pieces": [{"type": unit["identifier"]} for unit in units], "slots": [],
                 "enemies": [{"enemyKey": k} for k in table("enemies")]}
        players = [{"extraLineup": {units[0]["baseId"]: {"charId": char}}} for char in table("backups")["units"]]
        for stage in table("stages"):
            if not stage.startswith("act3autochess_m"):
                continue
            # All maps share the same character and enemy art. Fetch that set once.
            full = stage == "act3autochess_m01"
            frames = [{"state": state, "selection": {"cards": [{"kind":"tactic"}]}}] if full else []
            prepare_art(dep, {"version":version, "stage":stage, "frames":frames, "players":players if full else [],
                              "opening":{"bosses":list(table("bosses")), "enemyTypes":list(table("factions")["types"])}}, season=season)
        prefix = Path() if version == LEGACY_RULESET_VERSION else Path("versions") / version
        for tree in ("public/css", "public/js", "shared", "server/sim", f"data/versions/{version}"):
            art.extend((p, prefix / p.relative_to(source)) for p in (source / tree).rglob("*") if p.is_file())
    for tree in ("public/assets", "public/fonts", "public/vendor", PIECE_DIR):
        art.extend((p, p.relative_to(dep)) for p in (dep / tree).rglob("*") if p.is_file())
    for name in ("LICENSE", ".release-index", "package-lock.json", "data/assets.json", "data/local-assets.json"):
        art.append((dep / name, name))
    pack("replay-assets", art)


if __name__ == "__main__":
    prepare()
