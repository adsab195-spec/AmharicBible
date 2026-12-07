"""Preview / test the Android UI in a desktop browser.

    python3 tools/dev_server.py [port]

Serves app/src/main/assets/web and answers /rpc with the very same Python
dispatcher the Android app uses (android_entry.call).  Works on a COPY of the
databases in a temp folder, so the shipped assets are never modified.
Use the browser's device toolbar (phone size) to see the mobile layout.
"""
import json, os, sys, tempfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "app", "src", "main", "assets")
PY = os.path.join(ROOT, "app", "src", "main", "python")
sys.path.insert(0, PY)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import dbparts  # noqa: E402

DATA = os.environ.get("BIBLE_DEV_DATA") or tempfile.mkdtemp(prefix="bible_dev_")
live = os.path.join(DATA, "AmharicBibleApp")
os.makedirs(live, exist_ok=True)
for name in ("bible.db", "dictionary.db"):
    dst = os.path.join(live, name)
    if not os.path.exists(dst):
        dbparts.unpack(name, live)
os.environ["XDG_DATA_HOME"] = DATA

import android_entry  # noqa: E402
android_entry.start(DATA)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=os.path.join(ASSETS, "web"), **kw)

    def do_POST(self):
        if self.path != "/rpc":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        out = android_entry.call(body.get("method", ""), json.dumps(body.get("args", []))).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print("http://127.0.0.1:%d/index.html   (data: %s)" % (port, DATA))
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
