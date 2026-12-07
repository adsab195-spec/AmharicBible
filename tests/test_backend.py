"""Backend smoke tests: the same Python dispatcher the Android app uses, run against the real databases.

    python3 -m unittest discover -s tests -v

Works on a temporary COPY of the databases; nothing in app/src/main/assets is modified.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "src", "main", "python"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import dbparts  # noqa: E402

DATA = tempfile.mkdtemp(prefix="bible_test_")
os.makedirs(os.path.join(DATA, "AmharicBibleApp"))
for name in ("bible.db", "dictionary.db"):
    dbparts.unpack(name, os.path.join(DATA, "AmharicBibleApp"))
os.environ["XDG_DATA_HOME"] = DATA

import android_entry  # noqa: E402


def call(method, *args):
    return json.loads(android_entry.call(method, json.dumps(list(args))))


class BackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        android_entry.start(DATA)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(DATA, ignore_errors=True)

    def ok(self, method, *args):
        r = call(method, *args)
        self.assertTrue(r["ok"], r)
        return r["value"]

    def test_six_translations_installed(self):
        codes = {t["code"] for t in self.ok("get_translations")}
        self.assertEqual(codes, {"amh", "amh-nast", "engwebu", "eng-kjv2006", "grc-lxx", "grc-sblgnt"})

    def test_navigation_and_chapter(self):
        nav = self.ok("get_nav")
        self.assertEqual(len(nav["OT"]) + len(nav["NT"]), 66)
        ch = self.ok("get_chapter", 43, 3)
        self.assertEqual(ch["chapter_count"], 21)
        self.assertTrue(any(v["verse"] == 16 for v in ch["verses"]))

    def test_reference_and_search(self):
        ref = self.ok("resolve_reference", "ዮሐ 3:16")
        self.assertEqual((ref["book_id"], ref["chapter"], ref["verse"]), (43, 3, 16))
        self.assertTrue(len(self.ok("search", "ፍቅር")) > 0)

    def test_word_study(self):
        self.assertTrue(self.ok("word_to_strong", 43, 3, 16, "ወደደ")["ok"])
        self.assertTrue(self.ok("greek_concordance", "G26", "strong")["ok"])
        self.assertIn("entries", self.ok("dictionary_search", "Abraham"))

    def test_bookmarks_notes_highlights_roundtrip(self):
        self.ok("add_bookmark", 43, 3, 16)
        self.assertTrue(any(b["verse"] == 16 for b in self.ok("list_bookmarks")))
        self.ok("save_note", 43, 3, 16, "hello")
        self.assertEqual(self.ok("get_notes_for_chapter", 43, 3)["16"]["content"], "hello")
        self.ok("set_highlight", 43, 3, 16, "yellow")
        backup = self.ok("backup_json")
        self.ok("remove_bookmark", 43, 3, 16)
        restored = self.ok("restore_json", backup)
        self.assertTrue(restored["ok"])
        self.assertTrue(any(b["verse"] == 16 for b in self.ok("list_bookmarks")))

    def test_reminder_settings(self):
        self.ok("save_reminder_settings", True, "06:45")
        self.assertEqual(self.ok("reminder_state"), {"enabled": True, "time": "06:45"})
        self.ok("save_reminder_settings", False, "not-a-time")
        self.assertEqual(self.ok("reminder_state"), {"enabled": False, "time": "08:00"})
        self.assertIn("message", self.ok("reminder_content"))

    def test_unknown_method_is_rejected(self):
        self.assertFalse(call("os_system", "ls")["ok"])
        self.assertFalse(call("__init__")["ok"])


if __name__ == "__main__":
    unittest.main()
