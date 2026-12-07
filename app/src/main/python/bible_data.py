"""
bible_data.py
-------------
All database access lives here. The database is multi-translation: built-in
Amharic (OT scraped + NT USFM), World English Bible and KJV 2006, plus any
translations the user imports from USFM zip files at runtime.

The LIVE database lives in a per-user data folder (see _user_data_dir),
separate from the app's own install folder, seeded on first run from the
bundled template at data/bible.db. This means reinstalling or updating the
app — which replaces every file next to main.py — never wipes out a user's
imported translations, bookmarks, notes, highlights or settings. Fixes to
the built-in translations' content still reach existing installs via
_refresh_builtin_content_if_needed, keyed off BUILTIN_CONTENT_VERSION.

Bookmarks, notes and history are keyed by canonical book/chapter/verse, so
they follow the reference across translations. This module has no GUI
dependency and can be tested on its own with plain Python.
"""
import datetime
import json
import os
import random
import re
import shutil
import sqlite3
import sys

import greek_importer
import reading_plans
import reference_lookup
import usfm_importer

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLED_DB_PATH = os.path.join(HERE, "data", "bible.db")
MIGRATE_FROM = os.path.join(HERE, "data", "migrate_from.db")

# Bump this whenever the BUILT-IN translations' content changes (a corrected
# book title, fixed verse text, etc.). On the next launch, any live database
# older than this gets just its built-in rows (is_builtin=1) refreshed from
# the freshly-installed bundled template — imported translations, bookmarks,
# notes, highlights and settings are never touched by this.
#
# History:
#   3 — original refresh mechanism.
#   4 — v1.3 bugfix: earlier releases could ship/install a live database whose
#       built-in verse text was truncated around footnote anchors (the old
#       ".zbl importer swallowed the verse's own words after a note call-out,
#       which looked like 'text after the note icon is missing until the next
#       full stop'). Bumping to 4 forces every existing install to re-sync its
#       built-in translations from the fixed bundled template once. The refresh
#       below additionally verifies content parity (verse counts + total text
#       length per built-in translation) on every launch, so a stale or
#       partially-refreshed database is now self-healing even if a stamp is
#       missing, wrong, or was written by a buggy older build.
#   5 — v2.7: the two Greek study texts (SBLGNT + Brenton Septuagint) joined
#       the built-in set, together with the greek_tokens/greek_words side
#       tables that power the tap-word Greek concordance popup. Bumping the
#       version re-syncs every existing install once so they get the Greek
#       texts without re-importing anything by hand.
BUILTIN_CONTENT_VERSION = 5


def _user_data_dir():
    """A stable, per-user folder OUTSIDE the app's own install folder.
    Updating or reinstalling the app replaces every file next to main.py
    (including the bundled data/bible.db template) — keeping the LIVE
    database elsewhere means imported translations, bookmarks, notes and
    settings survive that, instead of being wiped by the next update."""
    try:
        if sys.platform.startswith("win"):
            base = os.environ.get("APPDATA") or os.path.expanduser("~")
        elif sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
        else:
            base = os.environ.get("XDG_DATA_HOME") or os.path.join(
                os.path.expanduser("~"), ".local", "share")
        path = os.path.join(base, "AmharicBibleApp")
        os.makedirs(path, exist_ok=True)
        return path
    except OSError:
        return HERE  # last resort: behave like before (DB lives in the app folder)


def _default_db_path():
    """Path to the LIVE database the app actually reads/writes. Seeded once
    from the bundled template on first run; never overwritten wholesale
    after that (see _refresh_builtin_content_if_needed for how built-in
    content fixes still reach existing installs)."""
    live_path = os.path.join(_user_data_dir(), "bible.db")
    if live_path != BUNDLED_DB_PATH and not os.path.exists(live_path):
        try:
            shutil.copy2(BUNDLED_DB_PATH, live_path)
        except OSError:
            return BUNDLED_DB_PATH  # couldn't seed the user folder — fall back in place
    return live_path


DB_PATH = _default_db_path()

DEFAULT_SETTINGS = {
    "theme": "light",        # 'light' or 'dark'
    "font_size": "18",
    "font_family": "default",  # id from the frontend's FONT_OPTIONS list
    "translation": "amh-nast",  # አዲሱ መደበኛ ትርጉም (2001) — default translation
    "last_book_id": "40",    # Matthew, a friendly default
    "last_chapter": "1",
    "daily_reminder": "0",   # '1' = daily reading reminder is on (in-app + OS notification)
    "reminder_time": "08:00",  # 24h "HH:MM" — when the OS-level daily reminder fires
    # What tapping a word in a verse does. "greek" (default) opens the Greek
    # word-study popup (SBLGNT for the NT, Brenton Septuagint for the OT);
    # a translation code opens the same popup fed by that translation;
    # "search" restores the old behaviour (run a search in the current
    # translation); "off" renders plain, non-clickable words.
    "tap_word_source": "current",
}
# Accepted highlight colors (verse-highlighting feature). "none" clears it.
HIGHLIGHT_COLORS = {"yellow", "green", "blue", "pink", "purple", "orange"}

# Curated pool for "የዕለቱ ቃል" (verse of the day): well-known, self-contained
# verses that read as a complete thought on their own. A verse picked from
# the whole Bible at random too often lands on a genealogy entry, a bare
# list item, or a mid-sentence fragment that means nothing out of context —
# every entry here is a single verse that stands on its own.
# (book_id, chapter, verse) — book_id is the canonical 1..66 order.
VERSE_OF_DAY_POOL = [
    (1, 1, 1), (19, 23, 1), (19, 27, 1), (19, 34, 18), (19, 46, 1),
    (19, 46, 10), (19, 100, 5), (19, 118, 24), (19, 119, 105),
    (20, 3, 5), (20, 3, 6), (23, 40, 31), (23, 41, 10), (23, 43, 2),
    (24, 29, 11), (25, 3, 22), (25, 3, 23), (33, 6, 8), (35, 3, 19),
    (5, 31, 6), (5, 31, 8), (6, 1, 9),
    (40, 6, 33), (40, 11, 28), (40, 28, 20),
    (41, 10, 27), (42, 1, 37),
    (43, 1, 1), (43, 3, 16), (43, 8, 32), (43, 14, 6), (43, 14, 27),
    (43, 16, 33),
    (45, 8, 28), (45, 8, 38), (45, 8, 39), (45, 12, 2), (45, 12, 12),
    (46, 13, 4), (46, 13, 13),
    (48, 2, 20), (48, 5, 22), (48, 5, 23),
    (49, 2, 8), (49, 2, 10), (49, 6, 10),
    (50, 4, 6), (50, 4, 7), (50, 4, 13),
    (51, 3, 23),
    (55, 1, 7),
    (57, 4, 13),
    (58, 11, 1), (58, 11, 6), (58, 13, 5), (58, 13, 8),
    (59, 1, 2), (59, 1, 5), (59, 1, 17),
    (60, 5, 7),
    (62, 4, 18), (62, 4, 19),
    (65, 1, 20), (65, 1, 21),
    (66, 21, 4),
]


