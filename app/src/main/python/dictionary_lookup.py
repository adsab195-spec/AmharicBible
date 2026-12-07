"""dictionary_lookup.py -- Bible-dictionary study lookups (Easton, Smith,
Hastings, Hitchcock, Schaff) on top of data/dictionary.db (see
build_dictionary.py). Used by the tap-word popup's Dictionary tab."""
import difflib, os, re, sqlite3, sys, unicodedata

SOURCE_LABELS = {"easton": "Easton", "smith": "Smith", "hastings": "Hastings",
                 "hitchcock": "Hitchcock", "schaff": "Schaff"}
_G = {"α": "a", "β": "b", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "e", "θ": "th",
      "ι": "i", "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p",
      "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "u", "φ": "ph", "χ": "ch", "ψ": "ps", "ω": "o"}
# Greek stems (accents stripped) -> dictionary headword, for common concepts.
_STEMS = {"κυρι": "LORD", "πνευμ": "SPIRIT", "αγαπ": "LOVE", "πιστ": "FAITH", "χαριν": "GRACE",
          "χαρις": "GRACE", "ειρην": "PEACE", "σωτηρ": "SALVATION", "δικαιοσυν": "RIGHTEOUSNESS",
          "αμαρτι": "SIN", "βασιλει": "KINGDOM", "ουραν": "HEAVEN", "ψυχ": "SOUL", "καρδι": "HEART",
          "αιμα": "BLOOD", "θανατ": "DEATH", "ζωη": "LIFE", "ζωην": "LIFE", "ζωης": "LIFE",
          "ευαγγελ": "GOSPEL", "εκκλησι": "CHURCH", "προφητ": "PROPHET", "διαθηκ": "COVENANT",
          "νομο": "LAW", "αποστολ": "APOSTLE", "βαπτι": "BAPTISM", "μετανο": "REPENTANCE",
          "παραβολ": "PARABLE", "ελπι": "HOPE", "ιερευ": "PRIEST", "θυσι": "SACRIFICE"}
# Hebrew Strong's numbers -> Bible-dictionary headword, for the divine names
# and titles (the Bible dictionaries file Elohim under GOD, Yahweh under
# JEHOVAH, Adonai under LORD ...).
_HEB_ANCHORS = {
    "H430": "GOD", "H433": "GOD", "H426": "GOD", "H410": "GOD",
    "H3068": "JEHOVAH", "H3069": "JEHOVAH", "H3050": "JAH",
    "H136": "LORD", "H113": "LORD", "H7706": "SHADDAI", "H6635": "SABAOTH",
}
# Names people type / see in translations (upper case) -> dictionary headword.
ALIASES = {
    "ELOHIM": "GOD", "ELOAH": "GOD", "ELOHE": "GOD",
    "YAHWEH": "JEHOVAH", "YAHVEH": "JEHOVAH", "YHWH": "JEHOVAH",
    "JHWH": "JEHOVAH", "YEHOVAH": "JEHOVAH", "YEHWAH": "JEHOVAH", "JEHOVA": "JEHOVAH",
    "ADONAI": "LORD", "ADONAY": "LORD", "ADON": "LORD",
    "YAH": "JAH", "YAHU": "JAH", "EL SHADDAI": "SHADDAI", "ELSHADDAI": "SHADDAI",
    "TSEBAOTH": "SABAOTH", "TZEVAOTH": "SABAOTH", "ZEBAOTH": "SABAOTH",
}
# Divine names written out in translations -> Strong's Hebrew number. They are
# matched directly (no statistics), so they work in any verse.
DIVINE_NAMES = {
    # Elohim / Eloah / El
    "ኤሎሂም": "H430", "ኤሎሂ": "H430", "ኤሎህ": "H433", "ኤሎሃ": "H433", "ኤል": "H410",
    "elohim": "H430", "eloah": "H433", "elohe": "H430",
    # Yahweh / Jehovah / Yah
    "ያህዌ": "H3068", "ያሕዌ": "H3068", "ያሃዌ": "H3068", "ያህዌህ": "H3068", "ያዌ": "H3068",
    "ይሖዋ": "H3068", "ይሆዋ": "H3068", "የሆቫ": "H3068", "ያህወሃ": "H3068", "ያህ": "H3050",
    "yahweh": "H3068", "yahveh": "H3068", "jehovah": "H3068", "yhwh": "H3068", "jhwh": "H3068",
    "yah": "H3050", "jah": "H3050",
    # Adonai
    "አዶናይ": "H136", "አዶናዊ": "H136", "adonai": "H136", "adonay": "H136",
    # Shaddai / Sabaoth / Elyon
    "ሻዳይ": "H7706", "ሻዳዪ": "H7706", "shaddai": "H7706",
    "ሳባኦት": "H6635", "ሳባዖት": "H6635", "ጸባኦት": "H6635", "ጸባዖት": "H6635", "ጼባኦት": "H6635",
    "sabaoth": "H6635", "tsebaoth": "H6635",
    "ኤልዮን": "H5945", "ኤሊዮን": "H5945", "elyon": "H5945",
}
_GOD = {"θεος", "θεου", "θεω", "θεον", "θεε", "θεοι", "θεων", "θεους", "θεοις"}


def _strip(s):
    return "".join(c for c in unicodedata.normalize("NFD", s.lower())
                   if not unicodedata.combining(c))


def transliterate(word):
    out = "".join(_G.get(c, c) for c in _strip(word))
    return out[:1].upper() + out[1:]


def _skeleton(s):
    s = re.sub(r"[^a-z]", "", _strip(s).lower().replace("ph", "f").replace("th", "t")
               .replace("ch", "k").replace("c", "k").replace("q", "k"))
    s = re.sub(r"[aeiouyjwvh]", "", s)
    return re.sub(r"(.)\1+", r"\1", s)


class Dictionary:
    def __init__(self, path):
        self.path = path
        self._con = None

    def _db(self):
        if self._con is None and os.path.exists(self.path):
            self._con = sqlite3.connect(self.path, check_same_thread=False)
            self._con.row_factory = sqlite3.Row
        return self._con

    def _form_map(self):
        """(form, bare) -> most frequent Strong's number, loaded once so the
        Septuagint's ~470k words can be numbered without a query each."""
        fm = self.__dict__.get("_fm")
        if fm is None:
            fm = {}
            con = self._db()
            if con is not None:
                for form, bare, strong, _n in con.execute(
                        "SELECT form, bare, strong, n FROM forms ORDER BY n ASC"):
                    fm[(form, bare)] = strong      # higher n overwrites lower
            self._fm = fm
        return fm

    def strong_for_form(self, word):
        """Best-guess Strong's number for a Greek surface form (used for the
        Septuagint, whose text carries no numbers). Cached; None if unknown."""
        cache = self.__dict__.setdefault("_form_cache", {})
        if word in cache:
            return cache[word]
        out = None
        if word:
            fm = self._form_map()
            f = unicodedata.normalize("NFC", unicodedata.normalize("NFD", word.lower()).replace("\u0300", "\u0301"))
            for cand, bare in ((f, 0), (f + "ν", 0), (f.rstrip("ν"), 0), (_strip(f), 1)):
                out = fm.get((cand, bare))
                if out:
                    break
        cache[word] = out
        return out

    def lexicon(self, num=None, word=None):
        """Strong's Greek entry by number ("G26") or by Greek word form.
        Words without a number (Septuagint) are matched by form and flagged
        `inferred` -- a best guess, not part of the source text."""
        con = self._db()
        if con is None:
            return None
        inferred = False
        if not num and word:
            f = unicodedata.normalize("NFC", unicodedata.normalize("NFD", word.lower()).replace("\u0300", "\u0301"))
            r = None
            for cand, bare in ((f, 0), (f + "ν", 0), (f.rstrip("ν"), 0), (_strip(f), 1)):
                r = con.execute("SELECT strong FROM forms WHERE form=? AND bare=? ORDER BY n DESC",
                                (cand if not bare else _strip(f), bare)).fetchone()
                if r:
                    break
            if not r:
                return None
            num, inferred = r[0], True
        m = re.match(r"^([GgHh]?)0*(\d{1,5})$", (num or "").strip())
        if not m:
            return None
        lang = "he" if m.group(1) in ("H", "h") else "gr"
        num = ("H" if lang == "he" else "G") + m.group(2)
        r = con.execute("SELECT * FROM strongs WHERE num=?", (num,)).fetchone()
        if not r:
            return None
        # OpenScriptures splits Strong's text in two: the derivation holds the
        # start of the definition, `def` the rest. Together they read as printed.
        text = " ".join(x for x in (r["deriv"], r["def"]) if x).strip()
        return {"num": num, "lemma": r["lemma"], "translit": r["translit"], "text": text,
                "kjv": r["kjv"], "inferred": inferred, "lang": lang}

    # ------------------------------------------------------------ hebrew
    def has_hebrew(self):
        """True when build_hebrew.py has been run on dictionary.db."""
        if "_has_he" not in self.__dict__:
            con = self._db()
            self._has_he = bool(con and con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='hebrew_words'").fetchone())
        return self._has_he

    def hebrew_index(self):
        """(strongs_by_verse, verses_by_strong) for the Hebrew OT; cached.
        strongs_by_verse[(book, chapter, verse)] = ('H430', 'H1254', ...)
        (distinct numbers only -- the matcher never needs the Hebrew text,
        and keeping it cost ~70 MB of RAM). One shared key tuple per verse
        and interned number strings keep the index small."""
        idx = self.__dict__.get("_he_idx")
        if idx is None:
            per_verse, by_strong, keys = {}, {}, {}
            if self.has_hebrew():
                for b, c, v, st in self._db().execute(
                        "SELECT book_id, chapter, verse, strong FROM hebrew_words"):
                    k = keys.setdefault((b, c, v), (b, c, v))
                    st = sys.intern(st)
                    per_verse.setdefault(k, set()).add(st)
                    by_strong.setdefault(st, set()).add(k)
            idx = self._he_idx = ({k: tuple(v) for k, v in per_verse.items()}, by_strong)
        return idx

    def hebrew_verse_keys(self, strong):
        """Sorted (book, chapter, verse) of every OT verse containing `strong`."""
        m = re.match(r"^[Hh]?0*(\d{1,5})$", (strong or "").strip())
        if not m or not self.has_hebrew():
            return []
        return [tuple(r) for r in self._db().execute(
            "SELECT DISTINCT book_id, chapter, verse FROM hebrew_words WHERE strong=? "
            "ORDER BY book_id, chapter, verse", ("H" + m.group(1),))]

    def hebrew_concordance(self, strong, limit=150):
        """Hebrew-text concordance: each hit carries the verse in Hebrew."""
        keys = self.hebrew_verse_keys(strong)
        con = self._db()
        hits = []
        for b, c, v in keys[:limit]:
            rows = con.execute(
                "SELECT word, strong FROM hebrew_words WHERE book_id=? AND chapter=? "
                "AND verse=? ORDER BY pos", (b, c, v)).fetchall()
            target = "H" + re.sub(r"\D", "", strong)
            form = next((w for w, st in rows if st == target), "")
            # Hebrew reads right to left: the stored order is reading order
            hits.append({"book_id": b, "chapter": c, "verse": v, "verse_end": None,
                         "text": " ".join(w for w, _ in rows), "word": form,
                         "strong": target, "source": "hebrew-oshb"})
        return {"ok": True, "term": strong, "kind": "strong", "total": len(keys),
                "shown": len(hits), "hits": hits}

    def divine_strong(self, word):
        """Strong's number of a divine name written in `word` (Elohim, Yahweh ...)."""
        w = unicodedata.normalize("NFC", (word or "").strip())
        return DIVINE_NAMES.get(w) or DIVINE_NAMES.get(w.lower())

    def _entry(self, term, max_refs=40):
        con = self._db()
        row = con.execute("SELECT name FROM entries WHERE term=?", (term,)).fetchone()
        defs = con.execute("SELECT source, text FROM defs WHERE term=?", (term,)).fetchall()
        order = list(SOURCE_LABELS)
        defs = sorted(defs, key=lambda d: order.index(d["source"]))
        refs = con.execute("SELECT book_id, chapter, verse FROM refs WHERE term=? "
                           "ORDER BY book_id, chapter, verse LIMIT ?", (term, max_refs)).fetchall()
        meaning = next((d["text"] for d in defs if d["source"] == "hitchcock"), "")
        return {"term": term, "name": row["name"] if row else term.title(), "meaning": meaning,
                "defs": [{"source": d["source"], "label": SOURCE_LABELS[d["source"]], "text": d["text"]}
                         for d in defs if d["source"] != "hitchcock"],
                "refs": [dict(r) for r in refs]}

    def for_verse(self, book_id, chapter, verse, word=None, strong=None, verse_text=""):
        """Entries for one verse. If `word` (a Greek form) is given, the best
        match is flagged `matched` and sorted first."""
        con = self._db()
        if con is None:
            return {"ok": False, "error": "no_dictionary"}
        terms = [r[0] for r in con.execute(
            "SELECT DISTINCT term FROM refs WHERE book_id=? AND chapter=? AND verse=?",
            (book_id, chapter, verse))]
        # names/terms capitalised in the English verse text also count
        for w in set(re.findall(r"\b[A-Z][a-z]{2,}\b", verse_text or "")):
            if con.execute("SELECT 1 FROM entries WHERE term=?", (w.upper(),)).fetchone():
                terms.append(w.upper())
        terms = list(dict.fromkeys(terms))
        best, score_by = None, {}
        if strong and str(strong).upper().startswith("H"):
            return self._for_verse_hebrew(con, str(strong).upper(), terms)
        if word:
            norm = _strip(word)
            anchor = "GOD" if norm in _GOD else next((v for k, v in _STEMS.items() if norm.startswith(k)), None)
            if anchor and con.execute("SELECT 1 FROM entries WHERE term=?", (anchor,)).fetchone():
                best = anchor
                if anchor not in terms:
                    terms.append(anchor)
            else:
                sk = _skeleton(transliterate(word))
                for t in terms:
                    tsk = _skeleton(t.split()[0])
                    if len(sk) >= 2 and len(tsk) >= 2:
                        sc = difflib.SequenceMatcher(None, sk, tsk).ratio()
                        if sc >= 0.8:
                            score_by[t] = sc
                if score_by:
                    best = max(score_by, key=score_by.get)
        # Only the tapped word's own entry is returned -- never the other
        # entries that happen to cite this verse.
        entries = [dict(self._entry(best), matched=True)] if best else []
        return {"ok": True, "word": word, "strong": strong,
                "lexicon": self.lexicon(strong, word) if (strong or word) else None,
                "translit": transliterate(word) if word else "", "entries": entries}

    def _for_verse_hebrew(self, con, strong, terms):
        """Dictionary entry for a tapped word that translates a HEBREW word:
        the Hebrew Strong's card, plus the Bible-dictionary entry when it is a
        divine name / title (Elohim -> GOD ...) or a name cited in this verse."""
        lex = self.lexicon(strong)
        best = _HEB_ANCHORS.get(strong)
        if best and not con.execute("SELECT 1 FROM entries WHERE term=?", (best,)).fetchone():
            best = None
        if not best and lex:
            sk = _skeleton(lex["translit"].split("·")[0])
            scores = {}
            for t in terms:
                tsk = _skeleton(t.split()[0])
                if len(sk) >= 2 and len(tsk) >= 2:
                    sc = difflib.SequenceMatcher(None, sk, tsk).ratio()
                    if sc >= 0.8:
                        scores[t] = sc
            if scores:
                best = max(scores, key=scores.get)
        entries = [dict(self._entry(best), matched=True)] if best else []
        return {"ok": True, "word": lex["lemma"] if lex else "", "strong": strong, "lang": "he",
                "lexicon": lex, "translit": lex["translit"].split("·")[0].strip() if lex else "",
                "entries": entries}

    def search(self, q, limit=25):
        con = self._db()
        raw = (q or "").strip()
        q = raw.upper()
        if con is None or len(q) < 2:
            return {"ok": True, "entries": []}
        lex = None
        if re.match(r"^[GH]\d{1,5}$", q):
            lex = self.lexicon(q)
        elif re.search(r"[\u0370-\u03ff\u1f00-\u1fff]", raw):
            lex = self.lexicon(word=raw)
        elif re.search(r"[\u0590-\u05ff]", raw):
            lex = self._hebrew_by_form(raw)
        else:
            dn = self.divine_strong(raw)
            if dn:
                lex = self.lexicon(dn)
                head = _HEB_ANCHORS.get(dn) or ALIASES.get(q)
                ents = [dict(self._entry(head), matched=True)] if head and con.execute(
                    "SELECT 1 FROM entries WHERE term=?", (head,)).fetchone() else []
                if lex:
                    return {"ok": True, "lexicon": lex, "entries": ents}
        if lex:
            return {"ok": True, "lexicon": lex, "entries": []}
        alias = ALIASES.get(q)
        if alias and con.execute("SELECT 1 FROM entries WHERE term=?", (alias,)).fetchone():
            e = dict(self._entry(alias, 40), matched=True)
            return {"ok": True, "lexicon": None, "entries": [e]}
        rows = con.execute("SELECT term FROM entries WHERE term = ? OR term LIKE ? OR term LIKE ? "
                           "ORDER BY term = ? DESC, length(term) LIMIT ?",
                           (q, q + "%", "% " + q + "%", q, limit)).fetchall()
        return {"ok": True, "lexicon": None,
                "entries": [dict(self._entry(r[0], 40), matched=r[0] == q) for r in rows]}

    def _hebrew_by_form(self, text):
        """Hebrew Strong's entry for a typed Hebrew word (points / accents ignored)."""
        def bare(x):
            x = unicodedata.normalize("NFD", x)
            return "".join(c for c in x if "\u05d0" <= c <= "\u05ea")
        b = bare(text)
        con = self._db()
        if not b or con is None:
            return None
        for num, lemma in con.execute("SELECT num, lemma FROM strongs WHERE num LIKE 'H%'"):
            if bare(lemma) == b:
                return self.lexicon(num)
        return None

    def strongs(self, num):
        return {"ok": True, "lexicon": self.lexicon(num)}
