"""
greek_importer.py
-----------------
Imports the two bundled Greek *study* texts into a bible.db connection:

  grc-lxx     — The Old Testament in Greek (Septuagint), Sir Lancelot C. L.
                Brenton's translation (public domain). Plain text, no
                Strong's numbers.
  grc-sblgnt  — The Greek New Testament: SBL Edition (SBLGNT v1.2, 2023).
                © 2010 Society of Biblical Literature and Logos Bible
                Software, released under CC BY 4.0. Every word carries a
                Strong's number in the source USFM ("\\w λέγω|strong="G3004"\\w*").

Both are stored as ordinary built-in translations (so they are readable,
searchable and usable in the parallel view), PLUS — and this is the point —
their per-verse word streams are extracted into two side tables that power
the reader's tap-word Greek concordance popup:

  greek_tokens  one row per verse: the FULL token stream (words + the
                punctuation/spacing chunks between them) as a JSON array of
                strings. Word tokens are stored as "λέγω|G3004" (word with
                Strong's) or plain "λέγω"; punctuation/spacing chunks are
                stored as-is. The popup renders the Greek verse directly
                from this stream.
  greek_words   one row per WORD (no punctuation): the indexed form used by
                concordance queries ("every occurrence of G26 / of φῶς").

Only the 66 canonical books are imported. The Brenton file set uses the
USFM code "DAG" for Daniel (Greek text, Theodotion); it is remapped onto
the canonical DAN so the book is usable in the reader. Its chapter 3
follows the LXX numbering (the Prayer of Azariah and the Hymn of the Three
Young Men sit inside Dan 3:24-90), and the Psalms count the superscription
as verse 1 — both are properties of the LXX text itself, not import bugs.

This module has no GUI dependency: build_greek.py calls import_greek_resources()
against data/bible.db, and build_database.py calls the same function so a
full rebuild keeps the Greek texts.
"""
import json
import os
import re
import sqlite3

import usfm_importer

# Brenton uses a couple of non-canonical USFM codes for canonical books.
CODE_REMAP = {"DAG": "DAN"}

# Sub-directory names under data/usfm/
SBLGNT_DIR = "grcsbl"
LXX_DIR = "grcbrent"

GREEK_NT_CODE = "grc-sblgnt"
GREEK_OT_CODE = "grc-lxx"

GREEK_TRANSLATIONS = (
    {
        "code": GREEK_OT_CODE,
        "name": "Septuagint (Brenton)",
        "language": "Greek (Koine)",
        "description": "The Old Testament in Greek: the Septuagint, "
                       "translated by Sir Lancelot C. L. Brenton (public "
                       "domain). Bundled for word studies — tap any word "
                       "in a verse to see the Greek text and concordance.",
        "nt_only": 0,
        "dir": LXX_DIR,
        "order": 0,
    },
    {
        "code": GREEK_NT_CODE,
        "name": "SBL Greek New Testament",
        "language": "Greek (Koine)",
        "description": "The Greek New Testament: SBL Edition (SBLGNT), "
                       "© 2010 Society of Biblical Literature and Logos Bible "
                       "Software, CC BY 4.0. Bundled for word studies — every "
                       "word carries a Strong's number for the concordance.",
        "nt_only": 1,
        "dir": SBLGNT_DIR,
        "order": 1,
    },
)

# --------------------------------------------------------------------- #
# Token extraction
# --------------------------------------------------------------------- #

# Word characters for Greek tokens: basic + extended Greek blocks, the
# apostrophe-like marks used inside words (κατʼ, καθʼ ὅ) and the combining
# diacritics (breathings, accents, iota subscript). Deliberately NOT \w —
# Python's \w excludes combining marks, which would split every accented
# word at its first vowel.
_WORD_CHARS = (
    "A-Za-z"
    "\u0370-\u03ff"     # Greek and Coptic
    "\u1f00-\u1fff"     # Greek Extended (precomposed polytonic vowels)
    "\u2018\u2019"      # curly quotes used as apostrophes in some sources
    "\u02bc\u02bd"      # modifier letter apostrophe / turned comma
    "\u0300-\u036f"     # combining diacritical marks
)
WORD_TOKEN_RE = re.compile("[" + _WORD_CHARS + "]+")

