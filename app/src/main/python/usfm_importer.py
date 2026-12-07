"""
usfm_importer.py
----------------
Parses USFM 3.x scripture files (.usfm) and imports them into the app's
multi-translation SQLite database.

A USFM file is line-oriented markup. The markers this module cares about:

    \\id MAT        book code (canonical 66 codes are accepted)
    \\h / \\toc1..3 / \\mt1  book titles (used for display names)
    \\c N           chapter start
    \\v N  /  \\v N-M   verse text follows (ranges are kept as one entry
                       with verse_end filled in)

Everything else falls into three buckets:

  * paragraph markers (\\p, \\q1, \\b, \\m, ...) -> stored as a leading "\\n"
    on the verse text so the reader can show a paragraph break
  * inline formatting (\\w ..\\w*, \\add, \\nd, \\wj, ...) -> the inner text
    is kept, markers and attributes (|strong="H123") are dropped
  * metadata / headings (\\s1, \\d, \\ms, \\mr, \\sp, \\toc, \\h, ...) and
    footnotes / cross-references (\\f ..\\f*, \\x ..\\x*) -> removed

This module is pure-Python with no GUI dependency.
"""

import os
import re
import sqlite3
import zipfile

# --------------------------------------------------------------------------- #
# Legacy Private-Use-Area characters -> modern Unicode.                       #
# --------------------------------------------------------------------------- #
# Some minority-language USFM exports (notably Gamo/Gofa/Dawro Bible projects
# produced with older Paratext/Keyman keyboards) still encode a handful of
# language-specific consonants in the Private Use Area, because those
# consonants didn't have real Unicode codepoints yet when the keyboard/font
# was built. Unicode 6.0 (2010) later added proper codepoints for exactly
# these sounds in the "Ethiopic Extended-A" block (U+AB00-AB2F, explicitly
# reserved for Gamo-Gofa-Dawro, Basketo and Gumuz). Text still tagged with
# the old PUA codes renders as blank gaps in any standards-compliant font
# (including the ones bundled with this app), because those PUA slots were
# never publicly standardised or shipped in any font people actually have.
#
# The mapping below was reverse-engineered from a real Gamo (gmve) USFM
# export: each of the three 6-slot legacy PUA runs lines up, in the same
# order and with plausible relative frequency, with one of the three 6-glyph
# consonant families Unicode assigned in Ethiopic Extended-A. Remapping them
# turns the blank gaps into the correct Gamo letters using fonts already
# bundled with this app (no extra font needed).
LEGACY_PUA_TO_UNICODE = {
    # "Tth" series (retroflex t)
    0xE231: 0xAB01, 0xE232: 0xAB02, 0xE233: 0xAB03,
    0xE234: 0xAB04, 0xE235: 0xAB05, 0xE236: 0xAB06,
    # "Ddh" series (retroflex/implosive d) — rare in the sample corpus
    0xE2D9: 0xAB09, 0xE2DA: 0xAB0A, 0xE2DB: 0xAB0B,
    0xE2DC: 0xAB0C, 0xE2DD: 0xAB0D, 0xE2DE: 0xAB0E,
    # "Dz" series (voiced alveolar affricate)
    0xE2F9: 0xAB11, 0xE2FA: 0xAB12, 0xE2FB: 0xAB13,
    0xE2FC: 0xAB14, 0xE2FD: 0xAB15, 0xE2FE: 0xAB16,
}
_LEGACY_PUA_TABLE = str.maketrans(
    {chr(k): chr(v) for k, v in LEGACY_PUA_TO_UNICODE.items()}
)


def normalize_legacy_pua(text):
    """No-op for any text that doesn't contain these specific legacy
    codepoints (i.e. every language except old Gamo/Gofa/Dawro exports),
    so it's safe to run unconditionally on every import."""
    return text.translate(_LEGACY_PUA_TABLE)


HERE = os.path.dirname(os.path.abspath(__file__))

