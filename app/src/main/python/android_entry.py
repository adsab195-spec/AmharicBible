"""
android_entry.py
----------------
Android replacement for the desktop main.py.  The Kotlin side (PyBridge.kt)
starts Chaquopy, calls ``start(data_dir)`` once, then forwards every call the
web page makes through ``call(method, args_json)``.

The desktop ``Api`` class in main.py is reproduced here with the same method
names and return shapes, so web/js/app.js runs unchanged.  The only methods
that differ are the ones that needed a native desktop window (file dialogs,
Windows toasts, Task Scheduler): those are completed on the Kotlin side and
only their pure-data halves live here.
"""
import json
import os
import re
import sys
import traceback

APP_VERSION = "1.2"
APP_DEVELOPER = "Abenezer Wondimu, ADS"

_api = None


def _prepare_environment(data_dir):
    """Point bible_data at the app's private storage and skip the desktop-only
    'refresh built-in content from the bundled template' step (the database
    shipped in the APK *is* the live database, copied once by Kotlin)."""
    os.environ["XDG_DATA_HOME"] = data_dir
    os.environ.setdefault("HOME", data_dir)
    import bible_data

    live = os.path.join(data_dir, "AmharicBibleApp", "bible.db")
    bible_data.BUNDLED_DB_PATH = os.path.join(data_dir, "no-template", "bible.db")  # never exists
    bible_data.MIGRATE_FROM = os.path.join(data_dir, "no-template", "migrate_from.db")
    return live


