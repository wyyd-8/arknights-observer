"""Export a settled match's local-player statistics as a PNG."""
import argparse
from collections import Counter
from contextlib import closing
from functools import lru_cache
import json
import os
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont

from match_archive import Archive, MODE_LABELS
from operation_replay import upstream
from protocol import title, triple_on_purchase
from rulesets import rules, use_ruleset


def shelf_claims(db, segment, seat):
    """Count successful picks from a choice shelf, including zero-net-cost picks."""
    pending = {}
    claims = 0
    for incoming, kind, body in db.execute(
        "SELECT incoming,kind,body FROM packets WHERE segment=? AND kind IN (?,?) ORDER BY id",
        (segment, 0x13D, 0x162),
    ):
        if not incoming and kind == 0x13D and len(body) == 6:
            pending[body[:4]] = body[5] == 1
        elif incoming and kind == 0x162 and len(body) > 7:
            choice = pending.pop(body[:4], False)
            if choice and body[6] == 1 and body[7] == seat:
                claims += 1
    return claims


def acquisition_counts(before, after, actions, state, old_state, equipment_gifts):
    """Reconcile newly owned pieces with purchases whose material merged immediately."""
    old, new = Counter(before.values()), Counter(after.values())
    removed, gained = old - new, new - old
    operators = Counter()
    items = 0
    for kind, count in gained.items():
        if str(kind) not in rules().operators:
            continue
        base = rules().promoted_from.get(kind)
        if base is None:
            operators[kind] += count
            continue
        for _ in range(count):
            if removed[base] >= 2:
                # With only two prior copies consumed, the third was just acquired.
                used = min(3, removed[base])
                operators[base] += 3 - used
                removed[base] -= used
            elif removed[base]:
                removed[base] -= 1  # Direct promotion.
            else:
                operators[kind] += 1  # An already-elite operator was received.

    purchases = Counter(row[-1] for row in actions if row[0] == "买入装备")
    gifts = Counter()
    for kind, count in operators.items():
        for item, quantity in equipment_gifts.get(kind, {}).items():
            gifts[item] += count * quantity
    # The copy squad effect duplicates worn equipment. A copied base item can
    # merge immediately and therefore never receive its own inventory ID.
    if state.get("bandEffect") == 96 and old_state:
        for kind in operators:
            owners = [uid for uid, template in before.items() if template == kind]
            if operators[kind] and len(owners) == 1 and gained[kind]:
                gifts.update(p["type"] for p in old_state["pieces"] if p.get("owner") == owners[0])
    for kind, count in gained.items():
        if str(kind) not in rules().data["shopItemNamesByIdentifier"]:
            continue
        base = rules().equipment_from.get(kind)
        recipe = rules().fusions.get(kind, (base, base) if base is not None else ())
        for _ in range(count):
            if not recipe or not any(removed[t] for t in recipe):
                items += 1
                continue
            for material in recipe:
                if removed[material]:
                    removed[material] -= 1
                elif purchases[title(material)]:
                    purchases[title(material)] -= 1
                    items += 1
                elif gifts[material]:
                    gifts[material] -= 1
                    items += 1
    operator_count = max(sum(operators.values()), sum(row[0] == "买入干员" for row in actions))
    return operator_count, max(items, sum(row[0] == "买入装备" for row in actions))


def gift_catalog(data):
    def read(name):
        return json.loads((data / (name + ".json")).read_text("utf8"))

    garrisons, items = read("garrisons"), read("items")
    gifts = {}
    for piece in read("chess").values():
        amounts = Counter()
        for key in piece.get("garrisonIds") or ():
            effect = garrisons[key]
            if effect["effectType"] == "SERVER_GAIN_EQUIP":
                item = items.get(effect["bbStr"].get("chess"))
                if item:
                    amounts[int(item["identifier"])] += int(effect["bb"].get("count", 1))
        if amounts:
            gifts[int(piece["identifier"])] = amounts
    return gifts


def final_bonds(game):
    last = next((f for f in reversed(game["frames"]) if f.get("report")), None)
    if not last:
        return None
    players = last["report"]["players"]
    player = players.get(game["seat"], players.get(str(game["seat"]), {}))
    return player.get("postBonds")


