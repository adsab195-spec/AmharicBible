"""
zbl_importer.py
---------------
Parses BibleOffline-style `.zbl` Bible packages into the same "parsed books"
structure that usfm_importer produces, so both importers share the database
writing code (usfm_importer.import_books) and the versification flagging.

A .zbl file is a ZIP archive that contains:

    <bible name="..." shortName="..." assetPath="NASV" encrypted="true" ...>
        <part codeName="OT" name="..." path="X"> <book pos="0" chapters="50" name="ዘፍጥረት"/> ...
        <part codeName="NT" name="..." path="X"> <book pos="0" chapters="28" name="ማቴዎስ"/> ...
    <assetPath>/<part path>/<obfuscated book folder>/<obfuscated chapter files>

Obfuscation ("encryption") used by this format, recovered empirically:

  * names and text are character-shifted: each code point +7
    (e.g. 'Wzhstz' -> 'Psalms', 'Th{{ol~' -> 'Matthew');
  * names are stored as hex text; content is stored as a hex string of the
    UTF-8 bytes;
  * inside a chapter: lines are separated by blank lines; a verse line starts
    with '@^N', '@2N' or a plain 'N '; inline '@1..@9' tokens are formatting;
    cross references read '@[ref:ID text@]'.

  * footnotes are the one genuinely tricky part of this format, and getting
    them wrong is what used to make verses look "cut off" mid-sentence:
    an in-line call-out '@<fN@>@/' marks *where* footnote N is anchored,
    but the verse's own words continue normally right after it. The actual
    footnote *text* for every footnote called out in that verse block is
    appended at the very end of the block, as one run that starts with a
    single '†' then chains 'N,<footnote text>;' entries back to back (only
    the first entry repeats the '†'; later ones in the same run are just
    'N,text;'). Verified against the full bundled corpus: every block that
    contains a '@<fN@>@/' call-out has exactly one '†' later in that same
    block, and the 'N,text;' chain from '†' to the end of the block accounts
    for 100% of the remaining characters with nothing left over. Treating
    everything from '@<fN@>@/' up to the *first* ';' as "the footnote" (the
    naive reading of the format) is wrong: it swallows every word of real
    verse text between the call-out and the end of the footnote run,
    producing exactly the truncated-sentence symptom this comment is here
    to warn future maintainers about.

This module is pure-Python (stdlib only, incl. zipfile) with no GUI dependency.
"""

import os
import re
import zipfile

# --------------------------------------------------------------------------- #
# English book folder names -> canonical codes (usfm_importer.BOOK_ID order).  #
# --------------------------------------------------------------------------- #
FOLDER_TO_CODE = {
    "Genesis": "GEN", "Exodus": "EXO", "Leviticus": "LEV", "Numbers": "NUM",
    "Deuteronomy": "DEU", "Joshua": "JOS", "Judges": "JDG", "Ruth": "RUT",
    "1 Samuel": "1SA", "2 Samuel": "2SA", "1 Kings": "1KI", "2 Kings": "2KI",
    "1 Chronicles": "1CH", "2 Chronicles": "2CH", "Ezra": "EZR",
    "Nehemiah": "NEH", "Esther": "EST", "Job": "JOB", "Psalms": "PSA",
    "Proverbs": "PRO", "Ecclesiastes": "ECC", "Songs of Solomon": "SNG",
    "Isaiah": "ISA", "Jeremiah": "JER", "Lamentations": "LAM",
    "Ezekiel": "EZK", "Daniel": "DAN", "Hosea": "HOS", "Joel": "JOL",
    "Amos": "AMO", "Obadiah": "OBA", "Jonah": "JON", "Micah": "MIC",
    "Nahum": "NAM", "Habakkuk": "HAB", "Zephaniah": "ZEP", "Haggai": "HAG",
    "Zechariah": "ZEC", "Malachi": "MAL",
    "Matthew": "MAT", "Mark": "MRK", "Luke": "LUK", "John": "JHN",
    "Acts": "ACT", "Romans": "ROM", "1 Corinthians": "1CO",
    "2 Corinthians": "2CO", "Galatians": "GAL", "Ephesians": "EPH",
    "Philippians": "PHP", "Colossians": "COL", "1 Thessalonians": "1TH",
    "2 Thessalonians": "2TH", "1 Timothy": "1TI", "2 Timothy": "2TI",
    "Titus": "TIT", "Philemon": "PHM", "Hebrews": "HEB", "James": "JAS",
    "1 Peter": "1PE", "2 Peter": "2PE", "1 John": "1JN", "2 John": "2JN",
    "3 John": "3JN", "Jude": "JUD", "Revelation": "REV",
}

