"""Build the portable source distribution from an explicit runtime allowlist."""
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_updates import ASSET, VERSION
from tools.prepare_artwork import assets
from rulesets import PACKAGES

MODULES = ("app_updates", "battle", "battle_review", "boss_poster", "live_capture", "match_archive",
           "observer_service", "operation_replay", "packet_monitor", "protocol", "replay_art", "route_poster",
           "rulesets", "stats_poster")
FILES = ("release.properties", "LICENSE", "README.md", "observer/index.html", "observer/observer.js",
         "observer/observer.css", "replay/index.html", "replay/replay.css", "replay/viewer.js",
         "replay/example.json", "replay/extra-skills.json")


def build(output):
    output.parent.mkdir(exist_ok=True, parents=True)
    with ZipFile(output, "w", ZIP_DEFLATED) as bundle:
        bundle.write(ROOT / "tools/launch.pyw", "launch.pyw")
        bundle.writestr("Start.cmd", '@echo off\r\nstart "" pyw -3 "%~dp0launch.pyw"\r\n')
        bundle.writestr("current.txt", VERSION+"\n")
        bundle.write(ROOT / "LICENSE", "LICENSE")
        bundle.write(ROOT / "README.md", "README.md")
        paths = [ROOT / f for f in FILES] + [ROOT / (m+".py") for m in MODULES]
        paths += [ROOT / (p+"-ids.zh-CN.json") for p in PACKAGES.values()]
        paths.append(ROOT / "act3autochess-V3_1-rules.json")
        paths += [path for path, _ in assets() if path.is_file()]
        for path in paths:
            bundle.write(path, f"versions/{VERSION}/"+path.relative_to(ROOT).as_posix())
    return output


if __name__ == "__main__":
    print(build(ROOT / "dist" / ASSET))