def summarize(game, equipment_gifts, segment_starts=()):
    totals = Counter()
    spending = Counter()
    previous = None
    previous_units = {}
    previous_round = None
    saw_state = False
    checkpoint_rounds = {game["frames"][cp["frame"]]["round"] for cp in game["checkpoints"]}
    categories = {"买入干员": "买入干员", "买入装备": "买入装备", "刷新": "主动刷新",
                  "刷新结果": "主动刷新", "升本": "调配中心升本"}
    for index, frame in enumerate(game["frames"]):
        if index in segment_starts:
            previous = None
        state = frame.get("state")
        if frame.get("report") or frame.get("selection"):
            continue
        if not state:
            previous = None
            continue
        number = frame["round"]
        if previous_round != number and (previous_round not in checkpoint_rounds or previous_round != number-1):
            previous = None
        saw_state = True
        balance = state["money"]
        delta = balance - previous["money"] if previous else 0
        debit = max(-delta, 0)
        charges = Counter()
        actions = [re.split(r"\s{2,}|\t", a) for a in frame["actions"]]
        for fields in actions:
            label = fields[0]
            if label in categories and len(fields) > 1:
                amount = re.fullmatch(r"(?:净支|花费) (\d+)", fields[1])
                if amount:
                    charges[categories[label]] += int(amount[1])
            if label in ("刷新", "刷新结果"):
                totals["refresh"] += 1
            if label in ("装备", "装备效果") and fields[-1] == "晋升为精锐":
                totals["promote"] += 1
            if fields[:2] in (["装备效果", "装备合并"], ["装备效果", "装备组合"]):
                totals["fusion"] += 1
        # A free copy from an item can complete the same merge as a shop purchase.
        # A direct promotion consumes only one base operator and is excluded here.
        units = {p["uid"]: p["type"] for p in state["pieces"]}
        if previous is None:
            # A new baseline can already contain a late-game roster. Only the
            # explicit purchase/merge labels on this frame establish acquisitions.
            previous_units = units
        operators, items = acquisition_counts(previous_units, units, actions, state, previous, equipment_gifts)
        totals["operators"] += operators
        totals["items"] += items
        merged = sum(triple_on_purchase(t, previous_units, units)
                     for t in set(previous_units.values()))
        marked = any(fields[0] in ("买入干员", "分队效果") and fields[-1].endswith("（三连）")
                     for fields in actions)
        totals["triples"] += max(merged, int(marked))
        previous_units = units
        # A frame can describe a purchase and its side effect using the same balance.
        # Attribute the observed debit once. Keep ambiguous compound debits together.
        if previous is None:
            spending.update(charges)
        elif sum(charges.values()) <= debit:
            spending.update(charges)
            debit -= sum(charges.values())
        if debit:
            category = "分队效果" if all(row[0] == "分队效果" for row in actions) else "其他支出"
            spending[category] += debit
        previous = state
        previous_round = number
    if not saw_state:
        raise ValueError("这份记录缺少可统计的本机运营数据。")
    return totals, spending


PAPER, INK, MUTED, HAIR = "#F4F2E9", "#152F30", "#54696A", "#C4CDC4"
DARK, MINT = "#102C2C", "#7AF2C6"
PALETTE = ["#167760", "#385C73", "#CF824C", "#80769C", "#8D9377", "#686E69"]
FONT_DIR = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"


@lru_cache
def font(size, face):
    if os.environ.get("ARK_REPLAY_ASSETS"):
        system = Path("/system/fonts")
        choices = {"normal": ("NotoSansCJK-Regular.ttc", "NotoSansCJKsc-Regular.otf"),
                   "bold": ("NotoSansCJK-Bold.ttc", "NotoSansCJK-Regular.ttc", "NotoSansCJKsc-Regular.otf"),
                   "number": ("Roboto-Bold.ttf", "Roboto-Regular.ttf", "NotoSansCJK-Regular.ttc")}
        file = next((system / name for name in choices[face] if (system / name).is_file()), None)
        if file is None:
            raise ValueError("设备缺少海报需要的系统字体")
        return ImageFont.truetype(str(file), size)
    filename = {"normal": "msyh.ttc", "bold": "msyhbd.ttc", "number": "bahnschrift.ttf"}[face]
    return ImageFont.truetype(str(FONT_DIR / filename), size)


