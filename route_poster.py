"""Render the local player's round-by-round operating route from an archived match."""
import argparse
from contextlib import closing
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from match_archive import Archive, MODE_LABELS
from operation_replay import upstream
from rulesets import display_art, rules, use_ruleset
from stats_poster import DARK, HAIR, INK, MINT, MUTED, PAPER, font


PRE_COLOR, POST_COLOR = "#A2BEB0", "#176C56"
MIN_BOND_LAYERS = 10
MAX_BOND_ROWS = 9


def stacked_bonds(rounds):
    final = rounds[-1]["post"]
    qualified = (name for name, layers in final.items() if layers >= MIN_BOND_LAYERS)
    return sorted(qualified, key=lambda name: (-final[name], name))[:MAX_BOND_ROWS]


def checkpoints(game):
    reports = {}
    operations = {}
    for frame in game["frames"]:
        number = frame["round"]
        if frame.get("report"):
            players = frame["report"]["players"]
            reports[number] = players.get(game["seat"], players.get(str(game["seat"]), {}))
        operations.setdefault(number, []).extend(frame["actions"])
    result = []
    for cp in game["checkpoints"]:
        frame = game["frames"][cp["frame"]]
        number, state = frame["round"], frame["state"] or {}
        report = reports.get(number, {})
        pre = state.get("bonds") or {}
        post = {}
        if report.get("postBonds") is not None:
            post = {name: values[1] for name, values in report["postBonds"].items()}
        elif report.get("hasPreBonds") and report.get("hasPostBonds"):
            post = {name: values[1] for name, values in pre.items()}
            post.update({change["name"]: change["after"] for change in report.get("bondChanges", [])})
        pieces = [p for p in state.get("pieces", []) if str(p["type"]) in rules().operators and
                  p.get("pos") and 2 <= p["pos"][0] <= 5 and 2 <= p["pos"][1] <= 10]
        result.append(dict(number=number, level=state.get("level"), pieces=pieces, pre=pre,
                           post=post, actions=operations[number], known=bool(state)))
    return result


def draw_board(image, x, y, row, stage, player, assets, version):
    draw = ImageDraw.Draw(image)
    step = 47
    tiles = stage.get("deployTiles", {}).get("normal", {})
    buildable = {tuple(pos) for pos in tiles.get("melee", []) + tiles.get("rangedOnly", [])}
    draw.rounded_rectangle((x,y,x+step*9+20,y+step*4+20), radius=9, fill="#183334")
    for r in range(4):
        for c in range(9):
            xx, yy = x+10+c*step, y+10+r*step
            color = "#46645D" if (r+9,c+2) in buildable else "#274441"
            draw.rectangle((xx,yy,xx+step-3,yy+step-3), fill=color)
    for piece in row["pieces"]:
        r,c = piece["pos"][:2]
        xx, yy = x+10+(c-2)*step, y+10+(r-2)*step
        record = rules().operators[str(piece["type"])]
        base = record["chessId"][:-1]+"a" if record["isGolden"] else record["chessId"]
        pick = (player.get("extraLineup") or {}).get(base) or (player.get("operatorLoadouts") or {}).get(base) or {}
        portrait = display_art(version, assets, f"char/avatar/{pick.get('charId') or record.get('charId')}.png")
        if portrait.is_file():
            with Image.open(portrait) as src:
                thumb = ImageOps.fit(src.convert("RGBA"), (step-2,step-2), method=Image.Resampling.LANCZOS)
                image.paste(thumb, (xx,yy), thumb)
        else:
            name = pick.get("name") or record["name"] or "?"
            draw.text((xx+2,yy+5), name[:2], font=font(19,"bold"), fill="white")
        if record["isGolden"]:
            draw.rectangle((xx,yy+step-6,xx+step-3,yy+step-3), fill="#F5BF69")


