"""
reference_lookup.py
--------------------
Best-effort parsing of a free-text scripture reference — e.g. "John 3:16",
"1 John 4:9", "Matt 5", "ማቴ 5:3", "ዘፍ 1:1" — into (book_id, chapter, verse).

Used by two features that both need to turn *text* into a place to jump to:
  * cross-references extracted from USFM \\x markers (usfm_importer), which
    cite other passages using standard English abbreviations
  * the reader's quick chapter-jump box, where a person types a reference in
    whatever language/abbreviation they're used to

This module has no GUI or database dependency and only knows the canonical
66-book order (usfm_importer.BOOK_CODES).
"""
import re

from usfm_importer import BOOK_CODES, ENGLISH_SHORT

# Canonical Amharic book titles/abbreviations, in book_order (kept in sync
# with build_database.CANONICAL_TITLES / ABBREVIATIONS by the tests in
# skill-creator-less spot checks — duplicated here, deliberately small and
# dependency-free, rather than importing build_database which pulls in
# zbl_importer/usfm_importer at build-script scope).
AMHARIC_SHORT = [
    "ዘፍ", "ዘጸ", "ዘሌ", "ዘኍ", "ዘዳ", "ኢያ", "መሳ", "ሩት", "1ሳሙ", "2ሳሙ",
    "1ነገ", "2ነገ", "1ዜና", "2ዜና", "ዕዝ", "ነህ", "አስ", "ኢዮ", "መዝ", "ምሳ",
    "መክ", "መኃ", "ኢሳ", "ኤር", "ሰቆ", "ሕዝ", "ዳን", "ሆሴ", "ኢዩ", "አሞ",
    "አብ", "ዮና", "ሚክ", "ናሆ", "ዕን", "ሶፎ", "ሐጌ", "ዘካ", "ሚል",
    "ማቴ", "ማር", "ሉቃ", "ዮሐ", "ሐዋ", "ሮሜ", "1ቆሮ", "2ቆሮ", "ገላ", "ኤፌ",
    "ፊል", "ቆላ", "1ተሰ", "2ተሰ", "1ጢሞ", "2ጢሞ", "ቲቶ", "ፊልሞ", "ዕብ", "ያዕ",
    "1ጴጥ", "2ጴጥ", "1ዮሐ", "2ዮሐ", "3ዮሐ", "ይሁ", "ራእ",
]

# Full English names and the handful of extra common abbreviations that
# don't reduce cleanly from BOOK_CODES/ENGLISH_SHORT (e.g. "Judges" -> jdg
# is fine, but people also write "Jdgs", "Josh", "Deut", "Song of Songs"...).
_ENGLISH_FULL = [
    "Genesis", "Exodus", "Leviticus", "Numbers", "Deuteronomy", "Joshua",
    "Judges", "Ruth", "1 Samuel", "2 Samuel", "1 Kings", "2 Kings",
    "1 Chronicles", "2 Chronicles", "Ezra", "Nehemiah", "Esther", "Job",
    "Psalms", "Proverbs", "Ecclesiastes", "Song of Solomon", "Isaiah",
    "Jeremiah", "Lamentations", "Ezekiel", "Daniel", "Hosea", "Joel",
    "Amos", "Obadiah", "Jonah", "Micah", "Nahum", "Habakkuk", "Zephaniah",
    "Haggai", "Zechariah", "Malachi",
    "Matthew", "Mark", "Luke", "John", "Acts", "Romans", "1 Corinthians",
    "2 Corinthians", "Galatians", "Ephesians", "Philippians", "Colossians",
    "1 Thessalonians", "2 Thessalonians", "1 Timothy", "2 Timothy",
    "Titus", "Philemon", "Hebrews", "James", "1 Peter", "2 Peter",
    "1 John", "2 John", "3 John", "Jude", "Revelation",
]

_EXTRA_ALIASES = {
    "josh": 6, "jdgs": 7, "deut": 5, "song": 22, "songs": 22, "cant": 22,
    "eccles": 21, "qoheleth": 21, "ezek": 26, "nah": 34, "zeph": 36,
    "hag": 37, "zech": 38, "matt": 40, "mrk": 41, "luk": 42, "jhn": 43,
    "act": 44, "rom": 45, "philip": 51, "phi": 51, "1thess": 52,
    "2thess": 53, "1tim": 54, "2tim": 55, "tit": 56, "philem": 57,
    "heb": 58, "jas": 59, "1pet": 60, "2pet": 61, "1jn": 62, "2jn": 63,
    "3jn": 64, "jud": 65, "rev": 66, "apoc": 66, "revelations": 66,
    "psalm": 19, "psa": 19, "ps": 19, "prov": 20, "gen": 1, "exo": 1,
}


def _norm(s):
    return re.sub(r"[^a-z0-9\u1200-\u137f]", "", s.lower())


def _build_index():
    index = {}
    for i, code in enumerate(BOOK_CODES):
        book_id = i + 1
        for candidate in (code, ENGLISH_SHORT[i], _ENGLISH_FULL[i],
                          AMHARIC_SHORT[i]):
            key = _norm(candidate)
            if key:
                index.setdefault(key, book_id)
    for alias, book_id in _EXTRA_ALIASES.items():
        index.setdefault(_norm(alias), book_id)
    return index


_INDEX = _build_index()

# "1 John 4:9", "1John 4:9", "John 3:16", "ማቴ 5:3", "Matt 5", "ዘፍ 1",
# "Song of Solomon 2:1"
_REF_RE = re.compile(
    r"^\s*([1-3]?\s*[A-Za-z\u1200-\u137f]+(?:[ .]+[A-Za-z\u1200-\u137f]+)*)"
    r"\.?\s*(\d+)?\s*(?::\s*(\d+))?\s*$"
)


def resolve_reference(text, extra_names=None):
    """Best-effort: free text -> {'book_id', 'chapter', 'verse'} (verse and
    chapter are None if not given / not resolvable). Returns None if no book
    could be identified at all.

    `extra_names` is an optional dict of {normalized-name: book_id} used to
    also match a translation's own book names/short names (helps with
    imported translations whose language isn't covered by the built-in
    alias list above).
    """
    if not text:
        return None
    m = _REF_RE.match(text.strip())
    if not m:
        return None
    book_part, chapter, verse = m.groups()
    key = _norm(book_part)
    book_id = _INDEX.get(key)
    if book_id is None and extra_names:
        book_id = extra_names.get(key)
    if book_id is None:
        # try progressively shorter prefixes (handles trailing punctuation/
        # OCR noise the regex above didn't already strip)
        for n in range(len(key) - 1, 2, -1):
            book_id = _INDEX.get(key[:n]) or (extra_names or {}).get(key[:n])
            if book_id:
                break
    if book_id is None:
        return None
    return {
        "book_id": book_id,
        "chapter": int(chapter) if chapter else None,
        "verse": int(verse) if verse else None,
    }


def resolve_citation_list(text, extra_names=None):
    """A cross-reference's display text may cite several passages separated
    by ';' (or Amharic '፤') — resolve each one independently."""
    if not text:
        return []
    parts = re.split(r"[;\u1364]", text)
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        ref = resolve_reference(p, extra_names)
        out.append({"text": p, "ref": ref})
    return out
