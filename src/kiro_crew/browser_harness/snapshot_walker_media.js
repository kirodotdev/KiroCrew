// The `media` half of `snapshot_walker.js`: the owner's media buttons on an app's page, and
// the count of media endings they report. `browser_harness/media.py` evaluates it once a
// document in the walker's isolated world, where it leaves its function at
// `window[Symbol.for("kc.media")]` (a page element's name cannot shadow a symbol), and the
// walker's `media` calls it: the whole walker rides on every call's 64 KiB IPC line, which
// has no room for this half too.
(() => {
  function refuse(code) { return { ok: false, code: code }; }
  // Media endings, once per document, for the function below. An element's `ended` is true only until
  // the site acts on it: a player that takes its source away when the item ends (YouTube removes
  // `src`) leaves it paused at 0 with no duration, and a poll can miss the moment between. So an
  // ending is caught as it happens: the `ended` event, or the source going away (`emptied`) within
  // END_NEAR_S of the end. Media events do not bubble; a capturing listener on the window still
  // sees them, from this world too. Only the page's main element (the largest shown) is followed,
  // so a small preview or a sound effect ending is no ending.
  //
  // An ending counts only once the tab has stayed off that item for END_GRACE_MS: the same page
  // playing again before then is an advert handing over to the item itself (or the person replaying
  // it) and drops the ending. Playing again at another address (the site moving on to its own next
  // item) counts at once. shortcut: a player that swaps items without changing the address within
  // the grace reads as an advert; tell them apart by duration if a real site does that.
  var END_NEAR_S = 2;
  var END_GRACE_MS = 3000;
  function isMedia(el) {
    return !!el && (el.tagName === "VIDEO" || el.tagName === "AUDIO");
  }
  // The element `media` acts on: the one playing, else the largest shown one. With
  // `bySize`, the largest whether or not it plays: the main element for endings.
  function mainMedia(bySize) {
    var els = document.querySelectorAll("video,audio");
    var pick = null;
    var best = -1;
    for (var i = 0; i < els.length; i++) {
      var box = els[i].getBoundingClientRect();
      var score = (bySize || els[i].paused ? 0 : 1e12) + box.width * box.height;
      if (score > best) { best = score; pick = els[i]; }
    }
    return pick;
  }
  function place() {
    return String(location.pathname) + String(location.search);
  }
  // *pick* is the element this read found: one already ended when the listeners go
  // in is counted at once, so a first read and every later one name it alike.
  function mediaEnds(pick) {
    if (window.__kcMediaDoc === document && window.__kcMedia) return window.__kcMedia;
    var w = {
      // Names this document's endings apart from another document's (`endId`).
      doc: Math.random().toString(36).slice(2, 10),
      n: pick && pick.ended ? 1 : 0,
      // An ending counted and nothing played since: `ended` reads true.
      over: !!(pick && pick.ended),
      pending: null,
      times: new WeakMap(),
      lastEl: null
    };
    window.__kcMedia = w;
    window.__kcMediaDoc = document;
    function begin() {
      if (w.pending || w.over) return;
      w.pending = { at: Date.now(), place: place() };
    }
    function near(t) {
      return !!t && t.d > 0 && t.d - t.t <= END_NEAR_S;
    }
    function on(type, fn) {
      try {
        window.addEventListener(type, function (ev) {
          if (isMedia(ev.target) && ev.target === mainMedia(true)) fn(ev.target);
        }, true);
      } catch (e) {}
    }
    on("timeupdate", function (el) {
      if (isFinite(el.duration)) w.times.set(el, { t: el.currentTime, d: el.duration });
    });
    on("ended", begin);
    on("emptied", function (el) {
      if (near(w.times.get(el))) begin();
      w.times.delete(el);
    });
    on("playing", function () {
      // Past the grace with no read in between, or at another address: it counted.
      if (w.pending && (w.pending.place !== place() || Date.now() - w.pending.at >= END_GRACE_MS)) w.n++;
      w.pending = null;
      w.over = false;
      // What a read last saw near its end is over too: the read-time check below
      // must not raise the ending again from it.
      if (w.lastEl) w.times.delete(w.lastEl);
    });
    return w;
  }
  // Counts a pending ending the grace has passed. A read also notices the main
  // element it last saw near its end disconnected or emptied, for missed events.
  // A different selection alone is no ending: the tracked element must lose its source.
  function settleEnds(w, pick) {
    var seen = w.lastEl && w.times.get(w.lastEl);
    if (seen && seen.d > 0 && seen.d - seen.t <= END_NEAR_S &&
        (!w.lastEl.isConnected || !isFinite(w.lastEl.duration) || w.lastEl.readyState === 0)) {
      if (!w.pending && !w.over) w.pending = { at: Date.now(), place: place() };
      w.times.delete(w.lastEl);
    }
    if (w.pending && Date.now() - w.pending.at >= END_GRACE_MS) {
      w.pending = null;
      w.n++;
      w.over = true;
    }
    w.lastEl = pick;
    if (pick && isFinite(pick.duration)) w.times.set(pick, { t: pick.currentTime, d: pick.duration });
  }
  // The owner's media buttons on an app's page (`browser_harness/media.py`): play,
  // pause, seek or set the volume of the tab's main <video>/<audio>, and report its
  // state. Top document only. The element is the one playing, else the largest
  // shown one. Runs in the isolated world, so a page script cannot swap the
  // methods it calls. Reads no page text: only the element's own playback state
  // (the page's address is compared in the page for `mediaEnds`, never returned).
  window[Symbol.for("kc.media")] = function (action, value, inView) {
    var pick = mainMedia(false);
    var ends = mediaEnds(pick);
    if (!pick) return refuse("no_media");
    var num = typeof value === "number" && isFinite(value) ? value : null;
    if (action === "play") {
      try {
        var started = pick.play();
        if (started && typeof started.catch === "function") started.catch(function () {});
      } catch (e) { /* refused autoplay: the state below says paused */ }
    } else if (action === "pause") {
      pick.pause();
    } else if (action === "seek") {
      if (num === null || num < 0) return refuse("bad_value");
      pick.currentTime = num;
    } else if (action === "volume") {
      if (num === null || num < 0 || num > 1) return refuse("bad_value");
      pick.volume = num;
      if (num > 0) pick.muted = false;
    } else if (action !== "state") {
      return refuse("bad_action");
    }
    settleEnds(ends, mainMedia(true));
    var r = pick.getBoundingClientRect();
    return {
      ok: true,
      kind: pick.tagName.toLowerCase(),
      paused: !!pick.paused,
      // An ending the tab counted (`mediaEnds`) and nothing played since: also
      // after the site took the source away, never for one still in its grace.
      ended: ends.over,
      // Changes once per counted ending (`mediaEnds`), null before the first one
      // in this document: what a reader compares to call its ending once.
      endId: ends.n ? ends.doc + ":" + ends.n : null,
      currentTime: isFinite(pick.currentTime) ? pick.currentTime : 0,
      duration: isFinite(pick.duration) ? pick.duration : null,
      volume: pick.volume,
      muted: !!pick.muted,
      center: r.width > 0 && r.height > 0 ? inView(r.left + r.width / 2, r.top + r.height / 2) : null
    };
  };
})()