def draw_map(draw, stage):
    """Isometric deployment-area inset from this stage's actual tile definitions."""
    deploy = stage.get("deployTiles", {}).get("normal", {})
    coords = deploy.get("melee", []) + deploy.get("rangedOnly", [])
    if not coords:
        return
    rows = stage["rows"]
    r0, c0 = map(min, zip(*coords))
    r1, c1 = map(max, zip(*coords))
    cells = []
    for r in range(max(0, r0-1), min(len(rows), r1+2)):
        for c in range(max(0, c0-1), min(len(rows[r]), c1+2)):
            tile = stage["tiles"][rows[r][c]]["tileKey"]
            if tile != "tile_forbidden":
                cells.append((r, c, tile))
    if not cells:
        return
    xs = [c-r for r,c,_ in cells]
    ys = [r+c for r,c,_ in cells]
    scale = min(395/(max(xs)-min(xs)+2), 174/(max(ys)-min(ys)+2)/0.53)
    ox = 804 - (min(xs)+max(xs))*scale/2
    oy = 191 - (min(ys)+max(ys))*scale*.53/2
    colors = {"tile_road": "#44847A", "tile_start": "#E7AA79", "tile_end": MINT,
              "tile_wall": "#749795", "tile_mire": "#30675A", "tile_floor": "#527F77"}
    for r,c,tile in cells:
        x, y = ox+(c-r)*scale, oy+(r+c)*scale*.53
        w, h = scale*.95, scale*.50
        lift = 10 if tile == "tile_wall" else 3
        draw.polygon([(x-w,y),(x,y+h),(x+w,y),(x+w,y+5),(x,y+h+5),(x-w,y+5)], fill="#244A45")
        draw.polygon([(x-w,y-lift),(x,y-h-lift),(x+w,y-lift),(x,y+h-lift)],
                     fill=colors.get(tile, "#375A55"), outline="#193B38", width=2)