class AndroidApi:
    """Same public surface as main.Api, minus the desktop-window bits."""

    def __init__(self, data_dir):
        _prepare_environment(data_dir)
        from bible_data import BibleData
        from dictionary_lookup import Dictionary
        from word_aligner import WordAligner

        self.data_dir = data_dir
        self.db = BibleData()
        self.dictionary = Dictionary(os.path.join(data_dir, "AmharicBibleApp", "dictionary.db"))
        self.aligner = WordAligner(self.db._con, self.dictionary)

    # ------------------------------------------------------------ translations
    def get_translations(self):
        return self.db.get_translations()

    def set_translation(self, code):
        return self.db.set_translation(code)

    def delete_translation(self, code):
        self.aligner.clear()
        return self.db.delete_translation(code)

    def import_usfm_zip(self, path=None, name=None, language=None):
        """Path is always supplied: Kotlin shows the system file picker first
        and copies the chosen file into the app cache."""
        if not path:
            return {"ok": False, "error": "no_path", "detail": "No file was chosen."}
        self.aligner.clear()
        try:
            return self.db.import_translation(path, name, language)
        finally:
            # the cached copy of the picked file is no longer needed
            try:
                if os.path.dirname(path).endswith("imports"):
                    os.remove(path)
            except OSError:
                pass

    # ------------------------------------------------------------ navigation
    def get_nav(self):
        return self.db.get_nav()

    def get_chapter(self, book_id, chapter):
        return self.db.get_chapter(int(book_id), int(chapter))

    def search(self, query, scope="current", testament="ALL", mode="phrase"):
        return self.db.search(query, scope=scope, testament=testament, mode=mode)

    def get_chapter_parallel(self, book_id, chapter, code):
        return self.db.get_chapter_parallel(int(book_id), int(chapter), code)

    # ------------------------------------------------------------ greek study
    def get_greek_chapter(self, book_id, chapter):
        return self.db.get_greek_chapter(int(book_id), int(chapter))

    def greek_concordance(self, term, kind="strong", preferred=None):
        return self.db.greek_concordance(term, kind=kind, preferred=preferred)

    def translation_concordance(self, term, kind, code):
        term = (term or "").strip()
        if re.match(r"^[Hh]\d{1,5}$", term):
            keys = self.dictionary.hebrew_verse_keys(term)
            res = self.db.verses_for_keys(code, keys)
            if res.get("ok"):
                for h in res["hits"]:
                    h["word"] = ""
                res.update({"term": term.upper(), "kind": "strong"})
            return res
        return self.db.translation_concordance(term, kind, code)

    def hebrew_concordance(self, term):
        res = self.dictionary.hebrew_concordance(term)
        names = {}
        for b in sorted({h["book_id"] for h in res["hits"]}):
            r = self.db._con.execute(
                "SELECT bn.name, bn.short_name FROM book_names bn "
                "JOIN translations t ON t.id = bn.translation_id "
                "WHERE bn.book_id=? ORDER BY (t.code='amh-nast') DESC, t.id LIMIT 1",
                (b,)).fetchone()
            names[b] = (r[0], r[1]) if r else ("", "")
        for h in res["hits"]:
            h["book_name"], h["short_name"] = names.get(h["book_id"], ("", ""))
        return res

    # ------------------------------------------------------ bible dictionary
    def dictionary_for_verse(self, book_id, chapter, verse, word=None, strong=None):
        row = self.db._con.execute(
            "SELECT v.text FROM verses v JOIN translations t ON t.id=v.translation_id "
            "WHERE t.code='eng-kjv2006' AND v.book_id=? AND v.chapter=? AND v.verse<=? "
            "AND COALESCE(v.verse_end, v.verse)>=?",
            (int(book_id), int(chapter), int(verse), int(verse))).fetchone()
        return self.dictionary.for_verse(int(book_id), int(chapter), int(verse),
                                         word=word, strong=strong,
                                         verse_text=row[0] if row else "")

    def word_to_strong(self, book_id, chapter, verse, word, code=None):
        try:
            if not code:
                row = self.db._con.execute(
                    "SELECT t.code FROM translations t WHERE t.code IN "
                    "(SELECT value FROM settings WHERE key='translation') LIMIT 1").fetchone()
                code = row[0] if row else "amh-nast"
            return self.aligner.match(int(book_id), int(chapter), int(verse), word, code)
        except Exception as exc:  # never break the popup on a lookup failure
            return {"ok": False, "error": str(exc)}

    def strongs_entry(self, num):
        return self.dictionary.strongs(num)

    def dictionary_search(self, query):
        return self.dictionary.search(query)

    def word_concordance(self, word, code):
        return self.db.word_concordance(word, code)

    def resolve_reference(self, text):
        return self.db.resolve_reference(text)

    def verse_of_day(self):
        return self.db.verse_of_day()

    # ------------------------------------------------------------ bookmarks
    def list_bookmarks(self, tag=None):
        return self.db.list_bookmarks(tag=tag)

    def add_bookmark(self, book_id, chapter, verse):
        return self.db.add_bookmark(int(book_id), int(chapter), int(verse))

    def remove_bookmark(self, book_id, chapter, verse):
        return self.db.remove_bookmark(int(book_id), int(chapter), int(verse))

    def set_bookmark_tags(self, book_id, chapter, verse, tags):
        return self.db.set_bookmark_tags(int(book_id), int(chapter), int(verse), tags)

    def list_all_tags(self):
        return self.db.list_all_tags()

    # ---------------------------------------------------------------- notes
    def get_notes_for_chapter(self, book_id, chapter):
        notes = self.db.get_notes_for_chapter(int(book_id), int(chapter))
        return {str(k): v for k, v in notes.items()}

    def save_note(self, book_id, chapter, verse, content):
        notes = self.db.save_note(int(book_id), int(chapter), int(verse), content)
        return {str(k): v for k, v in notes.items()}

    # ----------------------------------------------------------- highlights
    def get_highlights_for_chapter(self, book_id, chapter):
        highlights = self.db.get_highlights_for_chapter(int(book_id), int(chapter))
        return {str(k): v for k, v in highlights.items()}

    def set_highlight(self, book_id, chapter, verse, color):
        highlights = self.db.set_highlight(int(book_id), int(chapter), int(verse), color)
        return {str(k): v for k, v in highlights.items()}

    def get_text_highlights_for_chapter(self, book_id, chapter):
        return self.db.get_text_highlights_for_chapter(int(book_id), int(chapter))

    def apply_text_highlights(self, book_id, chapter, code, segments, color):
        return self.db.apply_text_highlights(
            int(book_id), int(chapter), str(code or ""), segments or [], color)

    # ------------------------------------------------------------- settings
    def get_settings(self):
        return self.db.get_settings()

    def save_setting(self, key, value):
        return self.db.save_setting(key, value)

    def get_recent_history(self):
        return self.db.get_recent_history()

    # -------------------------------------------------------- reading plans
    def list_reading_plans(self):
        return self.db.list_reading_plans()

    def get_reading_plan(self, plan_id):
        return self.db.get_reading_plan(plan_id)

    def set_active_reading_plan(self, plan_id):
        return self.db.set_active_reading_plan(plan_id)

    def mark_reading_day(self, plan_id, day, done):
        return self.db.mark_reading_day(plan_id, int(day), bool(done))

    def reset_reading_plan(self, plan_id):
        return self.db.reset_reading_plan(plan_id)

    def reminder_content(self):
        return self.db.reminder_content()

    # ------------------------------------------------- halves of native calls
    # Kotlin opens the system file picker / save dialog and moves the bytes;
    # these two only produce / consume the JSON text.
    def backup_json(self):
        return json.dumps(self.db.export_user_data(), ensure_ascii=False, indent=2)

    def restore_json(self, text):
        try:
            payload = json.loads(text)
        except ValueError as exc:
            return {"ok": False, "error": "read_failed", "detail": str(exc)}
        return self.db.import_user_data(payload)

    def save_reminder_settings(self, enabled, time_str):
        """Persist the reminder switch; Kotlin schedules the actual alarm."""
        if not re.match(r"^\d{1,2}:\d{2}$", time_str or ""):
            time_str = "08:00"
        hh, mm = (int(x) for x in time_str.split(":"))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            time_str = "08:00"
        self.db.save_setting("daily_reminder", "1" if enabled else "0")
        self.db.save_setting("reminder_time", time_str)
        return {"enabled": bool(enabled), "time": time_str}

    def reminder_state(self):
        s = self.db.get_settings()
        return {"enabled": s.get("daily_reminder") == "1",
                "time": s.get("reminder_time") or "08:00"}

    def get_app_info(self):
        return {"version": APP_VERSION, "developer": APP_DEVELOPER, "free": True}