OT_CODES = [
    "GEN", "EXO", "LEV", "NUM", "DEU", "JOS", "JDG", "RUT", "1SA", "2SA",
    "1KI", "2KI", "1CH", "2CH", "EZR", "NEH", "EST", "JOB", "PSA", "PRO",
    "ECC", "SNG", "ISA", "JER", "LAM", "EZK", "DAN", "HOS", "JOL", "AMO",
    "OBA", "JON", "MIC", "NAM", "HAB", "ZEP", "HAG", "ZEC", "MAL",
]
ALL_CODES = OT_CODES + [
    "MAT", "MRK", "LUK", "JHN", "ACT", "ROM", "1CO", "2CO", "GAL", "EPH",
    "PHP", "COL", "1TH", "2TH", "1TI", "2TI", "TIT", "PHM", "HEB", "JAS",
    "1PE", "2PE", "1JN", "2JN", "3JN", "JUD", "REV",
]

VERSE_START_RE = re.compile(r"^[\s\u200b\u200e\u200f]*(@\^(\d+)|@2(\d+)|(\d+))(?=\s)")
# Footnote call-out anchor: marks WHERE a footnote is referenced. Does NOT
# consume any following text -- see the module docstring above.
FOOTNOTE_ANCHOR_RE = re.compile(r"@<f(\d+)@>@/")
# One footnote-text entry inside the trailing '†1,text;2,text;...' run.
FOOTNOTE_ENTRY_RE = re.compile(r"(\d+),(.*?);", re.DOTALL)
# Cross reference inside footnote text: '@[ref:12345 Gen 1:1@]' -> 'Gen 1:1'
XREF_RE = re.compile(r"@\[ref:\d+\s*(.*?)@\]", re.DOTALL)
MARKER_RE = re.compile(r"@.")
STRIP_LEAD_RE = re.compile(r"^[\s\u200b\u200e\u200f]+")
BOOK_TITLE_RE = re.compile(r"<bible\b([^>]*)>", re.DOTALL)

# Words-of-Jesus (red-letter) formatting: empirically, '@6' opens a direct
# quotation from Jesus and '@5' closes it (verified against the source --
# other speakers' quoted dialogue, e.g. John the Baptist's, is never
# wrapped this way). Re-use the same private-use sentinel characters
# usfm_importer emits for '\wj'/'\wj*' so the frontend needs no changes.
# Also reuse its footnote sentinels so zbl-imported translations get the
# same clickable footnote popovers as USFM imports.
from usfm_importer import (
    WJ_OPEN, WJ_CLOSE, FOOTNOTE_OPEN, FOOTNOTE_CLOSE, normalize_legacy_pua,
)
PART_RE = re.compile(
    r'<part\b[^>]*codeName="([^"]+)"[^>]*path\s*=\s*"([^"]+)"', re.DOTALL)
MANIFEST_BOOK_RE = re.compile(r'<book\s+pos="(\d+)"\s+chapters="(\d+)"\s*name\s*=\s*"([^"]*)"')


def _dexor(text):
    """Reverse the +7-per-code-point shift used by this format."""
    return "".join(chr(ord(c) - 7) for c in text)


