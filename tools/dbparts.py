"""Pack / unpack the databases that ship inside the APK (xz, one file each, ~75% smaller than raw).

    python3 tools/dbparts.py pack   path/to/bible.db        # writes app/src/main/assets/data/bible.db.xz
    python3 tools/dbparts.py unpack bible.db  /some/dir     # rebuilds /some/dir/bible.db
"""
import lzma
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "app", "src", "main", "assets", "data")


def pack(src):
    name = os.path.basename(src)
    dst = os.path.join(DATA, name + ".xz")
    with open(src, "rb") as f, lzma.open(dst, "wb", preset=9 | lzma.PRESET_EXTREME) as g:
        shutil.copyfileobj(f, g)
    print("%s -> %s" % (name, dst))


def unpack(name, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, name)
    src = os.path.join(DATA, name + ".xz")
    if not os.path.exists(src):
        raise FileNotFoundError("missing " + src)
    with lzma.open(src, "rb") as g, open(dest, "wb") as out:
        shutil.copyfileobj(g, out)
    return dest


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "pack":
        pack(sys.argv[2])
    elif len(sys.argv) >= 4 and sys.argv[1] == "unpack":
        print(unpack(sys.argv[2], sys.argv[3]))
    else:
        print(__doc__)
