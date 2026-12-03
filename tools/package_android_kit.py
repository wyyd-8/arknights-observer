"""Package the signed observer and the verified upstream PCAPdroid APK for first installs."""
import argparse
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
PCAP_APK = "PCAPdroid_v2.0.5.apk"
PCAP_SHA256 = "3568ed4b172269e23f0e22930ef49f15bb98816c1411cceddfae5765a1b383b7"


def build(pcap):
    with pcap.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != PCAP_SHA256:
            raise ValueError(f"{PCAP_APK} 与官方发行件的 SHA-256 不符")
    apk = ROOT / "android/build/ark-observer-android.apk"
    output = ROOT / "dist/ark-observer-android-kit.zip"
    output.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        with ZipFile(staging, "w") as bundle:
            bundle.write(apk, apk.name)
            bundle.write(pcap, PCAP_APK)
            bundle.write(ROOT / "android/安装说明.txt", "安装说明.txt")
            bundle.write(ROOT / "LICENSE", "COPYING.txt")
        staging.replace(output)
    finally:
        staging.unlink(missing_ok=True)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcapdroid_apk", type=Path)
    print(build(parser.parse_args().pcapdroid_apk))
