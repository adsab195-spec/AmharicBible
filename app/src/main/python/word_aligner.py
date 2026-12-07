"""word_aligner.py -- find which Greek word a tapped word translates.

The tap-word popup now opens straight on the dictionary entry for the word
the reader tapped (in Amharic, English, or any imported translation), so the
tapped word has to be tied to a Strong's number automatically.

Method (statistical, no hand-made word list): for the tapped word, collect
every verse of the same testament whose text contains it; for every Greek
word (Strong's number) in the tapped verse, collect every verse that contains
that Greek word; the Greek word whose verse-set overlaps most with the tapped
word's verse-set (Dice coefficient) is the translation. Names and concrete
nouns (ኢየሱስ -> G2424, ክርስቶስ -> G5547, እግዚአብሔር -> G2316) come out
near-perfect; very common function words are down-weighted, and weak
matches are reported as `confident: False` so the UI can call them a guess.

New Testament: the SBLGNT carries real Strong's numbers.
Old Testament: the Septuagint has none, so the form -> number table in
dictionary.db gives a best-guess number per Greek form (same as the old
popup did) and the result is flagged `inferred`.
"""
import re
import sys

import greek_importer

_MARKERS_RE = re.compile(r"\{\{(?:fn\d+|xr\d+|wj|/wj)\}\}")
_ETHIOPIC_RE = re.compile(r"[\u1200-\u139f\u2d80-\u2ddf\uab00-\uab2f]")
# Words present in nearly every verse: match them only when nothing else does.
_FUNCTION_STRONGS = {
    "G3588", "G2532", "G1722", "G1161", "G1510", "G846", "G3739", "G3754",
    "G1519", "G1537", "G4314", "G3361", "G3756", "G3767", "G2443", "G1063",
    "G235", "G2062", "G1473", "G4771", "G3778", "G3956",
}
# Hebrew words present in nearly every verse (sign of the object, "that",
# "and it was", "said", prepositions, negatives ...): match only as a last resort.
_FUNCTION_HEBREW = {
    "H853", "H834", "H3588", "H1961", "H559", "H5921", "H413", "H3605", "H518",
    "H3808", "H408", "H854", "H4480", "H5704", "H369", "H2009", "H3541", "H1571",
    "H935", "H6213", "H5414", "H1980", "H3318", "H1931", "H1992", "H589", "H859",
    "H2063", "H2088", "H1121", "H3027", "H6440", "H3117", "H776",
}
_MAX_TRIM_LEAD, _MAX_TRIM_TAIL = 2, 3   # Amharic prefixes / suffixes to peel off


def _support(co):
    """Shrink a score by how many verses back it up. A rare tapped word
    (an inflected form such as ሐሳብህን) shares just ONE verse -- the tapped
    verse itself -- with every word in that verse, so the rarest word there
    would otherwise win by default. With the shrink, the evidence of its root
    (ሐሳብ, seen in many verses) can outrank a lucky single co-occurrence:
    1 verse -> x0.50, 2 -> x0.67, 3 -> x0.75, 10 -> x0.91."""
    return co / (co + 1.0)


def _clean(text):
    return _MARKERS_RE.sub("", text or "")