def render(game, totals, spending, band, stage, icon, bond_icons, partial=False):
    extras = [("进阶与合成", totals["promote"] + totals["fusion"]),
              ("额外货架领取", totals["claims"]), ("主动刷新", totals["refresh"])]
    extras = [(name, count) for name, count in extras if count]
    rows = sorted(((name, n) for name, n in spending.items() if n), key=lambda kv: -kv[1])
    after_chart = 698 + len(rows)*51
    footer = after_chart + (178 if extras else 32)
    bonds = final_bonds(game)
    bond_groups = []
    for active in (True, False):
        entries = [(name, layers, members) for name, (on, layers, members) in (bonds or {}).items()
                   if bool(on) == active and (on or layers >= 20 or (members and layers))]
        if entries:
            bond_groups.append((active, sorted(entries, key=lambda row: -row[1])))
    bond_height = sum(82 * ((len(entries) + 2) // 3) + 14 for _, entries in bond_groups)
    im = Image.new("RGB", (1080, footer + 112 + (bond_height or 56)), PAPER)
    draw = ImageDraw.Draw(im)

    def text(x,y,value,size,fill=INK,face="normal",anchor="lt"):
        draw.text((x,y), str(value), fill=fill, font=font(size,face), anchor=anchor)

    draw.rectangle((0,0,1080,337), fill=DARK)
    draw.rectangle((55,43,62,66), fill=MINT)
    text(76,42,"卫戍协议   /   观察台",23,"#C7E4D9","bold")
    player_id = game.get("posterPlayerId") or "玩家 ID 未记录"
    text(1024,26 if partial else 41,player_id,24,"#CAE0D6",anchor="rt")
    if partial:
        text(1024,57,"仅统计已录片段",19,"#A6C3B7",anchor="rt")
    draw.line((56,87,1024,87), fill="#325553", width=2)
    draw_map(draw, stage)
    text(50,110,"全局统计",88,"#F2F5EA","bold")
    mode = (game["opening"] or {}).get("mode", "")
    text(57,224,MODE_LABELS.get(mode.encode(), "卫戍模拟"),32,MINT,"bold")
    if icon and icon.is_file():
        with Image.open(icon) as src:
            thumb = src.convert("RGBA").resize((48,48),Image.Resampling.LANCZOS)
            im.paste(thumb, (53,273), thumb)
    squad = "  /  ".join(filter(None, [band.get("name"), band.get("effectName")]))
    text(113 if icon and icon.is_file() else 56,283,squad or "本机运营记录",24,"#DFEAE3")
    if stage:
        text(1024,287,stage["name"].replace("(规程)","")+"  /  部署区",20,"#A6C3B7",anchor="rt")

    for x,(label,value,unit) in zip((56,389,718),[
        ("干员三连",totals["triples"],"次"),
        ("获取干员",totals["operators"],"名"),
        ("获取道具",totals["items"],"件")]):
        text(x,378,label,31,INK,"bold")
        text(x-3,431,value,88,"#13674F" if label=="获取干员" else INK,"number")
        end=draw.textlength(str(value), font=font(88,"number"))
        text(x+end+8,470,unit,25,MUTED)
    for x in (352,681):
        draw.line((x,378,x,516),fill=HAIR,width=2)
    draw.line((56,548,1024,548),fill=INK,width=3)
    text(56,580,"资金去向",38,INK,"bold")
    total = sum(spending.values())
    text(1024,594,f"净支出合计   {total}",26,MUTED,anchor="rt")
    x = 56
    for i,(_,value) in enumerate(rows):
        end = x + 968 * value / total
        draw.rectangle((x,650,max(x,end-3),672),fill=PALETTE[i%len(PALETTE)])
        x=end
    for i,(name,value) in enumerate(rows):
        y=698+i*51
        draw.rectangle((57,y+8,70,y+21),fill=PALETTE[i%len(PALETTE)])
        text(90,y,name,26)
        text(848,y,f"{value/total:.1%}",26,MUTED,"number","rt")
        text(1024,y-1,value,31,INK,"number","rt")
    if extras:
        draw.rectangle((0,after_chart+18,1080,footer), fill="#E1E8DE")
        text(56,after_chart+40,"其他运营成果",26,INK,"bold")
        for i,(label,n) in enumerate(extras):
            x=56+i*330
            text(x,after_chart+106,label,25)
            width=draw.textlength(label,font=font(25,"normal"))
            text(x+width+20,after_chart+95,n,49,"#14664F","number")
    draw.rectangle((0,footer,1080,im.height),fill=DARK)
    text(56,footer+30,"最终盟约",35,"#F2F5EA","bold")
    y = footer + 95
    if not bond_groups:
        text(56,y,"未采集" if bonds is None else "无符合显示条件的盟约",25,"#AEC4BC")
    for active, entries in bond_groups:
        accent = MINT if active else "#C0C8BD"
        text(56,y+9,"已激活" if active else "未激活",23,accent,"bold")
        for i, (name, layers, members) in enumerate(entries):
            x, top = 183 + i % 3 * 280, y + i // 3 * 82
            path = bond_icons.get(name)
            if path and path.is_file():
                with Image.open(path) as src:
                    alpha = src.convert("RGBA").getchannel("A").resize((40,40), Image.Resampling.LANCZOS)
                im.paste(accent, (x,top+6,x+40,top+46), alpha)
            text(x+54,top,name,25,"#EDF3EA","bold")
            text(x+54,top+34,f"{layers} 层 · {members} 人",22,"#B8CCC2")
        y += ((len(entries) + 2) // 3) * 82 + 14
    return im


def stats_poster(archive, game_id):
    segments = archive.segments(game_id)
    if not segments or not segments[-1]["terminal"]:
        raise ValueError("全局统计需要已结算的对局。")
    segment_starts = set()
    game = archive.poster_replay(game_id, segment_starts=segment_starts)
    rounds = [game["frames"][cp["frame"]]["round"] for cp in game["checkpoints"]]
    partial = (len(segments) > 1 or segments[0]["first_round"] != 1 or
               rounds != list(range(1, segments[-1]["last_round"] + 1)))
    claims = sum(shelf_claims(archive.db, part["id"], game["seat"]) for part in segments)
    root=upstream()
    data=upstream(game["version"])/"data"/"versions"/game["version"]
    with use_ruleset(game["version"]):
        totals, spending = summarize(game, gift_catalog(data), segment_starts)
    totals["claims"] = claims
    band_id=next((p["bandId"] for p in game["players"] if p["seat"]==game["seat"]),None)
    band=json.loads((data/"bands.json").read_text("utf8")).get(band_id,{})
    stage=json.loads((data/"stages.json").read_text("utf8")).get(game["stage"],{})
    icon=root/"public"/"assets"/"band"/f"{band_id}.png"
    bond_icons = {row["name"]: root/"public"/"assets"/"bond"/(key+".png")
                  for key, row in json.loads((data/"bonds.json").read_text("utf8")).items()}
    return render(game,totals,spending,band,stage,icon,bond_icons,partial)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=int, help="观察台对局编号")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    archive = Archive(initialize=False)
    with closing(archive.db):
        try:
            poster = stats_poster(archive, args.game)
        except ValueError as exc:
            parser.error(str(exc))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    poster.save(args.output,format="PNG",optimize=True)
    print(args.output.resolve(), poster.size)


if __name__=="__main__":
    main()