# --------------------------------------------------------------------------- #
# Canonical Protestant canon, in book_order (id 1..66).                        #
# --------------------------------------------------------------------------- #
BOOK_CODES = [
    "GEN", "EXO", "LEV", "NUM", "DEU", "JOS", "JDG", "RUT", "1SA", "2SA",
    "1KI", "2KI", "1CH", "2CH", "EZR", "NEH", "EST", "JOB", "PSA", "PRO",
    "ECC", "SNG", "ISA", "JER", "LAM", "EZK", "DAN", "HOS", "JOL", "AMO",
    "OBA", "JON", "MIC", "NAM", "HAB", "ZEP", "HAG", "ZEC", "MAL",
    "MAT", "MRK", "LUK", "JHN", "ACT", "ROM", "1CO", "2CO", "GAL", "EPH",
    "PHP", "COL", "1TH", "2TH", "1TI", "2TI", "TIT", "PHM", "HEB", "JAS",
    "1PE", "2PE", "1JN", "2JN", "3JN", "JUD", "REV",
]
BOOK_ID = {code: i + 1 for i, code in enumerate(BOOK_CODES)}

# English short sidebar labels for imported translations (toc3 fallback).
ENGLISH_SHORT = [
    "Gen", "Exo", "Lev", "Num", "Deu", "Jos", "Jdg", "Rut", "1Sa", "2Sa",
    "1Ki", "2Ki", "1Ch", "2Ch", "Ezr", "Neh", "Est", "Job", "Psa", "Pro",
    "Ecc", "Sng", "Isa", "Jer", "Lam", "Ezk", "Dan", "Hos", "Jol", "Amo",
    "Oba", "Jon", "Mic", "Nam", "Hab", "Zep", "Hag", "Zec", "Mal",
    "Mat", "Mrk", "Luk", "Jhn", "Act", "Rom", "1Co", "2Co", "Gal", "Eph",
    "Php", "Col", "1Th", "2Th", "1Ti", "2Ti", "Tit", "Phm", "Heb", "Jas",
    "1Pe", "2Pe", "1Jn", "2Jn", "3Jn", "Jud", "Rev",
]

# USFM markers that open a new paragraph / poetic line. Text stored for the
# verse in effect gets a "\\n" prefix so the UI can render a visual break.
PARA_MARKERS = {
    "p", "m", "b", "mi", "nb", "pi", "pi1", "pi2", "pc", "pr", "pm", "pmo",
    "pmc", "pmr", "q", "q1", "q2", "q3", "q4", "qc", "qr", "qd",
    "li", "li1", "li2", "li3", "lim", "lim1", "ili", "ili1", "im", "imi",
    "cls", "tr", "th", "thr", "tc", "tcr",
}

# USFM markers whose *content* is metadata (headings, titles, notes): swallow
# the text that follows until the next marker token.
SWALLOW_MARKERS = {
    "id", "ide", "usfm", "sts", "h", "h1", "h2", "h3",
    "toc1", "toc2", "toc3", "toca1", "toca2", "toca3",
    "mt", "mt1", "mt2", "mt3", "mte", "mte1", "mte2",
    "ms", "ms1", "ms2", "ms3", "mr", "s", "s1", "s2", "s3", "sr", "r",
    "sp", "sd", "sd1", "sd2", "d", "fl", "fm", "fk", "fv", "fr", "ft",
    "fqa", "fq", "f", "fe", "xo", "x", "xt", "xk", "xq", "xop", "cl", "cd",
    "cr", "cp", "ca", "va", "vp", "fig", "jmp", "k1", "kt",
}

MARKER_RE = re.compile(r"\\([a-zA-Z0-9+]+)(\*)?")
ATTRIB_RE = re.compile(r"\|[^ \t\n\r]*")
VERSE_RE = re.compile(r"^(\d+)(?:-(\d+))?$")

# Image blocks are dropped entirely; footnotes and cross-references are
# *extracted* (see _extract_notes) rather than dropped, so they can be
# surfaced in the reader as study notes / linked references.
BLOCK_REMOVE_RE = [
    re.compile(r"\\fig\s+.*?\\fig\*", re.DOTALL),
]

# Footnote / cross-reference blocks, captured whole (inner content in group 1)
# so their text can be pulled out before the general tokenizer runs.
FOOTNOTE_BLOCK_RE = re.compile(r"\\f\s+(.*?)\\f\*", re.DOTALL)
XREF_BLOCK_RE = re.compile(r"\\x\s+(.*?)\\x\*", re.DOTALL)
STRAY_F_CLOSE_RE = re.compile(r"\\f\*")
STRAY_X_CLOSE_RE = re.compile(r"\\x\*")

