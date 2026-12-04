"""Replay a recorded preparation phase in Stronghold-Protocol's browser components."""

import argparse
import base64
import errno
from collections import Counter
from datetime import datetime
from functools import lru_cache, partial
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import struct
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen
import webbrowser
from zipfile import ZipFile

from battle import RoundReport, battle_instances, health, player_profiles
from battle_review import elapsed_clock
from protocol import BOND_ROW, LEGACY_RULESET_VERSION, Match, ROOT, RULESET_VERSION, STAGE, band_options, phase_boards, phase_player, player_bond_states, read_bond_table, roster_with_end, shop, wire_keys
from rulesets import PACKAGES, load_rules, rules, use_ruleset
from replay_art import PIECE_DIR, prepare_art


REV = "55f528e9fc4872388360ee85e13eca8594856204"
ARCHIVE_HASH = "ea4ebaf0a26be6e86068677f0547bbfba72be00ca9ddfbe7babb49c3029d63a6"
UI = ROOT / "replay"


UPSTREAM_PINS = {
    LEGACY_RULESET_VERSION: (REV, ARCHIVE_HASH),
    RULESET_VERSION: ("7adea300bf44592e796bce18736f56d3b1fdc8e3",
                      "cd12b0d794497033e5cb97d6c112cc758164cdda70089337668104f0e54db6c7"),
}


def upstream(version=LEGACY_RULESET_VERSION):
    if version not in UPSTREAM_PINS:
        raise ValueError(f"不支持的回放资源版本 {version}")
    revision, digest = UPSTREAM_PINS[version]
    if bundled := os.environ.get("ARK_REPLAY_ASSETS"):
        base = Path(bundled).resolve()
        return base if version == LEGACY_RULESET_VERSION else base / "versions" / version
    cache = Path(os.getenv("LOCALAPPDATA", Path.home() / ".cache")) / "ArknightsReplay"
    folder = cache / f"Stronghold-Protocol-{revision}"
    if (folder / "public/js/ui/shopBar.js").is_file():
        return folder
    cache.mkdir(parents=True, exist_ok=True)
    print("首次启动，正在下载 Stronghold-Protocol 界面组件…", flush=True)
    with TemporaryDirectory(dir=cache) as work:
        archive = Path(work) / "upstream.zip"
        with urlopen(f"https://codeload.github.com/sganggs/Stronghold-Protocol/zip/{revision}", timeout=90) as src:
            with archive.open("wb") as dst:
                shutil.copyfileobj(src, dst)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
            raise ValueError("上游组件下载校验失败")
        with ZipFile(archive) as bundle:
            bundle.extractall(work)
        extracted = Path(work) / folder.name
        if not folder.exists():
            try:
                extracted.rename(folder)
            except OSError:
                if not (folder / "public/js/ui/shopBar.js").is_file():
                    raise
    return folder


def snapshot(state):
    number, money, slots, end = shop(state)
    worn = {}
    owned, board_end = roster_with_end(state, end, worn)
    if owned is None or owned[1] is None:
        return None
    units, board = owned
    pieces = {uid: {"uid": uid, "type": ident} for uid, ident in units.items()}
    for uid, position in board.items():
        pieces[uid]["pos"] = list(position)
    for item, owner in worn.items():
        if item in pieces and owner in pieces:
            pieces[item]["owner"] = owner
    offers = [None] * (max(slots, default=-1) + 1)
    for idx, price, ident, _ in struct.iter_unpack(">BBHB", state[13:end]):
        offers[idx] = {"type": ident, "price": price}
    return {"round": number, "level": state[4], "money": money, "slots": offers,
            "upgradePrice": state[6], "refreshPrice": state[7],
            "bonds": read_bond_table(state, board_end) if board_end is not None else None,
            "pieces": sorted(pieces.values(), key=lambda p: p["uid"])}


def prepare_vendor(folder):
    modules = {"preact": {"dist/preact.module.js": "preact.module.js",
                          "hooks/dist/hooks.module.js": "hooks.module.js"},
               "htm": {"dist/htm.module.js": "htm.module.js"}}
    vendor = folder / "public/vendor"
    vendor.mkdir(exist_ok=True)
    lock = json.loads((folder / "package-lock.json").read_bytes())["packages"]
    for name, files in modules.items():
        if all((vendor / f).is_file() for f in files.values()):
            continue
        pkg = lock[f"node_modules/{name}"]
        with TemporaryDirectory(dir=folder.parent) as work:
            archive = Path(work) / "package.tgz"
            with urlopen(pkg["resolved"], timeout=60) as src:
                archive.write_bytes(src.read())
            algorithm, expected = pkg["integrity"].split("-", 1)
            digest = hashlib.new(algorithm, archive.read_bytes()).digest()
            if base64.b64encode(digest).decode() != expected:
                raise ValueError(f"{name} 下载校验失败")
            with tarfile.open(archive) as bundle:
                for source, output in files.items():
                    temp = Path(work) / output
                    temp.write_bytes(bundle.extractfile("package/" + source).read())
                    temp.replace(vendor / output)