class WordAligner:
    def __init__(self, con, dictionary):
        self._con = con
        self._dict = dictionary
        self._text = {}     # (code, testament) -> {verse_key: text}
        self._greek = {}    # testament -> (words_by_verse, verses_by_strong)

    def clear(self):
        """Drop cached indexes (call after importing / deleting a translation)."""
        self._text.clear()
        self._greek.clear()

    # ------------------------------------------------------------ indexes
    def _translation_id(self, code):
        r = self._con.execute("SELECT id FROM translations WHERE code=?", (code,)).fetchone()
        return r[0] if r else None

    def _texts(self, code, testament):
        key = (code, testament)
        if key not in self._text:
            tid = self._translation_id(code)
            rows = self._con.execute(
                "SELECT v.book_id, v.chapter, v.verse, v.verse_end, v.text FROM verses v "
                "JOIN books b ON b.id = v.book_id WHERE v.translation_id=? AND b.testament=?",
                (tid, testament)).fetchall() if tid else []
            out = {}
            for b, c, v, ve, t in rows:
                txt = _clean(t)
                for n in range(v, (ve or v) + 1):
                    out.setdefault((b, c, n), txt)
            self._text[key] = out
        return self._text[key]

    def _greek_index(self, testament):
        if testament not in self._greek:
            code = (greek_importer.GREEK_NT_CODE if testament == "NT"
                    else greek_importer.GREEK_OT_CODE)
            tid = self._translation_id(code)
            per_verse, by_strong, keys = {}, {}, {}
            if tid:
                # stream the rows (no fetchall) and keep each verse's DISTINCT
                # (word, strong) pairs only, sharing one key tuple per verse and
                # interning strings: same matching, a fraction of the memory.
                cur = self._con.execute(
                    "SELECT gw.book_id, gw.chapter, gw.verse, gw.word, gw.strong "
                    "FROM greek_words gw JOIN books b ON b.id = gw.book_id "
                    "WHERE gw.translation_id=? AND b.testament=?",
                    (tid, testament))
                for b, c, v, word, strong in cur:
                    if not strong and testament == "OT":
                        strong = self._dict.strong_for_form(word)
                    if not strong:
                        continue
                    k = keys.setdefault((b, c, v), (b, c, v))
                    strong = sys.intern(strong)
                    per_verse.setdefault(k, set()).add((sys.intern(word), strong))
                    by_strong.setdefault(strong, set()).add(k)
            words = {k: tuple(v) for k, v in per_verse.items()}
            self._greek[testament] = (words, by_strong)
        return self._greek[testament]

    # ------------------------------------------------------------ matching
    @staticmethod
    def _variants(word):
        """The tapped word first, then versions with Amharic affixes peeled
        off (ለኢየሱስም -> ኢየሱስ), so inflected forms still find their root."""
        yield word, 0
        if not _ETHIOPIC_RE.search(word):
            return
        seen = {word}
        for lead in range(_MAX_TRIM_LEAD + 1):
            for tail in range(_MAX_TRIM_TAIL + 1):
                if not lead and not tail:
                    continue
                v = word[lead:len(word) - tail] if tail else word[lead:]
                if len(v) >= 2 and v not in seen:
                    seen.add(v)
                    yield v, lead + tail

    @staticmethod
    def _verses_containing(texts, variant):
        if _ETHIOPIC_RE.search(variant):
            return {k for k, t in texts.items() if variant in t}
        pat = re.compile(r"(?<!\w)" + re.escape(variant.lower()))
        return {k for k, t in texts.items() if pat.search(t.lower())}

    def _hebrew_result(self, strong, score, confident, **extra):
        lex = self._dict.lexicon(strong) or {}
        out = {"ok": True, "found": True, "testament": "OT", "lang": "he",
               "strong": strong, "hebrew": lex.get("lemma", ""), "greek": "",
               "score": score, "confident": confident, "inferred": False}
        out.update(extra)
        return out

    def _match_hebrew(self, book_id, chapter, verse, word, code):
        """Old Testament: tie the tapped word to the HEBREW word it translates
        (OSHB, Strong's numbers). Divine names (Elohim, Yahweh ...) are
        recognised directly; everything else by the same overlap statistic
        the Greek matcher uses. Returns None when there is no Hebrew data or
        nothing matches, so the caller falls back to the Greek (LXX) route."""
        if not self._dict.has_hebrew():
            return None
        for variant, trimmed in self._variants(word):
            if trimmed and len(variant) < 3:
                continue          # never peel a short name down (ኤልያስ -> ኤል)
            strong = self._dict.divine_strong(variant)
            if strong:
                return self._hebrew_result(strong, 1.0, True, matched_text=variant, direct=True)
        words, by_strong = self._dict.hebrew_index()
        cands = words.get((book_id, chapter, verse))
        if not cands:
            return None
        texts = self._texts(code, "OT")
        best = None
        for variant, trimmed in self._variants(word):
            a_set = self._verses_containing(texts, variant)
            if not a_set:
                continue
            for strong in cands:
                b_set = by_strong.get(strong, ())
                co = len(a_set & b_set)
                if not co:
                    continue
                prec = co / (len(a_set) + 0.5)
                rec = co / (len(b_set) + 0.5)
                score = 5.0 * prec * rec / (4.0 * prec + rec)
                score *= 0.96 ** trimmed * _support(co)
                if strong in _FUNCTION_HEBREW:
                    score *= 0.6
                if best is None or score > best[0]:
                    best = (score, co, strong, variant)
        if not best:
            return None
        score, co, strong, variant = best
        return self._hebrew_result(strong, round(score, 3), bool(score >= 0.3 and co >= 2),
                                   matched_text=variant)

    def match(self, book_id, chapter, verse, word, code):
        word = (word or "").strip()
        row = self._con.execute(
            "SELECT testament FROM books WHERE id=?", (book_id,)).fetchone()
        if not word or not row:
            return {"ok": True, "found": False}
        testament = row[0]
        if testament == "OT":
            he = self._match_hebrew(book_id, chapter, verse, word, code)
            if he:
                return he
        words, by_strong = self._greek_index(testament)
        key = (book_id, chapter, verse)
        cands = words.get(key)
        if not cands:
            return {"ok": True, "found": False, "testament": testament}
        texts = self._texts(code, testament)

        best = None   # (score, co, strong, greek_word, variant)
        for variant, trimmed in self._variants(word):
            a_set = self._verses_containing(texts, variant)
            if not a_set:
                continue
            for greek_word, strong in {(w, s) for w, s in cands}:
                b_set = by_strong.get(strong, ())
                co = len(a_set & b_set)
                if not co:
                    continue
                # F-measure leaning on recall of the Greek word (how reliably
                # that Greek word is rendered by the tapped word): this keeps
                # a verb like "said" from beating "God" for the word God.
                prec = co / (len(a_set) + 0.5)
                rec = co / (len(b_set) + 0.5)
                score = 5.0 * prec * rec / (4.0 * prec + rec)
                score *= 0.96 ** trimmed * _support(co)
                if strong in _FUNCTION_STRONGS:
                    score *= 0.6
                if best is None or score > best[0]:
                    best = (score, co, strong, greek_word, variant)
        if not best:
            return {"ok": True, "found": False, "testament": testament}
        score, co, strong, greek_word, variant = best
        return {
            "ok": True, "found": True, "testament": testament,
            "strong": strong, "greek": greek_word, "matched_text": variant,
            "score": round(score, 3),
            "confident": bool(score >= 0.3 and co >= 2),
            # Septuagint numbers are inferred from the word form
            "inferred": testament == "OT",
        }