# Sentinel tokens used to thread footnote/cross-reference/red-letter markup
# through the plain-text verse pipeline below. The frontend turns these
# back into clickable superscripts / colored spans at render time.
#
# Deliberately plain, visible ASCII (not Unicode Private-Use-Area
# characters, which an earlier version of this code used). PUA characters
# are invisible by design, which means if *anything* in the round trip from
# this database, through the Python<->JS bridge, to the browser DOM ever
# mishandles or strips them (a text filter, an antivirus/DLP hook, a font
# fallback edge case, a quirky WebView2 build), the failure is silent:
# the marker and everything after it just vanishes with no trace. Plain
# ASCII text can't be "invisible" in the same way, and is far less likely
# to be touched by any of those layers in the first place. Worst case if
# something ever does go wrong, you'd see literal "{{fn0}}" in the text
# instead of losing content — a loud, debuggable failure instead of a
# silent one.
FOOTNOTE_OPEN, FOOTNOTE_CLOSE = "{{fn", "}}"
XREF_OPEN, XREF_CLOSE = "{{xr", "}}"
WJ_OPEN, WJ_CLOSE = "{{wj}}", "{{/wj}}"

_FOOTNOTE_TOKEN_RE = re.compile(re.escape(FOOTNOTE_OPEN) + r"(\d+)" + re.escape(FOOTNOTE_CLOSE))
_XREF_TOKEN_RE = re.compile(re.escape(XREF_OPEN) + r"(\d+)" + re.escape(XREF_CLOSE))

# Used to pull the actual reference text (e.g. "Gen 1:1; Matt 1:1") out of a
# cross-reference's inner USFM, which otherwise leads with an \xo origin
# callout ("1:1: ") that isn't useful to show the reader.
_XT_RE = re.compile(r"\\xt\s+(.*?)(?:\\xt\*|\Z)", re.DOTALL)
_INNER_MARKER_RE = re.compile(r"\\[a-zA-Z0-9+]+\*?\s?")
_LEAD_CALLER_RE = re.compile(r"^[+\-\u2014a-zA-Z0-9]{1,3}\s+")


def _strip_inner_markers(s):
    s = ATTRIB_RE.sub("", s)
    s = _INNER_MARKER_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


_FT_RE = re.compile(r"\\ft\s+(.*?)(?=\\f[a-z]|\Z)", re.DOTALL)


def _footnote_display_text(inner):
    inner = _LEAD_CALLER_RE.sub("", inner.strip(), count=1)
    # Prefer the \ft (footnote text) segment over \fr (origin reference) /
    # \fk (keyword) callouts, which read as noise to an end reader.
    m = _FT_RE.search(inner)
    body = m.group(1) if m else inner
    return _strip_inner_markers(body)


def _xref_display_text(inner):
    m = _XT_RE.search(inner)
    body = m.group(1) if m else inner
    return _strip_inner_markers(body)


def _extract_notes(text):
    """Pull \\f ..\\f* footnotes and \\x ..\\x* cross-references out of the
    raw USFM text, replacing each with a small sentinel token that survives
    the line tokenizer below. Returns (text, footnotes, xrefs) where
    footnotes/xrefs are ordered lists of display strings; a token's digits
    are its index into the matching list."""
    footnotes, xrefs = [], []

    def repl_f(m):
        footnotes.append(_footnote_display_text(m.group(1)))
        return f"{FOOTNOTE_OPEN}{len(footnotes) - 1}{FOOTNOTE_CLOSE}"

    def repl_x(m):
        xrefs.append(_xref_display_text(m.group(1)))
        return f"{XREF_OPEN}{len(xrefs) - 1}{XREF_CLOSE}"

    text = FOOTNOTE_BLOCK_RE.sub(repl_f, text)
    text = XREF_BLOCK_RE.sub(repl_x, text)
    text = STRAY_F_CLOSE_RE.sub("", text)
    text = STRAY_X_CLOSE_RE.sub("", text)
    return text, footnotes, xrefs