def phase_snapshots(body, hp):
    records = sorted((entry[0], seat) for seat, entry in phase_boards(body, hp).items() if entry)
    result = {}
    waves = battle_instances(body) if body[1] == 4 else {}
    for idx, (start, seat) in enumerate(records):
        stop = records[idx + 1][0] if idx + 1 < len(records) else len(body)
        raw = body[start:stop]
        state = snapshot(raw)
        if state is None:
            continue
        # A missing seat boundary leaves the optional tail ambiguous.
        if len(records) == len(hp):
            effect, choices = band_options(raw)
            if effect is not None:
                state["bandEffect"] = effect
            if choices:
                state["bandChoices"] = list(choices)
        if seat in waves:
            counts = Counter(waves[seat].values())
            state["enemies"] = [{"enemyKey": key, "name": rules().enemies.get(key, key),
                                 "count": n, "reward": reward} for (key, reward), n in counts.items()]
        result[seat] = state
    return result


def opening_info(body):
    pos = 0

    def field(pattern):
        nonlocal pos
        size = struct.unpack_from(">H", body, pos)[0]
        pos += 2
        value = body[pos:pos + size]
        if len(value) != size or not re.fullmatch(pattern, value):
            raise ValueError
        pos += size
        return value.decode("ascii")

    try:
        mode = field(rb"mode_[a-z0-9_]+")
        field(STAGE)
        bosses = [field(rb"(?:boss_[0-9]+)?") for _ in range(2)]
    except (struct.error, ValueError):
        return None
    info = {"mode": mode, "bosses": bosses}
    try:
        pos += 5
        count = struct.unpack_from(">H", body, pos)[0]
        pos += 2
        if count <= len(rules().bonds):
            bonds = [field(rb"[a-zA-Z0-9]+Ship") for _ in range(count)]
            if len(set(bonds)) == count and struct.unpack_from(">H", body, pos)[0] in range(1, 5):
                info["bondFilter"] = bonds
    except (struct.error, ValueError):
        pass
    tail = re.search(rb"(?:\x00[\x01-\x20][A-Z][A-Z_0-9]{0,31})+\Z", body)
    if tail and tail.start() >= 2:
        pos = tail.start()
        count = struct.unpack_from(">H", body, pos - 2)[0]
        try:
            if 0 < count <= 32:
                classes = [field(rb"[A-Z][A-Z_0-9]{0,31}") for _ in range(count)]
                if pos == len(body) and len(set(classes)) == count:
                    info["enemyTypes"] = classes
        except (struct.error, ValueError):
            pass
    return info


def capture_messages(path, link):
    client = False
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                break
            if b'"message"' not in line and b'"connect"' not in line:
                continue
            row = json.loads(line)
            if row.get("link") != link:
                continue
            if row["event"] == "connect":
                client = row["path"] == "client"
                continue
            if not client or row["event"] != "message":
                continue
            incoming = row["direction"] == "in"
            kind = int(row["kind"], 16)
            body = bytes.fromhex(row["body"])
            stamp = datetime.fromisoformat(row["time"])
            yield incoming, kind, body, stamp


def extract(path, link, number):
    return replay_messages(capture_messages(path, link), number)


def replay_messages(messages, number, *, version=RULESET_VERSION, relative_to=None, segment_starts=None):
    with use_ruleset(version):
        return _replay_messages(messages, number, version, relative_to, segment_starts)


