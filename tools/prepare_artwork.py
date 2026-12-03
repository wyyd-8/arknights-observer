"""Rebuild optional replay thumbnails and supplemental season art from a pinned source."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import sys
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rulesets import LEGACY_RULESET_VERSION, load_rules

SOURCE = "https://raw.githubusercontent.com/yuanyan3060/ArknightsGameResource/74bff017962d60be0f711dae8bd97b2e14fbd807/"


def assets():
    for char in sorted(load_rules(LEGACY_RULESET_VERSION).data["extraOperatorNames"]):
        yield ROOT / "replay/extra-avatars" / (char+".webp"), "avatar/"+char+".png"
    art = ROOT / "replay/act3autochess-v3_1_1/art"
    for char, skill_count in (("char_4078_bdhkgt", 2), ("char_4152_morphs", 3), ("char_4169_caledo", 2)):
        for folder, suffixes in (("avatar", ("", "_2")), ("portrait", ("_1", "_2"))):
            for suffix in suffixes:
                relative = f"{folder}/{char}{suffix}.png"
                yield art / "char" / relative, relative
        for slot in range(1, skill_count+1):
            name = f"skchr_{char.split('_')[-1]}_{slot}.png"
            yield art / "skill" / name, "skill/skill_icon_"+name
    for enemy in ("enemy_1111_ucommd_2", "enemy_1401_pogpro_2"):
        yield art / "enemy/icon" / (enemy+".png"), "enemy/"+enemy+".png"


def prepare(asset):
    from PIL import Image
    target, remote = asset
    if target.is_file():
        return
    with urlopen(SOURCE+remote, timeout=30) as response:
        raw = response.read()
    with Image.open(BytesIO(raw)) as image:
        image.load()
        if target.suffix == ".webp":
            image.thumbnail((96, 96), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.save(output, "WEBP", quality=85)
            raw = output.getvalue()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_bytes(raw)
    temp.replace(target)


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(prepare, assets()))