def _localize_notes(text, footnotes, xrefs):
    """Re-key the (globally numbered) sentinel tokens that landed in one
    verse's text to a small per-verse list, so the DB only stores what each
    verse actually needs."""
    local_fn, local_xr = [], []

    def repl_f(m):
        gid = int(m.group(1))
        local_fn.append(footnotes[gid] if gid < len(footnotes) else "")
        return f"{FOOTNOTE_OPEN}{len(local_fn) - 1}{FOOTNOTE_CLOSE}"

    def repl_x(m):
        gid = int(m.group(1))
        local_xr.append(xrefs[gid] if gid < len(xrefs) else "")
        return f"{XREF_OPEN}{len(local_xr) - 1}{XREF_CLOSE}"

    text = _FOOTNOTE_TOKEN_RE.sub(repl_f, text)
    text = _XREF_TOKEN_RE.sub(repl_x, text)
    return text, local_fn, local_xr


def _clean_text(chunk):
    """Strip Strong's-number style attributes and normalise whitespace."""
    chunk = ATTRIB_RE.sub("", chunk)
    chunk = chunk.replace("\u00b6", " ")  # literal pilcrows in KJV text
    return re.sub(r"[ \t]+", " ", chunk)

def parse_usfm(text):
    """Parse one USFM document.

    Returns:
        {
          "code": "MAT",
          "title": "የማቴዎስ ወንጌል",
          "short": "ማቴ" | "Mat"  (best-effort),
          "chapters": [ {"chapter": 1, "verses": [{"verse": 1, "verse_end": 3,
                                                   "text": "..."}]}, ... ]
        }
    """
    text = normalize_legacy_pua(text)
    text, footnotes, xrefs = _extract_notes(text)
    for rx in BLOCK_REMOVE_RE:
        text = rx.sub(" ", text)

    book_code = None
    titles = {"toc2": "", "toc1": "", "h": "", "mt1": "", "toc3": ""}

    chapters = []
    cur_chapter_num = None
    cur_verses = None
    cur = None            # verse dict being built
    buf = ""
    swallow = True        # swallow text until first structural marker (\c)
    para_pending = False  # a paragraph marker was seen just before a \v

    NUM_AFTER_C = re.compile(r"\s*(\d+)")
    NUM_AFTER_V = re.compile(r"\s*(\d+(?:-\d+)?)")

    def flush_verse():
        nonlocal cur, buf
        if cur is not None:
            cur["text"] = buf
            cur_verses.append(cur)
        cur = None
        buf = ""

    def flush_chapter():
        nonlocal cur_chapter_num, cur_verses
        flush_verse()
        cur_chapter_num = None
        cur_verses = None

    for line in text.splitlines():
        # Tokenise the line, keeping text runs between markers.
        pos = 0
        for m in MARKER_RE.finditer(line):
            before = line[pos:m.start()]
            if before and not swallow and cur is not None:
                buf += _clean_text(before)
            pos = m.end()

            marker, closer = m.group(1), m.group(2)
            if marker == "wj":
                # Words of Jesus (red-letter text): thread sentinel markers
                # through so the frontend can wrap them in a colored span.
                if not swallow and cur is not None:
                    buf += WJ_CLOSE if closer else WJ_OPEN
                continue
            if closer:  # e.g. \w* \add* — inline closers, text already kept
                continue

            if marker == "id":
                rest = line[pos:].strip()
                book_code = rest.split()[0] if rest else None
                pos = len(line)
                swallow = True
                continue

            if marker in ("toc1", "toc2", "toc3", "h", "mt1"):
                titles[marker] = line[pos:].strip()
                pos = len(line)
                swallow = True
                continue

            if marker == "c":
                mm = NUM_AFTER_C.match(line[pos:])
                if mm:
                    pos += mm.end()
                    ch = int(mm.group(1))
                    flush_chapter()
                    cur_chapter_num = ch
                    cur_verses = []
                    chapters.append({"chapter": ch, "verses": cur_verses})
                swallow = False
                continue

            if marker == "v":
                mm = NUM_AFTER_V.match(line[pos:])
                if mm:
                    pos += mm.end()
                    start = int(mm.group(1).split("-")[0])
                    end = int(mm.group(1).split("-")[1]) if "-" in mm.group(1) else start
                    if cur_chapter_num is not None:
                        flush_verse()
                        cur = {"verse": start,
                               "verse_end": end if end != start else None}
                        buf = "\n" if para_pending else ""
                        para_pending = False
                swallow = False
                continue

            if marker in SWALLOW_MARKERS:
                swallow = True
                continue

            if marker in PARA_MARKERS:
                swallow = False
                if cur is not None:
                    buf += "\n"          # mid-verse break (poetry etc.)
                else:
                    para_pending = True  # break applies to the next verse
                continue

            # anything else (\w, \add, \nd, \wj, \k, \qs, \+w, ...) is transparent
            swallow = False
        tail = line[pos:]
        if tail and not swallow and cur is not None:
            buf += _clean_text(tail)
        if not swallow and cur is not None:
            buf += " "  # line break inside USFM is a soft wrap

    flush_chapter()

    # Clean each verse text: collapse soft-wrap whitespace, keep explicit
    # paragraph sentinels. A leading "\n" means "opens a new paragraph";
    # internal "\n" characters are poetic line breaks.
    for ch in chapters:
        cleaned = []
        for v in ch["verses"]:
            t = v["text"] or ""
            t = re.sub(r" *\n *", "\n", t)
            t = re.sub(r"\n{2,}", "\n", t)
            t = re.sub(r"[ \t]{2,}", " ", t).strip(" \t")
            # no space after an opening quote / bracket (marker-boundary artefact)
            t = re.sub(r"([\u201c\u2018(\[\u00ab])[ ]+", r"\1", t)
            leading_para = t.startswith("\n")
            t = t.lstrip("\n").strip()
            t = ("\n" + t) if (leading_para and t) else t
            t, fn, xr = _localize_notes(t, footnotes, xrefs)
            v["text"] = t
            v["footnotes"] = fn
            v["xrefs"] = xr
            if t:
                cleaned.append(v)
        ch["verses"] = cleaned

    title = titles["toc2"] or titles["h"] or titles["toc1"] or titles["mt1"] or ""
    short = titles["toc3"] or (title[:4] if title else "")
    return {"code": book_code, "title": title, "short": short,
            "chapters": chapters}


