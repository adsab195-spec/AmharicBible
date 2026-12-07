// ============================================================================
// app.js — talks to the Python backend via window.pywebview.api and renders
// the modern reader UI. No frameworks; plain DOM code.
//
// Features: multi-translation switching, USFM/ZIP import, search, verse of
// the day, bookmarks, verse notes, themes, font size, keyboard shortcuts.
// ============================================================================

(function () {
  "use strict";

  let api = null;
  let nav = null;
  let current = { bookId: null, chapter: null };
  let bookmarkKeys = new Set(); // "bookId:chapter:verse"
  let bookmarksCache = [];      // full bookmark list (with tags), for client-side tag filtering
  let allTagsCache = [];        // every tag currently in use, for the filter bar
  let activeTagFilter = null;   // tag currently filtering the drawer, or null for "all"
  let notesCache = {};          // verse -> {content, updated_at}
  let highlightsCache = {};     // verse -> color
  let textHlCache = [];         // highlights of selected parts of verses: {id, verse, code, start, end, color, text}
  let selMenuState = null;      // what the right-click selection menu currently acts on
  let fontSize = 18;
  let translations = [];
  let currentTranslation = null;
  let pickedImportPath = null;
  let initialized = false;
  let parallelActive = false;
  let parallelCode = null;
  let lastChapterData = null;
  let fontChoice = "default";
  let selectedVerses = new Set(); // multi-select for share/export (Ctrl/Cmd+click a verse number)
  let tapWordSource = "current"; // "current" (default: the translation being read) | "greek-only" | translation code | "search" | "off"
  let wordPopupState = { verseNum: null, mode: null };

  // ------------------------------------- smooth continuous arrow-key scroll
  // A single physics-style loop (rather than firing a new native
  // `scrollBy({behavior:"smooth"})` on every keydown/auto-repeat) so
  // holding Up/Down glides continuously instead of stuttering as
  // overlapping native smooth-scroll animations interrupt each other.
  // Speed is time-based (px/second), so it's consistent across displays
  // with different refresh rates.
  //
  // A quick tap and a held key need different outcomes: tapping the key
  // should nudge a few lines (like the old single 120px jump), while
  // holding it down should ramp up to a fast continuous scroll. Jumping
  // straight to top speed on keydown made every tap travel a huge
  // distance (top speed is fast). So instead we accelerate from a stop,
  // gently at first — a very short tap only reaches a low speed before
  // release — and keep ramping up the longer the key stays held.
  const SCROLL_MAX_VELOCITY = 9000; // px/s once fully ramped up (holding)
  const SCROLL_ACCEL = 24000;       // px/s^2 while held — tuned so a quick
                                     // tap (~100ms) only covers a few lines
  const SCROLL_DECEL = 70000;       // px/s^2 once released — stops quickly
                                     // rather than coasting on
  const REDUCE_MOTION = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const scrollKeysHeld = { up: false, down: false };
  let scrollVelocity = 0;
  let scrollRAFId = null;
  let scrollLastTime = null;

  function scrollAnimationStep(now) {
    const cs = el("content-scroll");
    if (!cs) { scrollRAFId = null; scrollLastTime = null; return; }

    if (scrollLastTime == null) scrollLastTime = now;
    // Clamp dt so an inactive tab / dropped frame can't produce one huge jump.
    const dt = Math.min((now - scrollLastTime) / 1000, 0.05);
    scrollLastTime = now;

    const dir = (scrollKeysHeld.down ? 1 : 0) - (scrollKeysHeld.up ? 1 : 0);
    const targetVelocity = dir * SCROLL_MAX_VELOCITY;

    if (REDUCE_MOTION) {
      scrollVelocity = targetVelocity;
    } else if (targetVelocity !== 0) {
      // Key held: ramp toward top speed. A brief tap releases long before
      // this reaches anywhere near SCROLL_MAX_VELOCITY.
      const step = SCROLL_ACCEL * dt;
      scrollVelocity = scrollVelocity < targetVelocity
        ? Math.min(scrollVelocity + step, targetVelocity)
        : Math.max(scrollVelocity - step, targetVelocity);
    } else if (scrollVelocity !== 0) {
      // Key released: ease off quickly rather than cutting to a dead stop.
      const step = SCROLL_DECEL * dt;
      scrollVelocity = scrollVelocity > 0
        ? Math.max(scrollVelocity - step, 0)
        : Math.min(scrollVelocity + step, 0);
    } else {
      scrollVelocity = 0;
    }

    if (scrollVelocity !== 0) {
      cs.scrollTop += scrollVelocity * dt;
    }

    if (scrollVelocity !== 0 || dir !== 0) {
      scrollRAFId = requestAnimationFrame(scrollAnimationStep);
    } else {
      scrollRAFId = null;
      scrollLastTime = null;
    }
  }

  function startScrollAnimation() {
    if (scrollRAFId == null) {
      scrollLastTime = null;
      scrollRAFId = requestAnimationFrame(scrollAnimationStep);
    }
  }

  function releaseAllScrollKeys() {
    scrollKeysHeld.up = false;
    scrollKeysHeld.down = false;
  }

  const FONT_OPTIONS = [
    {
      id: "default",
      name: "ነባሪ (GeezFutura)",
      stack: '"GeezFutura", "Nyala", "Abyssinica SIL", "Noto Serif Ethiopic", Georgia, serif',
    },
    {
      id: "selam",
      name: "ሰላም",
      stack: '"Selam", "GeezFutura", "Nyala", "Noto Serif Ethiopic", Georgia, serif',
    },
    {
      id: "semayawi",
      name: "ሰማያዊ",
      stack: '"Semayawi", "GeezFutura", "Nyala", "Noto Serif Ethiopic", Georgia, serif',
    },
    {
      id: "kigelia",
      name: "ኪገሊያ",
      stack: '"Kigelia", "GeezFutura", "Nyala", "Noto Serif Ethiopic", Georgia, serif',
    },
    {
      id: "notoserif",
      name: "Noto Serif Ethiopic",
      stack: '"Noto Serif Ethiopic", "GeezFutura", "Nyala", Georgia, serif',
    },
    {
      id: "nokiapure",
      name: "Nokia Pure",
      stack: '"Nokia Pure Headline", "GeezFutura", "Nyala", "Noto Serif Ethiopic", Georgia, serif',
    },
  ];

  const el = (id) => document.getElementById(id);

  // Sentinel tokens emitted by usfm_importer.py — kept in sync with
  // FOOTNOTE_OPEN/CLOSE, XREF_OPEN/CLOSE, WJ_OPEN/CLOSE there. Plain ASCII
  // by design (not Unicode Private-Use-Area characters) so nothing in the
  // Python -> JS bridge -> DOM round trip has any reason to mishandle or
  // silently strip them.
  const FOOTNOTE_OPEN = "{{fn", FOOTNOTE_CLOSE = "}}";
  const XREF_OPEN = "{{xr", XREF_CLOSE = "}}";
  const WJ_OPEN = "{{wj}}", WJ_CLOSE = "{{/wj}}";
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const ANY_SENTINEL_RE = new RegExp(
    `${esc(FOOTNOTE_OPEN)}\\d+${esc(FOOTNOTE_CLOSE)}|${esc(XREF_OPEN)}\\d+${esc(XREF_CLOSE)}|${esc(WJ_OPEN)}|${esc(WJ_CLOSE)}`
  );
  const TOKEN_RE = new RegExp(
    `${esc(FOOTNOTE_OPEN)}(\\d+)${esc(FOOTNOTE_CLOSE)}|${esc(XREF_OPEN)}(\\d+)${esc(XREF_CLOSE)}|${esc(WJ_OPEN)}|${esc(WJ_CLOSE)}`,
    "g"
  );

  // -------------------------------------------------------------- bootstrap
  window.addEventListener("pywebviewready", init);
  if (window.pywebview && window.pywebview.api) init();

  async function init() {
    if (initialized) return;
    if (!window.pywebview || !window.pywebview.api) return;
    initialized = true;
    api = window.pywebview.api;

    const [settings, navData, translationsData] = await Promise.all([
      api.get_settings(),
      api.get_nav(),
      api.get_translations(),
    ]);
    nav = navData;
    translations = translationsData;
    currentTranslation =
      translations.find((t) => t.code === settings.translation) || translations[0];
    fontSize = parseInt(settings.font_size, 10) || 18;
    document.documentElement.style.setProperty("--reading-size", fontSize + "px");
    fontChoice = FONT_OPTIONS.some((f) => f.id === settings.font_family)
      ? settings.font_family : "default";
    applyFontChoice(fontChoice);
    // "greek" was the old default (Greek text for every translation);
    // it now means "follow the translation being read".
    setTapWordSource(
      (!settings.tap_word_source || settings.tap_word_source === "greek")
        ? "current" : settings.tap_word_source,
      { save: false });
    if (settings.theme === "dark") {
      document.documentElement.setAttribute("data-theme", "dark");
    } else {
      document.documentElement.removeAttribute("data-theme");
    }
    loadPlanProgress(settings);
    await refreshActivePlan();

    renderNav();
    wireGlobalControls();
    wireSelectionMenu();
    renderTranslationMenu();
    if (window.innerWidth <= 980) {
      el("nav-rail").classList.add("collapsed");
    }
    await refreshBookmarks();
    await loadChapter(
      parseInt(settings.last_book_id, 10),
      parseInt(settings.last_chapter, 10)
    );
    showVerseOfDay();
    try {
      reminderSettings = await api.get_reminder_settings();
    } catch (e) {
      reminderSettings = { enabled: settings.daily_reminder === "1", time: settings.reminder_time || "08:00", supported: true };
    }
    updateReminderMenuLabel();
    maybeShowDailyReminder();
  }

  // ------------------------------------------------------------------- nav
  function renderNav() {
    const list = el("nav-list");
    list.innerHTML = "";
    list.appendChild(renderTestamentGroup("ብሉይ ኪዳን", nav.OT));
    list.appendChild(renderTestamentGroup("አዲስ ኪዳን", nav.NT));
  }

  function renderTestamentGroup(label, books) {
    const group = document.createElement("div");
    group.className = "testament-group";
    if (books.length) {
      const heading = document.createElement("div");
      heading.className = "testament-heading";
      heading.textContent = label;
      group.appendChild(heading);
    }
    books.forEach((book) => group.appendChild(renderBookRow(book)));
    return group;
  }

  function renderBookRow(book) {
    const row = document.createElement("div");
    row.className = "book-row";
    row.dataset.bookId = book.id;

    const head = document.createElement("button");
    head.className = "book-row-head";
    head.innerHTML =
      `<span class="short">${escapeHtml(book.short_name)}</span>` +
      `<span class="full">${escapeHtml(book.name)}</span>`;
    head.addEventListener("click", () => toggleBookRow(row));
    row.appendChild(head);

    const grid = document.createElement("div");
    grid.className = "chapter-grid";
    for (let c = 1; c <= book.chapters; c++) {
      const chip = document.createElement("button");
      chip.className = "chapter-chip";
      chip.textContent = c;
      chip.addEventListener("click", (e) => {
        e.stopPropagation();
        loadChapter(book.id, c);
        if (window.innerWidth <= 980) el("nav-rail").classList.add("collapsed");
      });
      grid.appendChild(chip);
    }
    row.appendChild(grid);
    return row;
  }

  function toggleBookRow(row) {
    const wasExpanded = row.classList.contains("expanded");
    document
      .querySelectorAll(".book-row.expanded")
      .forEach((r) => r.classList.remove("expanded"));
    if (!wasExpanded) row.classList.add("expanded");
  }

  function markActiveBook(bookId) {
    document.querySelectorAll(".book-row").forEach((r) => {
      r.classList.toggle("active", parseInt(r.dataset.bookId, 10) === bookId);
    });
    document
      .querySelectorAll(".chapter-chip.current")
      .forEach((c) => c.classList.remove("current"));
  }

  function markActiveChapterChip(bookId, chapter) {
    const row = document.querySelector(`.book-row[data-book-id="${bookId}"]`);
    if (!row) return;
    row.classList.add("expanded");
    document.querySelectorAll(".book-row").forEach((r) => {
      if (r !== row) r.classList.remove("expanded");
    });
    row.querySelectorAll(".chapter-chip").forEach((c, i) => {
      c.classList.toggle("current", i + 1 === chapter);
    });
  }

  // Keep the book navigator scrolled to whatever book/chapter is currently
  // open, so opening the sidebar always reveals where the reader actually
  // is (e.g. Revelation) instead of always showing Genesis at the top.
  function scrollNavToActiveBook() {
    const row = document.querySelector(".book-row.active");
    if (row) row.scrollIntoView({ block: "center" });
  }

  // --------------------------------------------------------------- chapter
  async function loadChapter(bookId, chapter, highlightVerse, opts = {}) {
    if (!bookId) return;
    // A jump to a specific verse (concordance hit, cross-reference, search
    // result ...) remembers where the reader was -- chapter, scroll position
    // and the open word panel -- so the Back chip can return there.
    const panelOpen = !el("word-popup").hidden && !!wordPopupState.word;
    const rp = (!opts.noReturn && highlightVerse && lastChapterData &&
      (panelOpen || Number(bookId) !== current.bookId || Number(chapter) !== current.chapter))
      ? captureReturnPoint(panelOpen) : null;
    hideWordPopup();
    el("search-results").hidden = true;
    el("search-results").innerHTML = "";
    el("scripture-card").hidden = false;
    el("nav-search-input").value = "";
    el("jump-suggestion").hidden = true;
    clearVerseSelection();

    const data = await api.get_chapter(bookId, chapter);
    if (data.error) return;
    if (rp) {
      returnStack.push(rp);
      if (returnStack.length > RETURN_MAX) returnStack.shift();
    }

    current.bookId = data.book_id;
    current.chapter = data.chapter;
    lastChapterData = data;

    el("chapter-book-name").textContent = data.book_name;
    el("chapter-number").textContent = chapterLabel() + " " + data.chapter;
    el("card-book-name").textContent = data.book_name;
    el("card-chapter-num").textContent = chapterLabel() + " " + data.chapter;
    el("chapter-progress").textContent = `${data.chapter} / ${data.chapter_count}`;

    renderVerses(data.verses);

    const flagBanner = el("chapter-flag-banner");
    flagBanner.hidden = !data.flag;

    el("prev-chapter-btn").disabled = !data.prev;
    el("next-chapter-btn").disabled = !data.next;
    el("prev-chapter-btn").onclick = () =>
      data.prev && loadChapter(data.prev.book_id, data.prev.chapter);
    el("next-chapter-btn").onclick = () =>
      data.next && loadChapter(data.next.book_id, data.next.chapter);

    markActiveBook(data.book_id);
    markActiveChapterChip(data.book_id, data.chapter);

    notesCache = await api.get_notes_for_chapter(bookId, data.chapter);
    applyNoteMarkers();

    highlightsCache = await api.get_highlights_for_chapter(bookId, data.chapter);
    applyHighlightMarkers();

    textHlCache = await api.get_text_highlights_for_chapter(bookId, data.chapter);
    applyTextHighlights();

    scrollNavToActiveBook();

    if (parallelActive) {
      await renderParallelColumn();
    }

    if (highlightVerse) {
      const target = document.querySelector(
        `.verse[data-verse="${highlightVerse}"]`
      );
      if (target) {
        target.scrollIntoView({ block: opts.silent ? "start" : "center", behavior: opts.silent ? "auto" : "smooth" });
        if (!opts.silent) {
          target.classList.add("flash");
          setTimeout(() => target.classList.remove("flash"), 1700);
        }
      }
    } else {
      el("content-scroll").scrollTop = 0;
    }

    updateReturnChip();

    // A short chapter may need no scrolling at all to be fully visible —
    // give layout a beat to settle, then check right away whether that
    // alone counts as "read" for an active reading plan.
    setTimeout(checkPlanReadProgress, 350);
  }

  function renderVerses(verses) {
    const container = el("verses-container");
    container.innerHTML = "";

    verses.forEach((v, i) => {
      const span = document.createElement("span");
      span.className = "verse";
      span.style.setProperty("--verse-i", Math.min(i, 24));
      span.dataset.verse = v.verse;
      if (v.verse_end) span.dataset.verseEnd = v.verse_end;

      const hasRange = v.verse_end && v.verse_end !== v.verse;
      if (v.text && v.text.startsWith("\n")) {
        span.classList.add("para-start");
      }
      const displayText = (v.text || "").replace(/^\n+/, "");

      const num = document.createElement("span");
      num.className = "verse-num";
      num.textContent = hasRange ? `${v.verse}–${v.verse_end}` : String(v.verse);
      num.title = "ጠቅ፦ ማስታወሻ/ምልክት · Ctrl+ጠቅ፦ ለብዙ ምርጫ (Ctrl+click: multi-select)";
      num.addEventListener("click", (e) => {
        if (e.ctrlKey || e.metaKey) {
          e.stopPropagation();
          toggleVerseSelection(v.verse);
          return;
        }
        openNotePopover(e, v.verse, v.verse_end);
      });
      span.appendChild(num);
      if (selectedVerses.has(v.verse)) span.classList.add("selected");

      const textSpan = document.createElement("span");
      textSpan.className = "verse-text";
      if (displayText) {
        textSpan.appendChild(renderVerseText(displayText, v.footnotes, v.xrefs));
        textSpan.appendChild(document.createTextNode(" "));
      } else {
        textSpan.classList.add("empty");
        textSpan.textContent = "[ጽሑፍ በምንጭ ሰነዱ ጠፍቷል] ";
      }
      span.appendChild(textSpan);

      const key = `${current.bookId}:${current.chapter}:${v.verse}`;
      if (bookmarkKeys.has(key)) span.classList.add("bookmarked");

      container.appendChild(span);
    });
  }

  // -------------------------------------------- footnotes / xrefs / red-letter
  const NOTE_LETTERS = "abcdefghijklmnopqrstuvwxyz";

  function renderVerseText(text, footnotes, xrefs) {
    const frag = document.createDocumentFragment();
    if (!text) return frag;
    if (!ANY_SENTINEL_RE.test(text)) {
      frag.appendChild(buildTapWordFragment(text));
      return frag;
    }
    let target = frag;
    let lastIndex = 0;
    TOKEN_RE.lastIndex = 0;
    let m;
    const appendPlain = (s) => {
      if (s) target.appendChild(buildTapWordFragment(s));
    };
    while ((m = TOKEN_RE.exec(text))) {
      appendPlain(text.slice(lastIndex, m.index));
      lastIndex = TOKEN_RE.lastIndex;
      const whole = m[0];
      if (whole === WJ_OPEN) {
        const wjSpan = document.createElement("span");
        wjSpan.className = "wj";
        target.appendChild(wjSpan);
        target = wjSpan;
      } else if (whole === WJ_CLOSE) {
        target = frag;
      } else if (m[1] !== undefined) {
        const idx = parseInt(m[1], 10);
        const noteText = (footnotes && footnotes[idx]) || "";
        target.appendChild(makeNoteMarker("fn", idx, noteText));
      } else if (m[2] !== undefined) {
        const idx = parseInt(m[2], 10);
        const citations = (xrefs && xrefs[idx]) || [];
        target.appendChild(makeNoteMarker("xr", idx, citations));
      }
    }
    appendPlain(text.slice(lastIndex));
    return frag;
  }

  // ------------------------------------------- tap-word concordance
  // Splits a run of plain verse text into alternating word / non-word
  // chunks. Word chunks (letters + digits, Ethiopic or Latin) become
  // clickable spans that open the tap-word study popup — by default the
  // GREEK concordance (SBLGNT for the NT, Brenton Septuagint for the OT,
  // both bundled with the app), or any other translation the person picks
  // in the translations menu (setting tap_word_source). Non-word chunks
  // (spaces, punctuation) are kept as plain text nodes so spacing,
  // line-wrapping and copy/paste are unaffected.
  const WORD_RE = /[\p{L}\p{N}]+/gu;

  function buildTapWordFragment(text) {
    const frag = document.createDocumentFragment();
    if (!text) return frag;
    let lastIndex = 0;
    WORD_RE.lastIndex = 0;
    let m;
    while ((m = WORD_RE.exec(text))) {
      if (m.index > lastIndex) {
        frag.appendChild(document.createTextNode(text.slice(lastIndex, m.index)));
      }
      const word = m[0];
      lastIndex = WORD_RE.lastIndex;
      // Very short "words" (single Latin letters, lone digits from verse
      // ranges, etc.) are rarely what someone means to look up and just
      // add visual clutter — skip tap-behaviour for those, render plain.
      if (word.length < 2) {
        frag.appendChild(document.createTextNode(word));
        continue;
      }
      // Plain span with no per-word listener — a chapter can contain
      // thousands of these, and giving each its own closure/listener was
      // the single biggest source of extra DOM/JS memory and per-chapter
      // render cost. A single delegated listener on the container (set up
      // once in init(), see handleTapWordClick) handles every word instead.
      const span = document.createElement("span");
      span.className = "tap-word";
      span.textContent = word;
      frag.appendChild(span);
    }
    if (lastIndex < text.length) {
      frag.appendChild(document.createTextNode(text.slice(lastIndex)));
    }
    return frag;
  }

  // Single delegated handler for every .tap-word span in the reading pane
  // (bound once on #verses-container in init()), replacing what used to be
  // one addEventListener per word per chapter render.
  function handleTapWordClick(e) {
    const span = e.target.closest(".tap-word");
    if (!span) return;
    // Don't hijack a click that's really the end of a text-selection
    // drag — let the person select/copy text normally.
    const sel = window.getSelection();
    if (sel && sel.toString().length > 0) return;
    if (tapWordSource === "off") return;
    if (tapWordSource === "search") {
      e.stopPropagation();
      searchWordOccurrences(span.textContent);
      return;
    }
    e.stopPropagation();
    const verseEl = span.closest(".verse");
    const verseNum = verseEl ? parseInt(verseEl.dataset.verse, 10) : null;
    if (!verseNum) return;
    // which translation is this word from? (parallel view: 2nd column = parallelCode)
    let code = currentTranslation ? currentTranslation.code : null;
    const col = span.closest(".parallel-col");
    if (col && col.parentElement && col !== col.parentElement.firstElementChild && parallelCode) {
      code = parallelCode;
    }
    // Tapping the word the panel is already about closes the panel.
    if (!el("word-popup").hidden && span === wordPanelSpan) {
      hideWordPopup();
      return;
    }
    openWordPopup(span.textContent, verseNum, code, span);
  }

  function searchWordOccurrences(word) {
    el("nav-rail").classList.remove("collapsed");
    searchFilters.scope = "current";
    el("nav-search-input").value = word;
    runSearch(word);
    el("nav-search-input").focus();
  }

  // ================================================== tap-word study panel
  // Tapping a word in a verse (Amharic, English, or any imported
  // translation) opens a panel docked on the RIGHT edge of the window. It
  // goes straight to the word's dictionary entry — no second tap needed:
  // the backend (word_aligner.py) works out which Greek word the tapped
  // word translates, and the Strong's card for that word is shown with the
  // TAPPED TEXT as its title. The Concordance tab lists every verse where
  // that Greek word occurs (SBLGNT for the NT, Brenton Septuagint for the
  // OT). If a translation is chosen as the panel's source in the
  // translations menu (tap_word_source), the Concordance tab lists the
  // tapped word inside that translation instead.
  const GREEK_NT_CODE = "grc-sblgnt";
  const GREEK_OT_CODE = "grc-lxx";
  let wordReqId = 0;        // guards against out-of-order async results
  let wordPanelSpan = null; // the tapped word highlighted in the reader
  let wpCollapsedNav = false; // true when opening the panel folded the book list

  // Shows the docked panel (and folds the book list on narrow windows).
  function showPanelShell(spanEl) {
    markTappedWord(spanEl);
    el("word-popup").hidden = false;
    el("app-shell").classList.add("wp-open");
    // On windows that can't fit book list + reader + panel side by side,
    // fold the book list away while the panel is open (restored on close).
    const rail = el("nav-rail");
    if (window.innerWidth < 1700 && !rail.classList.contains("collapsed")) {
      rail.classList.add("collapsed");
      wpCollapsedNav = true;
    }
  }

  async function openWordPopup(word, verseNum, code, spanEl, opts = {}) {
    const pop = el("word-popup");
    // Tapping another word while the panel is open: remember what it was
    // showing so the Back button can bring it back.
    if (!opts.noPush && !pop.hidden && wordPopupState.word) pushPanelHistory();
    if (pop.hidden) { wpHistory = []; updateBackBtn(); }
    dictSearchActive = false;
    wpReady = false;
    const reqId = ++wordReqId;
    concToken++;
    dictSearchToken++;
    clearTimeout(dictSearchTimer);
    wordPopupState = { verseNum, mode: tapWordSource, word, code, match: null };
    concShown = false;

    showPanelShell(spanEl);
    el("wp-ref").textContent = popupRefLabel(verseNum);
    el("wp-source").textContent = "";
    el("wp-conc").hidden = true;
    el("wp-conc-list").innerHTML = "";
    el("wp-conc-word").textContent = word;
    el("wp-conc-strong").textContent = "";
    el("wp-conc-count").textContent = "";
    el("wp-hint").textContent = "";
    el("wp-tab-conc-count").textContent = "";
    el("wp-dict-count").textContent = "";
    el("dict-q").value = "";
    el("wp-tabs").hidden = false;
    setWpTab("dict");
    el("wp-dict-list").innerHTML = '<div class="dict-note">…</div>';

    // which Greek word / Strong's number does the tapped word translate?
    let match = null;
    try {
      match = await api.word_to_strong(current.bookId, current.chapter, verseNum, word, code);
    } catch (err) { match = null; }
    if (reqId !== wordReqId) return;   // another word was tapped meanwhile
    if (!match || !match.ok) match = { found: false };
    wordPopupState.match = match;
    if (match.found) {
      el("wp-source").textContent = match.lang === "he" ? "OSHB"
        : match.testament === "OT" ? "LXX" : "SBLGNT";
    }
    // dictionary first (it is what the reader came for), concordance in parallel
    let loaded = 0;
    const loadedOne = () => { if (++loaded === 2 && reqId === wordReqId) wpReady = true; };
    Promise.resolve(loadDictionary(word, match, reqId)).finally(loadedOne);
    Promise.resolve(loadConcordance(word, match, reqId)).finally(loadedOne);
  }

  // Keeps the tapped word visibly marked in the reading pane while its
  // panel is open, so it is clear which word the panel is about.
  function markTappedWord(spanEl) {
    if (wordPanelSpan) wordPanelSpan.classList.remove("tap-word-selected");
    wordPanelSpan = spanEl || null;
    if (wordPanelSpan) wordPanelSpan.classList.add("tap-word-selected");
  }

  function popupRefLabel(verseNum) {
    if (!lastChapterData) return "";
    const end = (() => {
      const v = lastChapterData.verses.find((x) => x.verse === verseNum);
      return v && v.verse_end && v.verse_end !== v.verse ? v.verse_end : null;
    })();
    const label = end ? `${verseNum}–${end}` : String(verseNum);
    return `${lastChapterData.short_name || lastChapterData.book_name} ${lastChapterData.chapter}:${label}`;
  }

  function hideWordPopup() {
    wordReqId++;   // drop any lookup still in flight
    concToken++;
    dictSearchToken++;
    clearTimeout(dictSearchTimer);
    wpHistory = [];
    dictSearchActive = false;
    updateBackBtn();
    el("word-popup").hidden = true;
    el("app-shell").classList.remove("wp-open");
    markTappedWord(null);
    if (wpCollapsedNav) {
      el("nav-rail").classList.remove("collapsed");
      wpCollapsedNav = false;
    }
  }

  // ------------------------------------------------ Back / undo
  // Two levels of "go back":
  //  1. the panel's own history -- every time the panel's view is replaced
  //     (another word tapped, an H433 link followed, ALL VERSES, a
  //     dictionary search) the view it was showing is saved; the ‹ button
  //     (or Alt+Left / Ctrl+Z) puts it back exactly as it was.
  //  2. the reader's places -- jumping to a verse from the panel (or any
  //     "go to verse" link) remembers the chapter, scroll position and the
  //     open panel; the floating "Back" chip returns to all of it.
  const WP_HISTORY_MAX = 30;
  const RETURN_MAX = 20;
  let wpHistory = [];
  let returnStack = [];
  let concToken = 0;          // newest concordance request wins
  let dictSearchToken = 0;    // newest dictionary search wins
  let dictSearchActive = false;
  let wpReady = false;        // both tabs of the current word finished loading

  function wpBodyEl() { return el("word-popup").querySelector(".wp-body"); }

  // How to find a tapped word again after its chapter was re-rendered.
  function wpSpanKey(span) {
    if (!span) return null;
    const verseEl = span.closest(".verse");
    if (!verseEl) return null;
    const verse = verseEl.dataset.verse, text = span.textContent;
    const same = wpSameWordSpans(verse, text);
    return { verse, text, nth: Math.max(0, same.indexOf(span)) };
  }
  function wpSameWordSpans(verse, text) {
    return Array.from(document.querySelectorAll(".tap-word")).filter((s) => {
      const v = s.closest(".verse");
      return s.textContent === text && v && v.dataset.verse === String(verse);
    });
  }
  function wpFindSpan(key) {
    if (!key) return null;
    return wpSameWordSpans(key.verse, key.text)[key.nth] || null;
  }

  // Everything needed to put the panel back exactly as it is now. The
  // list contents are kept as live DOM nodes (not HTML), so buttons inside
  // them keep working after they are put back.
  function capturePanel(over = {}) {
    return Object.assign({
      state: Object.assign({}, wordPopupState),
      spanKey: wpSpanKey(wordPanelSpan),
      tab: dictTab,
      concShown,
      ref: el("wp-ref").textContent,
      source: el("wp-source").textContent,
      hint: el("wp-hint").textContent,
      concWord: el("wp-conc-word").textContent,
      concStrong: el("wp-conc-strong").textContent,
      concCount: el("wp-conc-count").textContent,
      tabConcCount: el("wp-tab-conc-count").textContent,
      dictCount: el("wp-dict-count").textContent,
      dictQ: el("dict-q").value,
      dictNodes: Array.from(el("wp-dict-list").childNodes),
      concNodes: Array.from(el("wp-conc-list").childNodes),
      scroll: wpBodyEl().scrollTop,
      // a lookup was still running: restoring would show a blank, so the
      // word is looked up again instead
      pending: !wpReady || el("wp-conc").classList.contains("loading"),
    }, over);
  }

  function restorePanel(snap, spanEl) {
    wordReqId++; concToken++; dictSearchToken++;
    clearTimeout(dictSearchTimer);
    dictSearchActive = false;
    if (snap.pending && snap.state && snap.state.word) {
      const st = snap.state;
      openWordPopup(st.word, st.verseNum, st.code, spanEl, { noPush: true });
      return;
    }
    showPanelShell(spanEl);
    wordPopupState = Object.assign({}, snap.state);
    concShown = snap.concShown;
    wpReady = true;
    el("wp-ref").textContent = snap.ref;
    el("wp-source").textContent = snap.source;
    el("wp-hint").textContent = snap.hint;
    el("wp-conc-word").textContent = snap.concWord;
    el("wp-conc-strong").textContent = snap.concStrong;
    el("wp-conc-count").textContent = snap.concCount;
    el("wp-tab-conc-count").textContent = snap.tabConcCount;
    el("wp-dict-count").textContent = snap.dictCount;
    el("dict-q").value = snap.dictQ;
    el("wp-tabs").hidden = false;
    el("wp-dict-list").replaceChildren(...snap.dictNodes);
    el("wp-conc-list").replaceChildren(...snap.concNodes);
    el("wp-conc").classList.remove("loading");
    setWpTab(snap.tab);
    wpBodyEl().scrollTop = snap.scroll || 0;
  }

  function pushPanelHistory(over) {
    wpHistory.push(capturePanel(over));
    if (wpHistory.length > WP_HISTORY_MAX) wpHistory.shift();
    updateBackBtn();
  }

  function panelBack() {
    const snap = wpHistory.pop();
    if (!snap) return false;
    restorePanel(snap, wpFindSpan(snap.spanKey));
    updateBackBtn();
    return true;
  }

  function updateBackBtn() {
    const b = el("wp-back");
    if (b) b.hidden = wpHistory.length === 0;
  }

  // ---- places the reader jumped away from
  function captureReturnPoint(panelOpen) {
    if (!lastChapterData) return null;
    return {
      bookId: current.bookId,
      chapter: current.chapter,
      name: lastChapterData.short_name || lastChapterData.book_name,
      scrollTop: el("content-scroll").scrollTop,
      word: panelOpen ? wordPopupState.word : "",
      panel: panelOpen ? capturePanel() : null,
      history: panelOpen ? wpHistory.slice() : [],
    };
  }

  function updateReturnChip() {
    const chip = el("return-chip");
    const rp = returnStack[returnStack.length - 1];
    chip.hidden = !rp;
    if (!rp) return;
    el("return-chip-label").textContent =
      `ተመለስ · Back to ${rp.name} ${rp.chapter}` + (rp.word ? ` · “${rp.word}”` : "");
  }

  async function returnToPreviousPlace() {
    const rp = returnStack.pop();
    updateReturnChip();
    if (!rp) return;
    await loadChapter(rp.bookId, rp.chapter, null, { noReturn: true });
    const cs = el("content-scroll");
    cs.scrollTop = rp.scrollTop;
    requestAnimationFrame(() => { cs.scrollTop = rp.scrollTop; });
    if (rp.panel) {
      wpHistory = rp.history.slice();
      restorePanel(rp.panel, wpFindSpan(rp.panel.spanKey));
      updateBackBtn();
    }
  }

  // ------------------------------------------------ concordance list
  // `match` is the word_to_strong() result for the tapped word. With a
  // match the list is every occurrence of that Greek word (by Strong's
  // number in the NT, by exact Greek form in the Septuagint); with no
  // match — or when another translation was chosen as the panel's source —
  // it is every verse of the clicked translation containing the word.
  async function loadConcordance(word, match, reqId) {
    const myTok = ++concToken;
    const conc = el("wp-conc");
    concShown = true;
    conc.hidden = dictTab !== "conc";
    conc.classList.add("loading");
    el("wp-conc-word").textContent = word;
    const numBadge = match && match.found && !match.inferred ? match.strong : "";
    el("wp-conc-strong").textContent = numBadge || "";
    el("wp-conc-count").textContent = "…";
    el("wp-conc-list").innerHTML = "";

    // Which translation's text should the verses be shown in? By default
    // the one the tapped word came from (the translation being read); the
    // menu can pin a different one, or ask for the Greek text itself.
    const srcCode = wordPopupState.code;
    const pinned = tapWordSource !== "current" && tapWordSource !== "greek-only" &&
      tapWordSource !== "off" && tapWordSource !== "search" && !!tapWordSource
      ? tapWordSource : null;
    const showCode = pinned || srcCode;
    const showingGreek = tapWordSource === "greek-only" ||
      showCode === GREEK_NT_CODE || showCode === GREEK_OT_CODE;
    let res = null;
    try {
      if (match && match.found && match.lang === "he") {
        // Old Testament word tied to a Hebrew word (OSHB).
        if (tapWordSource === "greek-only") {
          res = await api.hebrew_concordance(match.strong);        // the Hebrew text itself
        } else {
          res = await api.translation_concordance(match.strong, "strong", showCode);
          if (res && res.ok && !res.total) res = await api.word_concordance(word, showCode);
        }
      } else if (match && match.found && showingGreek) {
        res = !match.inferred
          ? await api.greek_concordance(match.strong, "strong", GREEK_NT_CODE)
          : await api.greek_concordance(match.greek, "word", GREEK_OT_CODE);
      } else if (match && match.found) {
        // same Greek word, verse text in the translation being read
        res = !match.inferred
          ? await api.translation_concordance(match.strong, "strong", showCode)
          : await api.translation_concordance(match.greek, "word", showCode);
        if (res && res.ok && !res.total) {
          // nothing mapped (e.g. book not in this translation): fall back
          // to the tapped word itself inside the translation
          res = await api.word_concordance(word, showCode);
        }
      } else if (showingGreek) {
        res = await api.greek_concordance(word, "word", GREEK_NT_CODE);
      } else {
        res = await api.word_concordance(word, showCode);
      }
    } catch (err) {
      res = null;
    }
    if ((reqId !== undefined && reqId !== wordReqId) || myTok !== concToken) return;
    if (!res || !res.ok) {
      el("wp-conc-count").textContent = "";
      el("wp-tab-conc-count").textContent = "";
      el("wp-conc-list").innerHTML =
        '<div class="wp-empty">መረጃ ማግኘት አልተቻለም።</div>';
      conc.classList.remove("loading");
      return;
    }
    el("wp-conc-count").textContent =
      res.total === 1 ? "1 ጥቅስ" : `${res.total} ጥቅሶች`;
    el("wp-tab-conc-count").textContent = res.total;
    renderConcHits(res);
    conc.classList.remove("loading");
  }

  // ------------------------------------------------ dictionary tab
  // Easton / Smith / Hastings / Hitchcock / Schaff entries for the verse
  // (from data/dictionary.db). The Strong's card for the tapped word comes
  // first — titled with the tapped text — followed by any matching Bible
  // dictionary entry.
  let dictTab = "dict";
  let concShown = false;

  function setWpTab(tab) {
    dictTab = tab;
    el("wp-tabs").querySelectorAll(".wp-tab").forEach((b) =>
      b.classList.toggle("active", b.dataset.tab === tab));
    el("wp-dict").hidden = tab !== "dict";
    el("wp-conc").hidden = tab !== "conc" || !concShown;
  }

  function showDictPrompt() {
    el("wp-dict-count").textContent = "";
    el("wp-dict-list").innerHTML =
      '<div class="dict-note">ቃል ተይበው ይፈልጉ · Type a word above to search the dictionary.</div>';
  }

  // Dictionary entry for ONE tapped word: the Strong's card of the Greek
  // word it translates and, when that word is a name/term in the Bible
  // dictionaries, that entry only. `word` is the tapped text; `match` is
  // the word_to_strong() result.
  async function loadDictionary(word, match, reqId) {
    if (!word) { showDictPrompt(); return; }
    const list = el("wp-dict-list");
    const verseNum = wordPopupState.verseNum;
    const noEntry = () => {
      el("wp-dict-count").textContent = "";
      list.innerHTML = '<div class="dict-note">ለ“' + word.replace(/[<>&]/g, "") +
        '” የመዝገበ ቃላት ግቤት አልተገኘም · No dictionary entry found for this word — try the ' +
        'Concordance tab, or search above.</div>';
    };
    if (!match || !match.found) { noEntry(); return; }
    let res = null;
    try {
      // The Septuagint has no Strong's numbers: pass none so the backend
      // marks the entry as a best guess from the word form.
      // (Hebrew matches carry a real Strong's H-number, so they are never "inferred")
      res = await api.dictionary_for_verse(
        current.bookId, current.chapter, verseNum,
        match.lang === "he" ? match.hebrew : match.greek,
        match.inferred ? null : match.strong);
    } catch (err) { res = null; }
    if (reqId !== wordReqId) return;
    if (!res || !res.ok) {
      list.innerHTML = '<div class="dict-note">መዝገበ ቃላቱ አልተገኘም · Dictionary data not found (data/dictionary.db).</div>';
      return;
    }
    res.label = word;
    res.guess = !match.confident;
    renderDictEntries(res.entries, res, null);
    if (!res.lexicon && !res.entries.length) noEntry();
  }

  function renderDictEntries(entries, ctx, note) {
    const list = el("wp-dict-list");
    list.innerHTML = "";
    const lex = ctx && ctx.lexicon;
    el("wp-dict-count").textContent = (entries.length + (lex ? 1 : 0)) || "";
    if (lex) list.appendChild(makeLexCard(lex, ctx && (ctx.label || ctx.word), !!(ctx && ctx.guess)));
    if (!entries.length && lex) return;
    if (!entries.length) {
      list.innerHTML = '<div class="dict-note">ምንም አልተገኘም · No entries found.</div>';
      return;
    }
    if (note) {
      const n = document.createElement("div");
      n.className = "dict-note";
      n.textContent = note;
      list.appendChild(n);
    }
    entries.forEach((e) => list.appendChild(makeDictCard(e, ctx)));
  }

  // Strong's Greek lexicon card (OpenScriptures, from Strong's 1890)
  // `label` is the text the reader tapped (or typed); it is the card's title
  // in place of the bare Strong's number. `guess` flags a weak word match.
  function makeLexCard(lex, label, guess) {
    const card = document.createElement("div");
    card.className = "dict-card lex-card matched";
    const src = document.createElement("div");
    src.className = "dict-note";
    const isHe = lex.lang === "he";
    src.textContent = isHe ? "Strong's Hebrew Dictionary" : "Strong's Dictionary";
    const t = document.createElement("div");
    t.className = "dict-term";
    t.textContent = label || lex.num;
    if (lex.inferred || guess) {
      const bd = document.createElement("span");
      bd.className = "dict-badge dict-badge-soft";
      bd.title = lex.inferred
        ? "This text (Septuagint) carries no Strong's numbers; the entry is the most likely match for this word form."
        : "The match between this word and the Greek text is uncertain; check the Greek word and use the search box if it looks wrong.";
      bd.textContent = "BEST GUESS";
      t.appendChild(bd);
    }
    card.append(src, t);
    card.appendChild(dictRow(isHe ? "Hebrew" : "Greek", lex.lemma,
      isHe ? "dict-hebrew" : "dict-greek"));
    card.appendChild(dictRow("Transliteration", lex.translit));
    if (label && label !== lex.num) card.appendChild(dictRow("Strong's", lex.num));
    const d = document.createElement("div");
    d.className = "dict-row";
    const lb = document.createElement("span");
    lb.className = "dict-label";
    lb.textContent = "Description:";
    d.append(lb);
    // G1234 / H1234 cross-references inside the text open that entry in place
    (lex.text || "").split(/([GH]\d{1,5})/).forEach((part) => {
      if (/^[GH]\d{1,5}$/.test(part)) {
        const a = document.createElement("button");
        a.type = "button";
        a.className = "lex-link";
        a.textContent = part;
        a.addEventListener("click", async () => {
          const r = await api.strongs_entry(part);
          if (r && r.lexicon) {
            pushPanelHistory();      // Back returns to the card it replaced
            card.replaceWith(makeLexCard(r.lexicon, part, false));
          }
        });
        d.appendChild(a);
      } else if (part) {
        d.appendChild(document.createTextNode(part));
      }
    });
    card.appendChild(d);
    if (lex.kjv) card.appendChild(dictRow("KJV usage", lex.kjv));
    const all = document.createElement("button");
    all.type = "button";
    all.className = "dict-more";
    all.textContent = "[ ALL VERSES · ሁሉንም ጥቅሶች ]";
    all.addEventListener("click", () => {
      // every verse where this Greek word occurs, under the same title
      const m = { found: true, strong: lex.num, greek: isHe ? "" : lex.lemma,
                  hebrew: isHe ? lex.lemma : "", lang: isHe ? "he" : "gr",
                  inferred: !!lex.inferred, confident: true,
                  testament: (isHe || lex.inferred) ? "OT" : "NT" };
      pushPanelHistory();
      loadConcordance(label || lex.lemma, m);
      setWpTab("conc");
    });
    card.appendChild(all);
    return card;
  }

  function dictRow(label, value, cls) {
    const r = document.createElement("div");
    r.className = "dict-row";
    const b = document.createElement("span");
    b.className = "dict-label";
    b.textContent = label + ":";
    const v = document.createElement("span");
    if (cls) v.className = cls;
    v.textContent = value;
    r.append(b, v);
    return r;
  }

  function makeDictCard(e, ctx) {
    const card = document.createElement("div");
    card.className = "dict-card" + (e.matched ? " matched" : "");
    const t = document.createElement("div");
    t.className = "dict-term";
    t.textContent = e.name;
    if (e.matched) {
      const bd = document.createElement("span");
      bd.className = "dict-badge";
      bd.textContent = "MATCH";
      t.appendChild(bd);
    }
    card.appendChild(t);
    if (e.matched && ctx && ctx.word) {
      card.appendChild(dictRow(ctx.lang === "he" ? "Hebrew" : "Greek", ctx.word,
        ctx.lang === "he" ? "dict-hebrew" : "dict-greek"));
      card.appendChild(dictRow("Transliteration", ctx.translit));
      if (ctx.strong) card.appendChild(dictRow("Strong's", ctx.strong));
    }
    if (e.meaning) card.appendChild(dictRow("Meaning", e.meaning));
    if (e.defs.length) {
      const d = document.createElement("div");
      d.className = "dict-row";
      const b = document.createElement("span");
      b.className = "dict-label";
      b.textContent = "Description:";
      const p = document.createElement("span");
      p.className = "dict-desc";
      p.append(b, document.createTextNode(e.defs[0].text));
      d.append(p);
      card.appendChild(d);
      const src = document.createElement("div");
      src.className = "dict-row dict-note";
      src.textContent = e.defs.map((x) => x.label).join(" · ");
      card.appendChild(src);
      const more = document.createElement("button");
      more.type = "button";
      more.className = "dict-more";
      more.textContent = "[ READ MORE ]";
      more.addEventListener("click", () => {
        const open = card.classList.toggle("open");
        more.textContent = open ? "[ SHOW LESS ]" : "[ READ MORE ]";
        if (open && e.defs.length > 1 && !card.querySelector(".dict-extra")) {
          const ex = document.createElement("div");
          ex.className = "dict-extra";
          e.defs.slice(1).forEach((x) => {
            const h = document.createElement("div");
            h.className = "dict-src";
            h.textContent = x.label;
            const tx = document.createElement("div");
            tx.className = "dict-desc";
            tx.textContent = x.text;
            ex.append(h, tx);
          });
          d.after(ex);
        }
        const ex = card.querySelector(".dict-extra");
        if (ex) ex.hidden = !open;
      });
      card.appendChild(more);
    }
    if (e.refs.length) {
      const refs = document.createElement("div");
      refs.className = "dict-refs";
      e.refs.slice(0, 14).forEach((r) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "dict-ref";
        b.textContent = `${bookShortName(r.book_id)} ${r.chapter}:${r.verse}`;
        b.addEventListener("click", () => {
          loadChapter(r.book_id, r.chapter, r.verse);
        });
        refs.appendChild(b);
      });
      card.appendChild(refs);
    }
    return card;
  }

  let dictSearchTimer = null;
  function onDictSearchInput() {
    clearTimeout(dictSearchTimer);
    const q = el("dict-q").value.trim();
    // first keystroke of a search: keep the view it replaces
    if (q && !dictSearchActive && !el("word-popup").hidden) {
      pushPanelHistory({ dictQ: "" });
      dictSearchActive = true;
    }
    const tok = ++dictSearchToken;
    dictSearchTimer = setTimeout(async () => {
      if (q.length < 2) { showDictPrompt(); return; }
      const res = await api.dictionary_search(q);
      if (tok !== dictSearchToken) return;
      renderDictEntries(res.entries || [], { lexicon: res.lexicon, label: q }, "የፍለጋ ውጤት · Search results");
    }, 250);
  }

  function renderConcHits(res) {
    const list = el("wp-conc-list");
    list.innerHTML = "";
    if (!res.hits.length) {
      list.innerHTML = '<div class="wp-empty">ውጤት አልተገኘም።</div>';
      return;
    }
    res.hits.forEach((h) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "conc-hit";
      const ref = document.createElement("span");
      ref.className = "conc-ref";
      ref.textContent = `${bookShortName(h.book_id, h.short_name)} ${h.chapter}:${h.verse}`;
      const form = document.createElement("span");
      form.className = "conc-form";
      const isHebrewHit = h.source === "hebrew-oshb";
      const isGreekHit = h.source === GREEK_NT_CODE || h.source === GREEK_OT_CODE || isHebrewHit;
      form.textContent = isGreekHit ? h.word : "";
      const src = document.createElement("span");
      src.className = "conc-src";
      src.textContent = concSourceLabel(h);
      const text = document.createElement("div");
      text.className = "conc-text";
      if (isHebrewHit) { form.classList.add("dict-hebrew"); text.dir = "rtl"; }
      const plain = plainVerseText(h.text || "");
      if (isGreekHit) {
        text.textContent = plain;
      } else {
        const found = highlightWordIn(text, plain, concNeedles(res));
        if (found) form.textContent = found;
      }
      if (!form.textContent) form.hidden = true;
      const head = document.createElement("div");
      head.className = "conc-hit-head";
      head.append(ref, form, src);
      btn.append(head, text);
      btn.addEventListener("click", () => {
        // loadChapter remembers this place (and the open panel) so the
        // Back chip can bring both back
        loadChapter(h.book_id, h.chapter, h.verse);
      });
      list.appendChild(btn);
    });
    if (res.total > res.shown) {
      const more = document.createElement("div");
      more.className = "conc-more";
      more.textContent = `${res.shown} ከ${res.total} ውስጥ ተሳይተዋል — ቀሪዎቹ በፍለጋ ይገኛሉ።`;
      list.appendChild(more);
    }
  }

  // Forms of the tapped word to look for inside each hit's verse text: the
  // aligner's matched stem (e.g. ኤጲስቆጶስ without its prefix) and the tapped
  // text itself, longest first.
  function concNeedles() {
    const m = wordPopupState.match || {};
    const set = new Set();
    [m.matched_text, wordPopupState.word].forEach((w) => { if (w && w.length > 1) set.add(w); });
    return [...set].sort((a, b) => b.length - a.length);
  }

  // Writes `plain` into `node`, wrapping the first word that contains one of
  // the needles in <mark>. Returns the whole word that was marked, or "".
  function highlightWordIn(node, plain, needles) {
    node.textContent = plain;
    const lower = plain.toLowerCase();
    for (const n of needles) {
      const i = lower.indexOf(n.toLowerCase());
      if (i < 0) continue;
      const isWordCh = (ch) => /[\p{L}\p{N}]/u.test(ch || "");
      let a = i, b = i + n.length;
      while (a > 0 && isWordCh(plain[a - 1])) a--;
      while (b < plain.length && isWordCh(plain[b])) b++;
      const mark = document.createElement("mark");
      mark.className = "conc-mark";
      mark.textContent = plain.slice(a, b);
      node.textContent = "";
      node.append(plain.slice(0, a), mark, plain.slice(b));
      return plain.slice(a, b);
    }
    return "";
  }

  function concSourceLabel(h) {
    if (h.source === GREEK_NT_CODE) return "SBLGNT";
    if (h.source === GREEK_OT_CODE) return "LXX";
    if (h.source === "hebrew-oshb") return "OSHB";
    const t = translations.find((x) => x.code === h.source);
    return t ? t.name : h.source || "";
  }

  // The Greek translations store Greek book names; for the compact hit
  // references prefer the active translation's short name for that book
  // (e.g. "ማቴ" / "Mat") so the list stays scannable.
  function bookShortName(bookId, fallback) {
    const all = (nav ? nav.OT.concat(nav.NT) : []);
    const b = all.find((x) => x.id === bookId);
    return b ? b.short_name : (fallback || "");
  }

  // ------------------------------------------------ tap-word source setting
  function setTapWordSource(value, opts = {}) {
    tapWordSource = (!value || value === "greek") ? "current" : value;
    document.documentElement.dataset.tapSource = tapWordSource;
    if (opts.save !== false) {
      api.save_setting("tap_word_source", tapWordSource);
      toast(tapWordSource === "current"
        ? "የቃል ጠቅ፦ አሁን የሚነበበው ትርጉም"
        : tapWordSource === "greek-only"
        ? "የቃል ጠቅ፦ የግሪክ ጥናት (Greek)"
        : tapWordSource === "search"
          ? "የቃል ጠቅ፦ ፍለጋ"
          : tapWordSource === "off"
            ? "የቃል ጠቅ፦ ጠፍቷል"
            : `የቃል ጠቅ፦ ${(translations.find((t) => t.code === tapWordSource) || {}).name || tapWordSource}`);
    }
    renderTranslationMenu();
  }

  function renderTapWordSourceMenu(container) {
    const options = [
      ["current", "አሁን የሚነበበው ትርጉም · Current translation"],
      ["greek-only", "ኦሪጅናል · Original text (Greek SBLGNT / Hebrew OSHB)"],
      ["search", "በአሁኑ ትርጉም ፈልግ · Search"],
      ["off", "ጠፍቷል · Off"],
    ];
    // Greek translations are already covered by "greek-only"; list the rest.
    translations
      .filter((t) => t.code !== GREEK_NT_CODE && t.code !== GREEK_OT_CODE)
      .forEach((t) => options.push([t.code, t.name]));
    options.forEach(([value, label]) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "tap-source-item" + (tapWordSource === value ? " active" : "");
      const dot = document.createElement("span");
      dot.className = "tap-source-dot";
      const body = document.createElement("span");
      body.className = "tap-source-label";
      body.textContent = label;
      item.append(dot, body);
      item.addEventListener("click", (e) => {
        e.stopPropagation();
        setTapWordSource(value);
      });
      container.appendChild(item);
    });
  }

  function makeNoteMarker(kind, idx, payload) {
    // IMPORTANT: this must be an inline text-flow element, not a <button>.
    // Browsers exclude form controls like <button> from the plain-text
    // walk used when serializing a manual text selection to the
    // clipboard — so selecting/copying a passage by hand (not through the
    // in-app Share feature) would silently stop dead at the first
    // footnote/cross-reference icon, even though the rest of the verse is
    // perfectly intact underneath. A <span> with button semantics keeps
    // it clickable and keyboard-accessible without breaking copy/paste.
    const btn = document.createElement("span");
    btn.setAttribute("role", "button");
    btn.tabIndex = 0;
    btn.className = "note-anchor " + (kind === "fn" ? "note-anchor-fn" : "note-anchor-xr");
    btn.textContent = kind === "fn" ? NOTE_LETTERS[idx % NOTE_LETTERS.length] : "↗";
    btn.title = kind === "fn" ? "ማስታወሻ" : "ተመሳሳይ ጥቅሶች";
    btn.addEventListener("click", (e) => openAnchorPopover(e, kind, payload));
    btn.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openAnchorPopover(e, kind, payload);
      }
    });
    return btn;
  }

  function openAnchorPopover(e, kind, payload) {
    e.stopPropagation();
    const pop = el("note-anchor-popover");
    const rect = e.target.getBoundingClientRect();
    pop.style.top = Math.min(rect.bottom + 8, window.innerHeight - 220) + "px";
    pop.style.left = Math.min(Math.max(rect.left - 20, 12), window.innerWidth - 320) + "px";
    pop.hidden = false;
    pop.querySelector(".note-anchor-kind").textContent =
      kind === "fn" ? "ማስታወሻ · Footnote" : "ተመሳሳይ ጥቅሶች · Cross-references";
    const body = pop.querySelector(".note-anchor-body");
    body.innerHTML = "";
    if (kind === "fn") {
      const p = document.createElement("p");
      // An empty footnote body means the marker survived in the verse text
      // but its note text was lost somewhere upstream (e.g. a database from
      // an older app version). Show a friendly placeholder instead of what
      // would otherwise look like a broken, blank popover.
      p.textContent = payload || "ምንም የማስታወሻ ጽሑፍ አልተገኘም።";
      body.appendChild(p);
    } else {
      const citations = payload || [];
      if (!citations.length) {
        body.innerHTML = '<p class="empty-note">ምንም ማጣቀሻ የለም</p>';
      }
      citations.forEach((c) => {
        const item = document.createElement("button");
        item.type = "button";
        item.className = "xref-item" + (c.ref && c.ref.book_id ? "" : " unresolved");
        item.textContent = c.text;
        if (c.ref && c.ref.book_id) {
          item.addEventListener("click", () => {
            pop.hidden = true;
            loadChapter(c.ref.book_id, c.ref.chapter || 1, c.ref.verse || undefined);
          });
        } else {
          item.disabled = true;
        }
        body.appendChild(item);
      });
    }
  }

  function applyNoteMarkers() {
    document.querySelectorAll(".verse").forEach((vEl) => {
      const verseNum = parseInt(vEl.dataset.verse, 10);
      const end = parseInt(vEl.dataset.verseEnd || vEl.dataset.verse, 10);
      const hasNote = Object.keys(notesCache).some((k) => {
        const n = parseInt(k, 10);
        return n >= verseNum && n <= end && notesCache[k].content;
      });
      vEl.classList.toggle("has-note", hasNote);
    });
  }

  const HIGHLIGHT_COLORS = ["yellow", "green", "blue", "pink", "purple", "orange"];

  function applyHighlightMarkers() {
    document.querySelectorAll(".verse").forEach((vEl) => {
      const verseNum = parseInt(vEl.dataset.verse, 10);
      const end = parseInt(vEl.dataset.verseEnd || vEl.dataset.verse, 10);
      const textEl = vEl.querySelector(".verse-text");
      if (!textEl) return;
      textEl.classList.remove("hl", ...HIGHLIGHT_COLORS.map((c) => `hl-${c}`));
      let color = null;
      for (let n = verseNum; n <= end && !color; n++) {
        if (highlightsCache[n]) color = highlightsCache[n];
      }
      if (color && HIGHLIGHT_COLORS.includes(color)) {
        textEl.classList.add("hl", `hl-${color}`);
      }
    });
  }

  // ================================== highlights of SELECTED text
  // Select some words, right-click, pick a colour: only that stretch of text
  // is highlighted (the verse-number popover still highlights a whole verse).
  //
  // A highlight is stored as character offsets into the verse's displayed
  // plain text -- every text node of .verse-text except footnote/xref
  // markers -- plus the translation code (offsets only fit the wording they
  // were made in) and the highlighted snippet itself. Offsets don't depend
  // on how the text is currently split into <span>/<mark> nodes, so they can
  // be measured even while earlier highlights are painted.

  // text nodes that make up a verse's readable text (not the a / ↗ markers)
  function verseTextNodes(vt) {
    const out = [];
    const w = document.createTreeWalker(vt, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) =>
        n.parentElement && n.parentElement.closest(".note-anchor")
          ? NodeFilter.FILTER_REJECT
          : NodeFilter.FILTER_ACCEPT,
    });
    let n;
    while ((n = w.nextNode())) out.push(n);
    return out;
  }

  // translation a rendered verse belongs to (matters in the parallel view,
  // where the second column shows a different translation)
  function codeForVerseEl(vEl) {
    const col = vEl.closest(".parallel-col");
    if (col && col.parentElement && col !== col.parentElement.firstElementChild && parallelCode) {
      return parallelCode;
    }
    return currentTranslation ? currentTranslation.code : "";
  }

  function unwrapTextHighlights(root) {
    root.querySelectorAll("mark.tx-hl").forEach((m) => {
      const parent = m.parentNode;
      while (m.firstChild) parent.insertBefore(m.firstChild, m);
      parent.removeChild(m);
      parent.normalize();
    });
  }

  // Paints textHlCache onto whatever verses are on screen.
  function applyTextHighlights() {
    const roots = [el("verses-container"), el("parallel-container")];
    roots.forEach((root) => {
      if (!root || root.hidden) return;
      unwrapTextHighlights(root);
      root.querySelectorAll(".verse").forEach((vEl) => {
        const vt = vEl.querySelector(".verse-text");
        if (!vt || vt.classList.contains("empty")) return;
        const verseNum = parseInt(vEl.dataset.verse, 10);
        const code = codeForVerseEl(vEl);
        const list = textHlCache.filter((h) => h.verse === verseNum && h.code === code);
        if (!list.length) return;
        list.forEach((h) => paintTextHighlight(vt, h));
      });
    });
  }

  function paintTextHighlight(vt, h) {
    if (!HIGHLIGHT_COLORS.includes(h.color)) return;
    let nodes = verseTextNodes(vt);
    const plain = nodes.map((n) => n.data).join("");
    let s = h.start, e = h.end;
    // If the wording no longer matches what was highlighted (e.g. the
    // translation was re-imported), look for the snippet; else skip it.
    if (h.text && plain.slice(s, e) !== h.text) {
      const idx = plain.indexOf(h.text);
      if (idx < 0) return;
      s = idx;
      e = idx + h.text.length;
    }
    if (e <= s || e > plain.length) return;
    const pieces = [];
    let pos = 0;
    nodes.forEach((n) => {
      const ns = pos, ne = pos + n.data.length;
      pos = ne;
      const a = Math.max(s, ns), b = Math.min(e, ne);
      if (b > a) pieces.push({ node: n, a: a - ns, b: b - ns });
    });
    pieces.forEach(({ node, a, b }) => {
      const r = document.createRange();
      r.setStart(node, a);
      r.setEnd(node, b);
      const mark = document.createElement("mark");
      mark.className = `tx-hl tx-hl-${h.color}`;
      mark.dataset.hid = h.id;
      r.surroundContents(mark);
    });
  }

  // number of readable characters in vt before the DOM point (node, off)
  function textOffsetAt(vt, node, off) {
    const pt = document.createRange();
    pt.setStart(node, off);
    pt.collapse(true);
    let total = 0;
    for (const tn of verseTextNodes(vt)) {
      const tr = document.createRange();
      tr.selectNodeContents(tn);
      const c = tr.comparePoint(pt.startContainer, pt.startOffset);
      if (c < 0) break;                       // point is before this node
      if (c === 0) {                          // point is inside this node
        total += pt.startContainer === tn ? pt.startOffset : 0;
        break;
      }
      total += tn.data.length;                // point is after this node
    }
    return total;
  }

  // The selection (or the highlight under the pointer) as per-verse
  // character ranges, or null when there is nothing to act on.
  function collectSelectionSegments(e) {
    const container = e.currentTarget;
    const sel = window.getSelection();
    let col = e.target.closest ? e.target.closest(".parallel-col") : null;
    if (!col && container.id === "parallel-container" && sel && sel.rangeCount) {
      const sc = sel.getRangeAt(0).startContainer;
      const host = sc.nodeType === 1 ? sc : sc.parentElement;
      col = host && host.closest(".parallel-col");
    }
    // Side-by-side view: only ever act on ONE column (one translation).
    if (!col && container.id === "parallel-container") return null;
    const root = col || container;
    const segments = [];
    let code = "";

    if (sel && !sel.isCollapsed && sel.rangeCount) {
      const range = sel.getRangeAt(0);
      root.querySelectorAll(".verse").forEach((vEl) => {
        const vt = vEl.querySelector(".verse-text");
        if (!vt || vt.classList.contains("empty")) return;
        const whole = document.createRange();
        whole.selectNodeContents(vt);
        const cs = whole.comparePoint(range.startContainer, range.startOffset);
        const ce = whole.comparePoint(range.endContainer, range.endOffset);
        if (cs > 0 || ce < 0) return; // selection starts after / ends before this verse
        const plain = verseTextNodes(vt).map((n) => n.data).join("");
        let start = cs < 0 ? 0 : textOffsetAt(vt, range.startContainer, range.startOffset);
        let end = ce > 0 ? plain.length : textOffsetAt(vt, range.endContainer, range.endOffset);
        while (start < end && /\s/.test(plain[start])) start++;
        while (end > start && /\s/.test(plain[end - 1])) end--;
        if (end <= start) return;
        segments.push({
          verse: parseInt(vEl.dataset.verse, 10),
          verseEnd: parseInt(vEl.dataset.verseEnd || vEl.dataset.verse, 10),
          start, end, text: plain.slice(start, end),
        });
        code = code || codeForVerseEl(vEl);
      });
    }

    if (!segments.length) {
      // No selection: right-clicking an existing highlight edits that one.
      const mk = e.target.closest ? e.target.closest("mark.tx-hl") : null;
      const h = mk && textHlCache.find((x) => String(x.id) === mk.dataset.hid);
      if (!h) return null;
      const vEl = mk.closest(".verse");
      segments.push({
        verse: h.verse,
        verseEnd: parseInt((vEl && vEl.dataset.verseEnd) || h.verse, 10),
        start: h.start, end: h.end, text: h.text,
      });
      code = h.code;
    }
    return { segments, code };
  }

  // Colour shared by every existing highlight the segments touch, if any.
  function activeColorForSegments(segments, code) {
    const colors = new Set();
    let covered = 0;
    segments.forEach((sg) => {
      textHlCache.forEach((h) => {
        if (h.code === code && h.verse === sg.verse && h.start < sg.end && h.end > sg.start) {
          colors.add(h.color);
          covered++;
        }
      });
    });
    return covered && colors.size === 1 ? [...colors][0] : "none";
  }

  function handleReaderContextMenu(e) {
    const info = collectSelectionSegments(e);
    if (!info) { hideSelMenu(); return; } // nothing selected -> normal browser menu
    e.preventDefault();
    openSelMenu(e.clientX, e.clientY, info);
  }

  function openSelMenu(x, y, info) {
    const menu = el("sel-menu");
    const { segments, code } = info;
    const first = segments[0], last = segments[segments.length - 1];
    selMenuState = {
      segments, code,
      bookId: current.bookId, chapter: current.chapter,
      verses: [...new Set(segments.map((sg) => sg.verse))],
      text: segments.map((sg) => sg.text).join(" "),
    };
    const label = last.verseEnd > first.verse
      ? `${first.verse}–${last.verseEnd}` : String(first.verse);
    selMenuState.label = `${el("chapter-book-name").textContent} ${current.chapter}:${label}`;
    selMenuState.firstVerse = first.verse;
    selMenuState.lastVerse = last.verseEnd;
    el("sel-menu-ref").textContent = selMenuState.label;

    refreshSelMenuState();
    menu.hidden = false;
    // keep it on screen
    const w = menu.offsetWidth, h = menu.offsetHeight;
    menu.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 8)) + "px";
    menu.style.top = Math.max(8, Math.min(y, window.innerHeight - h - 8)) + "px";
  }

  function hideSelMenu() {
    const menu = el("sel-menu");
    if (menu) menu.hidden = true;
    selMenuState = null;
  }

  function refreshSelMenuState() {
    const st = selMenuState;
    if (!st) return;
    const active = activeColorForSegments(st.segments, st.code);
    el("sel-highlight-row").querySelectorAll(".hl-swatch").forEach((b) =>
      b.classList.toggle("active", b.dataset.color === active));
    const star = el("sel-star-btn");
    const allMarked = st.verses.every((v) => bookmarkKeys.has(`${st.bookId}:${st.chapter}:${v}`));
    star.textContent = allMarked ? "★" : "☆";
    star.classList.toggle("is-marked", allMarked);
    star.title = allMarked ? "ምልክት አጥፋ" : "ምልክት አድርግ";
  }

  async function applySelMenuColor(color) {
    const st = selMenuState;
    if (!st) return;
    const segs = st.segments.map(({ verse, start, end, text }) => ({ verse, start, end, text }));
    const res = await api.apply_text_highlights(st.bookId, st.chapter, st.code, segs, color);
    // the person may have moved to another chapter while this was in flight
    if (st.bookId === current.bookId && st.chapter === current.chapter) {
      textHlCache = res;
      applyTextHighlights();
    }
    const sel = window.getSelection();
    if (sel) sel.removeAllRanges();
    hideSelMenu();
  }

  async function toggleSelMenuStar() {
    const st = selMenuState;
    if (!st) return;
    const keyOf = (v) => `${st.bookId}:${st.chapter}:${v}`;
    const allMarked = st.verses.every((v) => bookmarkKeys.has(keyOf(v)));
    for (const v of st.verses) {
      const has = bookmarkKeys.has(keyOf(v));
      if (allMarked && has) await api.remove_bookmark(st.bookId, st.chapter, v);
      else if (!allMarked && !has) await api.add_bookmark(st.bookId, st.chapter, v);
    }
    if (!allMarked) toast("ምልክት ታክሏል");
    await refreshBookmarks();
    renderVersesBookmarkState();
    refreshSelMenuState();
  }

  async function copySelMenuText() {
    const st = selMenuState;
    if (!st) return;
    try {
      await navigator.clipboard.writeText(st.text);
    } catch (_) {
      document.execCommand("copy"); // selection is still live; the browser copies it
    }
    toast("ተቀድቷል");
    hideSelMenu();
  }

  function wireSelectionMenu() {
    ["verses-container", "parallel-container"].forEach((id) => {
      const c = el(id);
      if (c) c.addEventListener("contextmenu", handleReaderContextMenu);
    });
    const menu = el("sel-menu");
    // clicking inside the menu must not collapse the text selection
    menu.addEventListener("mousedown", (e) => e.preventDefault());
    menu.addEventListener("contextmenu", (e) => e.preventDefault());
    menu.querySelectorAll(".hl-swatch").forEach((b) =>
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        applySelMenuColor(b.dataset.color);
      }));
    el("sel-star-btn").addEventListener("click", (e) => { e.stopPropagation(); toggleSelMenuStar(); });
    el("sel-copy-btn").addEventListener("click", (e) => { e.stopPropagation(); copySelMenuText(); });
    el("sel-share-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      const st = selMenuState;
      if (!st) return;
      openShareModal(st.label, st.text);
      hideSelMenu();
    });
    // dismiss: click/right-click elsewhere, scroll, resize
    document.addEventListener("mousedown", (e) => {
      if (!menu.hidden && !menu.contains(e.target)) hideSelMenu();
    });
    window.addEventListener("resize", hideSelMenu);
    el("content-scroll").addEventListener("scroll", hideSelMenu, { passive: true });
  }

  // ------------------------------------------------------------- controls
  function wireGlobalControls() {
    el("toggle-nav-btn").addEventListener("click", () => {
      const rail = el("nav-rail");
      const wasCollapsed = rail.classList.contains("collapsed");
      rail.classList.toggle("collapsed");
      if (wasCollapsed) scrollNavToActiveBook();
    });
    el("toggle-drawer-btn").addEventListener("click", () =>
      el("drawer").classList.toggle("open")
    );
    el("close-drawer-btn").addEventListener("click", () =>
      el("drawer").classList.remove("open")
    );

    el("font-inc").addEventListener("click", () => changeFontSize(1));
    el("font-dec").addEventListener("click", () => changeFontSize(-1));

    el("font-family-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      renderFontFamilyMenu();
      el("font-family-menu").hidden = !el("font-family-menu").hidden;
    });
    el("theme-toggle").addEventListener("click", toggleTheme);

    // ---- search + quick jump
    let searchTimer = null;
    let jumpTimer = null;
    el("nav-search-input").addEventListener("input", (e) => {
      clearTimeout(searchTimer);
      clearTimeout(jumpTimer);
      const q = e.target.value.trim();
      if (!q) {
        el("search-results").hidden = true;
        el("search-results").innerHTML = "";
        el("scripture-card").hidden = false;
        el("jump-suggestion").hidden = true;
        return;
      }
      jumpTimer = setTimeout(() => checkQuickJump(q), 120);
      searchTimer = setTimeout(() => runSearch(q), 220);
    });
    el("nav-search-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        const ref = el("jump-suggestion").dataset;
        if (ref.bookId) {
          e.preventDefault();
          goToJumpSuggestion();
        }
      }
    });

    // ---- parallel/compare view
    el("parallel-toggle-btn").addEventListener("click", toggleParallelView);
    el("parallel-close-btn").addEventListener("click", closeParallelView);
    el("parallel-pick-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      renderParallelPickMenu();
      el("parallel-pick-menu").hidden = !el("parallel-pick-menu").hidden;
    });

    // ---- multi-verse selection bar
    el("multi-select-share-btn").addEventListener("click", openShareModalFromSelection);
    el("multi-select-clear-btn").addEventListener("click", clearVerseSelection);

    // ---- delegated tap-word concordance click (see handleTapWordClick)
    el("verses-container").addEventListener("click", handleTapWordClick);
    el("parallel-container").addEventListener("click", handleTapWordClick);

    // ---- tap-word study popup (Greek concordance by default)
    el("word-popup").querySelector(".wp-close").addEventListener("click", hideWordPopup);
    el("wp-back").addEventListener("click", panelBack);
    el("return-chip-btn").addEventListener("click", returnToPreviousPlace);
    el("return-chip-x").addEventListener("click", () => { returnStack = []; updateReturnChip(); });
    el("wp-tabs").querySelectorAll(".wp-tab").forEach((b) =>
      b.addEventListener("click", () => setWpTab(b.dataset.tab)));
    el("dict-q").addEventListener("input", onDictSearchInput);
    el("word-popup").querySelector(".wp-search-link").addEventListener("click", (e) => {
      e.stopPropagation();
      const word = wordPopupState.word || el("wp-conc-word").textContent;
      if (!word) return;
      hideWordPopup();
      searchWordOccurrences(word);
    });

    // ---- reading-plan auto-completion: scrolling near the end of a
    // chapter that's part of today's plan reading counts as "read"
    let planScrollTimer = null;
    el("content-scroll").addEventListener("scroll", () => {
      clearTimeout(planScrollTimer);
      planScrollTimer = setTimeout(checkPlanReadProgress, 150);
    });

    // ---- reading plans
    el("reading-plan-btn").addEventListener("click", openPlanModal);
    el("plan-close-btn").addEventListener("click", closePlanModal);
    el("plan-back-btn").addEventListener("click", showPlanList);
    el("plan-backdrop").addEventListener("click", (e) => {
      if (e.target === el("plan-backdrop")) closePlanModal();
    });

    // ---- about modal
    el("nav-brand-btn").addEventListener("click", openAboutModal);
    el("nav-brand-btn").addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openAboutModal(); }
    });
    el("about-close-btn").addEventListener("click", closeAboutModal);
    el("about-backdrop").addEventListener("click", (e) => {
      if (e.target === el("about-backdrop")) closeAboutModal();
    });

    // ---- more menu (backup / restore)
    el("more-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      el("more-menu").hidden = !el("more-menu").hidden;
    });
    el("backup-export-btn").addEventListener("click", async () => {
      el("more-menu").hidden = true;
      const res = await api.export_backup();
      if (res && res.ok) toast("ምትኬ ተቀምጧል");
      else if (!(res && res.cancelled)) toast("ምትኬ ማስቀመጥ አልተቻለም", "error");
    });
    el("backup-import-btn").addEventListener("click", async () => {
      el("more-menu").hidden = true;
      const res = await api.import_backup();
      if (res && res.ok) {
        toast("ምትኬ ተመልሷል");
        await refreshBookmarks();
        if (current.bookId) {
          notesCache = await api.get_notes_for_chapter(current.bookId, current.chapter);
          applyNoteMarkers();
          highlightsCache = await api.get_highlights_for_chapter(current.bookId, current.chapter);
          applyHighlightMarkers();
          textHlCache = await api.get_text_highlights_for_chapter(current.bookId, current.chapter);
          applyTextHighlights();
        }
      } else if (!(res && res.cancelled)) {
        toast("ምትኬ መልስ አልተቻለም", "error");
      }
    });
    el("print-export-btn").addEventListener("click", () => {
      el("more-menu").hidden = true;
      openPrintModal();
    });
    el("reminder-toggle-btn").addEventListener("click", () => {
      el("more-menu").hidden = true;
      openReminderModal();
    });

    // ---- daily reminder modal
    el("reminder-close-btn").addEventListener("click", closeReminderModal);
    el("reminder-cancel-btn").addEventListener("click", closeReminderModal);
    el("reminder-backdrop").addEventListener("click", (e) => {
      if (e.target === el("reminder-backdrop")) closeReminderModal();
    });
    el("reminder-enabled-input").addEventListener("change", (e) => {
      el("reminder-time-field").classList.toggle("disabled", !e.target.checked);
    });
    el("reminder-now-btn").addEventListener("click", () => {
      el("reminder-time-input").value = nowLocalHHMM();
    });
    el("reminder-save-btn").addEventListener("click", saveReminderSettings);

    // ---- verse share modal
    el("share-close-btn").addEventListener("click", closeShareModal);
    el("share-backdrop").addEventListener("click", (e) => {
      if (e.target === el("share-backdrop")) closeShareModal();
    });
    el("share-copy-text-btn").addEventListener("click", copyShareText);
    el("share-copy-image-btn").addEventListener("click", copyShareImage);
    el("share-download-image-btn").addEventListener("click", downloadShareImage);

    // ---- print / export modal
    el("print-close-btn").addEventListener("click", closePrintModal);
    el("print-cancel-btn").addEventListener("click", closePrintModal);
    el("print-backdrop").addEventListener("click", (e) => {
      if (e.target === el("print-backdrop")) closePrintModal();
    });
    el("print-confirm-btn").addEventListener("click", runPrintExport);

    // ---- translation menu
    el("translation-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = el("translation-menu");
      menu.hidden = !menu.hidden;
    });
    el("open-import-btn").addEventListener("click", () => {
      el("translation-menu").hidden = true;
      openImportModal();
    });
    document.addEventListener("click", (e) => {
      const menu = el("translation-menu");
      if (!menu.hidden && !e.target.closest(".translation-wrap")) {
        menu.hidden = true;
      }
      const pop = el("note-popover");
      if (!pop.hidden && !pop.contains(e.target) && !e.target.closest(".verse-num")) {
        pop.hidden = true;
      }
      // The word panel is docked on the right and stays open while the
      // person keeps reading / tapping other words; close it with × or Esc.
      const anchorPop = el("note-anchor-popover");
      if (!anchorPop.hidden && !anchorPop.contains(e.target) && !e.target.closest(".note-anchor")) {
        anchorPop.hidden = true;
      }
      const parallelMenu = el("parallel-pick-menu");
      if (!parallelMenu.hidden && !e.target.closest(".parallel-bar")) {
        parallelMenu.hidden = true;
      }
      const moreMenu = el("more-menu");
      if (!moreMenu.hidden && !e.target.closest(".more-wrap")) {
        moreMenu.hidden = true;
      }
      const fontMenu = el("font-family-menu");
      if (!fontMenu.hidden && !e.target.closest(".font-family-wrap")) {
        fontMenu.hidden = true;
      }
    });
    el("note-anchor-popover")
      .querySelector(".note-anchor-close")
      .addEventListener("click", () => {
        el("note-anchor-popover").hidden = true;
      });

    // ---- import modal
    el("import-close-btn").addEventListener("click", closeImportModal);
    el("import-cancel-btn").addEventListener("click", closeImportModal);
    el("import-backdrop").addEventListener("click", (e) => {
      if (e.target === el("import-backdrop")) closeImportModal();
    });
    el("import-file-btn").addEventListener("click", pickImportFile);
    el("import-confirm-btn").addEventListener("click", confirmImport);

    // ---- verse of the day
    el("verse-of-day").querySelector(".votd-dismiss").addEventListener("click", (e) => {
      e.stopPropagation();
      votdDismissed = true;   // stay hidden for the rest of this session
      el("verse-of-day").hidden = true;
    });
    el("verse-of-day").addEventListener("click", () => {
      const ref = el("verse-of-day").dataset;
      if (ref.bookId) {
        loadChapter(parseInt(ref.bookId, 10), parseInt(ref.chapter, 10),
          parseInt(ref.verse, 10));
      }
    });

    // ---- keyboard shortcuts
    document.addEventListener("keydown", (e) => {
      const tag = (e.target.tagName || "").toLowerCase();
      const inField = tag === "input" || tag === "textarea";
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        el("nav-rail").classList.remove("collapsed");
        el("nav-search-input").focus();
        return;
      }
      // TAB closes the word-study panel when it is open (from anywhere,
      // including its own search box), instead of moving focus.
      if (e.key === "Tab" && !el("word-popup").hidden) {
        e.preventDefault();
        hideWordPopup();
        return;
      }
      // Back / undo: Alt+Left (anywhere) or Ctrl+Z (outside text fields).
      // First the panel's own history, then the place the reader jumped from.
      const undoKey = (e.altKey && e.key === "ArrowLeft") ||
        ((e.ctrlKey || e.metaKey) && !e.shiftKey && !inField && (e.key === "z" || e.key === "Z"));
      if (undoKey && (wpHistory.length || returnStack.length)) {
        e.preventDefault();
        if (!el("word-popup").hidden && wpHistory.length) panelBack();
        else returnToPreviousPlace();
        return;
      }
      if (inField) return;
      if (e.key === "Tab") {
        // Tab opens/closes the book sidebar instead of moving keyboard
        // focus around the page (there's no meaningful tab-order here).
        e.preventDefault();
        el("toggle-nav-btn").click();
        return;
      }
      // Only the arrow keys drive scrolling / page (chapter) changes here —
      // Up/Down scroll the reading pane, Left/Right change chapter. Other
      // keys that browsers normally use to scroll (Space, Page Up/Down,
      // Home/End) are deliberately blocked so navigation stays limited to
      // the arrow keys only.
      if (e.key === "ArrowUp") {
        e.preventDefault();
        if (!e.repeat) {
          scrollKeysHeld.up = true;
          startScrollAnimation();
        }
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        if (!e.repeat) {
          scrollKeysHeld.down = true;
          startScrollAnimation();
        }
      } else if (e.key === "ArrowLeft" && !el("prev-chapter-btn").disabled) {
        el("prev-chapter-btn").click();
      } else if (e.key === "ArrowRight" && !el("next-chapter-btn").disabled) {
        el("next-chapter-btn").click();
      } else if ([" ", "Spacebar", "PageUp", "PageDown", "Home", "End"].includes(e.key)) {
        e.preventDefault();
      } else if (e.key === "Escape") {
        hideSelMenu();
        el("note-popover").hidden = true;
        el("note-anchor-popover").hidden = true;
        hideWordPopup();
        el("translation-menu").hidden = true;
        el("more-menu").hidden = true;
        el("parallel-pick-menu").hidden = true;
        el("font-family-menu").hidden = true;
        closeImportModal();
        closeAboutModal();
        closePlanModal();
        closeShareModal();
        closePrintModal();
        closeReminderModal();
        clearVerseSelection();
      }
    });

    // Release whichever arrow key stopped being held so the scroll loop
    // eases to a stop instead of continuing forever. Also reset on
    // blur/visibility-change so a key released while the window was
    // unfocused (e.g. after Alt+Tab) can't leave scrolling stuck on.
    document.addEventListener("keyup", (e) => {
      if (e.key === "ArrowUp") scrollKeysHeld.up = false;
      else if (e.key === "ArrowDown") scrollKeysHeld.down = false;
    });
    window.addEventListener("blur", releaseAllScrollKeys);
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) releaseAllScrollKeys();
    });
  }

  // ------------------------------------------------------- quick jump
  async function checkQuickJump(query) {
    const box = el("jump-suggestion");
    // only bother the backend for things that look like a reference
    // (letters/Amharic script optionally followed by numbers), not full
    // sentences someone is searching full text for.
    if (!/^[0-9]?\s*[A-Za-z\u1200-\u137f]+[\s.]*\d*[:\s]*\d*$/.test(query)) {
      box.hidden = true;
      return;
    }
    const ref = await api.resolve_reference(query);
    if (!ref || !ref.book_id) {
      box.hidden = true;
      return;
    }
    box.dataset.bookId = ref.book_id;
    box.dataset.chapter = ref.chapter;
    box.dataset.verse = ref.verse || "";
    const where = ref.verse
      ? `${ref.book_name} ${ref.chapter}:${ref.verse}`
      : `${ref.book_name} ${ref.chapter}`;
    box.innerHTML =
      `<svg viewBox="0 0 24 24" width="14" height="14"><path fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" d="m9 6 6 6-6 6"/></svg>` +
      `<span>ወደ <b>${escapeHtml(where)}</b> ዝለል <span class="jump-hint">Enter ↵</span></span>`;
    box.hidden = false;
    box.onclick = goToJumpSuggestion;
  }

  function goToJumpSuggestion() {
    const ref = el("jump-suggestion").dataset;
    if (!ref.bookId) return;
    loadChapter(parseInt(ref.bookId, 10), parseInt(ref.chapter, 10),
      ref.verse ? parseInt(ref.verse, 10) : undefined);
    el("jump-suggestion").hidden = true;
    el("search-results").hidden = true;
    el("nav-search-input").value = "";
  }

  // --------------------------------------------------------------- search
  let searchFilters = { scope: "current", testament: "ALL", mode: "phrase" };
  let lastQuery = "";

  async function runSearch(query) {
    lastQuery = query;
    const results = await api.search(
      query, searchFilters.scope, searchFilters.testament, searchFilters.mode
    );
    el("scripture-card").hidden = true;
    const box = el("search-results");
    box.hidden = false;
    box.innerHTML = "";
    box.appendChild(renderSearchFilterBar());
    const meta = document.createElement("div");
    meta.className = "search-meta";
    meta.textContent = `${results.length} ውጤት ለ “${query}”`;
    box.appendChild(meta);
    results.forEach((r) => {
      const card = document.createElement("div");
      card.className = "search-hit";
      const verseLabel = r.verse_end && r.verse_end !== r.verse
        ? `${r.verse}–${r.verse_end}` : String(r.verse);
      const badge = searchFilters.scope === "all" && !r.is_current_translation
        ? `<span class="hit-translation">${escapeHtml(r.translation_name)}</span>` : "";
      card.innerHTML =
        `<div class="hit-ref">${escapeHtml(r.book_name)} ${r.chapter}:${verseLabel}${badge}</div>` +
        `<div class="hit-text">${highlightTerm(plainVerseText(r.text), query)}</div>`;
      card.addEventListener("click", () =>
        loadChapter(r.book_id, r.chapter, r.verse)
      );
      box.appendChild(card);
    });
  }

  function renderSearchFilterBar() {
    const bar = document.createElement("div");
    bar.className = "search-filter-bar";

    const scopeGroup = makeFilterGroup(
      [["current", "የአሁኑ ትርጉም"], ["all", "ሁሉም ትርጉሞች"]],
      searchFilters.scope,
      (v) => { searchFilters.scope = v; runSearch(lastQuery); }
    );
    const testamentGroup = makeFilterGroup(
      [["ALL", "ሁሉም"], ["OT", "ብሉይ ኪዳን"], ["NT", "አዲስ ኪዳን"]],
      searchFilters.testament,
      (v) => { searchFilters.testament = v; runSearch(lastQuery); }
    );
    const modeGroup = makeFilterGroup(
      [["phrase", "ሐረግ"], ["words", "ቃላት"]],
      searchFilters.mode,
      (v) => { searchFilters.mode = v; runSearch(lastQuery); }
    );
    bar.appendChild(scopeGroup);
    bar.appendChild(testamentGroup);
    bar.appendChild(modeGroup);
    return bar;
  }

  function makeFilterGroup(options, active, onPick) {
    const group = document.createElement("div");
    group.className = "filter-group";
    options.forEach(([value, label]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "filter-pill" + (value === active ? " active" : "");
      btn.textContent = label;
      btn.addEventListener("click", () => onPick(value));
      group.appendChild(btn);
    });
    return group;
  }

  function highlightTerm(text, term) {
    const safe = escapeHtml(text);
    const t = term.trim();
    if (!t) return safe;
    const idx = safe.indexOf(escapeHtml(t));
    if (idx === -1) return safe;
    return (
      safe.slice(0, idx) +
      `<strong>` +
      safe.slice(idx, idx + t.length) +
      `</strong>` +
      safe.slice(idx + t.length)
    );
  }

  function escapeHtml(s) {
    const d = document.createElement("div");
    d.textContent = s == null ? "" : String(s);
    return d.innerHTML;
  }

  // ---------------------------------------------------------- verse of day
  let votdDismissed = false;   // once dismissed, do not pop up again this session

  async function showVerseOfDay() {
    if (votdDismissed) return;
    const v = await api.verse_of_day();
    if (!v) return;
    const banner = el("verse-of-day");
    banner.dataset.bookId = v.book_id;
    banner.dataset.chapter = v.chapter;
    banner.dataset.verse = v.verse;
    banner.querySelector(".votd-text").textContent = plainVerseText(v.text || "");
    const verseLabel = v.verse_end && v.verse_end !== v.verse
      ? `${v.verse}–${v.verse_end}` : String(v.verse);
    banner.querySelector(".votd-ref").textContent =
      `${v.short_name} ${v.chapter}:${verseLabel}`;
    banner.hidden = false;
  }

  // ------------------------------------------------------------- bookmarks
  async function refreshBookmarks() {
    const [list, tags] = await Promise.all([api.list_bookmarks(), api.list_all_tags()]);
    bookmarksCache = list;
    allTagsCache = tags;
    bookmarkKeys = new Set(list.map((b) => `${b.book_id}:${b.chapter}:${b.verse}`));
    if (activeTagFilter && !tags.includes(activeTagFilter)) activeTagFilter = null;
    renderBookmarkTagBar();
    renderBookmarkDrawer(
      activeTagFilter
        ? list.filter((b) => (b.tags || []).includes(activeTagFilter))
        : list
    );
  }

  function renderBookmarkTagBar() {
    const bar = el("bookmark-tag-bar");
    if (!allTagsCache.length) {
      bar.hidden = true;
      bar.innerHTML = "";
      return;
    }
    bar.hidden = false;
    bar.innerHTML = "";
    const allPill = document.createElement("button");
    allPill.type = "button";
    allPill.className = "tag-filter-pill" + (activeTagFilter ? "" : " active");
    allPill.textContent = "ሁሉም";
    allPill.addEventListener("click", () => {
      activeTagFilter = null;
      refreshBookmarks();
    });
    bar.appendChild(allPill);
    allTagsCache.forEach((tag) => {
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = "tag-filter-pill" + (activeTagFilter === tag ? " active" : "");
      pill.textContent = tag;
      pill.addEventListener("click", () => {
        activeTagFilter = activeTagFilter === tag ? null : tag;
        refreshBookmarks();
      });
      bar.appendChild(pill);
    });
  }

  function renderBookmarkDrawer(list) {
    const box = el("bookmark-list");
    box.innerHTML = "";
    if (!list.length) {
      box.innerHTML = activeTagFilter
        ? `<div class="empty-note">በ“${escapeHtml(activeTagFilter)}” መለያ ምንም ምልክት የለም።</div>`
        : `<div class="empty-note">ገና ምንም ምልክት አልተደረገም።<br>ጥቅስ ቁጥር ላይ ተጭነው ምልክት ያድርጉ።</div>`;
      return;
    }
    list.forEach((b) => {
      const item = document.createElement("div");
      item.className = "bookmark-item";
      const text = (b.text || "").replace(/^\n+/, "");
      item.innerHTML =
        `<div class="bm-ref">${escapeHtml(b.short_name)} ${b.chapter}:${b.verse}</div>` +
        `<div class="bm-text">${escapeHtml(text)}</div>` +
        `<button class="bm-share" title="ማጋራት"><svg viewBox="0 0 24 24" width="12" height="12"><path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="M15 6.5a2.7 2.7 0 1 0-2.65-3.2M15 6.5a2.7 2.7 0 0 1-2.65 3.2m2.65-3.2L9.35 9.7M9 12a2.7 2.7 0 1 1-2.65-3.2M9 12a2.7 2.7 0 0 0-2.65-3.2M9 12l5.35 3.2M12.35 15.2a2.7 2.7 0 1 0 2.65 3.2 2.7 2.7 0 0 0-2.65-3.2Z"/></svg></button>` +
        `<button class="bm-remove" title="ምልክት አጥፋ"><svg viewBox="0 0 24 24" width="12" height="12"><path fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" d="M6 6l12 12M18 6 6 18"/></svg></button>`;

      const tagsBox = document.createElement("div");
      tagsBox.className = "bm-tags";
      (b.tags || []).forEach((tag) => {
        tagsBox.appendChild(makeTagChip(tag, async (e) => {
          const next = (b.tags || []).filter((t) => t !== tag);
          await api.set_bookmark_tags(b.book_id, b.chapter, b.verse, next);
          await refreshBookmarks();
        }));
      });
      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "bm-add-tag";
      addBtn.textContent = "+ መለያ";
      addBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const input = document.createElement("input");
        input.className = "bm-tag-input";
        input.placeholder = "መለያ…";
        input.addEventListener("click", (ev) => ev.stopPropagation());
        input.addEventListener("keydown", async (ev) => {
          if (ev.key !== "Enter") return;
          const tag = input.value.trim();
          if (tag) {
            const next = (b.tags || []).slice();
            if (!next.some((t) => t.toLowerCase() === tag.toLowerCase())) next.push(tag);
            await api.set_bookmark_tags(b.book_id, b.chapter, b.verse, next);
            await refreshBookmarks();
          } else {
            addBtn.hidden = false;
            input.remove();
          }
        });
        addBtn.hidden = true;
        addBtn.after(input);
        input.focus();
      });
      tagsBox.appendChild(addBtn);
      item.appendChild(tagsBox);

      item.addEventListener("click", (e) => {
        if (e.target.closest(".bm-remove") || e.target.closest(".bm-share") ||
            e.target.closest(".bm-add-tag") || e.target.closest(".bm-tag-input") ||
            e.target.closest(".tag-chip")) return;
        loadChapter(b.book_id, b.chapter, b.verse);
        if (window.innerWidth <= 980) el("drawer").classList.remove("open");
      });
      item.querySelector(".bm-share").addEventListener("click", (e) => {
        e.stopPropagation();
        openShareModal(`${b.short_name} ${b.chapter}:${b.verse}`, plainVerseText(text));
      });
      item.querySelector(".bm-remove").addEventListener("click", async (e) => {
        e.stopPropagation();
        await api.remove_bookmark(b.book_id, b.chapter, b.verse);
        await refreshBookmarks();
        renderVersesBookmarkState();
      });
      box.appendChild(item);
    });
  }

  function renderVersesBookmarkState() {
    document.querySelectorAll(".verse").forEach((vEl) => {
      const start = parseInt(vEl.dataset.verse, 10);
      const end = parseInt(vEl.dataset.verseEnd || vEl.dataset.verse, 10);
      let marked = false;
      for (let n = start; n <= end; n++) {
        if (bookmarkKeys.has(`${current.bookId}:${current.chapter}:${n}`)) {
          marked = true;
          break;
        }
      }
      vEl.classList.toggle("bookmarked", marked);
    });
  }

  // ---------------------------------------------------------- note popover
  function openNotePopover(e, verseNum, verseEnd) {
    e.stopPropagation();
    const pop = el("note-popover");
    const rect = e.target.getBoundingClientRect();
    pop.style.top = Math.min(rect.bottom + 8, window.innerHeight - 240) + "px";
    pop.style.left =
      Math.min(Math.max(rect.left - 20, 12), window.innerWidth - 300) + "px";
    pop.hidden = false;

    const label = verseEnd && verseEnd !== verseNum ? `${verseNum}–${verseEnd}` : String(verseNum);
    pop.querySelector(".note-popover-ref").textContent =
      `${el("chapter-book-name").textContent} ${current.chapter}:${label}`;

    const existing = notesCache[verseNum];
    el("note-textarea").value = existing ? existing.content : "";

    el("note-save-btn").onclick = async () => {
      const content = el("note-textarea").value;
      notesCache = await api.save_note(current.bookId, current.chapter, verseNum, content);
      applyNoteMarkers();
      pop.hidden = true;
      toast("ማስታወሻ ተቀምጧል");
    };
    el("note-delete-btn").onclick = async () => {
      notesCache = await api.save_note(current.bookId, current.chapter, verseNum, "");
      applyNoteMarkers();
      pop.hidden = true;
    };

    ensureBookmarkToggle(pop, verseNum);
    ensureHighlightSwatches(pop, verseNum);
    ensureTagRow(pop, verseNum);
    ensureShareToggle(pop, verseNum, verseEnd);
  }

  function ensureHighlightSwatches(pop, verseNum) {
    const activeColor = highlightsCache[verseNum] || "none";
    pop.querySelectorAll(".hl-swatch").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.color === activeColor);
      btn.onclick = async (e) => {
        e.stopPropagation();
        const color = btn.dataset.color;
        highlightsCache = await api.set_highlight(
          current.bookId, current.chapter, verseNum, color
        );
        applyHighlightMarkers();
        ensureHighlightSwatches(pop, verseNum);
      };
    });
  }

  function ensureBookmarkToggle(pop, verseNum) {
    const btn = pop.querySelector(".note-bookmark-toggle");
    const key = `${current.bookId}:${current.chapter}:${verseNum}`;
    const isBm = bookmarkKeys.has(key);
    btn.textContent = isBm ? "★" : "☆";
    btn.classList.toggle("is-marked", isBm);
    btn.title = isBm ? "ምልክት አጥፋ" : "ምልክት አድርግ";
    btn.onclick = async (e) => {
      e.stopPropagation();
      if (bookmarkKeys.has(key)) {
        await api.remove_bookmark(current.bookId, current.chapter, verseNum);
      } else {
        await api.add_bookmark(current.bookId, current.chapter, verseNum);
        toast("ምልክት ታክሏል");
      }
      await refreshBookmarks();
      renderVersesBookmarkState();
      ensureBookmarkToggle(pop, verseNum);
      ensureTagRow(pop, verseNum);
    };
  }

  // -------------------------------------------------------------- tags
  function currentBookmarkTags(verseNum) {
    const b = bookmarksCache.find(
      (x) => x.book_id === current.bookId && x.chapter === current.chapter && x.verse === verseNum
    );
    return b ? b.tags || [] : [];
  }

  function ensureTagRow(pop, verseNum) {
    const chipsBox = pop.querySelector("#note-tag-chips");
    const input = pop.querySelector("#note-tag-input");
    const render = () => {
      const tags = currentBookmarkTags(verseNum);
      chipsBox.innerHTML = "";
      tags.forEach((tag) => chipsBox.appendChild(makeTagChip(tag, async () => {
        const next = currentBookmarkTags(verseNum).filter((t) => t !== tag);
        await api.set_bookmark_tags(current.bookId, current.chapter, verseNum, next);
        await refreshBookmarks();
        ensureBookmarkToggle(pop, verseNum);
        render();
      })));
    };
    render();
    input.value = "";
    input.onkeydown = async (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const tag = input.value.trim();
      if (!tag) return;
      const next = currentBookmarkTags(verseNum);
      if (!next.some((t) => t.toLowerCase() === tag.toLowerCase())) next.push(tag);
      input.value = "";
      await api.set_bookmark_tags(current.bookId, current.chapter, verseNum, next);
      await refreshBookmarks();
      renderVersesBookmarkState();
      ensureBookmarkToggle(pop, verseNum);
      render();
    };
  }

  function makeTagChip(tag, onRemove) {
    const chip = document.createElement("span");
    chip.className = "tag-chip";
    const label = document.createElement("span");
    label.textContent = tag;
    chip.appendChild(label);
    if (onRemove) {
      const rm = document.createElement("button");
      rm.type = "button";
      rm.setAttribute("aria-label", "መለያ አጥፋ");
      rm.innerHTML = `<svg viewBox="0 0 24 24" width="9" height="9"><path fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" d="M6 6l12 12M18 6 6 18"/></svg>`;
      rm.addEventListener("click", (e) => {
        e.stopPropagation();
        onRemove();
      });
      chip.appendChild(rm);
    }
    return chip;
  }

  // ------------------------------------------------------------ share
  function ensureShareToggle(pop, verseNum, verseEnd) {
    const btn = pop.querySelector(".note-share-toggle");
    btn.onclick = (e) => {
      e.stopPropagation();
      openShareModalFromCurrent(verseNum, verseEnd);
    };
  }

  // ----------------------------------------------- multi-verse selection
  // Ctrl/Cmd+click a verse number to add/remove it from the selection, then
  // share or export every selected verse together as one image/text.
  function toggleVerseSelection(verseNum) {
    if (selectedVerses.has(verseNum)) {
      selectedVerses.delete(verseNum);
    } else {
      selectedVerses.add(verseNum);
    }
    const vEl = document.querySelector(`.verse[data-verse="${verseNum}"]`);
    if (vEl) vEl.classList.toggle("selected", selectedVerses.has(verseNum));
    updateMultiSelectBar();
  }

  function clearVerseSelection() {
    if (!selectedVerses.size) {
      updateMultiSelectBar();
      return;
    }
    selectedVerses.clear();
    document.querySelectorAll(".verse.selected").forEach((el2) => el2.classList.remove("selected"));
    updateMultiSelectBar();
  }

  function updateMultiSelectBar() {
    const bar = el("multi-select-bar");
    if (!bar) return;
    const n = selectedVerses.size;
    if (n === 0) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    el("multi-select-count").textContent = `${n} ጥቅሶች ተመርጠዋል · ${n} selected`;
  }

  function multiSelectRangeLabel() {
    const sorted = [...selectedVerses].sort((a, b) => a - b);
    const parts = [];
    let start = sorted[0], prev = sorted[0];
    for (let i = 1; i < sorted.length; i++) {
      if (sorted[i] === prev + 1) { prev = sorted[i]; continue; }
      parts.push(start === prev ? `${start}` : `${start}\u2013${prev}`);
      start = prev = sorted[i];
    }
    parts.push(start === prev ? `${start}` : `${start}\u2013${prev}`);
    return parts.join(", ");
  }

  function multiSelectCombinedText() {
    if (!lastChapterData) return "";
    const sorted = [...selectedVerses].sort((a, b) => a - b);
    return sorted
      .map((n) => {
        const v = lastChapterData.verses.find((x) => x.verse === n);
        return v ? plainVerseText(v.text) : "";
      })
      .filter(Boolean)
      .join(" ");
  }

  function openShareModalFromSelection() {
    if (!lastChapterData || !selectedVerses.size) return;
    const label = multiSelectRangeLabel();
    const text = multiSelectCombinedText();
    openShareModal(`${lastChapterData.book_name} ${lastChapterData.chapter}:${label}`, text);
  }

  // ---------------------------------------------------------- translations
  function renderTranslationMenu() {
    const label = el("translation-label");
    label.textContent = currentTranslation ? currentTranslation.name : "—";

    const list = el("translation-list");
    list.innerHTML = "";
    translations.forEach((t) => {
      const item = document.createElement("button");
      item.className =
        "translation-item" + (t.code === (currentTranslation || {}).code ? " active" : "");
      const check = document.createElement("span");
      check.className = "t-item-check";
      check.innerHTML =
        t.code === (currentTranslation || {}).code
          ? `<svg viewBox="0 0 24 24" width="16" height="16"><path fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" d="m5 12.5 4.5 4.5L19 7.5"/></svg>`
          : "";
      const body = document.createElement("span");
      body.className = "t-item-body";
      const meta = [];
      if (t.language) meta.push(escapeHtml(t.language));
      meta.push(`${t.book_count} መጽሐፍት`);
      body.innerHTML =
        `<span class="t-item-name">${escapeHtml(t.name)}</span>` +
        `<span class="t-item-meta">${meta.join(" · ")}</span>`;
      item.appendChild(check);
      item.appendChild(body);

      if (!t.is_builtin) {
        const del = document.createElement("button");
        del.className = "t-item-delete";
        del.title = "ትርጉም አጥፋ";
        del.innerHTML = `<svg viewBox="0 0 24 24" width="14" height="14"><path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" d="M4 7h16M9.5 7V5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v2m2.5 0-.7 12a1.5 1.5 0 0 1-1.5 1.4H9.2a1.5 1.5 0 0 1-1.5-1.4L7 7M10 11v6m4-6v6"/></svg>`;
        del.addEventListener("click", (e) => {
          e.stopPropagation();
          deleteTranslation(t);
        });
        item.appendChild(del);
      }

      item.addEventListener("click", () => switchTranslation(t.code));
      list.appendChild(item);
    });

    // ---- tap-word popup source (Greek concordance by default) ----
    const divider = document.createElement("div");
    divider.className = "menu-divider";
    list.appendChild(divider);
    const sectionTitle = document.createElement("div");
    sectionTitle.className = "tap-source-title";
    sectionTitle.innerHTML =
      'የቃል ጠቅ ማሳያ <span class="menu-title-en">Tap-word panel</span>';
    list.appendChild(sectionTitle);
    const srcWrap = document.createElement("div");
    srcWrap.className = "tap-source-list";
    renderTapWordSourceMenu(srcWrap);
    list.appendChild(srcWrap);
  }

  async function switchTranslation(code) {
    if (!code || code === (currentTranslation || {}).code) {
      el("translation-menu").hidden = true;
      return;
    }
    // Remember roughly where the person was reading so switching translations
    // doesn't yank them back to the top of the chapter.
    const topVerse = getTopVisibleVerse();
    const res = await api.set_translation(code);
    if (res.error) {
      toast("ትርጉም ማስተካከል አልተቻለም", "error");
      return;
    }
    el("translation-menu").hidden = true;
    translations = await api.get_translations();
    currentTranslation = translations.find((t) => t.code === code);
    renderTranslationMenu();

    nav = await api.get_nav();
    renderNav();

    const allBooks = nav.OT.concat(nav.NT);
    const keep = allBooks.find((b) => b.id === current.bookId);
    if (keep) {
      await loadChapter(keep.id, Math.min(current.chapter, keep.chapters),
        topVerse, { silent: true });
    } else {
      const first = nav.NT[0] || nav.OT[0];
      if (first) await loadChapter(first.id, 1);
    }
    await refreshBookmarks();
    showVerseOfDay();
    toast(`ትርጉም፦ ${currentTranslation.name}`);
  }

  // Finds the verse currently nearest the top of the reading pane, so we can
  // scroll back to (approximately) the same spot after a re-render — e.g.
  // switching translations shouldn't reset the person to the top.
  function getTopVisibleVerse() {
    const scrollEl = el("content-scroll");
    if (!scrollEl) return null;
    const containerTop = scrollEl.getBoundingClientRect().top;
    const selector = parallelActive
      ? "#parallel-container .parallel-col:first-child .verse"
      : "#verses-container .verse";
    const verses = document.querySelectorAll(selector);
    for (const v of verses) {
      const rect = v.getBoundingClientRect();
      if (rect.bottom > containerTop + 32) {
        return parseInt(v.dataset.verse, 10) || null;
      }
    }
    return null;
  }

  function chapterLabel() {
    const lang = (currentTranslation || {}).language || "";
    return /engl/i.test(lang) ? "Chapter" : "ምዕራፍ";
  }

  async function deleteTranslation(t) {
    const btn = event && event.target.closest ? event.target.closest(".t-item-delete") : null;
    if (btn && !btn.dataset.armed) {
      btn.dataset.armed = "1";
      btn.style.background = "var(--danger-soft)";
      btn.style.color = "var(--danger)";
      setTimeout(() => {
        if (btn.isConnected) {
          delete btn.dataset.armed;
          btn.style.background = "";
          btn.style.color = "";
        }
      }, 3000);
      return;
    }
    const res = await api.delete_translation(t.code);
    if (!res.ok) {
      toast("ትርጉም ማጥፋት አልተቻለም", "error");
      return;
    }
    translations = await api.get_translations();
    currentTranslation =
      translations.find((x) => x.code === (currentTranslation || {}).code) || translations[0];
    await api.set_translation(currentTranslation.code);
    renderTranslationMenu();
    nav = await api.get_nav();
    renderNav();
    const first = nav.NT[0] || nav.OT[0];
    if (first) await loadChapter(first.id, 1);
    await refreshBookmarks();
    toast(`“${t.name}” ተሰርዟል`);
  }

  // ------------------------------------------------------------ parallel view
  function toggleParallelView() {
    if (parallelActive) {
      closeParallelView();
      return;
    }
    parallelActive = true;
    el("parallel-toggle-btn").classList.add("active");
    el("parallel-bar").hidden = false;
    el("parallel-col-a-name").textContent = (currentTranslation || {}).name || "—";
    if (!parallelCode) {
      const alt = translations.find((t) => t.code !== (currentTranslation || {}).code);
      parallelCode = alt ? alt.code : null;
    }
    if (parallelCode) {
      const t = translations.find((x) => x.code === parallelCode);
      el("parallel-col-b-name").textContent = t ? t.name : "ትርጉም ምረጥ";
      renderParallelColumn();
    }
  }

  function closeParallelView() {
    parallelActive = false;
    el("parallel-toggle-btn").classList.remove("active");
    el("parallel-bar").hidden = true;
    const container = el("parallel-container");
    container.hidden = true;
    container.innerHTML = "";
    el("verses-container").hidden = false;
  }

  function renderParallelPickMenu() {
    const menu = el("parallel-pick-menu");
    menu.innerHTML = "";
    translations
      .filter((t) => t.code !== (currentTranslation || {}).code)
      .forEach((t) => {
        const item = document.createElement("button");
        item.className = "translation-item" + (t.code === parallelCode ? " active" : "");
        item.textContent = t.name;
        item.addEventListener("click", () => {
          parallelCode = t.code;
          el("parallel-col-b-name").textContent = t.name;
          menu.hidden = true;
          renderParallelColumn();
        });
        menu.appendChild(item);
      });
  }

  // Builds one read-only parallel column from a plain verses[] array (the
  // same shape api.get_chapter / api.get_chapter_parallel both return).
  // Deliberately independent of #verses-container so nothing needs to be
  // moved between DOM trees — column A is simply built from the data we
  // already fetched for the main reader, not by relocating live nodes.
  function buildParallelColumn(verses) {
    const col = document.createElement("div");
    col.className = "parallel-col";
    (verses || []).forEach((v) => {
      const row = document.createElement("span");
      row.className = "verse";
      row.dataset.verse = v.verse;
      if (v.verse_end) row.dataset.verseEnd = v.verse_end;
      const num = document.createElement("span");
      num.className = "verse-num";
      num.textContent = v.verse_end && v.verse_end !== v.verse
        ? `${v.verse}–${v.verse_end}` : String(v.verse);
      num.addEventListener("click", (e) => openNotePopover(e, v.verse, v.verse_end));
      row.appendChild(num);
      const textSpan = document.createElement("span");
      textSpan.className = "verse-text";
      const displayText = (v.text || "").replace(/^\n+/, "");
      if (displayText) {
        textSpan.appendChild(renderVerseText(displayText, v.footnotes, v.xrefs));
      } else {
        textSpan.classList.add("empty");
        textSpan.textContent = "[ጽሑፍ በምንጭ ሰነዱ ጠፍቷል]";
      }
      row.appendChild(textSpan);
      col.appendChild(row);
    });
    return col;
  }

  async function renderParallelColumn() {
    if (!parallelActive || !parallelCode || !current.bookId || !lastChapterData) return;
    el("parallel-col-a-name").textContent = (currentTranslation || {}).name || "—";
    const data = await api.get_chapter_parallel(current.bookId, current.chapter, parallelCode);
    const container = el("parallel-container");
    el("verses-container").hidden = true;
    container.hidden = false;
    container.innerHTML = "";

    if (window.innerWidth <= 860 && !data.error) {
      // phone: one verse at a time, translation A then B underneath
      container.classList.add("stacked");
      const bBy = new Map();
      (data.verses || []).forEach((v) => bBy.set(Number(v.verse), v));
      (lastChapterData.verses || []).forEach((v) => {
        const pair = document.createElement("div");
        pair.className = "parallel-pair";
        pair.appendChild(buildParallelColumn([v]));
        const b = bBy.get(Number(v.verse));
        pair.appendChild(buildParallelColumn(b ? [b] : []));
        container.appendChild(pair);
      });
      applyNoteMarkers();
      applyHighlightMarkers();
      return;
    }
    container.classList.remove("stacked");
    container.appendChild(buildParallelColumn(lastChapterData.verses));

    if (data.error) {
      const empty = document.createElement("div");
      empty.className = "parallel-col";
      empty.innerHTML = `<div class="empty-note">ይህ ትርጉም ይህን መጽሐፍ አልያዘም።</div>`;
      container.appendChild(empty);
    } else {
      container.appendChild(buildParallelColumn(data.verses));
    }

    // Notes/highlights/bookmarks key on book+chapter+verse, not translation,
    // so the same markers apply to whichever column(s) show that verse.
    applyNoteMarkers();
    applyHighlightMarkers();
    applyTextHighlights();
    renderVersesBookmarkState();
  }

  // --------------------------------------------------------- import modal
  function openImportModal() {
    pickedImportPath = null;
    el("import-backdrop").hidden = false;
    el("import-step-pick").hidden = false;
    el("import-step-fields").hidden = true;
    el("import-step-progress").hidden = true;
    el("import-summary").hidden = true;
  }

  function closeImportModal() {
    el("import-backdrop").hidden = true;
  }

  async function pickImportFile() {
    el("import-file-btn").disabled = true;
    try {
      const res = await api.pick_usfm_file();
      if (res && res.ok && res.path) {
        pickedImportPath = res.path;
        const base = res.path.split(/[\\/]/).pop().replace(/\.(zip|usfm|sfm)$/i, "");
        el("import-name-input").value = base.replace(/[-_]?usfm$/i, "") || base;
        el("import-lang-input").value = "";
        el("import-step-pick").hidden = true;
        el("import-step-fields").hidden = false;
      } else if (res && res.cancelled) {
        // user closed the native dialog — stay on the pick step
      } else {
        toast((res && res.detail) || "ፋይል መምረጥ አልተቻለም", "error");
      }
    } finally {
      el("import-file-btn").disabled = false;
    }
  }

  async function confirmImport() {
    if (!pickedImportPath) return;
    const name = el("import-name-input").value.trim();
    const language = el("import-lang-input").value.trim();
    el("import-step-fields").hidden = true;
    el("import-step-progress").hidden = false;
    el("import-progress-label").textContent = "ፋይሎች በመተንተን ላይ…";
    animateProgressBar();

    try {
      const res = await api.import_usfm_zip(pickedImportPath, name, language);
      stopProgressBar();
      if (res && res.ok) {
        el("import-progress-bar").style.width = "100%";
        el("import-progress-label").textContent =
          `${res.books} መጽሐፍት · ${res.verses} ጥቅሶች ተጭነዋል`;
        translations = await api.get_translations();
        await switchTranslation(res.code);
        setTimeout(() => {
          closeImportModal();
          el("import-progress-bar").style.width = "0%";
        }, 900);
        toast(`“${res.name}” ተጨምሯል — ${res.books} መጽሐፍት, ${res.verses} ጥቅሶች`);
      } else {
        const msg =
          res && res.error === "no_books_found"
            ? "የመጽሐፍ ቅዱስ መጻሕፍት አልተገኙም — የUSFM ፋይል መሆኑን አረጋግጥ።"
            : (res && res.detail) || "ማስገባት አልተሳካም";
        toast(msg, "error");
        el("import-step-progress").hidden = true;
        el("import-step-pick").hidden = false;
      }
    } catch (err) {
      stopProgressBar();
      toast("ያልተጠበቀ ስህተት ተከስቷል", "error");
      el("import-step-progress").hidden = true;
      el("import-step-pick").hidden = false;
    }
  }

  let progressTimer = null;
  function animateProgressBar() {
    stopProgressBar();
    let pct = 0;
    el("import-progress-bar").style.width = "4%";
    progressTimer = setInterval(() => {
      pct = Math.min(pct + (85 - pct) * 0.12, 85);
      el("import-progress-bar").style.width = pct + "%";
    }, 220);
  }
  function stopProgressBar() {
    if (progressTimer) {
      clearInterval(progressTimer);
      progressTimer = null;
    }
  }

  // ------------------------------------------------------------ about modal
  let appInfo = null;
  async function openAboutModal() {
    if (!appInfo) {
      try {
        appInfo = await api.get_app_info();
      } catch (e) {
        appInfo = null;
      }
    }
    if (appInfo) {
      el("about-version").textContent = "v" + appInfo.version;
      el("about-developer").textContent = appInfo.developer;
    }
    el("about-backdrop").hidden = false;
  }
  function closeAboutModal() {
    el("about-backdrop").hidden = true;
  }

  // --------------------------------------------------------- reading plans
  let planCache = [];
  let currentPlanDetail = null;
  let activePlan = null;          // full detail of the currently active plan, kept in sync
  let planProgress = {};          // { [planId]: { day, verses: ["bookId:chapter", ...] } }
                                   // tracks which of *today's* readings have been opened & read,
                                   // so a multi-chapter day only completes once all of them are read

  function planProgressKey(bookId, chapter) {
    return `${bookId}:${chapter}`;
  }

  function loadPlanProgress(settings) {
    try {
      planProgress = JSON.parse(settings.plan_day_progress || "{}") || {};
    } catch (e) {
      planProgress = {};
    }
  }

  function savePlanProgress() {
    api.save_setting("plan_day_progress", JSON.stringify(planProgress));
  }

  async function refreshActivePlan() {
    const settings = await api.get_settings();
    const planId = settings.active_reading_plan;
    if (!planId) {
      activePlan = null;
      return;
    }
    const plan = await api.get_reading_plan(planId);
    activePlan = plan && !plan.error ? plan : null;
  }

  function currentPlanDay() {
    if (!activePlan) return null;
    return activePlan.days.find((d) => !d.done) || null;
  }

  // Called whenever the reader has genuinely finished a chapter (scrolled
  // to the end, or the chapter fit on screen with nothing to scroll). If
  // that chapter is part of today's active-plan reading, records it — and
  // once every reading for the day has been read, marks the day done
  // automatically and congratulates the person, with no manual checkbox
  // tap required.
  async function markChapterReadForPlan(bookId, chapter) {
    if (!activePlan) return;
    const day = currentPlanDay();
    if (!day) return;
    const isInDay = day.readings.some((r) => r.book_id === bookId && r.chapter === chapter);
    if (!isInDay) return;

    const key = planProgressKey(bookId, chapter);
    const entry = planProgress[activePlan.id];
    let verses = entry && entry.day === day.day ? entry.verses : [];
    if (verses.includes(key)) return; // already recorded, nothing to do
    verses = [...verses, key];
    planProgress[activePlan.id] = { day: day.day, verses };
    savePlanProgress();

    const allRead = day.readings.every((r) => verses.includes(planProgressKey(r.book_id, r.chapter)));
    if (!allRead) return;

    const updated = await api.mark_reading_day(activePlan.id, day.day, true);
    const planId = activePlan.id;
    activePlan = updated;
    delete planProgress[planId];
    savePlanProgress();
    celebratePlanDayDone(updated, day.day);

    if (!el("plan-backdrop").hidden && currentPlanDetail && currentPlanDetail.id === updated.id) {
      currentPlanDetail = updated;
      renderPlanDetail(updated);
    }
  }

  function celebratePlanDayDone(plan, dayNum) {
    const finished = plan.days_done >= plan.days.length;
    const message = finished
      ? `🎉 እንኳን ደስ አለህ! “${plan.name}” ሙሉ በሙሉ ጨርሰሃል! · Plan complete — congratulations!`
      : `🎉 ቀን ${dayNum} ተነበበ! እንኳን ደስ አለህ። · Day ${dayNum} complete — great job!`;
    toast(message, "celebrate");
  }

  // Checks whether the currently-open chapter has actually been read
  // (scrolled to the bottom, or short enough to need no scrolling at all)
  // and if so, feeds it into the plan-progress tracker above.
  function checkPlanReadProgress() {
    if (!activePlan || !current.bookId) return;
    const cs = el("content-scroll");
    if (!cs) return;
    const nearBottom = cs.scrollTop + cs.clientHeight >= cs.scrollHeight - 60;
    const fitsWithoutScrolling = cs.scrollHeight <= cs.clientHeight + 20;
    if (nearBottom || fitsWithoutScrolling) {
      markChapterReadForPlan(current.bookId, current.chapter);
    }
  }

  async function openPlanModal() {
    el("plan-backdrop").hidden = false;
    await showPlanList();
  }
  function closePlanModal() {
    el("plan-backdrop").hidden = true;
  }

  async function showPlanList() {
    el("plan-step-detail").hidden = true;
    el("plan-step-list").hidden = false;
    planCache = await api.list_reading_plans();
    const box = el("plan-list");
    box.innerHTML = "";
    planCache.forEach((p) => {
      const item = document.createElement("button");
      item.className = "plan-item" + (p.active ? " active" : "");
      const pct = p.days ? Math.round((p.days_done / p.days) * 100) : 0;
      const streakBadge = p.days_done > 0
        ? `<span class="plan-streak">🔥 ${p.days_done} ቀን</span>`
        : "";
      item.innerHTML =
        `<div class="plan-item-name">${escapeHtml(p.name)}</div>` +
        `<div class="plan-item-desc">${escapeHtml(p.description)}</div>` +
        `<div class="plan-item-progress">` +
        `<div class="progress-track"><div class="progress-bar" style="width:${pct}%"></div></div>` +
        `<span>${p.days_done} / ${p.days} ቀን</span>${streakBadge}</div>`;
      item.addEventListener("click", () => openPlanDetail(p.id));
      box.appendChild(item);
    });
  }

  async function openPlanDetail(planId) {
    const plan = await api.get_reading_plan(planId);
    if (plan.error) return;
    currentPlanDetail = plan;
    el("plan-step-list").hidden = true;
    el("plan-step-detail").hidden = false;
    renderPlanDetail(plan);
    await api.set_active_reading_plan(planId);
    await refreshActivePlan();
  }

  function renderPlanDetail(plan) {
    el("plan-detail-name").textContent = plan.name;
    el("plan-detail-desc").textContent = plan.description;
    const pct = plan.days.length ? Math.round((plan.days_done / plan.days.length) * 100) : 0;
    el("plan-progress-bar").style.width = pct + "%";
    el("plan-progress-label").textContent = `${plan.days_done} / ${plan.days.length} ቀን ተጠናቋል`;

    let streakEl = document.querySelector(".plan-detail-head .plan-streak");
    if (!streakEl) {
      streakEl = document.createElement("span");
      streakEl.className = "plan-streak";
      const head = document.querySelector(".plan-detail-head") || el("plan-detail-name").parentElement;
      if (head) head.appendChild(streakEl);
    }
    if (plan.days_done > 0) {
      streakEl.classList.remove("zero");
      streakEl.textContent = `🔥 ${plan.days_done} ቀን ተከታታይ`;
    } else {
      streakEl.classList.add("zero");
      streakEl.textContent = "ገና ንባብ አልጀመርክም";
    }

    const box = el("plan-days");
    box.innerHTML = "";
    plan.days.forEach((day) => {
      const row = document.createElement("div");
      row.className = "plan-day" + (day.done ? " done" : "");
      const readingText = day.readings
        .map((r) => `${r.short_name || r.book_name} ${r.chapter}`)
        .join(" · ");
      const check = document.createElement("button");
      check.type = "button";
      check.className = "plan-day-check";
      check.innerHTML = day.done
        ? `<svg viewBox="0 0 24 24" width="14" height="14"><path fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" d="m5 12.5 4.5 4.5L19 7.5"/></svg>`
        : "";
      check.addEventListener("click", async (e) => {
        e.stopPropagation();
        const updated = await api.mark_reading_day(plan.id, day.day, !day.done);
        currentPlanDetail = updated;
        renderPlanDetail(updated);
        if (activePlan && activePlan.id === updated.id) activePlan = updated;
      });
      const body = document.createElement("div");
      body.className = "plan-day-body";
      body.innerHTML =
        `<div class="plan-day-num">ቀን ${day.day}</div>` +
        `<div class="plan-day-refs">${escapeHtml(readingText)}</div>`;
      body.addEventListener("click", () => {
        const first = day.readings[0];
        if (first) {
          closePlanModal();
          loadChapter(first.book_id, first.chapter);
        }
      });
      row.appendChild(check);
      row.appendChild(body);
      box.appendChild(row);
    });
  }

  // ---------------------------------------------------------------- prefs
  function changeFontSize(delta) {
    fontSize = Math.max(14, Math.min(28, fontSize + delta));
    document.documentElement.style.setProperty("--reading-size", fontSize + "px");
    api.save_setting("font_size", fontSize);
  }

  function applyFontChoice(id) {
    const opt = FONT_OPTIONS.find((f) => f.id === id) || FONT_OPTIONS[0];
    document.documentElement.style.setProperty("--font-serif", opt.stack);
  }

  function setFontChoice(id) {
    fontChoice = id;
    applyFontChoice(id);
    api.save_setting("font_family", id);
    renderFontFamilyMenu();
  }

  function renderFontFamilyMenu() {
    const menu = el("font-family-menu");
    menu.innerHTML = "";
    FONT_OPTIONS.forEach((opt) => {
      const item = document.createElement("button");
      item.className = "font-item" + (opt.id === fontChoice ? " active" : "");
      const check = document.createElement("span");
      check.className = "font-item-check";
      check.innerHTML = opt.id === fontChoice
        ? `<svg viewBox="0 0 24 24" width="16" height="16"><path fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" d="m5 12.5 4.5 4.5L19 7.5"/></svg>`
        : "";
      const sample = document.createElement("span");
      sample.className = "font-item-sample";
      sample.style.fontFamily = opt.stack;
      sample.textContent = opt.name;
      item.appendChild(check);
      item.appendChild(sample);
      item.addEventListener("click", () => setFontChoice(opt.id));
      menu.appendChild(item);
    });
  }

  function toggleTheme() {
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    if (isDark) {
      document.documentElement.removeAttribute("data-theme");
      api.save_setting("theme", "light");
    } else {
      document.documentElement.setAttribute("data-theme", "dark");
      api.save_setting("theme", "dark");
    }
  }

  // ------------------------------------------------------------- share
  function plainVerseText(raw) {
    if (!raw) return "";
    const stripFn = new RegExp(esc(FOOTNOTE_OPEN) + "\\d+" + esc(FOOTNOTE_CLOSE), "g");
    const stripXr = new RegExp(esc(XREF_OPEN) + "\\d+" + esc(XREF_CLOSE), "g");
    const stripWj = new RegExp(esc(WJ_OPEN) + "|" + esc(WJ_CLOSE), "g");
    return raw
      .replace(/^\n+/, "")
      .replace(stripFn, "")
      .replace(stripXr, "")
      .replace(stripWj, "")
      .trim();
  }

  let shareContext = { ref: "", text: "", style: "amber" };

  // Six modern card styles: each defines the DOM preview's gradient/text
  // colors and the matching canvas render, plus which decorative "motif"
  // (a big quote mark, or a plain minimal rule) suits the mood.
  const SHARE_STYLES = {
    amber: {
      label: "ሙቅ ወርቃማ", bgFrom: "#92400E", bgTo: "#F59E0B",
      ink: "#FFF7ED", ref: "#FFF7ED", brand: "#FFF7ED", motif: "quote",
    },
    midnight: {
      label: "ጨለማ ሰማያዊ", bgFrom: "#0F172A", bgTo: "#312E81",
      ink: "#F1F5F9", ref: "#C7D2FE", brand: "#94A3B8", motif: "rule",
    },
    sunrise: {
      label: "ንጋት", bgFrom: "#F472B6", bgTo: "#FBBF24",
      ink: "#3F1D0F", ref: "#3F1D0F", brand: "#5C2A17", motif: "quote",
    },
    paper: {
      label: "ወረቀት", bgFrom: "#FAF7F0", bgTo: "#EDE3D0",
      ink: "#2B2118", ref: "#7C4A24", brand: "#8A7C68", motif: "rule",
    },
    forest: {
      label: "ደን", bgFrom: "#052E1E", bgTo: "#14532D",
      ink: "#F0FDF4", ref: "#FDE68A", brand: "#86EFAC", motif: "quote",
    },
    mono: {
      label: "ጥቁርና ነጭ", bgFrom: "#0A0A0A", bgTo: "#262626",
      ink: "#FFFFFF", ref: "#FFFFFF", brand: "#9CA3AF", motif: "rule",
    },
  };

  function renderShareStyleRow() {
    const row = el("share-style-row");
    if (row.children.length) return; // built once
    Object.keys(SHARE_STYLES).forEach((id) => {
      const s = SHARE_STYLES[id];
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "share-style-swatch";
      btn.dataset.style = id;
      btn.title = s.label;
      btn.style.background = `linear-gradient(160deg, ${s.bgFrom}, ${s.bgTo})`;
      btn.addEventListener("click", () => applyShareStyle(id));
      row.appendChild(btn);
    });
  }

  function applyShareStyle(styleId) {
    const s = SHARE_STYLES[styleId] || SHARE_STYLES.amber;
    shareContext.style = styleId;
    const card = el("share-card-preview");
    card.style.background = `linear-gradient(160deg, ${s.bgFrom}, ${s.bgTo})`;
    card.style.color = s.ink;
    el("share-card-ref").style.color = s.ref;
    el("share-card-brand").style.color = s.brand;
    el("share-card-quote").style.display = s.motif === "quote" ? "" : "none";
    el("share-card-rule").style.display = s.motif === "rule" ? "block" : "none";
    document.querySelectorAll(".share-style-swatch").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.style === styleId);
    });
  }

  function openShareModal(refLabel, text) {
    shareContext = { ref: refLabel, text: plainVerseText(text), style: shareContext.style || "amber" };
    el("share-card-text").textContent = shareContext.text;
    el("share-card-ref").textContent = refLabel;
    el("share-hint").textContent = "";
    renderShareStyleRow();
    applyShareStyle(shareContext.style);
    el("share-backdrop").hidden = false;
  }

  function closeShareModal() {
    el("share-backdrop").hidden = true;
  }

  function openShareModalFromCurrent(verseNum, verseEnd) {
    if (!lastChapterData) return;
    const v = lastChapterData.verses.find((x) => x.verse === verseNum);
    if (!v) return;
    const label = verseEnd && verseEnd !== verseNum ? `${verseNum}–${verseEnd}` : String(verseNum);
    openShareModal(`${lastChapterData.book_name} ${lastChapterData.chapter}:${label}`, v.text);
  }

  function wrapCanvasText(ctx, text, maxWidth) {
    const words = text.split(/\s+/).filter(Boolean);
    const lines = [];
    let line = "";
    words.forEach((w) => {
      const test = line ? line + " " + w : w;
      if (line && ctx.measureText(test).width > maxWidth) {
        lines.push(line);
        line = w;
      } else {
        line = test;
      }
    });
    if (line) lines.push(line);
    return lines;
  }

  async function renderShareCanvas(refLabel, text, styleId) {
    if (document.fonts && document.fonts.ready) {
      try { await document.fonts.ready; } catch (e) { /* best effort */ }
    }
    const s = SHARE_STYLES[styleId] || SHARE_STYLES.amber;
    const W = 1080, H = 1350;
    const canvas = document.createElement("canvas");
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d");

    const rootStyles = getComputedStyle(document.documentElement);
    const serifStack = (rootStyles.getPropertyValue("--font-serif") || "serif").trim() || "serif";

    const grad = ctx.createLinearGradient(0, 0, W, H);
    grad.addColorStop(0, s.bgFrom);
    grad.addColorStop(1, s.bgTo);
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, W, H);

    ctx.fillStyle = s.ink;
    ctx.textAlign = "center";
    ctx.textBaseline = "alphabetic";

    if (s.motif === "quote") {
      ctx.globalAlpha = 0.32;
      ctx.font = "700 170px Georgia, serif";
      ctx.fillText("\u201C", W / 2, 300);
      ctx.globalAlpha = 1;
    } else {
      ctx.globalAlpha = 0.55;
      ctx.fillRect(W / 2 - 46, 200, 92, 5);
      ctx.globalAlpha = 1;
    }

    const maxWidth = W - 170;
    let fontSizePx = 56;
    let lines = [text];
    for (; fontSizePx >= 26; fontSizePx -= 2) {
      ctx.font = `400 ${fontSizePx}px ${serifStack}`;
      lines = wrapCanvasText(ctx, text, maxWidth);
      if (lines.length * (fontSizePx * 1.55) <= H - 620) break;
    }
    ctx.font = `400 ${fontSizePx}px ${serifStack}`;
    const lineHeight = fontSizePx * 1.55;
    const startY = H / 2 - ((lines.length - 1) * lineHeight) / 2;
    lines.forEach((line, i) => ctx.fillText(line, W / 2, startY + i * lineHeight));

    ctx.fillStyle = s.ref;
    ctx.font = `700 32px "Segoe UI", ${serifStack}`;
    ctx.fillText(refLabel, W / 2, H - 190);

    ctx.fillStyle = s.brand;
    ctx.globalAlpha = 0.85;
    ctx.font = `600 22px "Segoe UI", sans-serif`;
    ctx.fillText("የአማርኛ መጽሐፍ ቅዱስ", W / 2, H - 120);
    ctx.globalAlpha = 1;

    return canvas;
  }

  async function copyShareText() {
    const formatted = `\u201C${shareContext.text}\u201D\n— ${shareContext.ref}`;
    try {
      await navigator.clipboard.writeText(formatted);
      toast("ጽሑፍ ተቀድቷል");
    } catch (e) {
      el("share-hint").textContent = "ጽሑፍ መቅዳት አልተቻለም።";
    }
  }

  async function copyShareImage() {
    try {
      const canvas = await renderShareCanvas(shareContext.ref, shareContext.text, shareContext.style);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
      if (!blob) throw new Error("no-blob");
      if (window.AndroidBridge && api && typeof api.copy_image_png === "function") {
        const res = await api.copy_image_png(canvas.toDataURL("image/png"));
        if (!(res && res.ok)) throw new Error("native-copy-failed");
        toast("ምስል ተቀድቷል");
        return;
      }
      if (!navigator.clipboard || !window.ClipboardItem) throw new Error("no-clipboard-api");
      await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
      toast("ምስል ተቀድቷል");
    } catch (e) {
      el("share-hint").textContent = "ምስል መቅዳት አልተቻለም — ከታች ያለውን “አውርድ” ተጠቀም።";
    }
  }

  async function downloadShareImage() {
    const btn = el("share-download-image-btn");
    const originalLabel = btn.innerHTML;
    btn.disabled = true;
    el("share-hint").textContent = "";
    try {
      const canvas = await renderShareCanvas(shareContext.ref, shareContext.text, shareContext.style);
      const dataUrl = canvas.toDataURL("image/png");
      const suggested = (shareContext.ref || "verse").replace(/[^\w\u1200-\u137f]+/g, "-") + ".png";
      // Go through Python to write the file — a plain <a download> click is
      // unreliable inside the desktop webview (some backends drop it
      // silently), so the native Save-As dialog is the trustworthy path.
      if (api && typeof api.save_image_png === "function") {
        const res = await api.save_image_png(dataUrl, suggested);
        if (res && res.ok) {
          toast("ምስል ተቀምጧል");
        } else if (!(res && res.cancelled)) {
          el("share-hint").textContent = "ምስል ማስቀመጥ አልተቻለም።";
        }
      } else {
        // Fallback for a plain-browser preview of this page (no pywebview API).
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
        if (!blob) throw new Error("no-blob");
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = suggested;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 4000);
      }
    } catch (e) {
      el("share-hint").textContent = "ምስል ማውረድ አልተቻለም።";
    } finally {
      btn.disabled = false;
      btn.innerHTML = originalLabel;
    }
  }

  // ------------------------------------------------------ print / export
  function closePrintModal() {
    el("print-backdrop").hidden = true;
  }

  function openPrintModal() {
    const chapterLbl = lastChapterData
      ? `${lastChapterData.book_name} ${lastChapterData.chapter}` : "—";
    el("print-scope-chapter-label").textContent = chapterLbl;
    el("print-scope-bookmarks-label").textContent = `${bookmarksCache.length} ጥቅሶች`;
    const planLabel = el("print-scope-plan-label");
    planLabel.textContent = currentPlanDetail ? currentPlanDetail.name : "ምንም ዕቅድ አልነቃም";
    el("print-backdrop").hidden = false;
  }

  function printEscape(s) {
    return escapeHtml(s == null ? "" : String(s));
  }

  async function runPrintExport() {
    const scope = (document.querySelector('input[name="print-scope"]:checked') || {}).value;
    const area = el("print-area");
    if (scope === "bookmarks") {
      area.innerHTML =
        `<h1>ምልክት የተደረገባቸው ጥቅሶች</h1><h2>Bookmarked verses</h2>` +
        bookmarksCache.map((b) => {
          const text = plainVerseText(b.text);
          return `<div class="p-verse"><b>${printEscape(b.short_name)} ${b.chapter}:${b.verse}</b>${printEscape(text)}</div>`;
        }).join("");
    } else if (scope === "plan" && currentPlanDetail) {
      const plan = currentPlanDetail;
      area.innerHTML =
        `<h1>${printEscape(plan.name)}</h1><h2>${printEscape(plan.description)}</h2>` +
        plan.days.map((d) => {
          const refs = d.readings.map((r) => `${r.short_name || r.book_name} ${r.chapter}`).join(" · ");
          return `<div class="p-day"><div class="p-day-title">ቀን ${d.day}${d.done ? " ✓" : ""}</div>` +
                 `<div class="p-day-refs">${printEscape(refs)}</div></div>`;
        }).join("");
    } else {
      if (!lastChapterData) { closePrintModal(); return; }
      const flag = lastChapterData.flag
        ? `<div class="p-flag">ማሳሰቢያ፦ በዚህ ምዕራፍ የቁጥር አሰጣጡ ከታተሙ መጻሕፍት ጋር ትንሽ ልዩነት ሊኖረው ይችላል።</div>` : "";
      area.innerHTML =
        `<h1>${printEscape(lastChapterData.book_name)} ${lastChapterData.chapter}</h1>` +
        `<h2>${printEscape((currentTranslation || {}).name || "")}</h2>` + flag +
        lastChapterData.verses.map((v) => {
          const text = plainVerseText(v.text);
          const label = v.verse_end && v.verse_end !== v.verse ? `${v.verse}–${v.verse_end}` : v.verse;
          return `<div class="p-verse"><b>${label}</b>${printEscape(text)}</div>`;
        }).join("");
    }
    closePrintModal();
    setTimeout(() => window.print(), 60);
  }

  // ---------------------------------------------------- daily reminder
  let reminderSettings = { enabled: false, time: "08:00", supported: true };
  let reminderClockTimer = null;

  // The reminder now follows this computer's own local clock (same clock
  // schtasks schedules against on the Python side), so the "current time"
  // shown here is just this machine's local time — not a fixed zone.
  function nowLocalHHMM() {
    const d = new Date();
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }
  function nowLocalDisplay() {
    const d = new Date();
    let h = d.getHours();
    const m = String(d.getMinutes()).padStart(2, "0");
    const ampm = h >= 12 ? "PM" : "AM";
    h = h % 12; if (h === 0) h = 12;
    return `${h}:${m} ${ampm}`;
  }
  function tickReminderClock() {
    const el2 = el("reminder-now-clock");
    if (el2) el2.textContent = nowLocalDisplay();
  }
  function startReminderClock() {
    stopReminderClock();
    tickReminderClock();
    reminderClockTimer = setInterval(tickReminderClock, 15000);
  }
  function stopReminderClock() {
    if (reminderClockTimer) { clearInterval(reminderClockTimer); reminderClockTimer = null; }
  }

  function updateReminderMenuLabel() {
    el("reminder-status").textContent = reminderSettings.enabled
      ? `በርቷል · ${reminderSettings.time}`
      : "ጠፍቷል";
    el("reminder-toggle-btn").classList.toggle("active", reminderSettings.enabled);
  }

  async function openReminderModal() {
    try {
      reminderSettings = await api.get_reminder_settings();
    } catch (e) {
      /* keep whatever we last had cached */
    }
    el("reminder-enabled-input").checked = reminderSettings.enabled;
    el("reminder-time-input").value = reminderSettings.time || "08:00";
    el("reminder-time-field").classList.toggle("disabled", !reminderSettings.enabled);
    el("reminder-hint").textContent = reminderSettings.supported
      ? ""
      : "ይህ ባህሪ በዚህ ስርዓት ላይ አይደገፍም — መተግበሪያው ክፍት ሲሆን ብቻ ያሳውቃል።";
    el("reminder-backdrop").hidden = false;
    startReminderClock();
  }
  function closeReminderModal() {
    el("reminder-backdrop").hidden = true;
    stopReminderClock();
  }

  async function saveReminderSettings() {
    const enabled = el("reminder-enabled-input").checked;
    const time = el("reminder-time-input").value || "08:00";
    const btn = el("reminder-save-btn");
    btn.disabled = true;
    try {
      const res = await api.set_reminder(enabled, time);
      reminderSettings = { enabled: res.enabled, time: res.time, supported: reminderSettings.supported };
      updateReminderMenuLabel();
      closeReminderModal();
      if (enabled) {
        toast(
          res.background_scheduled
            ? `የዕለት ማስታወሻ በርቷል — በየቀኑ ${res.time} ላይ ያሳውቃል`
            : "የዕለት ማስታወሻ በርቷል (መተግበሪያው ክፍት ሲሆን ብቻ)"
        );
        maybeShowDailyReminder(true);
      } else {
        toast("የዕለት ማስታወሻ ጠፍቷል");
      }
    } catch (e) {
      toast("ማስቀመጥ አልተቻለም", "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function maybeShowDailyReminder(force) {
    if (!reminderSettings.enabled && !force) return;
    let content;
    try {
      content = await api.reminder_content();
    } catch (e) {
      return;
    }
    if (!content) return;
    toast(`${content.title} — ${content.message}`);
    try {
      await api.send_native_notification(content.title, content.message);
    } catch (e) {
      /* best effort only — the in-app toast above already covers it */
    }
  }

  // ---------------------------------------------------------------- toast
  function toast(message, kind) {
    const holder = el("toast-holder");
    const t = document.createElement("div");
    t.className = "toast" + (kind === "error" ? " error" : "") + (kind === "celebrate" ? " celebrate" : "");
    const icon = kind === "error"
      ? `<svg viewBox="0 0 24 24" width="15" height="15"><path fill="currentColor" d="M12 2 1.5 20.5h21L12 2Zm0 5.5a1 1 0 0 1 1 1V13a1 1 0 1 1-2 0V8.5a1 1 0 0 1 1-1Zm0 6.7a1.15 1.15 0 1 1 0 2.3 1.15 1.15 0 0 1 0-2.3Z"/></svg>`
      : `<svg viewBox="0 0 24 24" width="15" height="15"><path fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" d="m5 12.5 4.5 4.5L19 7.5"/></svg>`;
    t.innerHTML = `<span class="t-icon">${icon}</span><span>${escapeHtml(message)}</span>`;
    holder.appendChild(t);
    if (kind === "celebrate") spawnConfetti();
    setTimeout(() => {
      t.classList.add("leaving");
      setTimeout(() => t.remove(), 350);
    }, kind === "celebrate" ? 4600 : 3400);
  }

  // Small, dependency-free confetti burst for reading-plan-day-complete
  // celebrations. Pure CSS keyframe fall + spin per piece, self-cleaning.
  const CONFETTI_COLORS = ["#F59E0B", "#10B981", "#3B82F6", "#EC4899", "#8B5CF6", "#EF4444"];
  function spawnConfetti() {
    const layer = document.createElement("div");
    layer.className = "confetti-layer";
    const count = 26;
    for (let i = 0; i < count; i++) {
      const piece = document.createElement("span");
      piece.className = "confetti-piece";
      piece.style.left = Math.random() * 100 + "vw";
      piece.style.background = CONFETTI_COLORS[i % CONFETTI_COLORS.length];
      piece.style.animationDelay = (Math.random() * 0.4) + "s";
      piece.style.animationDuration = (2.2 + Math.random() * 1.2) + "s";
      piece.style.transform = `rotate(${Math.random() * 360}deg)`;
      layer.appendChild(piece);
    }
    document.body.appendChild(layer);
    setTimeout(() => layer.remove(), 3800);
  }
})();