class BibleData:
    def __init__(self, db_path=DB_PATH):
        self.db_path = db_path
        self._migrate_legacy_user_data()
        self._con = sqlite3.connect(self.db_path, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA foreign_keys = ON")
        # WAL keeps readers (the UI thread reading chapters) from ever
        # blocking behind writers (bookmarks/notes/settings), and avoids
        # rewriting the whole rollback journal on every small write. Modest,
        # explicit cache/mmap limits keep sqlite's own memory footprint
        # small and predictable rather than growing with usage.
        try:
            self._con.execute("PRAGMA journal_mode = WAL")
            self._con.execute("PRAGMA synchronous = NORMAL")
            self._con.execute("PRAGMA cache_size = -2000")   # ~2MB page cache
            self._con.execute("PRAGMA mmap_size = 0")        # no memory-mapped I/O
            self._con.execute("PRAGMA temp_store = FILE")    # spill temp data to disk, not RAM
        except sqlite3.DatabaseError:
            pass  # best-effort tuning only; never fatal to app startup
        self._tid = None       # cached current translation id
        self._tcode = None
        self._ensure_highlights_table()
        self._ensure_text_highlights_table()
        self._ensure_verse_note_columns()
        self._ensure_reading_plan_table()
        self._ensure_tag_columns()
        # Greek side tables (tap-word concordance) must exist in live
        # databases BEFORE the built-in refresh below copies their rows in.
        greek_importer.ensure_greek_tables(self._con)
        self._refresh_builtin_content_if_needed()

    # ------------------------------------------------ built-in content sync
    # Tables whose rows are copied wholesale from the bundled template when a
    # built-in content refresh runs. Columns are resolved at refresh time as
    # the INTERSECTION of the live table and the template table (see
    # _common_columns) so a schema drift between an old live database and the
    # freshly-installed template — extra, missing, or reordered columns — can
    # never break the copy with a silent "table has N columns but M values
    # were supplied" error the way a naive `INSERT ... SELECT *` would.
    _SYNC_TABLES = ("translations", "book_names", "verses", "chapter_flags",
                    "greek_tokens", "greek_words")

    @staticmethod
    def _common_columns(con, table, tmpl_schema="bundled"):
        """Column names shared by `table` in the live (main) database and the
        ATTACHed template database, in the TEMPLATE's order. The template is
        the source of truth for what the refreshed rows should contain; the
        live side is the source of truth for what can actually be inserted."""
        tmpl = [r["name"] for r in con.execute(f"PRAGMA {tmpl_schema}.table_info({table})")]
        live = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        return [c for c in tmpl if c in live]

    def _align_live_schema_with_template(self):
        """Add any template columns that are missing from the live tables
        (older installs predate e.g. verses.footnotes / verses.xrefs) so the
        column-intersection copy below carries the full row content across.
        Best-effort per column: an un-addable column only means that one
        column keeps its old (empty/default) content in the live copy."""
        for table in self._SYNC_TABLES:
            live = {r["name"] for r in self._con.execute(f"PRAGMA table_info({table})")}
            for col in self._con.execute(f"PRAGMA bundled.table_info({table})"):
                if col["name"] in live:
                    continue
                decl = col["type"] or "TEXT"
                default = col["dflt_value"]
                if default is None:
                    # NOT NULL needs a default for ALTER TABLE ADD COLUMN;
                    # fall back to the type's empty value.
                    default = "''" if "CHAR" in decl.upper() or "TEXT" in decl.upper() else "0"
                try:
                    self._con.execute(
                        f'ALTER TABLE {table} ADD COLUMN "{col["name"]}" {decl} DEFAULT {default}')
                except sqlite3.DatabaseError:
                    pass  # keep going — _common_columns will simply skip it

    @staticmethod
    def _bundled_signature():
        """Cheap, near-instant fingerprint of the bundled template file
        (size + mtime), so ANY rebuild of data/bible.db — during active
        development or a real release — is detected on the very next launch
        without hashing or reading the whole (tens-of-MB) file. This is what
        makes the refresh below fully automatic: you no longer need to
        remember to bump BUILTIN_CONTENT_VERSION by hand while iterating on
        content, and you never need to delete the live database to pick up
        a rebuilt template."""
        try:
            st = os.stat(BUNDLED_DB_PATH)
            return f"{st.st_size}:{int(st.st_mtime_ns)}"
        except OSError:
            return ""

    def _builtin_content_matches_template(self):
        """Cheap content-parity probe: every built-in translation in the live
        database must have exactly the same (code, verse count, total verse
        text length, book-name count, chapter-flag count) as the bundled
        template. Catches databases that are stale, truncated around
        footnote anchors, or half-refreshed EVEN when the version stamp and
        file signature both claim they are current. Returns (ok, reason)."""
        # Read-only in intent: we never execute a write against this handle,
        # so opening it plainly (like _migrate_legacy_user_data does) is safe
        # and dodges URI-escaping quirks of mode=ro on Windows paths.
        tmpl_con = sqlite3.connect(BUNDLED_DB_PATH)
        try:
            tmpl_con.row_factory = sqlite3.Row

            def profile(con):
                out = {}
                for r in con.execute(
                    "SELECT t.code AS code, COUNT(v.id) AS n, "
                    "COALESCE(TOTAL(LENGTH(v.text)), 0) AS s "
                    "FROM translations t LEFT JOIN verses v ON v.translation_id = t.id "
                    "WHERE t.is_builtin=1 GROUP BY t.id ORDER BY t.code"
                ):
                    out[r["code"]] = [int(r["n"]), int(r["s"]), 0, 0]
                for r in con.execute(
                    "SELECT t.code AS code, COUNT(bn.book_id) AS n "
                    "FROM translations t LEFT JOIN book_names bn ON bn.translation_id = t.id "
                    "WHERE t.is_builtin=1 GROUP BY t.id"
                ):
                    if r["code"] in out:
                        out[r["code"]][2] = int(r["n"])
                for r in con.execute(
                    "SELECT t.code AS code, COUNT(cf.book_id) AS n "
                    "FROM translations t LEFT JOIN chapter_flags cf ON cf.translation_id = t.id "
                    "WHERE t.is_builtin=1 GROUP BY t.id"
                ):
                    if r["code"] in out:
                        out[r["code"]][3] = int(r["n"])
                return {k: tuple(v) for k, v in out.items()}

            live = profile(self._con)
            tmpl = profile(tmpl_con)
        finally:
            tmpl_con.close()
        if live != tmpl:
            for code in sorted(set(live) | set(tmpl)):
                a, b = live.get(code), tmpl.get(code)
                if a != b:
                    return False, (
                        f"content mismatch for built-in '{code}': "
                        f"live={a} bundled={b}")
        return True, ""

    def _refresh_builtin_content_if_needed(self):
        """Bring the 4 built-in translations up to date with whatever the
        installed app now bundles (e.g. a corrected book title), without
        touching anything the user added: imported translations, bookmarks,
        notes, highlights, or settings.

        Three independent triggers, so content fixes reach existing installs
        (and every rebuilt template during development) even when one of
        them is defeated:
          1. the bundled template file's (size, mtime) signature no longer
             matches what's stamped on the live database — the automatic
             mechanism that fires whenever data/bible.db is rebuilt, with no
             manual version bump required;
          2. the live database's 'builtin_content_version' stamp is older
             than BUILTIN_CONTENT_VERSION (manual override, still useful
             for forcing a refresh on installs whose template file happens
             to land with an unchanged size+mtime); or
          3. the content-parity probe finds the live built-in rows differ
             from the bundled template (a wrong/absent/stale stamp, an
             interrupted older refresh, or text truncated by a bug the
             template has since fixed).
        Any failure is reported on stderr — run.bat keeps a console open, so
        a refresh that could not complete is never a fully silent event
        again."""
        if self.db_path == BUNDLED_DB_PATH or not os.path.exists(BUNDLED_DB_PATH):
            return  # already running straight off the template, or no template to sync from

        needs_refresh = False
        reason = ""
        bundled_sig = self._bundled_signature()
        row = self._con.execute(
            "SELECT value FROM settings WHERE key='builtin_content_signature'"
        ).fetchone()
        stored_sig = row["value"] if row else ""
        if bundled_sig and bundled_sig != stored_sig:
            needs_refresh = True
            reason = f"template signature changed ({stored_sig!r} -> {bundled_sig!r})"
        if not needs_refresh:
            row = self._con.execute(
                "SELECT value FROM settings WHERE key='builtin_content_version'"
            ).fetchone()
            current = int(row["value"]) if row and str(row["value"]).isdigit() else 0
            if current < BUILTIN_CONTENT_VERSION:
                needs_refresh = True
                reason = f"stamp {current} < {BUILTIN_CONTENT_VERSION}"
        if not needs_refresh:
            try:
                ok, why = self._builtin_content_matches_template()
                if not ok:
                    needs_refresh = True
                    reason = why
            except sqlite3.DatabaseError as exc:
                needs_refresh = True
                reason = f"parity probe failed: {exc}"
        if not needs_refresh:
            return

        detached = False
        try:
            # ATTACH cannot run inside an open transaction — whatever the
            # _ensure_* helpers did before us must be committed first.
            self._con.commit()
            self._con.execute("ATTACH DATABASE ? AS bundled", (BUNDLED_DB_PATH,))
            detached = True

            self._align_live_schema_with_template()

            # Remove every live built-in (by the LIVE database's own idea of
            # which ids are built-in — template ids may have drifted between
            # releases), children explicitly first so the copy stays correct
            # even on old databases whose foreign keys were never enforced.
            live_ids = [r["id"] for r in self._con.execute(
                "SELECT id FROM translations WHERE is_builtin=1").fetchall()]
            if live_ids:
                placeholders = ",".join("?" * len(live_ids))
                self._con.execute(
                    f"DELETE FROM chapter_flags WHERE translation_id IN ({placeholders})",
                    live_ids)
                self._con.execute(
                    f"DELETE FROM verses WHERE translation_id IN ({placeholders})", live_ids)
                self._con.execute(
                    f"DELETE FROM book_names WHERE translation_id IN ({placeholders})", live_ids)
                for side_table in ("greek_tokens", "greek_words"):
                    self._con.execute(
                        f"DELETE FROM {side_table} WHERE translation_id IN ({placeholders})",
                        live_ids)
                self._con.execute(
                    f"DELETE FROM translations WHERE id IN ({placeholders})", live_ids)

            # Copy the bundled built-ins back, column-intersection style, so
            # neither extra live columns nor missing live columns can break
            # the INSERT with a silent "N columns but M values" error.
            copied = 0
            for table in self._SYNC_TABLES:
                cols = self._common_columns(self._con, table)
                if not cols:
                    continue
                collist = ", ".join(f'"{c}"' for c in cols)
                if table == "translations":
                    sql = (f"INSERT INTO {table} ({collist}) "
                           f"SELECT {collist} FROM bundled.{table} WHERE is_builtin=1")
                else:
                    sql = (f"INSERT INTO {table} ({collist}) "
                           f"SELECT {collist} FROM bundled.{table} WHERE translation_id IN "
                           f"(SELECT id FROM bundled.translations WHERE is_builtin=1)")
                cur = self._con.execute(sql)
                copied += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

            usfm_importer.rebuild_fts(self._con)

            self._con.execute("DETACH DATABASE bundled")
            detached = False
            self._con.execute(
                "INSERT INTO settings (key, value) VALUES ('builtin_content_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(BUILTIN_CONTENT_VERSION),))
            if bundled_sig:
                self._con.execute(
                    "INSERT INTO settings (key, value) VALUES ('builtin_content_signature', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (bundled_sig,))
            self._con.commit()
            self._tid = None
            self._tcode = None
            print(f"[bible_data] built-in content refreshed from bundled template "
                  f"({reason}); {copied} rows re-copied.", file=sys.stderr, flush=True)
        except sqlite3.DatabaseError as exc:
            try:
                self._con.rollback()
            except sqlite3.DatabaseError:
                pass
            if detached:
                try:
                    self._con.execute("DETACH DATABASE bundled")
                except sqlite3.DatabaseError:
                    pass
            print(f"[bible_data] WARNING: built-in content refresh FAILED ({reason}): {exc}\n"
                  f"[bible_data] The translations in data/bible.db were NOT updated. "
                  f"If verse text still looks truncated around note icons, delete the live "
                  f"database (see README §Troubleshooting) or re-import the translation.",
                  file=sys.stderr, flush=True)

    # --------------------------------------------------------- highlights
    def _ensure_highlights_table(self):
        """Older installs won't have this table yet — create it on the fly
        so upgrading the app never requires rebuilding data/bible.db."""
        self._con.execute(
            "CREATE TABLE IF NOT EXISTS highlights ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "book_id INTEGER NOT NULL,"
            "chapter INTEGER NOT NULL,"
            "verse INTEGER NOT NULL,"
            "color TEXT NOT NULL,"
            "updated_at TEXT NOT NULL,"
            "UNIQUE(book_id, chapter, verse))"
        )
        self._con.commit()

    def _ensure_text_highlights_table(self):
        """Highlights of a SELECTED PART of a verse (as opposed to the
        whole-verse `highlights` table). Offsets are character positions in
        the verse's displayed plain text (footnote/xref markers excluded) and
        are only meaningful for the translation they were made in, so the
        translation code is stored with them. `snippet` is the highlighted
        text itself, used to re-find it if a translation's wording is ever
        updated. Created on the fly so upgrades never need a rebuild."""
        self._con.execute(
            "CREATE TABLE IF NOT EXISTS text_highlights ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "book_id INTEGER NOT NULL,"
            "chapter INTEGER NOT NULL,"
            "verse INTEGER NOT NULL,"
            "tcode TEXT NOT NULL,"
            "start_off INTEGER NOT NULL,"
            "end_off INTEGER NOT NULL,"
            "color TEXT NOT NULL,"
            "snippet TEXT NOT NULL DEFAULT '',"
            "updated_at TEXT NOT NULL,"
            "UNIQUE(book_id, chapter, verse, tcode, start_off, end_off))"
        )
        self._con.execute(
            "CREATE INDEX IF NOT EXISTS idx_text_highlights_chapter "
            "ON text_highlights (book_id, chapter)"
        )
        self._con.commit()

    def _ensure_verse_note_columns(self):
        """Older installs' verses table won't have footnotes/xrefs columns
        yet — add them on the fly (default '[]') so upgrading never requires
        rebuilding data/bible.db. New content in these columns still only
        arrives via a re-import or the built-in content refresh above."""
        cols = {r["name"] for r in
                self._con.execute("PRAGMA table_info(verses)").fetchall()}
        if "footnotes" not in cols:
            self._con.execute(
                "ALTER TABLE verses ADD COLUMN footnotes TEXT NOT NULL DEFAULT '[]'")
        if "xrefs" not in cols:
            self._con.execute(
                "ALTER TABLE verses ADD COLUMN xrefs TEXT NOT NULL DEFAULT '[]'")
        self._con.commit()

    def _ensure_reading_plan_table(self):
        self._con.execute(
            "CREATE TABLE IF NOT EXISTS reading_plan_progress ("
            "plan_id TEXT NOT NULL,"
            "day INTEGER NOT NULL,"
            "done_at TEXT NOT NULL,"
            "PRIMARY KEY (plan_id, day))"
        )
        self._con.commit()

    def _ensure_tag_columns(self):
        """Older installs' bookmarks table won't have a tags column yet —
        add it on the fly (default '[]', a JSON array of tag strings) so
        upgrading the app never requires rebuilding data/bible.db."""
        cols = {r["name"] for r in
                self._con.execute("PRAGMA table_info(bookmarks)").fetchall()}
        if "tags" not in cols:
            self._con.execute(
                "ALTER TABLE bookmarks ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
        self._con.commit()

    # ------------------------------------------------- legacy user migration
    def _migrate_legacy_user_data(self):
        """If the user dropped their pre-v2 database in as migrate_from.db,
        carry bookmarks / notes / settings / history into the new database."""
        if not os.path.exists(MIGRATE_FROM):
            return
        con = sqlite3.connect(self.db_path)
        try:
            has_flag = con.execute(
                "SELECT value FROM settings WHERE key='migrated_v2'"
            ).fetchone()
            if not has_flag:
                con.execute("ATTACH ? AS old", (MIGRATE_FROM,))
                con.execute(
                    "INSERT OR IGNORE INTO bookmarks SELECT * FROM old.bookmarks")
                con.execute(
                    "INSERT OR IGNORE INTO notes SELECT * FROM old.notes")
                con.execute(
                    "INSERT OR IGNORE INTO settings SELECT * FROM old.settings")
                con.execute(
                    "INSERT OR IGNORE INTO history SELECT * FROM old.history")
                con.execute(
                    "INSERT INTO settings (key, value) VALUES ('migrated_v2','1') "
                    "ON CONFLICT(key) DO UPDATE SET value='migrated_v2'")
                con.execute("DETACH old")
                con.commit()
        except sqlite3.DatabaseError:
            pass  # unreadable legacy file — ignore
        finally:
            con.close()
        try:
            os.replace(MIGRATE_FROM, MIGRATE_FROM + ".done")
        except OSError:
            pass

    # ----------------------------------------------------------- translations
    def get_translations(self):
        rows = self._con.execute(
            "SELECT id, code, name, language, description, is_builtin, "
            "(SELECT COUNT(*) FROM verses v WHERE v.translation_id=t.id) AS verse_count, "
            "(SELECT COUNT(DISTINCT book_id) FROM book_names bn WHERE bn.translation_id=t.id) "
            "AS book_count "
            "FROM translations t ORDER BY t.is_builtin DESC, "
            "CASE WHEN t.language='Amharic' THEN 0 ELSE 1 END, t.id"
        ).fetchall()
        return [dict(r) for r in rows]

    def current_translation(self):
        """(id, code, name) of the active translation (cached)."""
        row = self._con.execute(
            "SELECT value FROM settings WHERE key='translation'").fetchone()
        code = row["value"] if row else "amh"
        t = self._con.execute(
            "SELECT id, code, name FROM translations WHERE code=?", (code,)
        ).fetchone()
        if not t:
            t = self._con.execute(
                "SELECT id, code, name FROM translations WHERE code='amh'"
            ).fetchone()
        return t["id"], t["code"], t["name"]

    def _translation_id(self):
        tid, _code, _name = self.current_translation()
        return tid

    def set_translation(self, code):
        t = self._con.execute(
            "SELECT id, code FROM translations WHERE code=?", (code,)).fetchone()
        if not t:
            return {"error": "unknown_translation"}
        self.save_setting("translation", t["code"])
        return {"ok": True, "code": t["code"], "id": t["id"]}

    # ---------------------------------------------------------- navigation
    def get_nav(self):
        tid = self._translation_id()
        cur = self._con.execute(
            "SELECT b.id, b.testament, bn.name, bn.short_name, bn.chapter_count "
            "FROM book_names bn JOIN books b ON b.id = bn.book_id "
            "WHERE bn.translation_id=? AND bn.chapter_count > 0 "
            "ORDER BY b.book_order", (tid,))
        ot, nt = [], []
        for row in cur.fetchall():
            item = {
                "id": row["id"],
                "name": row["name"],
                "short_name": row["short_name"],
                "chapters": row["chapter_count"],
            }
            (ot if row["testament"] == "OT" else nt).append(item)
        return {"OT": ot, "NT": nt}

    def _book(self, book_id, tid=None):
        tid = tid or self._translation_id()
        row = self._con.execute(
            "SELECT b.id, b.book_order, b.testament, bn.name, bn.short_name, "
            "bn.chapter_count "
            "FROM books b JOIN book_names bn ON bn.book_id = b.id "
            "WHERE b.id=? AND bn.translation_id=?",
            (book_id, tid),
        ).fetchone()
        return dict(row) if row else None

    def _present_book_orders(self, tid):
        """book_order values of the books this translation actually contains."""
        rows = self._con.execute(
            "SELECT b.book_order FROM book_names bn JOIN books b ON b.id=bn.book_id "
            "WHERE bn.translation_id=? AND bn.chapter_count>0 ORDER BY b.book_order",
            (tid,)).fetchall()
        return [r["book_order"] for r in rows]

    # ------------------------------------------------------------ reading
    def get_chapter(self, book_id, chapter):
        tid = self._translation_id()
        book = self._book(book_id, tid)
        if not book:
            return {"error": "book_not_found"}
        chapter = max(1, min(int(chapter), book["chapter_count"]))

        rows = self._con.execute(
            "SELECT verse, verse_end, text, footnotes, xrefs FROM verses "
            "WHERE translation_id=? AND book_id=? AND chapter=? ORDER BY verse",
            (tid, book_id, chapter),
        ).fetchall()
        verses = [self._verse_dict(r) for r in rows]

        flag_row = self._con.execute(
            "SELECT expected_verses, actual_verses FROM chapter_flags "
            "WHERE translation_id=? AND book_id=? AND chapter=?",
            (tid, book_id, chapter),
        ).fetchone()
        flag = None
        if flag_row:
            flag = {
                "expected": flag_row["expected_verses"],
                "actual": flag_row["actual_verses"],
            }

        prev_ref = self._shift_chapter(book, chapter, -1, tid)
        next_ref = self._shift_chapter(book, chapter, +1, tid)

        self._record_history(book_id, chapter)

        return {
            "book_id": book["id"],
            "book_name": book["name"],
            "short_name": book["short_name"],
            "testament": book["testament"],
            "translation": self.current_translation()[1],
            "chapter": chapter,
            "chapter_count": book["chapter_count"],
            "verses": verses,
            "flag": flag,
            "prev": prev_ref,
            "next": next_ref,
        }

    @staticmethod
    def _verse_dict(r):
        """Row -> verse dict, decoding footnotes/xrefs JSON and resolving
        each cross-reference citation to a navigable (book_id, chapter,
        verse) where possible."""
        try:
            footnotes = json.loads(r["footnotes"]) if r["footnotes"] else []
        except (ValueError, TypeError):
            footnotes = []
        try:
            xref_texts = json.loads(r["xrefs"]) if r["xrefs"] else []
        except (ValueError, TypeError):
            xref_texts = []
        xrefs = [reference_lookup.resolve_citation_list(t) for t in xref_texts]
        return {
            "verse": r["verse"],
            "verse_end": r["verse_end"],
            "text": r["text"],
            "footnotes": footnotes,
            "xrefs": xrefs,
        }

    def get_chapter_parallel(self, book_id, chapter, code):
        """Chapter text for a *specific* translation, independent of the
        currently-active one — used by the side-by-side compare view. Does
        not touch reading history or the 'current translation' setting."""
        t = self._con.execute(
            "SELECT id FROM translations WHERE code=?", (code,)).fetchone()
        if not t:
            return {"error": "unknown_translation"}
        tid = t["id"]
        book = self._book(book_id, tid)
        if not book:
            return {"error": "book_not_found"}
        chapter = max(1, min(int(chapter), book["chapter_count"]))
        rows = self._con.execute(
            "SELECT verse, verse_end, text, footnotes, xrefs FROM verses "
            "WHERE translation_id=? AND book_id=? AND chapter=? ORDER BY verse",
            (tid, book_id, chapter),
        ).fetchall()
        return {
            "book_id": book["id"],
            "book_name": book["name"],
            "short_name": book["short_name"],
            "translation": code,
            "chapter": chapter,
            "chapter_count": book["chapter_count"],
            "verses": [self._verse_dict(r) for r in rows],
        }

    # ------------------------------------------------------- greek study
    def get_greek_chapter(self, book_id, chapter):
        """Greek text + clickable word tokens for every verse of a chapter,
        for the tap-word study popup. The NT is served from the SBLGNT and
        the OT from the Brenton Septuagint, independent of the active
        translation. Verses the Greek source doesn't cover (Nehemiah /
        Esther, or a whole missing book) are simply absent from `verses` —
        the frontend shows a friendly note for those."""
        book = self._con.execute(
            "SELECT testament FROM books WHERE id=?", (book_id,)).fetchone()
        if not book:
            return {"error": "book_not_found"}
        code = (greek_importer.GREEK_NT_CODE if book["testament"] == "NT"
                else greek_importer.GREEK_OT_CODE)
        src_label = "LXX" if code == greek_importer.GREEK_OT_CODE else "SBLGNT"
        out = {"ok": True, "source": {"code": code, "label": src_label}, "verses": {}}

        t = self._con.execute(
            "SELECT id FROM translations WHERE code=?", (code,)).fetchone()
        if not t:
            return out
        tid = t["id"]

        # Verse rows give the text and the verse-range end (verse ranges in
        # the source share one token stream, stored under the start verse).
        rows = self._con.execute(
            "SELECT verse, verse_end, text FROM verses "
            "WHERE translation_id=? AND book_id=? AND chapter=? ORDER BY verse",
            (tid, book_id, chapter)).fetchall()
        toks = self._con.execute(
            "SELECT verse, tokens FROM greek_tokens "
            "WHERE translation_id=? AND book_id=? AND chapter=?",
            (tid, book_id, chapter)).fetchall()

        tokens_by_start = {}
        for r in toks:
            try:
                tokens_by_start[r["verse"]] = json.loads(r["tokens"])
            except (ValueError, TypeError):
                tokens_by_start[r["verse"]] = []

        def tokens_for(verse_num, start_row):
            start = start_row["verse"]
            if start in tokens_by_start:
                return tokens_by_start[start]
            return []

        by_start = {r["verse"]: r for r in rows}
        for r in rows:
            end = r["verse_end"] or r["verse"]
            for n in range(r["verse"], end + 1):
                if n in by_start and by_start[n]["verse"] != r["verse"]:
                    continue  # a more specific row covers this verse
                out["verses"][str(n)] = {
                    "text": r["text"],
                    "tokens": tokens_for(n, r),
                }
        return out

    def greek_concordance(self, term, kind="strong", preferred=None, limit=150):
        """Every occurrence of a Greek word across the built-in Greek texts.

        kind="strong": `term` is a Strong's number ("G26", "26", …); searched
        in the SBLGNT (the LXX edition bundled here has no Strong's numbers).
        kind="word":   `term` is an exact surface form ("φῶς"); searched in
        BOTH Greek texts, hits from `preferred` translation listed first.
        """
        term = (term or "").strip()
        if not term:
            return {"ok": False, "error": "empty_term"}
        limit = max(1, min(int(limit), 400))

        if kind == "strong":
            m = re.match(r"^[GgHh]?(\d{1,5})$", term)
            if not m:
                return {"ok": False, "error": "bad_term", "term": term}
            strong = "G" + str(int(m.group(1)))
            sources = [(greek_importer.GREEK_NT_CODE, 0)]
            where = "gw.strong = ?"
            param = strong
        else:
            sources = [
                (greek_importer.GREEK_NT_CODE, 0),
                (greek_importer.GREEK_OT_CODE, 1),
            ]
            if preferred == greek_importer.GREEK_OT_CODE:
                sources = [(greek_importer.GREEK_OT_CODE, 0),
                           (greek_importer.GREEK_NT_CODE, 1)]
            where = "gw.word = ?"
            param = term

        source_rows = []
        for src_code, rank in sources:
            t = self._con.execute(
                "SELECT id, name FROM translations WHERE code=?", (src_code,)
            ).fetchone()
            if not t:
                continue
            source_rows.append((t["id"], src_code, rank))

        if not source_rows:
            return {"ok": True, "term": term, "kind": kind,
                    "total": 0, "shown": 0, "hits": []}

        ids = ",".join(str(t[0]) for t in source_rows)
        rank_expr = " CASE gw.translation_id " + " ".join(
            f"WHEN {t[0]} THEN {t[2]}" for t in source_rows) + " END"
        src_expr = " CASE gw.translation_id " + " ".join(
            f"WHEN {t[0]} THEN '{t[1]}'" for t in source_rows) + " END"

        base = (
            "SELECT gw.book_id, gw.chapter, gw.verse, gw.word, gw.strong, "
            f"{src_expr} AS src, {rank_expr} AS rank, "
            "v.verse_end, v.text, bn.name AS book_name, bn.short_name, "
            "b.book_order "
            "FROM greek_words gw "
            "JOIN verses v ON v.translation_id = gw.translation_id "
            " AND v.book_id = gw.book_id AND v.chapter = gw.chapter "
            " AND v.verse = gw.verse "
            "JOIN book_names bn ON bn.translation_id = gw.translation_id "
            " AND bn.book_id = gw.book_id "
            "JOIN books b ON b.id = gw.book_id "
            f"WHERE gw.translation_id IN ({ids}) AND {where} "
        )
        total = self._con.execute(
            "SELECT COUNT(*) FROM greek_words gw "
            f"WHERE gw.translation_id IN ({ids}) AND {where}",
            (param,)).fetchone()[0]
        rows = self._con.execute(
            base + "ORDER BY rank, b.book_order, gw.chapter, gw.verse LIMIT ?",
            (param, limit)).fetchall()
        del source_rows

        hits = [{
            "book_id": r["book_id"],
            "book_name": r["book_name"],
            "short_name": r["short_name"],
            "chapter": r["chapter"],
            "verse": r["verse"],
            "verse_end": r["verse_end"],
            "text": r["text"],
            "word": r["word"],
            "strong": r["strong"],
            "source": r["src"],
        } for r in rows]
        return {"ok": True, "term": term, "kind": kind,
                "total": total, "shown": len(hits), "hits": hits}

    def verses_for_keys(self, code, keys, limit=150):
        """Verses of translation `code` that cover the given (book, chapter,
        verse) keys -- used by the Hebrew concordance, whose occurrences are
        known only by reference. A merged row (verse..verse_end) covers every
        key inside its range and is listed once. `keys` must be in canonical
        order; hits keep that order."""
        t = self._con.execute(
            "SELECT id FROM translations WHERE code=?", (code,)).fetchone()
        if not t:
            return {"ok": False, "error": "unknown_translation"}
        books = sorted({k[0] for k in keys})
        if not books:
            return {"ok": True, "total": 0, "shown": 0, "hits": []}
        marks = ",".join("?" * len(books))
        rows = self._con.execute(
            "SELECT v.id AS vid, v.book_id, v.chapter, v.verse, v.verse_end, v.text, "
            "bn.name AS book_name, bn.short_name "
            "FROM verses v JOIN book_names bn ON bn.translation_id = v.translation_id "
            " AND bn.book_id = v.book_id "
            f"WHERE v.translation_id=? AND v.book_id IN ({marks})",
            [t["id"]] + books).fetchall()
        cover = {}
        for r in rows:
            for n in range(r["verse"], (r["verse_end"] or r["verse"]) + 1):
                k = (r["book_id"], r["chapter"], n)
                if k not in cover or r["verse"] == n:   # exact start wins
                    cover[k] = r
        seen, found = set(), []
        for k in keys:
            r = cover.get(k)
            if r and r["vid"] not in seen:
                seen.add(r["vid"])
                found.append(r)
        hits = [{
            "book_id": r["book_id"], "book_name": r["book_name"],
            "short_name": r["short_name"], "chapter": r["chapter"],
            "verse": r["verse"], "verse_end": r["verse_end"], "text": r["text"],
            "word": "", "strong": None, "source": code,
        } for r in found[:max(1, min(int(limit), 400))]]
        return {"ok": True, "total": len(found), "shown": len(hits), "hits": hits}

    def translation_concordance(self, term, kind, code, limit=150):
        """Concordance of a Greek word (Strong's number or exact form) that
        returns each verse's text in the CURRENT translation `code` instead
        of in Greek. The Greek side tables say *where* the word occurs; the
        verse text shown comes from the reader's own translation, so the
        panel stays in the language they are reading.

        A merged verse row (verse..verse_end) covers every Greek verse inside
        its range, and is listed once."""
        term = (term or "").strip()
        if not term:
            return {"ok": False, "error": "empty_term"}
        limit = max(1, min(int(limit), 400))
        t = self._con.execute(
            "SELECT id FROM translations WHERE code=?", (code,)).fetchone()
        if not t:
            return {"ok": False, "error": "unknown_translation"}
        tid = t["id"]

        if kind == "strong":
            m = re.match(r"^[GgHh]?(\d{1,5})$", term)
            if not m:
                return {"ok": False, "error": "bad_term", "term": term}
            term = "G" + str(int(m.group(1)))
            greek_codes = [greek_importer.GREEK_NT_CODE]
            where = "gw.strong = ?"
        else:
            greek_codes = [greek_importer.GREEK_NT_CODE,
                           greek_importer.GREEK_OT_CODE]
            where = "gw.word = ?"
        gids = [r["id"] for r in (
            self._con.execute("SELECT id FROM translations WHERE code=?", (c,)).fetchone()
            for c in greek_codes) if r]
        if not gids:
            return {"ok": True, "term": term, "kind": kind,
                    "total": 0, "shown": 0, "hits": []}
        ids = ",".join(str(i) for i in gids)

        # one row per (translation verse row); the Greek form is kept for
        # reference. Ordered in canonical book order.
        rows = self._con.execute(
            "SELECT v.id AS vid, v.book_id, v.chapter, v.verse, v.verse_end, "
            "v.text, bn.name AS book_name, bn.short_name, b.book_order, "
            "MIN(gw.word) AS greek_word, MIN(gw.strong) AS strong "
            "FROM greek_words gw "
            "JOIN verses v ON v.translation_id = ? "
            " AND v.book_id = gw.book_id AND v.chapter = gw.chapter "
            " AND v.verse <= gw.verse AND COALESCE(v.verse_end, v.verse) >= gw.verse "
            "JOIN book_names bn ON bn.translation_id = v.translation_id "
            " AND bn.book_id = v.book_id "
            "JOIN books b ON b.id = v.book_id "
            f"WHERE gw.translation_id IN ({ids}) AND {where} "
            "GROUP BY v.id "
            "ORDER BY b.book_order, v.chapter, v.verse",
            (tid, term)).fetchall()

        total = len(rows)
        hits = [{
            "book_id": r["book_id"],
            "book_name": r["book_name"],
            "short_name": r["short_name"],
            "chapter": r["chapter"],
            "verse": r["verse"],
            "verse_end": r["verse_end"],
            "text": r["text"],
            "word": r["greek_word"],
            "strong": r["strong"],
            "source": code,
        } for r in rows[:limit]]
        return {"ok": True, "term": term, "kind": kind,
                "total": total, "shown": len(hits), "hits": hits}

    def word_concordance(self, word, code, limit=150):
        """Concordance of an exact word form inside ONE ordinary translation
        (the tap-word popup's custom-translation mode). Greek translations
        are routed to greek_concordance(word) by the caller; this path uses
        the FTS index with a LIKE + exact-token fallback, mirroring the
        main search's behaviour."""
        word = (word or "").strip()
        if not word:
            return {"ok": False, "error": "empty_term"}
        limit = max(1, min(int(limit), 400))
        t = self._con.execute(
            "SELECT id FROM translations WHERE code=?", (code,)).fetchone()
        if not t:
            return {"ok": False, "error": "unknown_translation"}
        tid = t["id"]

        select = (
            "SELECT v.book_id, v.chapter, v.verse, v.verse_end, v.text, "
            "bn.name AS book_name, bn.short_name, b.book_order "
            "FROM verses v "
            "JOIN book_names bn ON bn.translation_id = v.translation_id "
            " AND bn.book_id = v.book_id "
            "JOIN books b ON b.id = v.book_id "
        )

        def token_filter(rows):
            """FTS matches the exact token already; the LIKE fallback needs
            an exact-word check so 'λόγος' doesn't match 'λόγου'."""
            pat = re.compile(r"(?<![\w])" + re.escape(word) + r"(?![\w])")
            return [r for r in rows if pat.search(r["text"] or "")]

        fts_sql = (select +
                   "JOIN verses_fts f ON f.rowid = v.id "
                   "WHERE v.translation_id=? AND f.text MATCH ? "
                   "ORDER BY b.book_order, v.chapter, v.verse LIMIT ?")
        like_sql = (select +
                    "WHERE v.translation_id=? AND v.text LIKE ? "
                    "ORDER BY b.book_order, v.chapter, v.verse LIMIT ?")
        like_word = f"%{word}%"
        rows = []
        try:
            safe = word.replace('"', '""')
            rows = self._con.execute(
                fts_sql, (tid, f'"{safe}"', limit)).fetchall()
            total = self._con.execute(
                "SELECT COUNT(*) FROM verses v JOIN verses_fts f "
                "ON f.rowid = v.id WHERE v.translation_id=? AND f.text MATCH ?",
                (tid, f'"{safe}"')).fetchone()[0]
        except sqlite3.OperationalError:
            rows = token_filter(self._con.execute(
                like_sql, (tid, like_word, limit * 3)).fetchall())[:limit]
            total = len(token_filter(self._con.execute(
                like_sql, (tid, like_word, 100000)).fetchall()))
        hits = [{
            "book_id": r["book_id"],
            "book_name": r["book_name"],
            "short_name": r["short_name"],
            "chapter": r["chapter"],
            "verse": r["verse"],
            "verse_end": r["verse_end"],
            "text": r["text"],
            "word": word,
            "strong": None,
            "source": code,
        } for r in rows]
        return {"ok": True, "term": word, "kind": "word",
                "total": total, "shown": len(hits), "hits": hits}

    def _shift_chapter(self, book, chapter, delta, tid):
        target = chapter + delta
        if 1 <= target <= book["chapter_count"]:
            return {"book_id": book["id"], "chapter": target, "book_name": book["name"]}
        # cross into the neighbouring book *within this translation*
        orders = self._present_book_orders(tid)
        try:
            idx = orders.index(book["book_order"])
        except ValueError:
            return None
        nidx = idx + delta
        if nidx < 0 or nidx >= len(orders):
            return None
        row = self._con.execute(
            "SELECT b.id, bn.name, bn.chapter_count FROM books b "
            "JOIN book_names bn ON bn.book_id=b.id AND bn.translation_id=? "
            "WHERE b.book_order=?",
            (tid, orders[nidx]),
        ).fetchone()
        if not row:
            return None
        target_chapter = 1 if delta > 0 else row["chapter_count"]
        return {"book_id": row["id"], "chapter": target_chapter, "book_name": row["name"]}

    # ------------------------------------------------------------- search
    def search(self, query, limit=80, scope="current", testament="ALL", mode="phrase"):
        """
        scope: 'current' (active translation only) | 'all' (every translation
               installed, each hit tagged with its translation name/code)
        testament: 'ALL' | 'OT' | 'NT'
        mode: 'phrase' (exact phrase, current default behaviour) |
              'words' (match all words, any order — fuzzier)
        """
        query = (query or "").strip()
        if not query:
            return []
        tid = self._translation_id()
        safe = query.replace('"', '""')
        if mode == "words":
            terms = [t.replace('"', '""') for t in query.split() if t]
            match_expr = " AND ".join(f'"{t}"' for t in terms) if terms else f'"{safe}"'
        else:
            match_expr = f'"{safe}"'

        base_select = (
            "SELECT v.translation_id, v.book_id, v.chapter, v.verse, v.verse_end, "
            "v.text, bn.name, bn.short_name, b.testament, t.code AS t_code, "
            "t.name AS t_name "
            "FROM verses_fts f "
            "JOIN verses v ON v.id = f.rowid "
            "JOIN book_names bn ON bn.book_id = v.book_id AND bn.translation_id = v.translation_id "
            "JOIN books b ON b.id = v.book_id "
            "JOIN translations t ON t.id = v.translation_id "
            f"WHERE f.text MATCH '{match_expr}' "
        )
        params = []
        if scope != "all":
            base_select += "AND v.translation_id = ? "
            params.append(tid)
        if testament in ("OT", "NT"):
            base_select += "AND b.testament = ? "
            params.append(testament)
        base_select += "LIMIT ?"
        params.append(limit)

        try:
            rows = self._con.execute(base_select, params).fetchall()
        except sqlite3.OperationalError:
            like_sql = (
                "SELECT v.translation_id, v.book_id, v.chapter, v.verse, v.verse_end, "
                "v.text, bn.name, bn.short_name, b.testament, t.code AS t_code, "
                "t.name AS t_name "
                "FROM verses v "
                "JOIN book_names bn ON bn.book_id = v.book_id AND bn.translation_id = v.translation_id "
                "JOIN books b ON b.id = v.book_id "
                "JOIN translations t ON t.id = v.translation_id "
                "WHERE v.text LIKE ? "
            )
            like_params = [f"%{query}%"]
            if scope != "all":
                like_sql += "AND v.translation_id = ? "
                like_params.append(tid)
            if testament in ("OT", "NT"):
                like_sql += "AND b.testament = ? "
                like_params.append(testament)
            like_sql += "LIMIT ?"
            like_params.append(limit)
            rows = self._con.execute(like_sql, like_params).fetchall()

        return [
            {
                "book_id": r["book_id"],
                "book_name": r["name"],
                "short_name": r["short_name"],
                "chapter": r["chapter"],
                "verse": r["verse"],
                "verse_end": r["verse_end"],
                "text": r["text"],
                "translation_code": r["t_code"],
                "translation_name": r["t_name"],
                "is_current_translation": r["translation_id"] == tid,
            }
            for r in rows
        ]

    # -------------------------------------------------------- quick jump
    def resolve_reference(self, text):
        """Parse a free-text reference like 'ማቴ 5:3' or 'John 3:16' typed
        into the quick-jump box, using the current translation's own book
        names as extra aliases (helps imported translations)."""
        tid = self._translation_id()
        rows = self._con.execute(
            "SELECT book_id, name, short_name FROM book_names WHERE translation_id=?",
            (tid,),
        ).fetchall()
        extra = {}
        for r in rows:
            for candidate in (r["name"], r["short_name"]):
                key = re.sub(r"[^a-z0-9\u1200-\u137f]", "",
                             (candidate or "").lower())
                if key:
                    extra.setdefault(key, r["book_id"])
        ref = reference_lookup.resolve_reference(text, extra_names=extra)
        if not ref:
            return None
        book = self._book(ref["book_id"], tid)
        if not book:
            return None
        chapter = ref["chapter"] or 1
        chapter = max(1, min(chapter, book["chapter_count"]))
        return {
            "book_id": book["id"],
            "book_name": book["name"],
            "short_name": book["short_name"],
            "chapter": chapter,
            "verse": ref["verse"],
        }

    # --------------------------------------------------------- verse/day
    def verse_of_day(self):
        """Pick today's featured verse. Prefers a curated pool of well-known,
        self-contained verses (seeded by date, so it's the same all day and
        different tomorrow) so it always reads as a complete thought instead
        of landing on a bare genealogy entry or a one-word fragment. Falls
        back to a length-filtered random verse for translations that don't
        cover any of the curated references (e.g. a partial NT-only import)."""
        tid = self._translation_id()
        today = datetime.date.today().toordinal()
        rng = random.Random(today)

        pool = list(VERSE_OF_DAY_POOL)
        rng.shuffle(pool)
        for book_id, chapter, verse in pool:
            row = self._con.execute(
                "SELECT v.book_id, v.chapter, v.verse, v.verse_end, v.text, "
                "bn.name, bn.short_name "
                "FROM verses v "
                "JOIN book_names bn ON bn.book_id=v.book_id AND bn.translation_id=v.translation_id "
                "WHERE v.translation_id=? AND v.book_id=? AND v.chapter=? AND v.verse<=? "
                "AND COALESCE(v.verse_end, v.verse) >= ? AND v.text != ''",
                (tid, book_id, chapter, verse, verse),
            ).fetchone()
            if row and len(row["text"].split()) >= 4:
                return self._votd_dict(row)

        row = self._meaningful_random_verse(tid, rng)
        return self._votd_dict(row) if row else None

    def _meaningful_random_verse(self, tid, rng, min_words=6):
        """Random verse whose text has at least min_words words (counted by
        spaces, good enough for this purpose), so a fallback pick still
        reads as a real sentence rather than a lone name or number. Loosens
        to any non-empty verse if the translation has nothing that long."""
        word_count_expr = "(LENGTH(v.text) - LENGTH(REPLACE(v.text, ' ', '')) + 1)"
        count = self._con.execute(
            f"SELECT COUNT(*) c FROM verses v WHERE v.translation_id=? "
            f"AND v.text != '' AND {word_count_expr} >= ?",
            (tid, min_words),
        ).fetchone()["c"]
        if not count:
            min_words = 0
            count = self._con.execute(
                "SELECT COUNT(*) c FROM verses WHERE translation_id=? AND text != ''",
                (tid,)).fetchone()["c"]
        if not count:
            return None
        offset = rng.randrange(count)
        sql = (
            "SELECT v.book_id, v.chapter, v.verse, v.verse_end, v.text, "
            "bn.name, bn.short_name "
            "FROM verses v "
            "JOIN book_names bn ON bn.book_id=v.book_id AND bn.translation_id=v.translation_id "
            f"WHERE v.translation_id=? AND v.text != '' AND {word_count_expr} >= ? "
            "LIMIT 1 OFFSET ?"
        )
        return self._con.execute(sql, (tid, min_words, offset)).fetchone()

    @staticmethod
    def _votd_dict(row):
        return {
            "book_id": row["book_id"],
            "book_name": row["name"],
            "short_name": row["short_name"],
            "chapter": row["chapter"],
            "verse": row["verse"],
            "verse_end": row["verse_end"],
            "text": row["text"],
        }

    # ------------------------------------------------------------ bookmarks
    def list_bookmarks(self, tag=None):
        """All bookmarks for the active translation, newest first. Pass
        `tag` to only return bookmarks carrying that tag (case-insensitive)."""
        tid = self._translation_id()
        rows = self._con.execute(
            "SELECT bm.id, bm.book_id, bm.chapter, bm.verse, bm.created_at, "
            "bm.tags, bn.name, bn.short_name, v.text, v.verse_end "
            "FROM bookmarks bm "
            "JOIN book_names bn ON bn.book_id = bm.book_id AND bn.translation_id=? "
            "LEFT JOIN verses v ON v.translation_id=? AND v.book_id=bm.book_id "
            "AND v.chapter=bm.chapter "
            "AND v.verse <= bm.verse AND COALESCE(v.verse_end, v.verse) >= bm.verse "
            "ORDER BY bm.created_at DESC",
            (tid, tid),
        ).fetchall()
        out = []
        tag_norm = (tag or "").strip().lower()
        for r in rows:
            try:
                tags = json.loads(r["tags"]) if r["tags"] else []
            except (ValueError, TypeError):
                tags = []
            if tag_norm and tag_norm not in [t.lower() for t in tags]:
                continue
            out.append({
                "id": r["id"],
                "book_id": r["book_id"],
                "book_name": r["name"],
                "short_name": r["short_name"],
                "chapter": r["chapter"],
                "verse": r["verse"],
                "text": r["text"] or "",
                "created_at": r["created_at"],
                "tags": tags,
            })
        return out

    def add_bookmark(self, book_id, chapter, verse):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self._con.execute(
            "INSERT OR IGNORE INTO bookmarks (book_id, chapter, verse, created_at, tags) "
            "VALUES (?, ?, ?, ?, '[]')",
            (book_id, chapter, verse, now),
        )
        self._con.commit()
        return self.list_bookmarks()

    def remove_bookmark(self, book_id, chapter, verse):
        self._con.execute(
            "DELETE FROM bookmarks WHERE book_id=? AND chapter=? AND verse=?",
            (book_id, chapter, verse),
        )
        self._con.commit()
        return self.list_bookmarks()

    def is_bookmarked(self, book_id, chapter, verse):
        row = self._con.execute(
            "SELECT 1 FROM bookmarks WHERE book_id=? AND chapter=? AND verse=?",
            (book_id, chapter, verse),
        ).fetchone()
        return bool(row)

    # ------------------------------------------------------- bookmark tags
    def set_bookmark_tags(self, book_id, chapter, verse, tags):
        """Overwrite the tag list for a bookmark. If the verse isn't
        bookmarked yet, tagging it bookmarks it first — tagging implies
        "keep track of this verse", so there's no separate untagged/tagged
        bookmark state to manage."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        clean = []
        seen = set()
        for t in tags or []:
            t = (t or "").strip()
            if not t or t.lower() in seen:
                continue
            seen.add(t.lower())
            clean.append(t[:40])
        clean = clean[:12]
        self._con.execute(
            "INSERT INTO bookmarks (book_id, chapter, verse, created_at, tags) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(book_id, chapter, verse) DO UPDATE SET tags=excluded.tags",
            (book_id, chapter, verse, now, json.dumps(clean, ensure_ascii=False)),
        )
        self._con.commit()
        return self.list_bookmarks()

    def list_all_tags(self):
        """Every distinct tag currently in use, for the drawer's filter bar
        and tag-entry autocomplete — sorted alphabetically."""
        rows = self._con.execute(
            "SELECT tags FROM bookmarks WHERE tags != '[]' AND tags != ''"
        ).fetchall()
        tags = set()
        for r in rows:
            try:
                for t in json.loads(r["tags"]):
                    if t:
                        tags.add(t)
            except (ValueError, TypeError):
                pass
        return sorted(tags, key=lambda s: s.lower())

    # ---------------------------------------------------------------- notes
    def get_notes_for_chapter(self, book_id, chapter):
        rows = self._con.execute(
            "SELECT verse, content, updated_at FROM notes WHERE book_id=? AND chapter=?",
            (book_id, chapter),
        ).fetchall()
        return {r["verse"]: {"content": r["content"], "updated_at": r["updated_at"]} for r in rows}

    def save_note(self, book_id, chapter, verse, content):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        content = (content or "").strip()
        if not content:
            self._con.execute(
                "DELETE FROM notes WHERE book_id=? AND chapter=? AND verse=?",
                (book_id, chapter, verse),
            )
        else:
            self._con.execute(
                "INSERT INTO notes (book_id, chapter, verse, content, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(book_id, chapter, verse) DO UPDATE SET "
                "content=excluded.content, updated_at=excluded.updated_at",
                (book_id, chapter, verse, content, now),
            )
        self._con.commit()
        return self.get_notes_for_chapter(book_id, chapter)

    def get_highlights_for_chapter(self, book_id, chapter):
        rows = self._con.execute(
            "SELECT verse, color FROM highlights WHERE book_id=? AND chapter=?",
            (book_id, chapter),
        ).fetchall()
        return {r["verse"]: r["color"] for r in rows}

    def set_highlight(self, book_id, chapter, verse, color):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        color = (color or "").strip().lower()
        if not color or color == "none" or color not in HIGHLIGHT_COLORS:
            self._con.execute(
                "DELETE FROM highlights WHERE book_id=? AND chapter=? AND verse=?",
                (book_id, chapter, verse),
            )
        else:
            self._con.execute(
                "INSERT INTO highlights (book_id, chapter, verse, color, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(book_id, chapter, verse) DO UPDATE SET "
                "color=excluded.color, updated_at=excluded.updated_at",
                (book_id, chapter, verse, color, now),
            )
        self._con.commit()
        return self.get_highlights_for_chapter(book_id, chapter)

    # ---------------------------------------------- partial-verse highlights
    def get_text_highlights_for_chapter(self, book_id, chapter):
        rows = self._con.execute(
            "SELECT id, verse, tcode, start_off, end_off, color, snippet "
            "FROM text_highlights WHERE book_id=? AND chapter=? "
            "ORDER BY verse, start_off",
            (book_id, chapter),
        ).fetchall()
        return [
            {"id": r["id"], "verse": r["verse"], "code": r["tcode"],
             "start": r["start_off"], "end": r["end_off"],
             "color": r["color"], "text": r["snippet"]}
            for r in rows
        ]

    def apply_text_highlights(self, book_id, chapter, tcode, segments, color):
        """Paint (or, for color "none", erase) the given character ranges.

        `segments` is a list of {verse, start, end, text}. Whatever the new
        range overlaps is trimmed away first -- a highlight cut in the middle
        becomes two -- so the newest color always wins and ranges of one
        verse never overlap."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        color = (color or "").strip().lower()
        paint = color in HIGHLIGHT_COLORS
        cur = self._con.cursor()
        for seg in segments or []:
            try:
                verse = int(seg["verse"])
                s, e = int(seg["start"]), int(seg["end"])
            except (KeyError, TypeError, ValueError):
                continue
            text = seg.get("text") or ""
            if s < 0 or e <= s:
                continue
            old = cur.execute(
                "SELECT id, start_off, end_off, color, snippet FROM text_highlights "
                "WHERE book_id=? AND chapter=? AND verse=? AND tcode=? "
                "AND start_off < ? AND end_off > ?",
                (book_id, chapter, verse, tcode, e, s),
            ).fetchall()
            for r in old:
                cur.execute("DELETE FROM text_highlights WHERE id=?", (r["id"],))
                rs, re_, snip = r["start_off"], r["end_off"], r["snippet"] or ""
                if rs < s:                       # keep the part before
                    cur.execute(
                        "INSERT OR REPLACE INTO text_highlights (book_id, chapter, verse, "
                        "tcode, start_off, end_off, color, snippet, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (book_id, chapter, verse, tcode, rs, s, r["color"],
                         snip[:s - rs], now))
                if re_ > e:                      # keep the part after
                    cur.execute(
                        "INSERT OR REPLACE INTO text_highlights (book_id, chapter, verse, "
                        "tcode, start_off, end_off, color, snippet, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (book_id, chapter, verse, tcode, e, re_, r["color"],
                         snip[e - rs:], now))
            if paint:
                cur.execute(
                    "INSERT OR REPLACE INTO text_highlights (book_id, chapter, verse, "
                    "tcode, start_off, end_off, color, snippet, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (book_id, chapter, verse, tcode, s, e, color, text, now))
        self._con.commit()
        return self.get_text_highlights_for_chapter(book_id, chapter)

    # ------------------------------------------------------------- settings
    def get_settings(self):
        rows = self._con.execute("SELECT key, value FROM settings").fetchall()
        settings = dict(DEFAULT_SETTINGS)
        settings.update({r["key"]: r["value"] for r in rows})
        return settings

    def save_setting(self, key, value):
        self._con.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        self._con.commit()
        return self.get_settings()

    # ------------------------------------------------------------- history
    def _record_history(self, book_id, chapter):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self._con.execute(
            "INSERT INTO history (book_id, chapter, visited_at) VALUES (?, ?, ?)",
            (book_id, chapter, now),
        )
        # keep history bounded
        self._con.execute(
            "DELETE FROM history WHERE id NOT IN "
            "(SELECT id FROM history ORDER BY visited_at DESC LIMIT 200)"
        )
        self._con.execute(
            "INSERT INTO settings (key, value) VALUES ('last_book_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(book_id),),
        )
        self._con.execute(
            "INSERT INTO settings (key, value) VALUES ('last_chapter', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(chapter),),
        )
        self._con.commit()

    def get_recent_history(self, limit=15):
        rows = self._con.execute(
            "SELECT h.book_id, h.chapter, MAX(h.visited_at) as visited_at, "
            "bn.name, bn.short_name "
            "FROM history h JOIN book_names bn ON bn.book_id=h.book_id "
            "AND bn.translation_id=? "
            "GROUP BY h.book_id, h.chapter "
            "ORDER BY visited_at DESC LIMIT ?",
            (self._translation_id(), limit),
        ).fetchall()
        return [
            {
                "book_id": r["book_id"],
                "book_name": r["name"],
                "short_name": r["short_name"],
                "chapter": r["chapter"],
                "visited_at": r["visited_at"],
            }
            for r in rows
        ]

    # ------------------------------------------------------- reading plans
    def list_reading_plans(self):
        summaries = reading_plans.list_plans()
        progress = {
            r["plan_id"]: r["n"]
            for r in self._con.execute(
                "SELECT plan_id, COUNT(*) AS n FROM reading_plan_progress "
                "GROUP BY plan_id"
            ).fetchall()
        }
        active = self.get_settings().get("active_reading_plan") or ""
        for s in summaries:
            s["days_done"] = progress.get(s["id"], 0)
            s["active"] = s["id"] == active
            streak = self._plan_streak(s["id"])
            s["current_streak"] = streak["current"]
            s["best_streak"] = streak["best"]
        return summaries

    def _plan_streak(self, plan_id):
        """Current and best consecutive-calendar-day streaks for a plan,
        based on the dates its days were marked done (one completion per
        calendar day is what counts — marking 3 days done in one sitting
        is a streak of 1, which is the honest reading of "streak")."""
        rows = self._con.execute(
            "SELECT done_at FROM reading_plan_progress WHERE plan_id=? "
            "ORDER BY done_at", (plan_id,)
        ).fetchall()
        dates = sorted({
            datetime.datetime.fromisoformat(r["done_at"]).date()
            for r in rows if r["done_at"]
        })
        if not dates:
            return {"current": 0, "best": 0}

        best = cur_run = 1
        for i in range(1, len(dates)):
            if (dates[i] - dates[i - 1]).days == 1:
                cur_run += 1
            else:
                cur_run = 1
            best = max(best, cur_run)

        today = datetime.date.today()
        last = dates[-1]
        gap = (today - last).days
        if gap > 1:
            current = 0  # streak broken — last reading was 2+ days ago
        else:
            # walk backwards from the most recent date counting consecutive days
            current = 1
            for i in range(len(dates) - 1, 0, -1):
                if (dates[i] - dates[i - 1]).days == 1:
                    current += 1
                else:
                    break
        return {"current": current, "best": best}

    def get_reading_plan(self, plan_id):
        plan = reading_plans.get_plan(plan_id)
        if not plan:
            return {"error": "unknown_plan"}
        done_days = {
            r["day"]
            for r in self._con.execute(
                "SELECT day FROM reading_plan_progress WHERE plan_id=?", (plan_id,)
            ).fetchall()
        }
        tid = self._translation_id()
        days = []
        for i, refs in enumerate(plan["readings"]):
            day_no = i + 1
            enriched = []
            for r in refs:
                book = self._book(r["book_id"], tid)
                enriched.append({
                    "book_id": r["book_id"],
                    "chapter": r["chapter"],
                    "book_name": book["name"] if book else "",
                    "short_name": book["short_name"] if book else "",
                })
            days.append({"day": day_no, "readings": enriched, "done": day_no in done_days})
        streak = self._plan_streak(plan_id)
        return {
            "id": plan["id"],
            "name": plan["name"],
            "description": plan["description"],
            "days": days,
            "days_done": len(done_days),
            "current_streak": streak["current"],
            "best_streak": streak["best"],
        }

    def _plan_started_date(self, plan_id):
        """The calendar date this plan's pace is measured from, so a daily
        reminder can tell whether the person is on schedule or has fallen
        behind. Stored once per plan (not reset by switching plans back and
        forth) under its own settings key. For a plan that already has
        progress from before this feature existed, backdate to its
        earliest completion instead of "today" — otherwise upgrading the
        app would instantly and wrongly flag someone as behind."""
        key = f"reading_plan_started:{plan_id}"
        stored = self.get_settings().get(key)
        if stored:
            try:
                return datetime.date.fromisoformat(stored)
            except ValueError:
                pass
        row = self._con.execute(
            "SELECT MIN(done_at) AS d FROM reading_plan_progress WHERE plan_id=?",
            (plan_id,),
        ).fetchone()
        start = (datetime.datetime.fromisoformat(row["d"]).date()
                 if row and row["d"] else datetime.date.today())
        self.save_setting(key, start.isoformat())
        return start

    def set_active_reading_plan(self, plan_id):
        self.save_setting("active_reading_plan", plan_id or "")
        if plan_id:
            self._plan_started_date(plan_id)  # initialize pace tracking now
        return {"ok": True}

    def reminder_content(self):
        """What a daily reminder should say right now: the active reading
        plan's next reading(s) if there is one and it isn't finished,
        otherwise today's verse of the day. Returns None only if there's
        genuinely nothing to show (no verse of the day available at all).

        If the person has fallen behind the plan's pace (missed a day or
        more), this bundles the overdue day(s) together with today's into
        one combined reminder instead of silently showing just the single
        oldest unread day forever — so a missed day is surfaced, not
        quietly absorbed. The catch-up list is capped at 5 days so someone
        who has been away for a month still gets a readable notification,
        with a "+N more days" note for the rest.
        """
        CATCH_UP_CAP = 5
        active = self.get_settings().get("active_reading_plan") or ""
        if active:
            plan = self.get_reading_plan(active)
            if not plan.get("error"):
                undone = [d for d in plan["days"] if not d["done"]]
                if undone:
                    total_days = len(plan["days"])
                    start = self._plan_started_date(active)
                    elapsed = (datetime.date.today() - start).days
                    expected_day = min(elapsed + 1, total_days)
                    behind = max(0, expected_day - undone[0]["day"])

                    if behind > 0:
                        catch_up = undone[: min(behind + 1, CATCH_UP_CAP)]
                        per_day = [
                            "ቀን {}: {}".format(
                                d["day"],
                                " · ".join(
                                    f"{(r['short_name'] or r['book_name'])} {r['chapter']}"
                                    for r in d["readings"]
                                ),
                            )
                            for d in catch_up
                        ]
                        day_span = (f"{catch_up[0]['day']}–{catch_up[-1]['day']}"
                                    if len(catch_up) > 1 else str(catch_up[0]["day"]))
                        message = "  |  ".join(per_day)
                        remaining = len(undone) - len(catch_up)
                        if remaining > 0:
                            message += f"  (+{remaining} ተጨማሪ ቀናት ቀርተዋል)"
                        first_readings = catch_up[0]["readings"]
                        return {
                            "kind": "plan_catchup",
                            "title": f"{plan['name']} — ያመለጡት ንባብ (ቀን {day_span})",
                            "message": message,
                            "book_id": first_readings[0]["book_id"] if first_readings else None,
                            "chapter": first_readings[0]["chapter"] if first_readings else None,
                        }

                    next_day = undone[0]
                    refs = " · ".join(
                        f"{(r['short_name'] or r['book_name'])} {r['chapter']}"
                        for r in next_day["readings"]
                    )
                    return {
                        "kind": "plan",
                        "title": f"{plan['name']} — ቀን {next_day['day']}",
                        "message": refs,
                        "book_id": next_day["readings"][0]["book_id"] if next_day["readings"] else None,
                        "chapter": next_day["readings"][0]["chapter"] if next_day["readings"] else None,
                    }
                # every day is marked done — fall through to verse of the day
        v = self.verse_of_day()
        if not v:
            return None
        return {
            "kind": "votd",
            "title": "የዕለቱ ቃል",
            "message": f"{v['short_name']} {v['chapter']}:{v['verse']} — "
                       f"{(v['text'] or '').replace(chr(10), ' ').strip()[:140]}",
            "book_id": v["book_id"],
            "chapter": v["chapter"],
        }

    def mark_reading_day(self, plan_id, day, done):
        if done:
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            self._con.execute(
                "INSERT OR IGNORE INTO reading_plan_progress (plan_id, day, done_at) "
                "VALUES (?, ?, ?)",
                (plan_id, int(day), now),
            )
        else:
            self._con.execute(
                "DELETE FROM reading_plan_progress WHERE plan_id=? AND day=?",
                (plan_id, int(day)),
            )
        self._con.commit()
        return self.get_reading_plan(plan_id)

    def reset_reading_plan(self, plan_id):
        """Start a plan over: forget every day marked done, and restart the
        pace clock (the daily reminder measures \"behind schedule\" from the
        plan's start date, so without this a reset plan would instantly look
        weeks behind). The plan stays the active one. Nothing else -- notes,
        bookmarks, other plans -- is touched."""
        if not reading_plans.get_plan(plan_id):
            return {"error": "unknown_plan"}
        self._con.execute("DELETE FROM reading_plan_progress WHERE plan_id=?", (plan_id,))
        self._con.commit()
        self.save_setting(f"reading_plan_started:{plan_id}",
                          datetime.date.today().isoformat())
        return self.get_reading_plan(plan_id)

    # --------------------------------------------------- backup / restore
    def export_user_data(self):
        """Everything a person would be upset to lose on reinstall: bookmarks,
        notes, highlights, reading-plan progress and settings. Never includes
        Bible text itself (that comes back with the app / a re-import)."""
        def rows(sql):
            return [dict(r) for r in self._con.execute(sql).fetchall()]

        return {
            "format": "amharic-bible-app-backup",
            "version": 1,
            "exported_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "bookmarks": rows(
                "SELECT book_id, chapter, verse, created_at, tags FROM bookmarks"),
            "notes": rows(
                "SELECT book_id, chapter, verse, content, updated_at FROM notes"),
            "highlights": rows(
                "SELECT book_id, chapter, verse, color, updated_at FROM highlights"),
            "text_highlights": rows(
                "SELECT book_id, chapter, verse, tcode, start_off, end_off, color, "
                "snippet, updated_at FROM text_highlights"),
            "reading_plan_progress": rows(
                "SELECT plan_id, day, done_at FROM reading_plan_progress"),
            "settings": rows("SELECT key, value FROM settings"),
        }

    def import_user_data(self, payload):
        """Merge a backup produced by export_user_data back in. Existing
        rows win on conflict for bookmarks/highlights/progress (INSERT OR
        IGNORE keeps whatever is already there); notes/settings from the
        backup overwrite, since a restored note is presumably the one you
        want to keep."""
        if not isinstance(payload, dict) or payload.get("format") != "amharic-bible-app-backup":
            return {"ok": False, "error": "not_a_backup_file"}

        counts = {"bookmarks": 0, "notes": 0, "highlights": 0, "text_highlights": 0,
                  "reading_plan_progress": 0, "settings": 0}
        cur = self._con.cursor()
        try:
            for b in payload.get("bookmarks", []):
                tags_json = b.get("tags")
                if isinstance(tags_json, list):
                    tags_json = json.dumps(tags_json, ensure_ascii=False)
                elif not isinstance(tags_json, str):
                    tags_json = "[]"
                cur.execute(
                    "INSERT OR IGNORE INTO bookmarks (book_id, chapter, verse, created_at, tags) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (b["book_id"], b["chapter"], b["verse"],
                     b.get("created_at") or datetime.datetime.now(datetime.timezone.utc).isoformat(),
                     tags_json))
                counts["bookmarks"] += cur.rowcount > 0

            for n in payload.get("notes", []):
                if not (n.get("content") or "").strip():
                    continue
                cur.execute(
                    "INSERT INTO notes (book_id, chapter, verse, content, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(book_id, chapter, verse) "
                    "DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at",
                    (n["book_id"], n["chapter"], n["verse"], n["content"],
                     n.get("updated_at") or datetime.datetime.now(datetime.timezone.utc).isoformat()))
                counts["notes"] += 1

            for h in payload.get("highlights", []):
                color = (h.get("color") or "").strip().lower()
                if color not in HIGHLIGHT_COLORS:
                    continue
                cur.execute(
                    "INSERT INTO highlights (book_id, chapter, verse, color, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(book_id, chapter, verse) "
                    "DO UPDATE SET color=excluded.color, updated_at=excluded.updated_at",
                    (h["book_id"], h["chapter"], h["verse"], color,
                     h.get("updated_at") or datetime.datetime.now(datetime.timezone.utc).isoformat()))
                counts["highlights"] += 1

            for t in payload.get("text_highlights", []):
                color = (t.get("color") or "").strip().lower()
                if color not in HIGHLIGHT_COLORS or not t.get("tcode"):
                    continue
                cur.execute(
                    "INSERT OR IGNORE INTO text_highlights (book_id, chapter, verse, tcode, "
                    "start_off, end_off, color, snippet, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (t["book_id"], t["chapter"], t["verse"], t["tcode"],
                     t["start_off"], t["end_off"], color, t.get("snippet") or "",
                     t.get("updated_at") or datetime.datetime.now(datetime.timezone.utc).isoformat()))
                counts["text_highlights"] += cur.rowcount > 0

            for p in payload.get("reading_plan_progress", []):
                cur.execute(
                    "INSERT OR IGNORE INTO reading_plan_progress (plan_id, day, done_at) "
                    "VALUES (?, ?, ?)",
                    (p["plan_id"], p["day"],
                     p.get("done_at") or datetime.datetime.now(datetime.timezone.utc).isoformat()))
                counts["reading_plan_progress"] += cur.rowcount > 0

            skip_keys = {"last_book_id", "last_chapter"}  # don't yank the reader elsewhere
            for s in payload.get("settings", []):
                if s.get("key") in skip_keys:
                    continue
                cur.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (s["key"], s["value"]))
                counts["settings"] += 1

            self._con.commit()
        except (sqlite3.DatabaseError, KeyError, TypeError) as exc:
            self._con.rollback()
            return {"ok": False, "error": "invalid_backup", "detail": str(exc)}

        return {"ok": True, "counts": counts}

    # ------------------------------------------------------- translation import
    def import_translation(self, path, name=None, language=None):
        """Import a translation from a USFM zip / folder / file, or from a
        BibleOffline .zbl package, as a new translation."""
        if not os.path.exists(path):
            return {"ok": False, "error": "file_not_found", "path": path}

        base = os.path.basename(path)
        stem = re.sub(r"\.(zip|usfm|sfm|zbl)$", "", base, flags=re.IGNORECASE)
        code = re.sub(r"[^A-Za-z0-9\-]+", "-", stem).strip("-").lower()
        code = re.sub(r"-usfm$", "", code)
        if not code:
            # non-Latin file name (e.g. Amharic): make a stable unique code
            import hashlib
            code = "imported-" + hashlib.md5(
                base.encode("utf-8")).hexdigest()[:6]

        if base.lower().endswith(".zbl"):
            import zbl_importer  # lazy: only needed for .zbl imports
            books, meta = zbl_importer.parse_zbl(path)
            skipped = []
            if not name:
                name = (meta.get("name")
                        or re.sub(r"[-_]?usfm$", "", stem, flags=re.IGNORECASE)
                        or stem)
            description = "Imported from " + base
            if meta.get("copyright"):
                description += " — " + meta["copyright"]
        else:
            books, skipped = usfm_importer.parse_translation(path)
            if not name:
                name = re.sub(r"[-_]?usfm$", "", stem, flags=re.IGNORECASE) or stem
            description = "Imported from " + base
        if not books:
            return {"ok": False, "error": "no_books_found",
                    "detail": "No canonical Bible books were found in this file."}

        con = self._con
        cur = con.cursor()
        row = cur.execute(
            "SELECT id FROM translations WHERE code=?", (code,)).fetchone()
        if row:
            tid = row["id"]
            if not name:
                name = cur.execute(
                    "SELECT name FROM translations WHERE id=?", (tid,)
                ).fetchone()["name"]
        else:
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            cur.execute(
                "INSERT INTO translations (code, name, language, description, "
                "is_builtin, nt_only, imported_at) VALUES (?, ?, ?, ?, 0, ?, ?)",
                (code, name, language or "", description,
                 1 if all(usfm_importer.BOOK_ID[b["code"]] > 39 for b in books) else 0,
                 now))
            tid = cur.lastrowid

        totals = usfm_importer.import_books(con, tid, books,
                                            self._reference_table())
        usfm_importer.rebuild_fts(con)
        con.commit()

        return {
            "ok": True,
            "code": code,
            "name": name,
            "books": totals["books"],
            "verses": totals["verses"],
            "chapters": totals["chapters"],
            "flags": totals["flags"],
            "skipped": len(skipped),
        }

    def delete_translation(self, code):
        row = self._con.execute(
            "SELECT id, is_builtin FROM translations WHERE code=?", (code,)
        ).fetchone()
        if not row:
            return {"ok": False, "error": "unknown_translation"}
        if row["is_builtin"]:
            return {"ok": False, "error": "builtin_protected"}
        tid = row["id"]
        cur = self._con.cursor()
        cur.execute("DELETE FROM verses WHERE translation_id=?", (tid,))
        cur.execute("DELETE FROM book_names WHERE translation_id=?", (tid,))
        cur.execute("DELETE FROM chapter_flags WHERE translation_id=?", (tid,))
        cur.execute("DELETE FROM translations WHERE id=?", (tid,))
        usfm_importer.rebuild_fts(self._con)
        self._con.commit()
        # if the active translation was deleted, fall back to Amharic
        tid_now, code_now, _n = self.current_translation()
        if code_now == code:
            self.set_translation("amh")
        return {"ok": True}

    @staticmethod
    def _reference_table():
        from reference_versification import REFERENCE
        return REFERENCE