# --------------------------------------------------------------------------- #
# File discovery                                                              #
# --------------------------------------------------------------------------- #

def iter_usfm_sources(source):
    """Yield (name, text) for every .usfm file in a zip path or a directory."""
    if os.path.isfile(source) and source.lower().endswith(".zip"):
        with zipfile.ZipFile(source) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if not info.filename.lower().endswith((".usfm", ".sfm", ".txt")):
                    continue
                try:
                    text = zf.read(info).decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = zf.read(info).decode("utf-8", errors="replace")
                yield info.filename, text
    elif os.path.isdir(source):
        for root, _dirs, files in os.walk(source):
            for fn in sorted(files):
                if fn.lower().endswith((".usfm", ".sfm")):
                    path = os.path.join(root, fn)
                    with open(path, encoding="utf-8-sig") as fh:
                        yield fn, fh.read()
    elif os.path.isfile(source):
        with open(source, encoding="utf-8-sig") as fh:
            yield os.path.basename(source), fh.read()


def parse_translation(source):
    """Parse a zip / directory / single file into parsed books.

    Returns (books, skipped) where books is a list of parse_usfm() dicts whose
    code is one of the 66 canonical codes (one per book, first wins) and
    skipped lists non-canonical file names.
    """
    books, skipped = {}, []
    for name, text in iter_usfm_sources(source):
        parsed = parse_usfm(text)
        code = parsed["code"]
        if code not in BOOK_ID or code in books:
            skipped.append(name)
            continue
        parsed["code"] = code
        books[code] = parsed
    return list(books.values()), skipped


# --------------------------------------------------------------------------- #
# Database import                                                             #
# --------------------------------------------------------------------------- #