def board_highlights(rounds):
    final = rounds[-1]
    highest = max(final["post"].values(), default=0)
    leaders = sorted(name for name, value in final["post"].items() if value == highest and value > 0)
    first = None
    first_note = "未采集到末战盟约层数" if not final["post"] else "末战没有叠层盟约"
    if leaders:
        first_note = f"{leaders[0]} · 末战 {highest} 层，未记录到战前激活"
        for row in rounds:
            active = next((name for name in leaders if row["pre"].get(name, (False,))[0]), None)
            if active:
                first = row
                first_note = f"{active} · 末战 {highest} 层"
                break

    best = None
    best_total = -1
    for row in rounds:
        if not row["pre"] or row["pre"].keys() != row["post"].keys():
            continue
        total = sum(max(0, value - row["pre"][name][1]) for name, value in row["post"].items())
        if total > best_total:
            best, best_total = row, total
    peak_note = f"全部盟约合计 +{best_total} 层" if best else "缺少可比对的战前、战后盟约快照"
    return [("最高层盟约首次激活", first, first_note),
            ("单场作战叠层最多", best, peak_note),
            ("末战阵容", final, "")]


def render_route(game):
    with use_ruleset(game["version"]):
        return _render_route(game)


def _render_route(game):
    rounds = checkpoints(game)
    if not rounds:
        raise ValueError("没有战前检查点")
    root = upstream()
    data = upstream(game["version"])/"data"/"versions"/game["version"]
    stage = json.loads((data/"stages.json").read_text("utf8")).get(game["stage"], {})
    player = next(p for p in game["players"] if p["seat"] == game["seat"])
    band = json.loads((data/"bands.json").read_text("utf8")).get(player["bandId"], {})
    final = rounds[-1]
    names = stacked_bonds(rounds)
    milestones = board_highlights(rounds)
    lane_top, lane_height = (446 if names else 354), 78
    bottom = lane_top + max(1, len(names)) * lane_height
    image = Image.new("RGB", (1080, bottom + 392 + 238*len(milestones)), PAPER)
    d = ImageDraw.Draw(image)

    def text(x,y,value,size,color=INK,face="normal",anchor="lt"):
        d.text((x,y),str(value),font=font(size,face),fill=color,anchor=anchor)

    d.rectangle((0,0,1080,245), fill=DARK)
    d.rectangle((54,42,61,66), fill=MINT)
    text(76,40,"卫戍协议   /   观察台",24,"#C7E4D9","bold")
    text(1024,40,game.get("posterPlayerId") or "玩家 ID 未记录",24,"#C7E4D9",anchor="rt")
    text(50,91,"全局运营路线",74,"#F2F5EA","bold")
    mode = (game.get("opening") or {}).get("mode","").encode()
    subtitle = "　/　".join(filter(None,[MODE_LABELS.get(mode),band.get("effectName")]))
    text(56,190,subtitle,29,MINT)
    icon = root/"public"/"assets"/"band"/f"{player['bandId']}.png"
    if icon.is_file():
        with Image.open(icon) as src:
            thumb = src.convert("RGBA").resize((128,128),Image.Resampling.LANCZOS)
            image.paste(thumb,(877,89),thumb)

    text(55,286,"盟约成长",43,INK,"bold")
    start, end = rounds[0]["number"], final["number"]
    left, right = 206, 885
    def x_at(number):
        return round(left+(right-left)*(number-start)/max(1,end-start))
    if names:
        text(1024,303,f"末战 ≥ {MIN_BOND_LAYERS} 层  ·  {len(names)} 项",26,MUTED,anchor="rt")
        d.rectangle((56,355,73,374),fill=PRE_COLOR)
        text(84,352,"战前",25,MUTED)
        d.rectangle((161,355,178,374),fill=POST_COLOR)
        text(190,352,"战后",25,MUTED)
        text(1024,352,"各行独立缩放 · 数字标出变化后的战后层数",24,MUTED,anchor="rt")
        text(56,408,"盟约",24,MUTED)
        text(1024,408,"末战层数",24,MUTED,anchor="rt")
        for row in rounds:
            text(x_at(row["number"]),407,row["number"],26,MUTED,"number","mt")
    for i,name in enumerate(names):
        y=lane_top+i*lane_height
        baseline=y+lane_height-10
        if i%2==0:
            d.rectangle((42,y,1038,y+lane_height-1),fill="#E8ECE2")
        text(56,y+lane_height/2,name,29,INK,"bold","lm")
        text(1024,y+lane_height/2,final["post"].get(name,"—"),37,POST_COLOR,"number","rm")
        peak=max(max(row["post"].get(name,0),row["pre"].get(name,(False,0,0))[1]) for row in rounds)
        previous=None
        for row in rounds:
            x=x_at(row["number"])
            before=row["pre"].get(name)
            post=row["post"].get(name)
            for offset,value,color in ((-14,before[1] if before else None,PRE_COLOR),(2,post,POST_COLOR)):
                if value is not None:
                    height=max(2,round(32*value/peak)) if value else 0
                    d.rectangle((x+offset,baseline-height,x+offset+11,baseline),fill=color)
            if post is None or (post!=previous and (post or previous is not None)):
                text(x,y+5,post if post is not None else "—",24,MUTED if post is None else INK,"number","mt")
            previous=post
    if not names:
        d.rectangle((42,lane_top,1038,bottom-1),fill="#E8ECE2")
        message = f"本局没有盟约在末战达到 {MIN_BOND_LAYERS} 层" if final["post"] else "未采集到末战盟约层数"
        text(540,lane_top+lane_height/2,message,29,MUTED,anchor="mm")
    for row in rounds:
        x=x_at(row["number"])
        d.line((x,bottom+2,x,bottom+9),fill=MUTED,width=2)
        text(x,bottom+16,row["number"],25,MUTED,"number","mt")
    text(56,bottom+16,"回合",22,MUTED)
    text(56,bottom+75,"本数",25,MUTED)
    step=(right-left)/max(1,end-start)
    for i,row in enumerate(rounds):
        if i and row["level"]==rounds[i-1]["level"]:
            continue
        j=i+1
        while j<len(rounds) and rounds[j]["level"]==row["level"]:
            j+=1
        x1=x_at(row["number"])-min(24,step/2)
        x2=x_at(rounds[j-1]["number"])+min(24,step/2)
        d.rounded_rectangle((x1,bottom+65,x2-2,bottom+111),radius=4,fill="#D8E5DB")
        text((x1+x2)/2,bottom+89,row["level"] or "?",28,INK,"number","mm")
    refreshes = [sum(action.split()[0] in ("刷新", "刷新结果") for action in row["actions"])
                 for row in rounds]
    most = max(refreshes)
    text(56,bottom+149,"刷新",25,MUTED)
    for row,count in zip(rounds,refreshes):
        x=x_at(row["number"])
        height=round(49*count/max(1,most))
        d.rectangle((x-12,bottom+178-height,x+12,bottom+178),fill="#136F59" if count==most else "#83A99D")
    text(1024,bottom+148,f"峰值 {most} 次",24,MUTED,anchor="rt")

    d.line((56,bottom+213,1024,bottom+213),fill=INK,width=3)
    text(55,bottom+246,"阵容转折",43,INK,"bold")
    text(1024,bottom+264,"战前部署   /   金边为精锐",24,MUTED,anchor="rt")
    for index,(heading,row,note) in enumerate(milestones):
        y=bottom+332+238*index
        if index<len(milestones)-1:
            d.line((56,y+222,1024,y+222),fill=HAIR,width=1)
        if row is None:
            text(56,y+58,heading,36,INK,"bold")
            text(56,y+126,note,27,MUTED)
            continue
        number = row["number"]
        if row["known"]:
            draw_board(image,56,y,row,stage,player,root/"public"/"assets",game["version"])
        else:
            text(56,y+88,"未记录本机阵容",27,MUTED)
        x=538
        top = y + (39 if note else 63)
        text(x,top,f"第 {number} 回合   ·   {row['level'] or '?'} 本",26,"#18715D","bold")
        text(x,top+45,heading,36,INK,"bold")
        if note:
            text(x,top+97,note,28,INK)
    return image


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game",type=int)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    archive=Archive(initialize=False)
    with closing(archive.db):
        game=archive.poster_replay(args.game)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    render_route(game).save(args.output,format="PNG",optimize=True)
