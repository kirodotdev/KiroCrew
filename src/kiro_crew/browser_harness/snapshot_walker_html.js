// The `read` op's html format for `snapshot_walker.js`: the structure of one
// document's light DOM, or of a ref's subtree, scrubbed, with every text left
// out. `browser_harness/html_read.py` evaluates it once a document in the
// walker's isolated world, where it leaves the reader at
// `window[Symbol.for("kc.html")]` (a page element's name cannot shadow a
// symbol), and the walker's `read` calls it for an html read with the walker's
// own `insideSecretEditable`: the whole walker rides on every call's 64 KiB IPC
// line, which has no room for this half too. Its strings take single quotes: a
// double quote costs two bytes on that JSON line.
(() => {
  // The walker's, for the call under way: what a secret field holds.
  var insideSecretEditable, closedSlot;
  // A parsed path with the value of each `;name=value` path parameter
  // (`;jsessionid=`) blanked up to the next `/` or `;`, and everything after a
  // percent-encoded `?` or `#` (any depth: `%3F`, `%253F`) dropped, since the
  // parser leaves an encoded query inside the path, `&` and `=` encoded too.
  function scrubPath(p) {
    var m = /%(25)*(3f|23)/i.exec(p);
    if (m) p = p.slice(0, m.index + m[0].length);
    return p.replace(/;([^=\/;]*)=[^\/;]*/g, ';$1=');
  }

  // A URL as the browser's own parser reads it against `base`, the base URL
  // of the read root's own document, so every spelling it accepts (`\` for
  // `/`, tabs, leading controls, `@` inside a password) is read the same way
  // here. An `http:` or `https:` URL comes back absolute as its scheme, host
  // and path (`scrubPath`), with no userinfo, query or fragment. Any other
  // scheme (`data:`, `javascript:`, `blob:`, `mailto:`) keeps only the scheme
  // and its colon, since the rest is the payload. A value the parser refuses
  // is blanked whole. An empty value stays as written, for HTML's own rules to
  // read: an empty form action is the form's own document, not the base.
  function scrubUrl(v, base) {
    if (v === '') return '';
    var u;
    try { u = new URL(v, base); } catch (e) { return ''; }
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return u.protocol;
    return u.protocol + '//' + u.host + scrubPath(u.pathname);
  }

  // The attributes an html read keeps, matched on the full lowercased name,
  // never a pattern; every other one (`data-*`, `style`, `on*`, `srcset`,
  // `value`, `content`, a custom name) is removed, and so is every one that
  // holds label or hint text, a value, or which item is checked, selected,
  // pressed or active: `title`, `placeholder`, `aria-label`,
  // `aria-description`, `label` (a suggestion list can echo what was typed),
  // `checked`, `selected`, `aria-checked`, `aria-selected`, `aria-pressed`,
  // `aria-activedescendant`, and `aria-valuemin` and `aria-valuemax` (a
  // two-thumb slider gives each thumb the other's value). The free text kept
  // (`alt`, `aria-roledescription`, `aria-keyshortcuts`) gets only the
  // gateway's redaction.
  // A table of the names in the space-separated *list*, each after *prefix*,
  // added to *table* (a new one if none).
  function names(list, prefix, table) {
    table = table || {};
    list.split(' ').forEach(function (n) { table[(prefix || '') + n] = 1; });
    return table;
  }
  var KEPT_ATTRS = names(
    'labelledby describedby details hidden expanded disabled current haspopup controls owns' +
    ' level live atomic relevant busy modal required invalid errormessage readonly sort' +
    ' orientation multiselectable autocomplete posinset setsize colcount' +
    ' colindex colspan rowcount rowindex rowspan roledescription keyshortcuts', 'aria-', names(
      'id class role name type for lang dir hidden alt tabindex disabled readonly' +
      ' required multiple open popover method rel target width height colspan rowspan' +
      ' headers scope'));
  // Attributes whose value is a URL, rebuilt by `scrubUrl`; a `base` keeps none.
  var URL_ATTRS = names('href src action formaction poster cite xlink:href');
  var RAW_TEXT_TAGS = names('script style xmp iframe noembed noframes noscript plaintext textarea');
  function owns(table, key) { return {}.hasOwnProperty.call(table, key); }
  // What the serializer writes as a reference in an attribute value: `&quot;`
  // would hide `{"api_key":"..."}` from the redactor, which reads it in text.
  var ESCAPED = /["&<>\u00a0]/;
  // The native getter of `C.prototype[k]`, undefined where the engine has none;
  // with *fall*, one that reads the member there instead (happy-dom's `Document`
  // has no getter of its own).
  function getter(C, k, fall) { var d = Object.getOwnPropertyDescriptor(C.prototype, k); return d && d.get || fall && function () { return this[k]; }; }
  // The html half reads what it needs off a live or copied element, or off the
  // live document, through these natives: a form's named control shadows the
  // form's member of that name, and a document's named element the document's
  // (`<img name="documentElement">`, `<form name="implementation">`).
  var ATTRS = getter(Element, 'attributes'), UP = getter(Node, 'parentNode'), TYPE = getter(Node, 'nodeType');
  // `assignedSlot` by node type: an element's (1), a text's (3) and a CDATA
  // section's (4), which a page can adopt from an XML document; read off the
  // node where the engine has no getter of its own there (happy-dom).
  var TS = getter(Text, 'assignedSlot', 1), SLOT = [0, getter(Element, 'assignedSlot', 1), 0, TS, TS];
  // What the root, its copy, base URL and serialization and the frame count read.
  var LN = getter(Element, 'localName'), OUTER = getter(Element, 'outerHTML'), BASE = getter(Node, 'baseURI');
  var DOCEL = getter(Document, 'documentElement', 1), IMPL = getter(Document, 'implementation', 1);
  var QSA = Element.prototype.querySelectorAll, MATCH = Element.prototype.matches;

  // The first step of `holds`'s climb from *n*: its slot (one in a closed root is the
  // walker's to tell), else its parent. A
  // text is in what a secret field holds exactly when this is, so a node whose
  // step is goes, and the text read's rule (`insideSecretEditable`) is the one
  // rule here too. Read through the natives, as the pairing's node types are.
  function up(n) { var g = SLOT[TYPE.call(n)]; return g && g.call(n) || closedSlot(n) || UP.call(n); }

  // Removed through the element's own attribute map by namespace and local
  // name, whose methods no form control shadows, never `removeAttribute(name)`,
  // which lowercases the name it looks for, so a mixed-case name set by script
  // would stay. An engine that splits a prefix off a name the HTML parser read
  // refuses that lookup; there the Attr node goes. An `is` is emptied, never
  // removed: with none, the serializer writes the element's own `is` value,
  // which the parser took from it and no member reads back.
  function dropAttr(el, attr) {
    if (attr.name.toLowerCase() === 'is') { attr.value = ''; return; }
    try { ATTRS.call(el).removeNamedItemNS(attr.namespaceURI, attr.localName); } catch (e) { Element.prototype.removeAttributeNode.call(el, attr); }
  }

  // Keep only the listed attributes of one copied element, URLs rebuilt, and
  // only a value the serializer writes as is (`ESCAPED`); a `class` first loses
  // each token that is not, and goes when none is left. Written through the
  // Attr node, never `setAttribute(name)`: the HTML parser accepts names such
  // as `@keydown` that an engine checking the XML Name rule refuses there,
  // which would fail the whole read. A URL the page's Trusted Types refuse to
  // be written (a `script`'s `src`) goes instead.
  function scrubAttrs(el, tag, base) {
    var attrs = [].slice.call(ATTRS.call(el));
    for (var a = 0; a < attrs.length; a++) {
      var attr = attrs[a], name = attr.name.toLowerCase(), url = owns(URL_ATTRS, name) && tag !== 'base';
      if (url) try { attr.value = scrubUrl(attr.value, base); } catch (e) { url = false; }
      if (name === 'class') attr.value = attr.value.split(/[\t\n\f\r ]+/).filter(function (c) { return c && !ESCAPED.test(c); }).join(' ');
      if (!(url || owns(KEPT_ATTRS, name)) || ESCAPED.test(attr.value) || name === 'class' && !attr.value) dropAttr(el, attr);
    }
  }

  // Scrub the copy in place: script, style and the other raw-text bodies and
  // every `template`'s content emptied, every attribute off the list removed,
  // comments and processing instructions (a page's script can make one; the
  // serializer writes its data) removed, each through its own `remove`, which
  // no form control shadows as one named `removeChild` shadows its parent's,
  // and every text that is not empty (a CDATA section too, white space too)
  // made a single `\u2026`, so no character of a page's text stays. Last,
  // every `selectedcontent` is emptied: it holds the engine's copy of the
  // chosen option, and a change to an option can make the engine copy it
  // there again as new nodes.
  function scrubCopy(top, doc, base) {
    var els = [].slice.call(QSA.call(top, '*'));
    els.unshift(top);
    els.forEach(function (el) { scrubEl(el, doc, base); });
    var nodes = [], walk = doc.createTreeWalker(top, 128 | 64 | 8 | 4);
    while (walk.nextNode()) nodes.push(walk.currentNode);
    nodes.forEach(function (n) { if (n.nodeType > 4) n.remove(); else if (n.data) n.data = '\u2026'; });
    els.forEach(function (el) { if (LN.call(el) === 'selectedcontent') empty(doc, el); });
  }

  function scrubEl(el, doc, base) {
    var tag = LN.call(el).toLowerCase();
    // The HTML parser keeps fallback markup in raw-text bodies as one text
    // node, so a field-by-field scrub cannot reach credentials inside it. A
    // Range empties it: a `script`'s `textContent` is a Trusted Types sink.
    if (owns(RAW_TEXT_TAGS, tag)) empty(doc, el);
    if (tag === 'template' && el.content) el.content.textContent = '';
    scrubAttrs(el, tag, base);
  }

  // Remove from the copy every node in what a secret field holds, as the text
  // read judges it (`insideSecretEditable`, asked of the live node's `up` once
  // per parent), before the copy loses an attribute (`secretish` reads
  // `autocomplete` and the quick-ask marker): each node strictly inside such a
  // field, or slotted into one from outside the copy, goes whole, attributes
  // too; the field itself keeps the ones `scrubCopy` keeps. The deep copy walks
  // in the same order as the original, and a copy whose nodes do not pair is
  // emptied whole. Neither walk enters a `selectedcontent`, which `scrubCopy`
  // empties: the copy's select fills it from its default option, not the one
  // the person chose. A node goes through a Range of `doc`: a form's control
  // named `remove` shadows that method. Both walkers are `doc`'s, which a page
  // element named `createTreeWalker` cannot shadow; a walk below an element
  // root meets only element parents.
  function chosenCopy(x) { var p = UP.call(x); return p && LN.call(p) === 'selectedcontent' ? 2 : 1; }
  function cutProtected(live, copy, doc) {
    var a = doc.createTreeWalker(live, 13, chosenCopy);
    var b = doc.createTreeWalker(copy, 13, chosenCopy);
    var cut = [], memo = new Map(), n, m, t, p;
    for (n = a.currentNode, m = b.currentNode; n && m; n = a.nextNode(), m = b.nextNode()) {
      t = TYPE.call(n);
      if (t !== TYPE.call(m) || t === 1 && LN.call(n) !== LN.call(m)) break;
      p = up(n);
      if (!memo.has(p)) memo.set(p, insideSecretEditable(p));
      if (memo.get(p)) cut.push(m);
    }
    if (n || m) return empty(doc, copy);
    cut.forEach(function (x) { var r = doc.createRange(); r.selectNode(x); r.deleteContents(); });
  }

  function empty(doc, x) { var r = doc.createRange(); r.selectNodeContents(x); r.deleteContents(); }

  // The root serialized from a copy in a document with no window: nothing in the
  // copy loads, runs or upgrades, and the live DOM is never touched. It is the
  // structure of one document's light DOM, or of the tree under a ref, without
  // the shadow roots inside it (`cutProtected`, `scrubCopy`): an agent
  // that wants the words reads the text format. `url` is the page address cut
  // as a URL attribute is, `title` is empty (the page's title is its text too),
  // and `skippedFrames` counts the frame elements of the tree, whose documents
  // are left out. Every URL resolves against the root's own document; a `base`
  // keeps no `href`. A root strictly inside a protected field reads as nothing,
  // its attributes too. The root is an element: a ref's, or the document's.
  function readHtml(root) {
    var out = { url: scrubUrl(location.href), title: '', skippedFrames: 0, content: '' }, f = 'iframe,frame,object,embed';
    root = root || DOCEL.call(document);
    if (insideSecretEditable(up(root))) return out;
    var doc = IMPL.call(document).createHTMLDocument(''), copy = doc.importNode(root, true);
    cutProtected(root, copy, doc);
    scrubCopy(copy, doc, BASE.call(root));
    out.content = OUTER.call(copy) || '';
    out.skippedFrames = QSA.call(root, f).length + (MATCH.call(root, f) ? 1 : 0);
    return out;
  }
  window[Symbol.for('kc.html')] = function (root, held, slot) {
    insideSecretEditable = held;
    closedSlot = slot;
    return readHtml(root);
  };
  return true;
})()
