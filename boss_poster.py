"""Render an archived match's boss damage reports for sharing."""
import argparse
from contextlib import closing
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from battle_review import DAMAGE_NOTICES, OTHER_DAMAGE
from match_archive import Archive, MODE_LABELS
from operation_replay import upstream
from rulesets import display_art, rules, use_ruleset
from stats_poster import DARK, HAIR, INK, MINT, MUTED, PAPER, font


def render_boss(game):
    with use_ruleset(game["version"]):
        return _render_boss(game)


def _render_boss(game):
    fights = []
    for frame in game["frames"]:
        report = frame.get("report") or {}
        if not report.get("boss"):
            continue
        review = report.get("bossReview") or {}
        damage = review.get("localDamage") or {}
        ranks = damage.get("ranking", []) if damage.get("seat") == game["seat"] else []
        notices = [n for n in review.get("notices", []) if n["text"] in DAMAGE_NOTICES.values()]
        fights.append((frame["round"], ranks, notices))
    if not any(ranks or notices for _, ranks, notices in fights):
        raise ValueError("这场对局没有录到领袖战伤害明细或伤害播报。")

    root = upstream()
    assets = root / "public" / "assets"
    config = json.loads((upstream(game["version"]) / "data" / "versions" / game["version"] / "bosses.json").read_text("utf8"))
    opening = game.get("opening") or {}
    mode = opening.get("mode", "")
    bosses = {}
    for key in opening.get("bosses", []):
        boss = config.get(key, {})
        number = boss.get("templates", {}).get(mode, {}).get("round")
        if number:
            bosses[number] = boss
    portraits = {op["name"]: op["charId"] for op in rules().operators.values() if op.get("charId")}
    player = next((p for p in game["players"] if p["seat"] == game["seat"]), {})
    for pick in (player.get("extraLineup") or {}).values():
        portraits[pick["name"]] = pick["charId"]

    # Real modes have one or two bosses. Pair reports so longer recordings still fit.
    pairs = [fights[i:i+2] for i in range(0, len(fights), 2)]
    def block_height(pair):
        return 312 + 79 * max(1, *(len(r) for _, r, _ in pair)) + 43 * max(1, *(len(n) for _, _, n in pair))

    image = Image.new("RGB", (1080, 272 + sum(map(block_height, pairs))), PAPER)
    draw = ImageDraw.Draw(image)
    def text(x, y, value, size, color=INK, face="normal", anchor="lt"):
        draw.text((x, y), str(value), font=font(size, face), fill=color, anchor=anchor)

    def icon(path, x, y, side, bg):
        draw.rectangle((x,y,x+side-1,y+side-1), fill=bg)
        if path and path.is_file():
            with Image.open(path) as src:
                thumb = ImageOps.fit(src.convert("RGBA"), (side, side), method=Image.Resampling.LANCZOS)
                image.paste(thumb, (x, y), thumb)
        else:
            text(x+side/2, y+side/2, "·", 32, PAPER, "bold", "mm")

    draw.rectangle((0,0,1080,239), fill=DARK)
    draw.rectangle((54,42,61,64), fill=MINT)
    text(76,41,"卫戍协议   /   观察台",23,"#C7E4D9","bold")
    text(1026,41,game.get("posterPlayerId") or "玩家 ID 未记录",24,"#CAE0D6",anchor="rt")
    draw.line((54,85,1026,85), fill="#395952", width=2)
    text(50,108,"领袖战输出详报",70,PAPER,"bold")
    text(56,197,MODE_LABELS.get(mode.encode(), "卫戍模拟"),24,MINT,"bold")
    text(1026,199,"本机伤害明细",23,"#BBD4C9",anchor="rt")

    top = 266
    for pair in pairs:
        column_width = 471 if len(pair) == 2 else 972
        notice_top = top + 178 + 79 * max(1, *(len(r) for _, r, _ in pair))
        for i, (number, ranking, notices) in enumerate(pair):
            x = 54 + 501*i
            end = x + column_width
            color, pale = (("#176B56","#DDE9DF") if i == 0 else ("#935129","#F1E3D2"))
            total = sum(value for _, value in ranking)
            boss = bosses.get(number, {})
            draw.rectangle((x,top,end,top+121), fill=pale)
            draw.rectangle((x,top,x+5,top+121), fill=color)
            text(x+18,top+15,f"第 {number} 回合",20,color,"bold")
            text(x+18,top+46,boss.get("name","领袖战"),30,INK,"bold")
            text(x+19,top+90,"本机合计   " + (f"{total:,}" if ranking else "未采集"),21,INK)
            if boss.get("enemyKey"):
                icon(assets/"enemy"/"icon"/(boss["enemyKey"]+".png"), end-109,top+13,96,DARK)
            text(x,top+143,"伤害来源",21,MUTED,"bold")
            text(end,top+143,"伤害量  /  本机占比",20,MUTED,anchor="rt")
            if not ranking:
                text(x,top+195,"本回合未采集到本机伤害明细",22,MUTED)
            for j,(name, value) in enumerate(ranking):
                y = top + 178 + 79*j
                text(x,y+17,f"{j+1:02}",17,MUTED,"number")
                base = name.removesuffix("（精锐）")
                portrait = portraits.get(base)
                icon(display_art(game["version"], assets, f"char/avatar/{portrait}.png") if portrait else None,
                     x+31,y+2,53, "#586665" if name==OTHER_DAMAGE else "#35494A")
                if name != base:
                    draw.rectangle((x+31,y+52,x+83,y+55), fill="#DCAD57")
                share = value/total if total else 0
                text(x+95,y+1,base,23,INK,"bold")
                text(end,y+1,f"{value:,}",25,INK,"number","rt")
                bar_x, bar_end = x+96,end-82
                draw.rectangle((bar_x,y+39,bar_end,y+45), fill=HAIR)
                if value:
                    draw.rectangle((bar_x,y+39,bar_x+max(1,round((bar_end-bar_x)*share)),y+45), fill=color)
                text(end,y+32,f"{share:.1%}",20,color,"number","rt")
            draw.line((x,notice_top,end,notice_top), fill=color,width=3)
            text(x,notice_top+21,"伤害播报",25,INK,"bold")
            text(end,notice_top+26,"开局后",19,MUTED,anchor="rt")
            for j,n in enumerate(notices):
                y = notice_top + 69 + j*43
                seat = n["seat"]
                label = "本人" if seat == game["seat"] else f"{seat}号位"
                text(x,y,label,20,color,"bold")
                text(x+77,y,n["text"],20,INK)
                text(end,y,n["time"].removeprefix("+"),20,MUTED,"number","rt")
            if not notices:
                text(x,notice_top+69,"未记录到伤害播报",21,MUTED)
        top += block_height(pair)
    return image


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("game", type=int)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    archive = Archive(initialize=False)
    with closing(archive.db):
        poster = render_boss(archive.poster_replay(args.game))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    poster.save(args.output)