# \w word|strong="G1234"\w*   — the SBLGNT word markup. The lemma/other
# attributes, when present, sit between the word and the strong number and
# are stripped afterwards. The strong number is optional so the same regex
# also catches plain \w word\w* tokens.
W_TOKEN_RE = re.compile(
    r'\\w\s+([^\\]+?)\s*(?:\|strong="G(\d+)")?\s*\\w\*')

# Note/words-of-Jesus sentinel tokens inserted by the standard pipeline —
# stripped from the popup's token stream (the study popup doesn't render
# footnote markers; the verse text row keeps them for the reader pane).
SENTINEL_RE = re.compile(r"\{\{(?:fn|xr)\d+\}\}|\{\{wj\}\}|\{\{/wj\}\}")

# Editorial sigla used by the SBLGNT critical text (⸀ ⸂ ⸃ …): stripped.
SIGLA_RE = re.compile("[\u2e00-\u2e1f]")

# Residual USFM markers inside a verse's raw span (\p \add \nd \wj \qs …).
RESIDUAL_MARKER_RE = re.compile(r"\\[a-zA-Z0-9+]+\*?")

# Verse/chapter boundaries for the raw scan.
_CHAPTER_NUM_RE = re.compile(r"\\c\s+(\d+)")
_VERSE_NUM_RE = re.compile(r"\\v\s+(\d+)(?:-(\d+))?")


def _normalize_strong(digits):
    """'0976' -> 'G976' (Strong's numbers are conventionally unpadded)."""
    try:
        return "G" + str(int(digits))
    except (TypeError, ValueError):
        return None


def _clean_gap(chunk):
    """Turn the raw text between \\w tokens into a displayable chunk: strip
    leftover markers/sigla/note-sentinels and collapse whitespace. Returns
    '' if nothing displayable remains."""
    chunk = SENTINEL_RE.sub(" ", chunk)
    chunk = usfm_importer.ATTRIB_RE.sub("", chunk)
    chunk = RESIDUAL_MARKER_RE.sub(" ", chunk)
    chunk = SIGLA_RE.sub("", chunk)
    chunk = re.sub(r"[ \t]+", " ", chunk)
    return chunk.strip(" ")


def extract_verse_tokens(raw_verse_text):
    """One verse's raw USFM content -> ordered token stream.

    Returns a list of strings: word tokens ("λέγω|G3004" or "λέγω") and
    display chunks (spaces, punctuation) in original order. The stream is
    what the popup renders; the word tokens alone feed greek_words.
    """
    stream = []

    def emit_gap(chunk):
        chunk = _clean_gap(chunk)
        if not chunk:
            return
        last = 0
        for m in WORD_TOKEN_RE.finditer(chunk):
            if m.start() > last:
                stream.append(chunk[last:m.start()])
            stream.append(m.group(0))
            last = m.end()
        if last < len(chunk):
            stream.append(chunk[last:])

    pos = 0
    for m in W_TOKEN_RE.finditer(raw_verse_text):
        emit_gap(raw_verse_text[pos:m.start()])
        pos = m.end()
        word_part = usfm_importer.ATTRIB_RE.sub("", m.group(1))
        word_part = SIGLA_RE.sub("", word_part)
        strong = _normalize_strong(m.group(2)) if m.group(2) else None
        words = WORD_TOKEN_RE.findall(word_part)
        if not words:
            continue
        for w in words:
            stream.append(f"{w}|{strong}" if strong else w)
    emit_gap(raw_verse_text[pos:])
    return stream


def extract_greek_words(stream):
    """Token stream -> [(pos, word, strong_or_None), ...] for greek_words."""
    words = []
    for tok in stream:
        m = re.match(r"^(.+)\|([GH]\d{1,5})$", tok)
        if m:
            words.append((m.group(1), m.group(2)))
        elif WORD_TOKEN_RE.fullmatch(tok):
            words.append((tok, None))
    return [(i, w, s) for i, (w, s) in enumerate(words)]