def _replay_messages(messages, number, version, relative_to, segment_starts):
    match = Match()
    phase = stage = current = own = active_round = view_seat = None
    frames, checkpoints = [], []
    profiles, player_hp, deadlines = {}, {}, {}
    report = None
    boss_review = None
    finished_boss_reviews = []
    opening = None
    last_stamp = None
    selections = {}

    def checkpoint(stamp, hp, states):
        local = states.get(own)
        frame = {"time": stamp.strftime("%H:%M:%S"), "timestamp": stamp.timestamp(),
                 "round": active_round, "checkpoint": "prepEnd",
                 "hp": hp, "actions": ["休整结束 · 战前"], "state": local}
        if view_seat in hp and view_seat != own:
            frame["viewSeat"] = view_seat
        checkpoints.append({"frame": len(frames), "peers": {s: v for s, v in states.items() if s != own}})
        frames.append(frame)

    def finish_report(stamp, hp, after_bonds=None, terminal=False):
        checkpoint_data = checkpoints[-1]
        frame = frames[checkpoint_data["frame"]]
        states = {**checkpoint_data["peers"], own: frame["state"]}
        summary = report.summary(hp, rules().enemies)
        for seat, row in summary["players"].items():
            before = (states.get(seat) or {}).get("bonds")
            after = (after_bonds or {}).get(seat)
            row["hasPreBonds"] = before is not None
            row["hasPostBonds"] = after is not None
            if terminal and after is not None:
                row["postBonds"] = after
                if seat == own and match.bond_event and match.bond_event[1] == "末战记录":
                    row["bondSource"] = "末战记录"
            if before is not None and after is not None:
                row["bondChanges"] = [
                    {"name": name, "before": old[1], "after": after[name][1]}
                    for name, old in before.items() if name in after and old[1] != after[name][1]
                ]
        if boss_review is not None:
            # The client can send its last damage frames after the terminal phase.
            finished_boss_reviews.append((summary, boss_review, stamp.tzinfo))
        frames.append({"time": stamp.strftime("%H:%M:%S"), "timestamp": stamp.timestamp(),
                       "round": report.number, "report": summary,
                       "hp": hp or report.before, "state": frame["state"],
                       "actions": [f"第 {report.number} 回合 · 作战记录"]})

    for incoming, kind, body, stamp in messages:
        if kind == 0:  # Connection boundary inside a single archived match.
            if segment_starts is not None:
                segment_starts.add(len(frames))
            loadouts = match.loadouts
            match = Match()
            match.seat = own
            match.loadouts = loadouts
            phase = current = active_round = view_seat = None
            continue
        last_stamp = stamp
        ops = match.handle(incoming, kind, body, stamp.timestamp())
        if report and incoming and phase == 4 and kind == 0x16E:
            report.record_perfect(body)
        if report and not incoming and body[:1] == bytes([report.number]):
            if phase == 4 and kind == 0x137 and player_hp.get(view_seat, 0) > 0:
                report.record_local(view_seat, body, match.battle, spectating=view_seat != own)
            elif phase == 5 and kind == 0x139:
                report.record_outcomes(body, match.battle)
        if incoming and kind == 0x12C:
            profiles.update(player_profiles(body))
            if relative_to is not None:
                match.battle.nicknames.clear()
            opening = opening_info(body) or opening
            keys = wire_keys(STAGE, body)
            stage = keys[0][0].decode() if keys else stage
        if incoming and kind == 0x12E and len(body) >= 13:
            seat, next_phase, rnd = body[:3]
            hp = health(body, 11)
            if not hp or (seat != 0 and seat not in hp) or next_phase not in (2, 3, 4, 5, 6, 7) or not 1 <= rnd <= 99:
                continue
            if own is None and match.seat in hp:
                own = match.seat
            new_prep = next_phase == 3 and (rnd, next_phase) != (active_round, phase)
            if report and (rnd != report.number or next_phase == 7):
                settled = rnd == report.number + 1 or (rnd == report.number and next_phase == 7)
                after_bonds = None
                terminal = rnd == report.number and next_phase == 7
                if terminal and match.bond_event:
                    after_bonds = match.bonds_by_seat
                elif (rnd == report.number + 1 and next_phase in (2, 3)) or terminal:
                    after_bonds = player_bond_states(body, hp)
                finish_report(stamp, hp if settled else {}, after_bonds, terminal)
                report = None
                boss_review = None
            if rnd != active_round:
                current = None
            active_round, phase, view_seat = rnd, next_phase, seat
            player_hp.update(hp)
            if phase == 2 and match.battle.options and rnd not in selections:
                cards = []
                for _, key in sorted(match.battle.options.items()):
                    info = match.battle.choices.get(key, [key])
                    kind = ("bounty" if key.startswith("enemyeffect_") else
                            "item" if key.startswith("chess_item_") else "tactic")
                    card = {"id": key, "kind": kind, "name": info[0]}
                    if kind == "bounty" and len(info) > 1:
                        card["enemyKey"] = info[1]
                    cards.append(card)
                labels = {"bounty": "奖励怪选择", "item": "装备选择", "tactic": "特殊效果选择"}
                label = labels[cards[0]["kind"]] if len({c["kind"] for c in cards}) == 1 else "轮选"
                frame = {"time": stamp.strftime("%H:%M:%S"), "timestamp": stamp.timestamp(),
                         "round": rnd, "hp": dict(hp), "state": None, "actions": [f"第 {rnd} 回合 · {label}"],
                         "selection": {"cards": cards, "picks": {}}}
                selections[rnd] = frame
                frames.append(frame)
            if phase in (4, 6) and rnd not in deadlines:
                deadlines[rnd] = stamp.timestamp()
                checkpoint(stamp, hp, phase_snapshots(body, hp))
                report = RoundReport(rnd, hp, phase == 6)
                if report.boss and match.review.round == rnd:
                    boss_review = match.review
            elif phase in (4, 6) and report and report.number == rnd:
                saved = checkpoints[-1]
                frame = frames[saved["frame"]]
                if frame["state"] is None or hp.keys() - {own} - saved["peers"].keys():
                    for player, state in phase_snapshots(body, hp).items():
                        if player != own:
                            saved["peers"].setdefault(player, state)
                        elif frame["state"] is None:
                            frame["state"] = state
            if report and phase == 5:
                report.record_relay(body, match.battle, roster_with_end)
            if new_prep and seat != own:
                current = phase_snapshots(body, hp).get(own)
                frames.append({"time": stamp.strftime("%H:%M:%S"), "timestamp": stamp.timestamp(),
                               "round": rnd, "hp": dict(player_hp), "actions": ["休整开始"],
                               "viewSeat": seat, "state": current})
        if incoming and kind == 0x14C and len(body) == 11 and phase == 2 and active_round in selections:
            frame = selections[active_round]
            seat, slot = body[:2]
            draft = frame["selection"]
            if frame["hp"].get(seat, 0) > 0 and slot < len(draft["cards"]) and seat not in draft["picks"]:
                draft["picks"][seat] = slot
                frame.update(time=stamp.strftime("%H:%M:%S"), timestamp=stamp.timestamp())
        if (active_round is None or match.round != active_round or phase != 3 or (not incoming and kind != 0x178)
                or view_seat != own or match.seat != own):
            continue
        band_events = []
        for op in ops:
            for line in op.splitlines():
                if line.startswith("分队效果\t"):
                    _, name, target = line.split("\t", 2)
                    band_events.append({"name": name, "target": target})
        state = None
        if kind == 0x12E:
            state = phase_player(body, raw=True)
        elif kind in (0x132, 0x162):
            state = body[7:] if kind == 0x162 else body
        if state is not None and shop(state) and state[0] == own and state[3] == active_round:
            current = snapshot(state)
            if current is None:
                continue
        elif kind == 0x148 and ops and current:
            current = dict(current, pieces=[dict(p) for p in current["pieces"]])
            tail = body[3 + 10 * int.from_bytes(body[1:3], "big"):]
            if (current["bonds"] is not None and len(tail) >= 2 and
                    len(tail) == 2 + BOND_ROW.size * int.from_bytes(tail[:2], "big")):
                changes = {rules().bonds[i]: (bool(a), stacks, members)
                           for a, stacks, _, i, members in BOND_ROW.iter_unpack(tail[2:])
                           if i in rules().bonds and a in (0, 1)}
                current["bonds"] = current["bonds"] | changes
            for piece in current["pieces"]:
                if piece["uid"] in match.board:
                    piece["pos"] = list(match.board[piece["uid"]])
                else:
                    piece.pop("pos", None)
        elif current and band_events:
            current = dict(current)
        else:
            continue
        current["bandEffect"] = match.effect
        current["bandChoices"] = list(match.choices)
        battle = match.battle
        if battle.prep_wave_known and battle.number == active_round and battle.view_seat == match.seat:
            current["enemies"] = [{"enemyKey": key, "name": rules().enemies.get(key, key),
                                   "count": n, "reward": bool(reward)}
                                  for _, key, n, reward in battle.rows]
        else:
            current["enemies"] = None
        labels = [part.replace("\t", "  ") for op in ops for part in op.splitlines()
                  if not part.startswith("货架\t")]
        if frames and current == frames[-1]["state"] and not labels:
            continue
        frames.append({"time": stamp.strftime("%H:%M:%S"), "timestamp": stamp.timestamp(),
                       "round": active_round, "hp": dict(player_hp), "bandEvents": band_events,
                       "actions": labels or ["休整开始" if kind == 0x12E else "货架或阵容同步"], "state": current})
    if report:
        finish_report(last_stamp, {})
    for summary, review, tz in finished_boss_reviews:
        summary["bossReview"] = review.replay_summary(tz, relative_to)
    if not frames:
        raise ValueError("所选记录尚无可还原的运营或战斗阶段")
    players = [{"seat": s, "lp": lp, "name": profiles.get(s, (f"{s}号位", None))[0],
                "extraLineup": {slot: {**pick, "name": rules().data["extraOperatorNames"].get(pick["charId"], pick["charId"])}
                                for slot, pick in match.loadouts.get(s, {}).items() if "_diy" in slot}
                               if s in match.loadouts else None,
                "operatorLoadouts": {slot: pick for slot, pick in match.loadouts.get(s, {}).items() if "_diy" not in slot},
                "bandId": profiles.get(s, (None, None))[1]} for s, lp in sorted(player_hp.items())]
    if relative_to is not None:
        def offset(stamp):
            return max(0, round(stamp-relative_to, 6))
        for player in players:
            player["name"] = f"{player['seat']} 号位"
        for frame in frames:
            frame["timestamp"] = offset(frame["timestamp"])
            frame["time"] = elapsed_clock(frame["timestamp"])
        deadlines = {n: offset(stamp) for n, stamp in deadlines.items()}
    return {**({"timeBasis": "relative"} if relative_to is not None else {}),
            "version": version, "stage": stage, "round": number, "opening": opening,
            "frames": frames, "checkpoints": checkpoints, "deadlines": deadlines,
            "seat": own or match.seat, "players": players}