def _decode_entry_name(hexname):
    """'577a6873747a' -> 'Psalms' (hex -> utf-8 -> shift -7)."""
    try:
        return _dexor(bytes.fromhex(hexname).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def _decode_content(raw):
    """Chapter file bytes -> decoded text ('hex ascii' -> utf-8 -> shift -7)."""
    hex_text = raw.decode("ascii", errors="strict").strip()
    return _dexor(bytes.fromhex(hex_text).decode("utf-8"))


def _clean_footnote_text(text):
    """Clean up one footnote's own display text (same tokens as verse text,
    minus the need to worry about anchors/dagger-runs recursively)."""
    text = XREF_RE.sub(lambda m: m.group(1).strip(), text)
    text = MARKER_RE.sub("", text)
    text = text.replace("\u200b", "").replace("\u00ad", "")
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def _split_footnote_run(block):
    """A verse block may end with a '†1,text;2,text;...' run holding the
    text for every footnote called out earlier in the block (see module
    docstring). Returns (block_without_run, {footnote_num: text}). If there
    is no '†' the block is returned unchanged with an empty dict."""
    idx = block.find("\u2020")  # '†'
    if idx == -1:
        return block, {}
    main = block[:idx]
    run = block[idx + 1:]
    entries = {}
    for num, body in FOOTNOTE_ENTRY_RE.findall(run):
        entries[num] = _clean_footnote_text(body)
    return main, entries


def _clean_verse_text(block):
    """Strip footnote call-outs (threading their text through as sentinel
    tokens), cross references, formatting tokens; tidy spaces.
    Returns (text, footnotes) where footnotes is an ordered list of display
    strings, matching usfm_importer's per-verse shape."""
    block = normalize_legacy_pua(block)
    block, footnote_bodies = _split_footnote_run(block)

    footnotes = []

    def repl_anchor(m):
        body = footnote_bodies.get(m.group(1), "")
        footnotes.append(body)
        return f"{FOOTNOTE_OPEN}{len(footnotes) - 1}{FOOTNOTE_CLOSE}"

    block = FOOTNOTE_ANCHOR_RE.sub(repl_anchor, block)
    # A cross reference can in principle also appear directly in running
    # verse text (observed only inside footnotes in the bundled corpus, but
    # harmless to also handle here defensively).
    block = XREF_RE.sub(lambda m: m.group(1).strip(), block)
    # Thread red-letter markers through before the generic '@.' stripper
    # below would otherwise eat them.
    block = block.replace("@6", WJ_OPEN).replace("@5", WJ_CLOSE)
    block = MARKER_RE.sub("", block)
    block = block.replace("\u200b", "").replace("\u00ad", "")
    block = re.sub(r"[ \t]+", " ", block)
    return STRIP_LEAD_RE.sub("", block).strip(), footnotes


def parse_chapter_text(text):
    """One decoded chapter -> list of {verse, verse_end, text, footnotes}
    (sorted)."""
    verses = {}
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        m = VERSE_START_RE.match(block)
        if not m:
            continue  # heading / book-chapter header line
        num = int(next(g for g in m.groups()[1:] if g))
        body, footnotes = _clean_verse_text(block[m.end():])
        if body:
            verses[num] = (body, footnotes)
    return [{"verse": n, "verse_end": None, "text": verses[n][0],
              "footnotes": verses[n][1]}
            for n in sorted(verses)]


def parse_zbl(path):
    """Parse a .zbl package.

    Returns (books, meta) where books is a list of dicts shaped exactly like
    usfm_importer.parse_usfm() output:
        {"code": "MAT", "title": "ማቴዎስ", "short": "ማቴ",
         "chapters": [{"chapter": 1, "verses": [...]}, ...]}
    and meta carries the bible-level metadata from the manifest.
    """
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()

        manifest_name = next(n for n in names
                             if n.endswith("/manifest.bible")
                             or n == "manifest.bible")
        manifest = zf.read(manifest_name).decode("utf-8", errors="replace")

        meta = {"name": "", "short": "", "copyright": ""}
        m = BOOK_TITLE_RE.search(manifest)
        if m:
            attrs = m.group(1)
            def attr(key):
                mm = re.search(key + r'\s*=\s*"([^"]*)"', attrs)
                return mm.group(1).strip() if mm else ""
            meta["name"] = attr("name")
            meta["short"] = attr("shortName")
            cr = attr("copyrightShort")
            meta["copyright"] = cr.replace("\u200b", "").replace("@8", "").strip()

        # part path folders, e.g. both parts -> "NASV/iqyebcvnzsha"
        asset = ""
        ma = re.search(r'assetPath\s*=\s*"([^"]*)"', manifest)
        if ma:
            asset = ma.group(1).strip("/")

        books = []
        entries = {}
        for part_code, part_path in PART_RE.findall(manifest):
            prefix = "/".join(p for p in (asset, part_path) if p)
            for info in zf.infolist():
                if info.is_dir() or not prefix or not info.filename.startswith(prefix + "/"):
                    continue
                rel = info.filename[len(prefix) + 1:]
                if "/" not in rel:
                    continue
                folder_hex, file_hex = rel.split("/", 1)
                folder = _decode_entry_name(folder_hex)
                fname = _decode_entry_name(file_hex)
                if not folder or not fname or not fname.endswith(".txt"):
                    continue
                book_code = FOLDER_TO_CODE.get(folder)
                if not book_code:
                    continue
                stem = fname[:-4]
                chap_str = stem[len(folder):]
                if not chap_str.isdigit():
                    continue
                entries.setdefault(book_code, {})[int(chap_str)] = zf.read(info)

        # manifest gives per-book Amharic display names in canonical order
        amharic_names = {}
        for part_code in ("OT", "NT"):
            mm = re.search(
                r'<part\b[^>]*codeName="' + part_code + r'".*?</part>',
                manifest, re.DOTALL)
            if not mm:
                continue
            base = 0 if part_code == "OT" else len(OT_CODES)
            for pos, _chapters, name in MANIFEST_BOOK_RE.findall(mm.group(0)):
                amharic_names[ALL_CODES[base + int(pos)]] = name.strip()

        for code, chapter_files in entries.items():
            chapters = []
            for chap_num in sorted(chapter_files):
                text = _decode_content(chapter_files[chap_num])
                chapters.append({"chapter": chap_num,
                                 "verses": parse_chapter_text(text)})
            title = amharic_names.get(code, code)
            books.append({"code": code, "title": title,
                          "short": title[:4], "chapters": chapters})
    return books, meta


def parse_translation(path):
    """Compat wrapper: like usfm_importer.parse_translation -> (books, skipped)."""
    books, _meta = parse_zbl(path)
    return books, []