def _merge_duplicate_verses(book):
    """Brenton's USFM edition repeats a verse number whenever an LXX verse
    is printed in several chunks (Jos 9:2 appears 7 times, 1Ki 2:35 15
    times, …). The verses table holds one row per (chapter, verse), so
    merge those chunks: texts join with a space, verse_end extends, and
    footnote/xref sentinel indices are re-keyed so they still point at the
    right note after concatenation."""
    fn_open, fn_close = usfm_importer.FOOTNOTE_OPEN, usfm_importer.FOOTNOTE_CLOSE
    xr_open, xr_close = usfm_importer.XREF_OPEN, usfm_importer.XREF_CLOSE

    def rekey(text, kind, offset):
        if not text or offset == 0:
            return text
        open_s = fn_open if kind == "fn" else xr_open
        return re.sub(
            re.escape(open_s) + r"(\d+)" + re.escape(fn_close),
            lambda m: f"{open_s}{int(m.group(1)) + offset}{fn_close}",
            text)

    for ch in book["chapters"]:
        merged, order = {}, []
        for v in ch["verses"]:
            n = v["verse"]
            if n not in merged:
                merged[n] = {
                    "verse": n,
                    "verse_end": v.get("verse_end"),
                    "text": v.get("text") or "",
                    "footnotes": list(v.get("footnotes") or []),
                    "xrefs": list(v.get("xrefs") or []),
                }
                order.append(n)
                continue
            m = merged[n]
            t = (v.get("text") or "").strip()
            fn_off = len(m["footnotes"])
            xr_off = len(m["xrefs"])
            if t:
                t = rekey(rekey(t, "fn", fn_off), "xr", xr_off)
                base = m["text"].rstrip()
                m["text"] = (base + " " + t) if base else t
            m["footnotes"] += list(v.get("footnotes") or [])
            m["xrefs"] += list(v.get("xrefs") or [])
            end = v.get("verse_end")
            if end:
                m["verse_end"] = max(m["verse_end"] or n, end)
        ch["verses"] = [merged[n] for n in order]


def parse_greek_book(text):
    """Parse one Greek USFM document.

    Returns the standard usfm_importer.parse_usfm() dict, with two additions:
      - the book code may be remapped (DAG -> DAN);
      - "raw_tokens" maps (chapter, verse_start) -> token stream, extracted
        with a small dedicated scan of the raw file (the standard pipeline
        strips the \\w attributes, which carry the Strong's numbers).
    """
    parsed = usfm_importer.parse_usfm(text)
    parsed["code"] = CODE_REMAP.get(parsed["code"], parsed["code"])
    _merge_duplicate_verses(parsed)

    # Drop note blocks so they can't confuse the boundary scan, then walk
    # the file tracking the chapter/verse each \v belongs to. Everything
    # between one \v and the next \c/\v is that verse's raw content.
    body, _fns, _xrs = usfm_importer._extract_notes(text)

    markers = []
    for m in _CHAPTER_NUM_RE.finditer(body):
        markers.append((m.start(), "c", int(m.group(1))))
    for m in _VERSE_NUM_RE.finditer(body):
        markers.append((m.start(), "v", int(m.group(1))))
    markers.sort()

    # Slice BETWEEN marker starts: everything from one \v to the next
    # \c/\v marker is that verse's raw content. A repeated verse number
    # (Brenton's chunked verses) accumulates into one segment.
    raw_tokens = {}
    chapter = None
    for i, (pos, kind, num) in enumerate(markers):
        end = markers[i + 1][0] if i + 1 < len(markers) else len(body)
        segment = body[pos:end]
        if kind == "c":
            chapter = num
        elif kind == "v":
            seg = segment[len(_VERSE_NUM_RE.match(segment).group(0)):]
            seg = re.sub(r"\s+", " ", seg).strip()
            if chapter is not None and seg:
                prev = raw_tokens.get((chapter, num))
                raw_tokens[(chapter, num)] = (prev + " " + seg) if prev else seg

    tokens = {}
    for (ch, vs), seg in raw_tokens.items():
        stream = extract_verse_tokens(seg)
        if any(WORD_TOKEN_RE.fullmatch(t) or "|" in t for t in stream):
            tokens[(ch, vs)] = stream
    parsed["raw_tokens"] = tokens
    return parsed


def parse_greek_translation(source_dir):
    """Parse every USFM file in a folder; keep canonical books only."""
    books, skipped = {}, []
    for name, text in usfm_importer.iter_usfm_sources(source_dir):
        parsed = parse_greek_book(text)
        code = parsed["code"]
        if code not in usfm_importer.BOOK_ID or code in books:
            skipped.append(name)
            continue
        books[code] = parsed
    return list(books.values()), skipped


# --------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------- #