# Methods the web page may call straight through.  Anything not listed here is
# either handled natively by Kotlin or is not part of the API.
PUBLIC = {name for name in dir(AndroidApi)
          if not name.startswith("_") and callable(getattr(AndroidApi, name))}


def restore_db(xz_path, dest):
    """Unpack an xz database copied out of the APK by Kotlin. Writes to .part first, renames when complete."""
    import lzma
    import shutil
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    with lzma.open(xz_path, "rb") as g, open(tmp, "wb") as out:
        shutil.copyfileobj(g, out, 1 << 20)
    os.replace(tmp, dest)
    return True


def start(data_dir):
    """Create the single Api instance. Safe to call twice."""
    global _api
    if _api is None:
        _api = AndroidApi(data_dir)
    return True


def call(method, args_json):
    """Entry point for everything the page and Kotlin ask for.
    Returns a JSON string: {"ok": true, "value": ...} or {"ok": false, "error": ...}."""
    try:
        if _api is None:
            raise RuntimeError("backend not started")
        if method not in PUBLIC:
            raise AttributeError("unknown method: " + method)
        args = json.loads(args_json) if args_json else []
        value = getattr(_api, method)(*args)
        return json.dumps({"ok": True, "value": value}, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - report to the page, never crash the bridge
        traceback.print_exc(file=sys.stderr)
        return json.dumps({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)},
                          ensure_ascii=False)