class ReplayServer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def __init__(self, *args, routes, **kwargs):
        self.routes = routes
        super().__init__(*args, **kwargs)

    def handle(self):
        # Closing the replay tab cancels its in-flight asset requests.
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_GET(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
            self.send_error(403)
            return
        path = unquote(urlsplit(self.path).path)
        resource = self.routes.get(path)
        if callable(resource):
            try:
                payload = resource()
            except (ValueError, OSError, KeyError) as exc:
                self.send_error(503, "Board assets unavailable")
                print(f"棋盘素材未就绪：{exc}", flush=True)
                return
            return self.send_bytes(payload, "application/json")
        if path in self.routes and isinstance(self.routes[path], bytes):
            return self.send_bytes(self.routes[path], mimetypes.guess_type(path)[0] or "application/json")
        for prefix, root in self.routes.items():
            if not isinstance(root, Path) or not path.startswith(prefix):
                continue
            file = (root / (path[len(prefix):] or "index.html")).resolve()
            if file.is_relative_to(root) and file.is_file():
                mime = "text/javascript" if file.suffix == ".js" else mimetypes.guess_type(file.name)[0]
                return self.send_bytes(file.read_bytes(), mime or "application/octet-stream")
            break
        self.send_error(404)

    def send_bytes(self, data, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def load_replay(path):
    return validate_replay(json.loads(path.read_bytes()))


def validate_replay(game):
    if (not isinstance(game, dict) or not isinstance(game.get("version"), str)
            or game["version"] not in PACKAGES
            or not isinstance(game.get("frames"), list) or not game["frames"]
            or not isinstance(game.get("players"), list)
            or ("stage" not in game or game["stage"] is not None and
                not re.fullmatch(r"act3autochess_m\d\d", str(game["stage"])))):
        raise ValueError("文件格式或回放版本不受支持")
    return game


def replay_routes(game):
    package = load_rules(game["version"])
    # Older exports sometimes used the character ID as the display name.
    game = {**game, "players": [
        {**player, "extraLineup": {
            slot: {**pick, "name": package.data["extraOperatorNames"].get(pick["charId"], pick.get("name") or pick["charId"])}
            for slot, pick in player["extraLineup"].items()
        }} if player.get("extraLineup") else player for player in game["players"]
    ]}
    payload = json.dumps(game, ensure_ascii=False, separators=(",", ":")).encode()
    dep = upstream(game["version"])
    art_root = upstream()
    season = dep / "data/versions" / game["version"]
    prepare_vendor(art_root)
    avatars = Path.home() / "Documents/maa/resource/template/avatar"
    try:
        art, local = prepare_art(art_root, game, season=season)
    except (ValueError, OSError, KeyError) as exc:
        print(f"棋盘素材未就绪，使用简图：{exc}", flush=True)
        art = {"chars": {f.stem: {"avatar": "/avatars/" + f.name, "portrait": "/avatars/" + f.name}
                         for f in avatars.glob("char_*.png")}}
        local = {"groups": {}}
    def add_lineup_art(assets):
        for player in game["players"]:
            for pick in (player.get("extraLineup") or {}).values():
                char = pick["charId"]
                if char in package.data["extraOperatorNames"] and (UI / "extra-avatars" / f"{char}.webp").is_file():
                    url = f"/extra-avatars/{char}.webp"
                    entry = assets["chars"].setdefault(char, {})
                    for key in ("avatar", "portrait"):
                        path = entry.get(key) or ""
                        if not path.startswith(f"/{game['version']}/art/") and not (
                                path.startswith("/assets/") and (art_root / "public" / path[1:]).is_file()):
                            entry[key] = url
    add_lineup_art(art)
    # Unknown maps are resolved by the viewer using the deployment rules for this season.
    # Prepare the chosen field on demand, keeping the exported record untouched.
    board_routes = {}
    if not game["stage"]:
        @lru_cache(maxsize=2)
        def board_assets(stage):
            assets, manifest = prepare_art(art_root, {**game, "stage": stage}, season=season)
            add_lineup_art(assets)
            return json.dumps({"assets": assets, "local": manifest}).encode()

        for stage in json.loads((season / "stages.json").read_bytes()):
            if STAGE.fullmatch(stage.encode()):
                board_routes[f"/board-assets/{stage}.json"] = partial(board_assets, stage)
        art["canLoadBoardAssets"] = True
    # Newer upstream builds moved the bond HUD out of game.css into its own sheet.
    panels = ("game-panels.css", "bond.css")
    panel_css = "".join(f'@import url("/css/screens/{name}");\n' for name in panels
                        if (dep / "public/css/screens" / name).is_file())
    routes = {**board_routes, "/replay-panels.css": panel_css.encode(), "/record.json": payload, "/portraits.json": json.dumps(art).encode(),
              "/data/local-assets.json": json.dumps(local).encode(), "/data/local-fx.json": b'{}',
              "/assets/": art_root / "public/assets", "/sim/": dep / "server/sim",
              "/avatars/": avatars, "/season/": season,
              "/shared/": dep / "shared", **{f"/{d}/": dep / "public" / d
              for d in ("js", "css")}, "/vendor/": art_root / "public/vendor", "/fonts/": art_root / "public/fonts"}
    if game["version"] == RULESET_VERSION:
        routes["/regulation-scenes/"] = art_root / PIECE_DIR
    routes["/"] = UI
    return routes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--link", type=int, default=5)
    parser.add_argument("--round", type=int, choices=range(1, 16), default=8)
    parser.add_argument("--export", type=Path)
    parser.add_argument("--replay", type=Path, help="打开从观察窗导出的回放 JSON")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--launch-sample", action="store_true",
                        help="在默认浏览器中打开或启动内置示例")
    args = parser.parse_args()
    if args.launch_sample:
        if args.capture or args.export or args.no_browser or args.replay:
            parser.error("--launch-sample 仅用于在浏览器中打开内置示例")
        args.port = args.port or 38949
        base = f"http://127.0.0.1:{args.port}/"
        try:
            with urlopen(base + "sample.json", timeout=1) as response:
                if response.read(64) == b'{"sample":"arknights-replay"}':
                    webbrowser.open(base + "?info=1")
                    return
        except OSError:
            pass
    game = (load_replay(args.replay) if args.replay else
            extract(args.capture, args.link, args.round) if args.capture
            else load_replay(UI / ("round8.json" if (UI / "round8.json").is_file() else "example.json")))
    if args.export:
        args.export.write_bytes(json.dumps(game, ensure_ascii=False, separators=(",", ":")).encode())
        return
    routes = replay_routes(game)
    if not args.capture and not args.replay:
        routes["/sample.json"] = b'{"sample":"arknights-replay"}'
    handler = partial(ReplayServer, routes=routes)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except OSError as exc:
        if not args.launch_sample or exc.errno != errno.EADDRINUSE:
            raise
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    with server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"运营回放　{url}　关闭此窗口可停止服务。", flush=True)
        if not args.no_browser:
            webbrowser.open(url + ("?info=1" if args.launch_sample else ""))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
