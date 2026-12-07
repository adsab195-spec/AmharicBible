"""Pack / unpack the databases that ship inside the APK.

GitHub refuses files over 100 MB and bible.db is ~125 MB, so the app ships it as gzip parts
(data/bible.db.1.gz, .2.gz ...). Gzip members simply concatenate, which is how the app (and tests) rebuild it.

    python3 tools/dbparts.py pack   path/to/bible.db        # writes app/src/main/assets/data/bible.db.N.gz
    python3 tools/dbparts.py pack   path/to/dictionary.db
    python3 tools/dbparts.py unpack bible.db  /some/dir     # rebuilds /some/dir/bible.db
"""
import glob
import gzip
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "app", "src", "main", "assets", "data")
PART = 32 * 1024 * 1024   # raw bytes per part -> each .gz is ~12 MB


def pack(src):
    name = os.path.basename(src)
    for old in glob.glob(os.path.join(DATA, name + ".*.gz")):
        os.remove(old)
    n = 0
    with open(src, "rb") as f:
        while True:
            chunk = f.read(PART)
            if not chunk:
                break
            n += 1
            with gzip.open(os.path.join(DATA, "%s.%d.gz" % (name, n)), "wb", compresslevel=9) as g:
                g.write(chunk)
    print("%s -> %d part(s) in %s" % (name, n, DATA))


def unpack(name, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, name)
    i = 1
    with open(dest, "wb") as out:
        while True:
            p = os.path.join(DATA, "%s.%d.gz" % (name, i))
            if not os.path.exists(p):
                break
            with gzip.open(p, "rb") as g:
                shutil.copyfileobj(g, out)
            i += 1
    if i == 1:
        raise FileNotFoundError("no parts for " + name)
    return dest


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "pack":
        pack(sys.argv[2])
    elif len(sys.argv) >= 4 and sys.argv[1] == "unpack":
        print(unpack(sys.argv[2], sys.argv[3]))
    else:
        print(__doc__)
