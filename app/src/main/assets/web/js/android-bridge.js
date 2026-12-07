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

  /* ------------------------------------------------------------ misc */
  // Anything that looks like <a download> inside a WebView is inert; the app
  // already routes its downloads through api.save_image_png().
  document.documentElement.classList.add("android");
  if (isTouch) document.documentElement.classList.add("touch");
})();
