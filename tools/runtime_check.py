"""Probe the interpreter and binary modules used by capture, storage and posters."""
import base64
import ctypes
import hashlib
from pathlib import Path
import sqlite3
import ssl
import sys

from PIL import Image, ImageDraw, ImageFont, ImageOps, features

if not (sys.version_info >= (3, 11) and ctypes.sizeof(ctypes.c_void_p) == 8
        and Path(sys.executable).with_name("pythonw.exe").is_file()
        and hasattr(Image, "Resampling") and hasattr(hashlib, "file_digest")
        and all(features.check(name) for name in ("webp", "freetype2", "zlib"))):
    sys.exit(1)
print(base64.b64encode(sys.executable.encode("utf-8")).decode("ascii"))
