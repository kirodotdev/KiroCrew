// Finds the element a ref named once the page has drawn it anew. `ref_again.py` runs this in
// the walker's isolated world. It leaves two functions there:
//
// `__kcNote(shown)` takes the walker's snapshot in the call that made it, before the page can
// run, and keeps what each ref was shown as. The note before it is kept too.
// `__kcAgain(ref)` points *ref*, whose element left the page, at the one element that was it in
// the note before and is it in the last one. The note before then stays the one in use, since
// the agent was not shown the last one.
//
// An element is known by the role and the name the walker showed, its own marks, and what it
// stands in: the page's address, base address and title, the heading before it,
// the texts of the nearest thing around it that says something beside its controls, and those of
// its outermost row. Without a row, they are those of the next thing that says more, since the
// nearest can be a caption such as "Actions". So the same button in another row, or on a page
// that shows something else, is another, and so is a link that leads elsewhere. What is in a
// frame gets no note: which record the frame shows, its own page may not say.
(() => {
  var HEADING = "h1,h2,h3,h4,h5,h6,[role=heading]";
  var CONTROLS = "a,button,input,select,textarea,summary,script,style,[role=button],[role=link],[role=menuitem],[role=tab]";
  var ROWS = "tr,li,article,[role=row],[role=listitem],[role=article],[role=option]";
  var MARKS = ["type", "role", "name", "aria-label", "placeholder", "title", "href", "formaction", "form"];
  // What a click does depends on these.
  var STATES = ["checked", "expanded", "disabled", "password"];
  var SELECTED = "input:checked,[aria-selected=true],[aria-checked=true],[aria-current]:not([aria-current=false]),option:checked";
  // More text than this around one element tells nothing apart, so it is not compared.
  var TEXT_CAP = 20000;
  var SAID = ["aria-label", "alt", "title", "href"];

  // A form's controls can stand in for the form's own properties, so these are read off the
  // prototypes.
  function read(el, name) {
    for (var up = Object.getPrototypeOf(el); up; up = Object.getPrototypeOf(up)) {
      var own = Object.getOwnPropertyDescriptor(up, name);
      if (own && own.get) return own.get.call(el);
    }
    return undefined;
  }
  // What *el* says, each text on its own, so that "12 | 3" is not "1 | 23", with the labels and the
  // links in it; `free`: whether one of the texts is no control's: whose row it is, and not the
  // "Edit" in it.
  function textsIn(el) {
    var parts = Document.prototype.createTreeWalker.call(document, el, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT), all = [], free = false, size = 0;
    while (parts.nextNode()) {
      var part = parts.currentNode;
      if (read(part, "nodeType") === 1) {
        SAID.forEach(function (mark) { var said = Element.prototype.getAttribute.call(part, mark); if (said) all.push(said); });
        continue;
      }
      var text = part.data.trim(), inside = part.parentElement;
      if (!text) continue;
      all.push(text.split(/\s+/).join(" "));
      if ((size += text.length) > TEXT_CAP) return { words: null, free: free };
      free = free || !(inside && Element.prototype.closest.call(inside, CONTROLS));
    }
    return { words: all.join("\n"), free: free };
  }
  function drawn(el) {
    var r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && (!el.checkVisibility || el.checkVisibility());
  }

  window.__kcNote = function (shown) {
    var refs = window.__kcRefs, headings = new Map(), texts = new Map(), note = new Map();
    // One of two that are alike can be past the end of an outline that was cut.
    note.cut = !!(shown && shown.error);
    // What is selected on the page, which a button of a toolbar acts on.
    note.selected = note.cut ? "" : JSON.stringify(Array.from(document.querySelectorAll(SELECTED), function (one) {
      var row = Element.prototype.closest.call(one, ROWS);
      return textsIn(row || one).words;
    }));
    function headingBefore(el) {
      var root = Node.prototype.getRootNode.call(el);
      if (!headings.has(root)) headings.set(root, Array.from(root.querySelectorAll(HEADING)).filter(drawn));
      var all = headings.get(root), found = null;
      for (var i = 0; i < all.length && (all[i].compareDocumentPosition(el) & 4); i++) found = all[i];
      return found && within(found).words;
    }
    function within(el) {
      if (!texts.has(el)) texts.set(el, textsIn(el));
      return texts.get(el);
    }
    ((!note.cut && shown && shown.nodes) || []).forEach(function (node) {
      var el = node.ref && refs.get(node.ref);
      if (!el || read(el, "ownerDocument") !== document) return;
      // The nearest thing around it that says whose it is, and the outermost row, or, without
      // a row, the next thing that says more.
      var said = [], outer = null, top = el;
      for (var up = el; (up = read(up, "parentNode") || read(up, "host")); top = up) {
        if (read(up, "nodeType") === 1 && Element.prototype.matches.call(up, ROWS)) outer = up;
        if (said.length < 2 && within(up).free && said[0] !== within(up).words) said.push(within(up).words);
      }
      if (!said.length) said.push(within(top).words);
      var form = read(el, "form") || Element.prototype.closest.call(el, "form");
      note.set(node.ref, {el: el, near: said[0], row: outer ? within(outer).words : said.length > 1 ? said[1] : "", key: JSON.stringify([
        location.href, read(document, "baseURI"), read(document, "title"), node.role, node.name,
        MARKS.map(function (mark) { return Element.prototype.getAttribute.call(el, mark); }),
        textsIn(el).words, headingBefore(el), STATES.map(function (on) { return !!(node.state || {})[on]; }),
        read(el, "type") === "password" ? null : Element.prototype.getAttribute.call(el, "value"), form && ["action", "method"].map(function (mark) { return Element.prototype.getAttribute.call(form, mark); })
      ])});
    });
    window.__kcBefore = window.__kcLast;
    window.__kcLast = note;
    return shown;
  };

  window.__kcAgain = function (ref) {
    var before = window.__kcBefore, last = window.__kcLast, was = before && before.get(ref);
    // One that is still there, but hidden, is not another one.
    if (!was || read(was.el, "isConnected")) return false;
    function only(note) {
      var found = [];
      note.forEach(function (one) { if (one.key === was.key && one.near === was.near && one.row === was.row) found.push(one.el); });
      return found.length === 1 && !note.cut && was.near != null && was.row != null ? found[0] : null;
    }
    if (before.selected !== last.selected) return false;
    var is = only(before) && only(last);
    if (!is) return false;
    window.__kcRefs.set(ref, was.el = is);
    window.__kcLast = before;
    return true;
  };
  return true;
})
