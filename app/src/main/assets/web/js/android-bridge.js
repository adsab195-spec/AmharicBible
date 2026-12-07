/* android-bridge.js
 * ---------------------------------------------------------------------------
 * The desktop app talks to Python through pywebview:  window.pywebview.api.X().
 * On Android the same call goes  JS -> AndroidBridge (Kotlin) -> Chaquopy
 * Python -> back to JS.  This file recreates window.pywebview.api so app.js
 * runs unchanged.  It also holds the small bits of glue a touch screen needs:
 *   - long-press text selection opens the highlight menu (desktop: right-click)
 *   - the Android Back button closes panels / goes back before leaving the app
 *   - window.print() is routed to Android's print service
 *
 * Outside the app (a desktop browser pointed at tools/dev_server.py) the
 * calls fall back to HTTP so the UI can be previewed and tested.
 */
(function () {
  "use strict";

  var native = window.AndroidBridge || null;
  var pending = Object.create(null);
  var seq = 0;

  // Kotlin calls this with (id, jsonString) when a request finishes.
  window.__bridgeResolve = function (id, json) {
    var p = pending[id];
    if (!p) return;
    delete pending[id];
    try {
      var r = JSON.parse(json);
      if (r.ok) p.resolve(r.value);
      else p.reject(new Error(r.error || "bridge error"));
    } catch (e) {
      p.reject(e);
    }
  };

  function invoke(method, args) {
    return new Promise(function (resolve, reject) {
      if (native) {
        var id = String(++seq);
        pending[id] = { resolve: resolve, reject: reject };
        native.call(id, method, JSON.stringify(args));
      } else {
        // dev preview only
        fetch("/rpc", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ method: method, args: args }),
        })
          .then(function (r) { return r.json(); })
          .then(function (r) {
            if (r.ok) resolve(r.value);
            else reject(new Error(r.error || "bridge error"));
          })
          .catch(reject);
      }
    });
  }

  var api = new Proxy({}, {
    get: function (_t, name) {
      if (typeof name !== "string" || name === "then") return undefined;
      return function () {
        var args = Array.prototype.slice.call(arguments);
        var p = invoke(name, args);
        if (name === "save_setting" && args[0] === "theme") {
          try { localStorage.setItem("abTheme", String(args[1])); } catch (e) { /* ignore */ }
        }
        return p;
      };
    },
  });
  window.pywebview = { api: api };

  /* ------------------------------------------------------------- print */
  window.print = function () {
    if (native && native.print) native.print();
  };

  /* ------------------------------------------------------- Back button */
  // Returns true when the page used the Back press (closed something or went
  // back to the previous place); false lets Android leave the app.
  window.__androidBack = function () {
    var esc = function () {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    };
    var visible = function (sel) {
      var n = document.querySelector(sel);
      return !!n && !n.hidden;
    };
    var overlays = [
      "#import-backdrop", "#about-backdrop", "#plan-backdrop", "#share-backdrop",
      "#print-backdrop", "#reminder-backdrop", "#word-popup", "#sel-menu",
      "#note-popover", "#note-anchor-popover", "#translation-menu", "#more-menu",
      "#parallel-pick-menu", "#font-family-menu",
    ];
    for (var i = 0; i < overlays.length; i++) {
      if (visible(overlays[i])) { esc(); return true; }
    }
    var rail = document.getElementById("nav-rail");
    if (rail && window.innerWidth <= 980 && !rail.classList.contains("collapsed")) {
      var t = document.getElementById("toggle-nav-btn");
      if (t) { t.click(); return true; }
    }
    var drawer = document.getElementById("drawer");
    if (drawer && drawer.classList.contains("open")) {
      var close = document.getElementById("close-drawer-btn");
      if (close) { close.click(); return true; }
    }
    // "back to where you were" / word-panel history (Alt+Left in the desktop app)
    var ev = new KeyboardEvent("keydown", { key: "ArrowLeft", altKey: true, bubbles: true, cancelable: true });
    document.dispatchEvent(ev);
    return ev.defaultPrevented;
  };

  /* ------------------------------------- touch: long-press selection menu */
  var isTouch = "ontouchstart" in window || (navigator.maxTouchPoints || 0) > 0;
  if (isTouch) {
    var inReader = function (node) {
      var n = node && node.nodeType === 3 ? node.parentNode : node;
      return !!(n && n.closest && n.closest("#verses-container, #parallel-container"));
    };
    var timer = null;
    document.addEventListener("selectionchange", function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        var sel = window.getSelection();
        if (!sel || sel.isCollapsed || !sel.rangeCount) return;
        var range = sel.getRangeAt(0);
        if (!inReader(range.commonAncestorContainer)) return;
        var rects = range.getClientRects();
        if (!rects.length) return;
        var last = rects[rects.length - 1];
        var target = range.endContainer.nodeType === 3 ? range.endContainer.parentNode : range.endContainer;
        // dispatch what a desktop right-click would; app.js opens its menu
        target.dispatchEvent(new MouseEvent("contextmenu", {
          bubbles: true, cancelable: true,
          clientX: Math.max(8, last.left), clientY: last.bottom + 8,
        }));
      }, 450);
    });
  }


  /* ------------------------------------------- verse-number multi-select */
  // Long-press a verse number (then drag over others) to start picking verses; once any verse is picked,
  // a plain tap on a number adds / removes it. Uses the same code path as Ctrl+click on desktop.
  (function () {
    var timer = null, active = false, startEl = null, seen = null;
    var numAt = function (x, y) {
      var n = document.elementFromPoint(x, y);
      return n && n.closest ? n.closest(".verse-num") : null;
    };
    var toggle = function (num) {
      num.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: true }));
    };
    var anySelected = function () { return !!document.querySelector(".verse.selected"); };

    document.addEventListener("touchstart", function (e) {
      var num = e.target.closest && e.target.closest(".verse-num");
      if (!num || e.touches.length !== 1) return;
      startEl = num; seen = new Set(); active = false;
      clearTimeout(timer);
      timer = setTimeout(function () {
        active = true; window.__vnumDrag = true;
        seen.add(num);
        toggle(num);
        if (navigator.vibrate) navigator.vibrate(15);
      }, 380);
    }, { passive: true });

    document.addEventListener("touchmove", function (e) {
      if (!startEl) return;
      var t = e.touches[0];
      if (!active) { // finger moved before the long-press fired: it's a scroll, not a pick
        var r = startEl.getBoundingClientRect();
        if (Math.abs(t.clientX - (r.left + r.width / 2)) > 14 || Math.abs(t.clientY - (r.top + r.height / 2)) > 14) {
          clearTimeout(timer); startEl = null;
        }
        return;
      }
      if (e.cancelable) e.preventDefault();
      var n = numAt(t.clientX, t.clientY);
      if (n && !seen.has(n)) { seen.add(n); toggle(n); }
    }, { passive: false });

    var finish = function () {
      clearTimeout(timer);
      var was = active;
      startEl = null; active = false;
      if (was) { window.__vnumSuppressClick = true; setTimeout(function () { window.__vnumSuppressClick = false; window.__vnumDrag = false; }, 350); }
    };
    document.addEventListener("touchend", finish, { passive: true });
    document.addEventListener("touchcancel", finish, { passive: true });

    // capture phase: swallow the click that follows a long-press; turn plain taps into toggles while picking
    document.addEventListener("click", function (e) {
      var num = e.target.closest && e.target.closest(".verse-num");
      if (!num || e.ctrlKey) return;
      if (window.__vnumSuppressClick) { e.stopImmediatePropagation(); e.preventDefault(); return; }
      if (anySelected()) { e.stopImmediatePropagation(); e.preventDefault(); toggle(num); }
    }, true);
  })();

  /* ---------------------------------------------------------- gestures */
  // Swipe left/right anywhere = next/previous chapter; swipe right in the word panel = back (or close);
  // swipe right from the left screen edge opens the book list; swipe left on the open list (or tap outside) closes it.
  (function () {
    var sx = 0, sy = 0, st = 0, target = null, tracking = false;
    var byId = function (id) { return document.getElementById(id); };
    var shown = function (id) { var n = byId(id); return !!n && !n.hidden; };
    var rail = byId("nav-rail");
    var narrow = function () { return window.innerWidth <= 980; };
    var navOpen = function () { return rail && !rail.classList.contains("collapsed"); };

    // dim layer behind the book list; tapping it closes the list
    var scrim = document.createElement("div");
    scrim.id = "nav-scrim";
    document.body.appendChild(scrim);
    var syncScrim = function () { scrim.classList.toggle("on", narrow() && navOpen()); };
    var closeNav = function () { if (navOpen()) byId("toggle-nav-btn").click(); };
    var openNav = function () { if (!navOpen()) byId("toggle-nav-btn").click(); };
    if (rail) new MutationObserver(syncScrim).observe(rail, { attributes: true, attributeFilter: ["class"] });
    window.addEventListener("resize", syncScrim);
    scrim.addEventListener("click", closeNav);
    syncScrim();

    var inScrollableX = function (n) {
      for (; n && n !== document.body; n = n.parentElement) {
        if (n.scrollWidth > n.clientWidth + 4) {
          var ox = getComputedStyle(n).overflowX;
          if (ox === "auto" || ox === "scroll") return true;
        }
      }
      return false;
    };

    document.addEventListener("touchstart", function (e) {
      tracking = e.touches.length === 1;
      if (!tracking) return;
      sx = e.touches[0].clientX; sy = e.touches[0].clientY; st = Date.now(); target = e.target;
    }, { passive: true });
    document.addEventListener("touchcancel", function () { tracking = false; }, { passive: true });

    document.addEventListener("touchend", function (e) {
      if (!tracking) return;
      tracking = false;
      if (window.__vnumDrag || document.querySelector(".verse.selected")) return;
      var t = e.changedTouches[0];
      var dx = t.clientX - sx, dy = t.clientY - sy;
      if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.6 || Date.now() - st > 700) return;
      var right = dx > 0;
      var sel = window.getSelection && window.getSelection().toString();
      if (sel) return;
      if (target && target.closest && target.closest("input, textarea, select")) return;

      // 1. book list open: swipe left closes it
      if (narrow() && navOpen()) { if (!right) closeNav(); return; }
      // 2. word / dictionary panel: swipe right = back, or close
      if (shown("word-popup")) {
        var tabs = byId("wp-tabs");
        if (tabs && !tabs.hidden) {
          var dictTab = tabs.querySelector('[data-tab="dict"]'), concTab = tabs.querySelector('[data-tab="conc"]');
          var onConc = concTab && concTab.classList.contains("active");
          if (!right && !onConc && concTab) { concTab.click(); return; }
          if (right && onConc && dictTab) { dictTab.click(); return; }
        }
        if (right) {
          var b = byId("wp-back");
          if (b && !b.hidden) b.click();
          else document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
        }
        return;
      }
      // 3. any other open overlay / menu: leave gestures alone
      var blockers = ["import-backdrop", "about-backdrop", "plan-backdrop", "share-backdrop", "print-backdrop",
        "reminder-backdrop", "sel-menu", "note-popover", "note-anchor-popover", "translation-menu", "more-menu",
        "parallel-pick-menu", "font-family-menu"];
      for (var i = 0; i < blockers.length; i++) if (shown(blockers[i])) return;
      var drawer = byId("drawer");
      if (drawer && drawer.classList.contains("open")) return;
      if (inScrollableX(target)) return;
      // 4. swipe right from the left edge opens the book list
      if (right && sx < 56 && narrow()) { openNav(); return; }
      // 5. change chapter
      var btn = byId(right ? "prev-chapter-btn" : "next-chapter-btn");
      if (btn && !btn.disabled) btn.click();
    }, { passive: true });
  })();

  /* ------------------------------------------------------------ misc */
  // Anything that looks like <a download> inside a WebView is inert; the app
  // already routes its downloads through api.save_image_png().
  document.documentElement.classList.add("android");
  if (isTouch) document.documentElement.classList.add("touch");
})();