def import_books(con, translation_id, books, reference=None):
    """Write parsed books into the DB for one translation.

    Returns a summary dict. `reference` is the verses-per-chapter table from
    reference_versification (used to flag chapters whose verse count is short
    of the standard Protestant versification).
    """
    import json
    from reference_versification import REFERENCE  # noqa: local import OK

    cur = con.cursor()
    book_ids = [BOOK_ID[b["code"]] for b in books]
    if not book_ids:
        return totals
    qmarks = ",".join("?" * len(book_ids))
    # Replace only the books present in this import — other books already
    # stored for the translation (e.g. the Amharic OT) are left untouched.
    cur.execute(
        f"DELETE FROM verses WHERE translation_id=? AND book_id IN ({qmarks})",
        [translation_id] + book_ids)
    cur.execute(
        f"DELETE FROM book_names WHERE translation_id=? AND book_id IN ({qmarks})",
        [translation_id] + book_ids)
    cur.execute(
        f"DELETE FROM chapter_flags WHERE translation_id=? AND book_id IN ({qmarks})",
        [translation_id] + book_ids)

    verse_rows = []
    name_rows = []
    flag_rows = []
    chapter_counts = {}
    totals = {"books": 0, "chapters": 0, "verses": 0, "flags": 0}

    for book in sorted(books, key=lambda b: BOOK_ID[b["code"]]):
        code = book["code"]
        book_id = BOOK_ID[code]
        short = book["short"] or ENGLISH_SHORT[book_id - 1]
        name_rows.append((translation_id, book_id, book["title"], short))

        max_ch = 0
        for ch in book["chapters"]:
            ch_num = ch["chapter"]
            max_ch = max(max_ch, ch_num)
            for v in ch["verses"]:
                fn = v.get("footnotes") or []
                xr = v.get("xrefs") or []
                verse_rows.append((
                    translation_id, book_id, ch_num, v["verse"], v["verse_end"],
                    v["text"],
                    json.dumps(fn, ensure_ascii=False) if fn else "[]",
                    json.dumps(xr, ensure_ascii=False) if xr else "[]",
                ))
            totals["chapters"] += 1

        chapter_counts[book_id] = max_ch
        totals["books"] += 1

        # versification check against the standard reference
        if reference is not None:
            ref_book = REFERENCE[book_id - 1] if book_id - 1 < len(REFERENCE) else None
            if ref_book:
                by_ch = {}
                for c in book["chapters"]:
                    # a verse range like \v 1-3 counts as three verses
                    n = sum((v["verse_end"] or v["verse"]) - v["verse"] + 1
                            for v in c["verses"])
                    by_ch[c["chapter"]] = n
                for idx, expected in enumerate(ref_book, start=1):
                    actual = by_ch.get(idx, 0)
                    if 0 < actual < expected:
                        flag_rows.append((translation_id, book_id, idx, expected, actual))

    cur.executemany(
        "INSERT INTO book_names (translation_id, book_id, name, short_name) "
        "VALUES (?, ?, ?, ?)", name_rows)
    cur.executemany(
        "INSERT INTO verses (translation_id, book_id, chapter, verse, verse_end, "
        "text, footnotes, xrefs) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", verse_rows)

    # per-translation chapter counts (for nav)
    for tid, book_id in [(t, b) for (t, b, _n, _s) in name_rows]:
        cur.execute(
            "UPDATE book_names SET chapter_count=? WHERE translation_id=? AND book_id=?",
            (chapter_counts.get(book_id, 0), tid, book_id))

    if flag_rows:
        cur.executemany(
            "INSERT OR IGNORE INTO chapter_flags "
            "(translation_id, book_id, chapter, expected_verses, actual_verses) "
            "VALUES (?, ?, ?, ?, ?)", flag_rows)
    totals["flags"] = len(flag_rows)
    totals["verses"] = len(verse_rows)
    return totals


def rebuild_fts(con):
    """Drop and rebuild the full-text index over all verses (fast enough)."""
    cur = con.cursor()
    cur.execute("DROP TABLE IF EXISTS verses_fts")
    cur.executescript(
        """
        CREATE VIRTUAL TABLE verses_fts USING fts5(
            text, content='verses', content_rowid='id', tokenize='unicode61'
        );
        """
    )
    cur.execute("INSERT INTO verses_fts(rowid, text) SELECT id, text FROM verses")
    con.commit()
