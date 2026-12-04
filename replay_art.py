"""Cache the replay's board and operators inside the pinned upstream installation."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import Request, urlopen
from zipfile import ZipFile
import zlib

from rulesets import ROOT, RULESET_VERSION


RELEASE = "https://github.com/sganggs/Stronghold-Protocol/releases/download/v0.4.0/Stronghold-Protocol-v0.4.0.zip"
DIRECTORY_START = 1139170244
SIZE = 1145084137
DIRECTORY_SHA = "b3d55643d95a80035db90ca2e9af12d2b09b89b3d8b60d2bf1e510c62bd2c9a4"
PIECE_DIR = "regulation-scenes-v0.4.1"
PIECE_UPDATE = "https://github.com/sganggs/Stronghold-Protocol/releases/download/v0.4.1/Stronghold-Protocol-v0.4.1-update.zip"
PIECE_SHA = "a79dcbd59e48462785407721e18e60f6267e18958bac334363ee70ed08e6bbab"


def regulation_scenes(folder):
    """Install the scene portion of the upstream delta, keeping unchanged assets in the base pack."""
    target = folder / PIECE_DIR
    manifest = target / "groups.json"
    if not manifest.is_file():
        if os.environ.get("ARK_REPLAY_ASSETS"):
            raise FileNotFoundError("安装包缺少规程分区场景")
        with TemporaryDirectory(dir=folder) as temp:
            path = Path(temp) / "update.zip"
            with urlopen(PIECE_UPDATE, timeout=90) as response, path.open("wb") as out:
                shutil.copyfileobj(response, out)
            with path.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != PIECE_SHA:
                    raise ValueError("规程场景更新包校验失败")
            staged = Path(temp) / PIECE_DIR
            with ZipFile(path) as archive:
                source = json.loads(archive.read("Stronghold-Protocol/data/local-assets.json"))["groups"]
                groups = {k: v for k, v in source.items() if re.fullmatch(r"scene/act3autochess_m\d\d", k)}
                textures = {}
                for records in groups.values():
                    doc = json.loads(archive.read("Stronghold-Protocol/public" + records["scene"]["path"]))
                    if doc.get("layout") != "pieces" or not {"sub_01","sub_02","sub_03"}.issubset(doc["groups"]):
                        raise ValueError("规程场景缺少地图分区")
                    for mat in doc["materials"].values():
                        for key in ("map", "normalMap", "emissionMap", "glossMap"):
                            if name := mat.get(key):
                                textures[name] = source["scene/tex"][name]
                groups["scene/tex"] = textures
                entries = set(archive.namelist())
                for records in groups.values():
                    for rec in records.values():
                        member = "Stronghold-Protocol/public" + rec["path"]
                        if member in entries:
                            relative = rec["path"].removeprefix("/assets/local/scene/")
                            dest = staged / relative
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            with archive.open(member) as src, dest.open("wb") as out:
                                shutil.copyfileobj(src, out)
                            rec["path"] = "/regulation-scenes/" + relative
            (staged / manifest.name).write_text(json.dumps(groups), encoding="utf-8")
            try:
                staged.rename(target)
            except OSError:
                if not manifest.is_file():
                    raise
    return json.loads(manifest.read_bytes())


def fetch_range(start, end):
    request = Request(RELEASE, headers={"Range": f"bytes={start}-{end - 1}"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=45) as response:
                if response.headers.get("Content-Range") != f"bytes {start}-{end - 1}/{SIZE}":
                    raise OSError("发行包未返回所需字节范围")
                result = response.read(end - start + 1)
                if len(result) != end - start:
                    raise OSError("发行包下载不完整")
                return result
        except OSError:
            if attempt == 2:
                raise


def save(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(contents)
    Path(temp.name).replace(path)


def prepare_art(folder, game, *, season=None):
    directory = folder / ".release-index"
    index = directory.read_bytes() if directory.is_file() else b""
    if hashlib.sha256(index).hexdigest() != DIRECTORY_SHA:
        index = fetch_range(DIRECTORY_START, SIZE)
        if hashlib.sha256(index).hexdigest() != DIRECTORY_SHA:
            raise ValueError("上游发行包目录校验失败")
        save(directory, index)
    with ZipFile(io.BytesIO(index)) as bundle:
        entries = {f.filename.removeprefix("Stronghold-Protocol/"): f for f in bundle.infolist()
                   if not f.is_dir()}

    def install(names):
        if os.environ.get("ARK_REPLAY_ASSETS"):
            return  # The mobile distribution resolves art from its installation.
        # Neighbouring ZIP entries can be fetched together, even across small gaps.
        batches = []
        for name in sorted(set(names), key=lambda n: entries[n].header_offset):
            entry = entries[name]
            target = folder / name
            if target.is_file() and target.stat().st_size == entry.file_size:
                continue
            start = DIRECTORY_START + entry.header_offset
            # The pinned archive's local headers can contain extra fields.
            end = min(DIRECTORY_START, start + entry.compress_size + 30 + len(entry.filename.encode()) + 65535)
            if not batches or start > batches[-1][1] + 65536 or end - batches[-1][0] > 6 * 1024**2:
                batches.append([start, end, []])
            batches[-1][1] = max(end, batches[-1][1])
            batches[-1][2].append((start, entry, target))

        def unpack(batch):
            first, last, files = batch
            block = fetch_range(first, last)
            for start, entry, target in files:
                pos = start - first
                if block[pos:pos+4] != b"PK\x03\x04":
                    raise ValueError("发行包条目头无效")
                name_len, extra = struct.unpack_from("<HH", block, pos + 26)
                pos += 30 + name_len + extra
                payload = block[pos:pos + entry.compress_size]
                if entry.compress_type == 8:
                    payload = zlib.decompress(payload, -15)
                if len(payload) != entry.file_size or zlib.crc32(payload) != entry.CRC:
                    raise ValueError(f"上游素材校验失败：{target.name}")
                save(target, payload)
        if batches:
            print("正在缓存本回合的棋盘与角色素材…", flush=True)
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(unpack, batches))

    stage = game["stage"]
    scene = f"public/assets/local/scene/{stage}/"
    install(["data/local-assets.json"])
    textures = set()
    scene_groups = {}
    if game["version"] == RULESET_VERSION and stage and re.fullmatch(r"act3autochess_m\d\d", stage):
        groups = regulation_scenes(folder)
        group = "scene/" + stage
        scene_groups[group] = groups[group]
        scene_path = groups[group]["scene"]["path"].removeprefix("/regulation-scenes/")
        doc = json.loads((folder / PIECE_DIR / scene_path).read_bytes())
        textures = {m[key] for m in doc["materials"].values()
                    for key in ("map", "normalMap", "emissionMap", "glossMap") if m.get(key)}
        scene_groups["scene/tex"] = {name: groups["scene/tex"][name] for name in textures}
        install(["public" + rec["path"] for records in scene_groups.values() for rec in records.values()
                 if rec["path"].startswith("/assets/")])
    elif stage:
        install([scene + "scene.json"])
        doc = json.loads((folder / scene / "scene.json").read_bytes())
        textures = {m[key] for m in doc["materials"].values()
                    for key in ("map", "normalMap", "emissionMap", "glossMap") if m.get(key)}
    states = [f["state"] for f in game["frames"] if f["state"]]
    states.extend(s for c in game.get("checkpoints", []) for s in c["peers"].values() if s)
    used = {p["type"] for state in states
            for p in state["pieces"] + list(filter(None, state["slots"]))}
    season = season or folder / "data/versions" / game["version"]
    operators = [c for c in json.loads((season / "chess.json").read_bytes()).values() if c["identifier"] in used]
    assets = json.loads((folder / "data/assets.json").read_bytes())
    enemy_keys = {e["enemyKey"] for state in states for e in state.get("enemies") or []}
    enemy_art = {k: assets["enemies"][k] for k in enemy_keys if k in assets["enemies"]}
    enemy_files = set()
    for rec in enemy_art.values():
        spine = (rec.get("spine") if stage else None) or {}
        for url in (rec.get("icon"), spine.get("atlas"), spine.get("skel"), *spine.get("textures", [])):
            if url:
                enemy_files.add("public" + url)
    chars = {c["charId"] for c in operators}
    skill_icons = {(c["assets"] or {}).get("skillIcon") for c in operators}
    used_slots = {c["baseId"] for c in operators}
    selected = {}
    for player in game.get("players", []):
        for table in ("operatorLoadouts", "extraLineup"):
            for slot, pick in (player.get(table) or {}).items():
                if slot in used_slots:
                    selected.setdefault(pick["charId"], set()).add(pick.get("skillIndex"))
    chars.update(selected)
    backups = json.loads((season / "backups.json").read_bytes())["units"]
    for char, indices in selected.items():
        forms = backups.get(char, {}).get("forms", {}).values()
        for record in [*forms, *(c for c in operators if c["charId"] == char)]:
            skill_icons.update(s["iconId"] for s in record.get("skills", [])
                              if s.get("index") in indices and s.get("iconId"))
    vendor = {f"public/vendor/{name}" for name in
              ("three.core.js", "three.module.js", "pixi.min.js", "pixi-spine.js")}
    needed = []
    for path in entries:
        rel = path.removeprefix("public/assets/")
        parts = rel.split("/")
        if (rel.startswith(("item/", "prof/", "bond/", "band/"))
                or (stage and rel.startswith(("local/map/", "local/mesh/")))
                or (stage and not scene_groups and (path.startswith(scene) or
                    (rel.startswith("local/scene/tex/") and Path(rel).stem in textures)))
                or (stage and rel.startswith("spine/op/") and parts[2] in chars)
                or (rel.startswith(("char/avatar/", "char/portrait/"))
                    and Path(rel).stem.removesuffix("_2").removesuffix("_1") in chars)
                or (rel.startswith("skill/") and Path(rel).stem in skill_icons)
                or (stage and path in vendor) or path in enemy_files):
            needed.append(path)
    install(needed)
    local = json.loads((folder / "data/local-assets.json").read_bytes())
    opening = game.get("opening") or {}
    briefing_files = set()
    marker = local["groups"].get("ui/outer", {}).get("img_bond_banned", {}).get("path")
    if opening and marker:
        briefing_files.add("public" + marker)
    bosses = json.loads((season / "bosses.json").read_bytes())
    for boss_id in opening.get("bosses") or []:
        key = bosses.get(boss_id, {}).get("enemyKey")
        icon = assets["enemies"].get(key, {}).get("icon")
        if icon:
            briefing_files.add("public" + icon)
            enemy_art.setdefault(key, {"icon": icon})
    types = json.loads((season / "factions.json").read_bytes())["types"]
    briefing_ui = {ref: path for ref, path in assets["ui"].items() if ref.startswith("bondBoardIcon/")}
    for frame in game["frames"]:
        for card in frame.get("selection", {}).get("cards", []):
            key = card.get("enemyKey")
            icon = assets["enemies"].get(key, {}).get("icon")
            if icon:
                enemy_art.setdefault(key, {"icon": icon})
                briefing_files.add("public" + icon)
            if card["kind"] == "tactic":
                briefing_ui.update({ref: path for ref, path in assets["ui"].items() if ref.startswith("buffIcon/")})
    briefing_files.update("public" + path for path in briefing_ui.values())
    for type_id in opening.get("enemyTypes") or []:
        icon = types.get(type_id, {}).get("icon")
        ref = f"enemyTypeIcon/{icon}"
        path = (assets["ui"].get(ref) or
                local["groups"].get("ui/outer", {}).get(icon, {}).get("path"))
        if path:
            briefing_ui[ref] = path
            briefing_files.add("public" + path)
    try:
        install(briefing_files.intersection(entries))
    except (OSError, ValueError) as exc:
        print(f"部分简报图标未缓存：{exc}", flush=True)
    installed = {"/" + p.relative_to(folder / "public").as_posix()
                 for p in (folder / "public/assets").rglob("*") if p.is_file()}
    local["groups"] = {group: {k: v for k, v in entries.items() if v.get("path") in installed}
                       for group, entries in local["groups"].items()}
    local["groups"].update(scene_groups)
    art = {key: assets[key] for key in ("version", "items", "bonds", "prof", "bands")}
    art["chars"] = {c: assets["chars"][c] for c in chars if c in assets["chars"]}
    art["enemies"] = enemy_art
    art["ui"] = {k: url for k, url in briefing_ui.items() if url in installed}
    art["skills"] = {k: url for k, url in assets["skills"].items() if url in installed}
    # Additional portraits and icons shipped with the selected season.
    version = game["version"]
    artwork = ROOT / "replay" / version / "art"
    if artwork.is_dir():
        def url(path):
            return "/" + path.relative_to(ROOT / "replay").as_posix()
        for char in chars - {None}:
            for field, asset in (("avatar", f"avatar/{char}"), ("avatarE2", f"avatar/{char}_2"),
                                 ("portrait", f"portrait/{char}_1"), ("portraitE2", f"portrait/{char}_2")):
                path = artwork / "char" / (asset + ".png")
                if path.is_file():
                    art["chars"].setdefault(char, {})[field] = url(path)
        for path in (artwork / "enemy/icon").glob("*.png"):
            art["enemies"].setdefault(path.stem, {})["icon"] = url(path)
        for path in (artwork / "skill").glob("*.png"):
            art["skills"][path.stem] = url(path)
    return art, local