GREEK_SCHEMA = """
CREATE TABLE IF NOT EXISTS greek_tokens (
    translation_id INTEGER NOT NULL,
    book_id INTEGER NOT NULL,
    chapter INTEGER NOT NULL,
    verse INTEGER NOT NULL,
    tokens TEXT NOT NULL,
    PRIMARY KEY (translation_id, book_id, chapter, verse)
);
CREATE TABLE IF NOT EXISTS greek_words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    translation_id INTEGER NOT NULL,
    book_id INTEGER NOT NULL,
    chapter INTEGER NOT NULL,
    verse INTEGER NOT NULL,
    pos INTEGER NOT NULL,
    word TEXT NOT NULL,
    strong TEXT,
    UNIQUE (translation_id, book_id, chapter, verse, pos)
);
CREATE INDEX IF NOT EXISTS idx_greek_words_strong
    ON greek_words (translation_id, strong);
CREATE INDEX IF NOT EXISTS idx_greek_words_word
    ON greek_words (translation_id, word);
CREATE INDEX IF NOT EXISTS idx_greek_words_chapter
    ON greek_words (translation_id, book_id, chapter);
"""


def ensure_greek_tables(con):
    """Create the side tables if missing (idempotent; also runs against
    older live databases at app startup so the refresh copy can't fail)."""
    con.executescript(GREEK_SCHEMA)


def _translation_id_for(con, code):
    row = con.execute(
        "SELECT id FROM translations WHERE code=?", (code,)).fetchone()
    return row[0] if row else None


def import_greek_resources(con, data_dir, reference=None):
    """Import both Greek texts into `con` (a bible.db connection).

    Idempotent: existing grc-* translation rows (and their verses /
    greek_tokens / greek_words) are replaced. Only canonical books are
    imported; `reference` is the standard versification table used to flag
    short chapters, exactly as for ordinary translations.
    """
    ensure_greek_tables(con)
    cur = con.cursor()

    for spec in GREEK_TRANSLATIONS:
        old = _translation_id_for(con, spec["code"])
        if old:
            cur.execute("DELETE FROM greek_words WHERE translation_id=?", (old,))
            cur.execute("DELETE FROM greek_tokens WHERE translation_id=?", (old,))
            cur.execute("DELETE FROM verses WHERE translation_id=?", (old,))
            cur.execute("DELETE FROM book_names WHERE translation_id=?", (old,))
            cur.execute("DELETE FROM chapter_flags WHERE translation_id=?", (old,))
            cur.execute("DELETE FROM translations WHERE id=?", (old,))

    summary = {}
    for spec in GREEK_TRANSLATIONS:
        source_dir = os.path.join(data_dir, "usfm", spec["dir"])
        if not os.path.isdir(source_dir):
            summary[spec["code"]] = {"error": "missing_source", "dir": source_dir}
            continue
        books, skipped = parse_greek_translation(source_dir)
        now = _utcnow()
        cur.execute(
            "INSERT INTO translations (code, name, language, description, "
            "is_builtin, nt_only, imported_at) VALUES (?, ?, ?, ?, 1, ?, ?)",
            (spec["code"], spec["name"], spec["language"],
             spec["description"], spec["nt_only"], now))
        tid = cur.lastrowid

        totals = usfm_importer.import_books(con, tid, books, reference)

        token_rows, word_rows = [], []
        for book in books:
            book_id = usfm_importer.BOOK_ID[book["code"]]
            for (ch, vs), stream in book["raw_tokens"].items():
                token_rows.append((tid, book_id, ch, vs,
                                   json.dumps(stream, ensure_ascii=False)))
                for pos, word, strong in extract_greek_words(stream):
                    word_rows.append((tid, book_id, ch, vs, pos, word, strong))
        cur.executemany(
            "INSERT OR REPLACE INTO greek_tokens "
            "(translation_id, book_id, chapter, verse, tokens) "
            "VALUES (?, ?, ?, ?, ?)", token_rows)
        cur.executemany(
            "INSERT OR REPLACE INTO greek_words "
            "(translation_id, book_id, chapter, verse, pos, word, strong) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", word_rows)

        summary[spec["code"]] = {
            "books": totals["books"],
            "verses": totals["verses"],
            "flags": totals["flags"],
            "token_verses": len(token_rows),
            "words": len(word_rows),
            "skipped": len(skipped),
        }
        con.commit()
    return summary


def _utcnow():
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat()
