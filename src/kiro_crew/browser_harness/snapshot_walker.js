// The page-side half of the `browser` MCP tool: ONE script, evaluated in the
// agent's tab through the Harness `js` helper, that installs `window.__kcWalker`
// once per document and returns it. `browser_harness/ops.py` appends a method
// call to this source (`<source>.snapshot()`), so every page-side read and
// write the tool performs is a method on the object this file builds. Nothing
// else is ever evaluated in the page.
//
// `snapshot` mints `eN` refs into `window.__kcRefs`, which live as long as the Document.
// Every method returns a JSON-serialisable value; a refusal is one (`{ok:false, code}`), no throw.
//
// `observe`, `check` and the element table follow the snapshot of browser-use/jev-ultrafast
// (jev_ultrafast/snapshot.js, MIT, Copyright (c) 2026 Browser Use; see NOTICE).
(() => {
  var NAME_CAP = 120;
  var CONSOLE_CAP = 500;
  // One console entry's text, so a page that logs a megabyte cannot fill the reply line. The
  // gateway caps the outline at 20,000 characters: nodes past NODE_CAP would not show.
  var CONSOLE_TEXT_CAP = 2000;
  var NODE_CAP = 1500;
  // The longest name `pick` sends; a longer one is withheld, never cut.
  var PICK_TEXT_CAP = 2000;
  // `glance` bounds: elements looked at, entries per list, and the longest name or message
  // read, four times the report's display caps (`change_report.NAME_CAP`, `TEXT_CAP`). Longer
  // text is left out, never cut: a credential reaches the gateway's redaction whole.
  var GLANCE_SCAN_CAP = 600;
  var GLANCE_LIST_CAP = 10;
  var GLANCE_NAME_CAP = 240;
  var GLANCE_TEXT_CAP = 640;
  // Most ids an `aria-labelledby` list may name for `glance` to read it.
  var GLANCE_ID_CAP = 4;
  // Cross-origin frames one snapshot hands the gateway to read (ops.py FRAME_READ_CAP).
  var FRAME_SLOT_CAP = 8;
  var INTERACTIVE_TAGS = { a: true, button: true, input: true, select: true, textarea: true };
  var INTERACTIVE_ROLES = {
    button: 1, link: 1, checkbox: 1, radio: 1, tab: 1, menuitem: 1, option: 1,
    "switch": 1, combobox: 1, textbox: 1
  };
  // A term of several words can be parted by a space: `splitCamel` puts it there.
  var SECRET_NAME_RE = /(^|[^a-z])(pass[-_ ]?(word|wd|code|phrase)|pwd|otp|totp|mfa|cvv|cvc|secret|token|api[-_ ]?key|one[-_ ]?time[-_ ]?code)([^a-z]|$)/i;
  // `autocomplete` tokens that name a secret field whatever it is called.
  // Kept equal to `dom_census.SECRET_AUTOCOMPLETE` by a test.
  var SECRET_AUTOCOMPLETE = ["current-password", "new-password", "one-time-code", "cc-csc"];

  // Whether char code *c* is white space as a regular expression's `\s` counts it.
  function isSpace(c) {
    return c === 32 || (c >= 9 && c <= 13) || c === 160 || c === 5760 ||
      (c >= 8192 && c <= 8202) || c === 8232 || c === 8233 || c === 8239 ||
      c === 8287 || c === 12288 || c === 65279;
  }
  // *s* with each run of white space made one space and both ends trimmed. The
  // text is rebuilt whole, so a credential in it is never split.
  function squashSpace(s) { return spaceWords(s).join(" "); }
  // How many elements *sel* finds that *keep* keeps, in the top document, its open
  // shadow roots and same-origin frames, 8 deep: a root too deep to look in counts
  // as one, so the screenshot it guards is refused, not let through.
  function countFields(sel, keep) {
    var n = 0;
    function count(root) {
      var found = root.querySelectorAll(sel);
      for (var i = 0; i < found.length; i++) if (keep(found[i])) n++;
    }
    count(document);
    return scanFrames(document, count).deep + n;
  }
  // Text sent after each cut, and what is left of the size one call may send so. The
  // gateway cuts the head where no credential is parted (`credential_cut.cut_field`),
  // which takes the text after it; none of that text goes further. CUT_AFTER is the
  // detector's `stream.CONTEXT`, and the size keeps the reply under REPLY_CAP_BYTES.
  var CUT_AFTER = 1024;
  var cutLeft = 1500000;
  // The bytes char code *c* takes in the worker's reply (see READ_JSON_BUDGET).
  function jsonSize(c) { return (c > 0x7e || c < 0x20) ? 6 : (c === 0x22 || c === 0x5c) ? 2 : 1; }
  // *s*, or, where it is longer than *n* characters (NAME_CAP when *n* is not given),
  // its first *n* and the text after them; where that text does not fit the size, the
  // first *n* alone, which the gateway leaves out of a request. Called only for a text
  // the reply holds, since each long one takes from the size.
  function cut(s, n) {
    n = n || NAME_CAP;
    if (s.length <= n) return s;
    var after = s.slice(n, n + CUT_AFTER), size = 0;
    for (var i = 0; i < after.length; i++) size += jsonSize(after.charCodeAt(i));
    if (size > cutLeft) after = undefined;
    else cutLeft -= size;
    return { cutHead: s.slice(0, n), cutAfter: after };
  }
  var HOLDS_VALUE = "input,textarea,iframe,frame,object,embed";
  // Whether *el* shows a document of its own inside a secret field: only this page can
  // tell what the frame is part of, so it counts as a filled secret field.
  function heldFrame(el) { return RC_EMB.test(el.tagName) && insideSecretEditable(el); }
  // The words of *s*, split at runs of white space, with no empty word.
  function spaceWords(s) {
    var words = [], word = "";
    for (var i = 0; i < s.length; i++) {
      if (isSpace(s.charCodeAt(i))) {
        if (word) words.push(word);
        word = "";
      } else {
        word += s.charAt(i);
      }
    }
    if (word) words.push(word);
    return words;
  }

  // A camelCase name split into words (`otpCode` -> `otp Code`, `OTPCode` ->
  // `OTP Code`), so the name rule's word boundaries see `otp` as a word.
  function splitCamel(s) {
    return s.replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2").replace(/([a-z0-9])([A-Z])/g, "$1 $2");
  }

  if (window.__kcRefDocObj !== document || !(window.__kcRefs instanceof Map)) {
    window.__kcRefs = new Map();
    window.__kcRefSeq = 0;
    window.__kcRefDocObj = document;
  }
  var refs = window.__kcRefs;
  // Refs are strong references; drop the ones whose element left the DOM so an
  // SPA that re-renders for hours does not pin every element ever walked.
  refs.forEach(function (el, r) { if (!el || !el.isConnected) refs.delete(r); });

  // *el* as its own class reads it: a form's control hides the member of the form it is
  // named like (`matches`, `parentNode`), in the isolated world too. For reads and calls
  // only; a DOM function takes *el* itself.
  function plain(el) {
    if (Object.prototype.toString.call(el) !== "[object HTMLFormElement]") return el;
    return new Proxy(el, { get: function (form, key) {
      if (typeof key === "symbol") return undefined;
      var v = Reflect.get(HTMLFormElement.prototype, key, form);
      return typeof v === "function" ? v.bind(form) : v;
    } });
  }
  function rootOf(el) { return el.shadowRoot && el.shadowRoot.nodeType === 11 ? el.shadowRoot : null; }
  function tagOf(el) { return el ? (plain(el).tagName || "").toLowerCase() : ""; }
  function attrOf(el, name) { return plain(el).getAttribute(name); }
  // An ARIA value, in any case, and whether the browser takes it as true: any but these.
  function aria(el, name) { return (attrOf(el, name) || "").toLowerCase(); }
  function isTrue(el, name) { return !["", "false", "undefined"].includes(aria(el, name)); }
  function opacityOf(cs) {
    var m = /opacity\(\s*([0-9.]+)(%?)\s*\)/.exec(cs.filter || "");
    return parseFloat(cs.opacity || "1") * (m ? parseFloat(m[1]) / (m[2] ? 100 : 1) : 1);
  }

  function visible(el) {
    var style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === "none" || style.visibility === "hidden") return false;
    var p = plain(el), rect = p.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) return false;
    // `display: none` up the tree. checkVisibility() reads the flat tree; the
    // offsetParent test does not cross a shadow root, so content slotted into a
    // web component's fixed dialog (Alaska's fs-auro-dialog) read as hidden.
    if (typeof p.checkVisibility === "function") return p.checkVisibility();
    if (p.offsetParent === null && style.position !== "fixed") return false;
    return true;
  }

  // Tags whose text is never part of a name: not drawn, or a form field whose
  // text is the field's content (a hidden prefilled <textarea> slotted into a
  // button must not name it). aria-hidden text is left out of a name too.
  var NAMELESS_TAGS = {
    script: 1, style: 1, template: 1, input: 1, textarea: 1, select: 1, option: 1
  };

  // Text as drawn, through <slot>s: a web component's inner <button> holds a <slot>, and its label
  // is the host's light-DOM text (Alaska's auro-button), which the button's own textContent never
  // contains. Every element is checked here, slots and slotted ones too, so hidden, field and
  // secret-field text adds nothing. A display:contents wrapper (a slot by default) draws no box of
  // its own, so only its style decides, not checkVisibility(). Pieces join with no separator, as
  // textContent joins them: "$1<span>.99</span>" reads "$1.99".
  function drawnText(node, depth) {
    if (node.nodeType === 3) return insideSecretEditable(node) ? "" : node.nodeValue;
    if (node.nodeType !== 1 || depth > 16) return "";
    var tag = tagOf(node), p = plain(node);
    if (NAMELESS_TAGS[tag] || isTrue(node, "aria-hidden")) return "";
    var style = window.getComputedStyle(node);
    if (!style || style.display === "none" || style.visibility === "hidden") return "";
    if (tag === "slot" && typeof node.assignedNodes === "function") {
      return joinText(node.assignedNodes({ flatten: true }), depth);
    }
    if (style.display !== "contents" && typeof p.checkVisibility === "function" &&
        !p.checkVisibility()) return "";
    return joinText(p.childNodes || [], depth);
  }

  function joinText(nodes, depth) {
    var s = "";
    for (var i = 0; i < nodes.length; i++) s += drawnText(nodes[i], depth + 1);
    return s;
  }

  // Why a quick ask would refuse this password input now ("disabled", "hidden", "covered"), or ""
  // when it could bind it, by the ask's own rule (quick_ask.py `_INSPECT_JS` + `target_problem`): a
  // box of at least 2 x 2, not hidden or faded to <= 0.05 up the composed tree, enabled, writable,
  // and at its centre only itself or its own label. An identifier-first page keeps the next step's
  // password field in the DOM already hidden, disabled or covered; given a ref, the agent asked for
  // it and was refused. A field the agent can scroll to (out of the window, or out of its scroll
  // box's view) keeps its ref; one no scroll brings in (fixed in place, or before the page's start)
  // is "hidden".
  function unaskable(el) {
    if (el.disabled === true || el.readOnly === true || isTrue(el, "aria-disabled")) return "disabled";
    // A same-origin frame's field: its own window's viewport and styles.
    var view = (el.ownerDocument && el.ownerDocument.defaultView) || window;
    var r = el.getBoundingClientRect();
    var cs = view.getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || cs.display === "none" || cs.visibility === "hidden"
        || opacityOf(cs) <= 0.05) return "hidden";
    // Up the composed tree, as `_INSPECT_JS` walks: through slots and shadow hosts.
    // The nearest scroll box below any fixed ancestor (the window's own scrolling,
    // html and body, is the scrollX/scrollY test below), and whether the field is
    // fixed with no scroll box between: then no scroll moves it.
    var doc = el.ownerDocument, fixed = cs.position === "fixed", sbox = null;
    for (var p = boxParent(el); p; p = boxParent(p)) {
      var ps = view.getComputedStyle(p);
      if (ps.display === "none" || ps.visibility === "hidden" || parseFloat(ps.opacity || "1") <= 0.05) return "hidden";
      if (fixed) continue;
      if (!sbox && p !== doc.body && p !== doc.documentElement
          && /auto|scroll/.test(ps.overflowX + " " + ps.overflowY)) sbox = p;
      if (ps.position === "fixed" && !sbox) fixed = true;
    }
    var cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    if (sbox) {
      var b = sbox.getBoundingClientRect();
      if (cx < b.left || cx >= b.right || cy < b.top || cy >= b.bottom) return "";
    }
    if (!(cx >= 0 && cy >= 0 && cx < view.innerWidth && cy < view.innerHeight)) {
      // Shopify parks a password-manager decoy in a fixed box past the window edge.
      return !fixed && cx + view.scrollX >= 0 && cy + view.scrollY >= 0 ? "" : "hidden";
    }
    var root = el.getRootNode ? el.getRootNode() : el.ownerDocument;
    var hit = (root && root.elementFromPoint ? root : el.ownerDocument).elementFromPoint(cx, cy);
    // No answer at all is not proof of an overlay: keep the ref.
    if (!hit || hit === el || el.contains(hit)) return "";
    return ownLabel(el, r, root, hit) ? "" : "covered";
  }

  // quick_ask.py `_INSPECT_JS` `ownLabel`: a control-free <label> inside the
  // field's own box that is one of its labels or sits in its small wrapper.
  function ownLabel(el, r, root, h) {
    var lab = h.closest ? h.closest("label") : null;
    if (!lab || lab.contains(el)) return false;
    if (lab.querySelector("input,select,textarea,button,a[href],iframe")) return false;
    var lr = lab.getBoundingClientRect();
    if (lr.left < r.left - 8 || lr.top < r.top - 8 || lr.right > r.right + 8 || lr.bottom > r.bottom + 8) return false;
    if (el.labels) for (var i = 0; i < el.labels.length; i++) if (el.labels[i] === lab) return true;
    if (lab.htmlFor) {
      var named = root && root.getElementById ? root.getElementById(lab.htmlFor) : null;
      if (named && named !== el) return false;
    }
    var box = el.parentElement;
    for (var up = 0; box && up < 2; up++, box = box.parentElement) {
      if (!box.contains(lab)) continue;
      var b = box.getBoundingClientRect();
      if (b.width > r.width * 2 + 48 || b.height > r.height * 3 + 48) return false;
      return box.querySelectorAll("input,select,textarea,button,a[href],iframe").length === 1;
    }
    return false;
  }

  // A box that failed visible() only for its size or offsetParent -- a 0 x 0
  // custom element host such as Reddit's auth-flow-manager, or an inline wrapper
  // -- still draws its children when nothing about it hides or clips them: the
  // snapshot walks through it like `display: contents`, emitting nothing for it.
  function drawsChildren(el, cs) {
    if (!cs || isFrame(el) || cs.display === "none") return false;
    if (cs.visibility === "hidden" || cs.visibility === "collapse" || cs.contentVisibility === "hidden") return false;
    if (opacityOf(cs) <= 0.05) return false;
    if (/hidden|clip|auto|scroll/.test(cs.overflow + " " + cs.overflowX + " " + cs.overflowY)) return false;
    if (/paint|strict|content/.test(cs.contain || "")) return false;
    if ((cs.clipPath || "none") !== "none" || (cs.clip || "auto") !== "auto") return false;
    return (cs.maskImage || cs.webkitMaskImage || "none") === "none";
  }

  function refuse(code) { return { ok: false, code: code }; }
  function roleTokens(el) { return spaceWords((attrOf(el, "role") || "").toLowerCase()); }
  // The role in use: `role` can list several, and the first one known here counts.
  function explicitRole(el) {
    var roles = roleTokens(el);
    return roles.find(function (r) { return r === "heading" || r === "listbox" || TABLE_ROLES[r]; }) || roles[0] || "";
  }

  function inputType(el) {
    return tagOf(el) === "input"
      ? String(el.getAttribute("type") || "text").toLowerCase()
      : "";
  }

  function roleFor(el) {
    var role = explicitRole(el);
    if (role) return role;
    var tag = tagOf(el);
    if (tag === "a") return el.hasAttribute("href") ? "link" : "";
    if (tag === "button") return "button";
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "input") {
      var t = inputType(el);
      if (t === "checkbox") return "checkbox";
      if (t === "radio") return "radio";
      if (t === "button" || t === "submit" || t === "reset") return "button";
      if (t === "hidden") return "";
      return "textbox";
    }
    if (/^h[1-6]$/.test(tag)) return "heading";
    return "";
  }

  function interactive(el, role) {
    var tag = tagOf(el);
    if (tag === "a") return el.hasAttribute("href");
    if (INTERACTIVE_TAGS[tag]) {
      if (tag === "input" && inputType(el) === "hidden") return false;
      return true;
    }
    if (plain(el).isContentEditable) return true;
    var ti = attrOf(el, "tabindex");
    if (ti !== null && ti !== "-1" && ti !== "") return true;
    if (role && INTERACTIVE_ROLES[role]) return true;
    return false;
  }

  // A field the person filled through a quick ask (quick_ask.py marks it before the
  // write): the agent never reads, focuses, retypes or copies it.
  function asked(el) {
    return !!el && plain(el).hasAttribute("data-kc-asked");
  }

  // While the page holds a filled secret field (a quick-ask field, or a password or secret-named
  // one the person typed into during a takeover), an agent selector may not test a value attribute
  // (React mirrors the live value into it) in any way: `body:has(...)`, a sibling combinator, a
  // region or a `count` would answer yes/no about the value one probe at a time. Escapes could
  // spell "value", so a backslash is refused too.
  function holdsSecretValue() {
    if (document.querySelector("[data-kc-asked]")) return true;
    var fields = document.querySelectorAll("input, textarea");
    for (var i = 0; i < fields.length; i++) {
      var el = fields[i];
      // A box to tick with no value of its own has the browser's "on".
      if (secretish(el) && (!!el.getAttribute("value") || (!!el.value && !["checkbox", "radio"].includes(inputType(el))))) return true;
    }
    return false;
  }

  function probeSelectorBlocked(sel) {
    if (!holdsSecretValue()) return false;
    var s = String(sel).toLowerCase();
    return s.indexOf("value") !== -1 || s.indexOf("\\") !== -1;
  }

  // Whether a person types or chooses in *el*: a native value field, the host of an
  // editable region (no element inside one) or an editable role. Not an input that is
  // only pressed or ticked; that list is kept equal to `dom_census.NO_VALUE_TYPES`.
  var NO_VALUE_TYPES = ["checkbox", "radio", "submit", "button", "reset", "image"];
  function typedInto(el) {
    var tag = tagOf(el);
    if (tag === "input") return !NO_VALUE_TYPES.includes(inputType(el));
    return tag === "textarea" || tag === "select" || editingHost(el) || fieldRole(el);
  }
  function fieldRole(el) { return roleTokens(el).some(function (r) { return r === "listbox" || EDITABLE_ROLES[r]; }); }
  // A design-mode document is edited from its root element down.
  function editingHost(el) {
    return ["", "true", "plaintext-only"].includes(String(attrOf(el, "contenteditable")).toLowerCase()) || (tagOf(el) === "html" && el.ownerDocument.designMode === "on");
  }
  // Whether the text in *el* must never reach the model: a secret name on a field.
  function secretField(el) { return secretish(el) && (asked(el) || typedInto(el)); }
  function secretOwner(el) { return secretish(el) && (asked(el) || typedInto(el) || fieldRole(el)); }
  function hostsField(el) { return !!rootOf(el) && Array.from(el.shadowRoot.querySelectorAll("*")).some(function (n) { return typedInto(n) || RC_EMB.test(n.tagName) || hostsField(n); }); }
  function ownName(el) {
    return ["name", "id", "autocomplete"].some(function (key) {
      return !(key[4] ? /^(on|off|)$/ : /^(input|textarea)$/.test(tagOf(el)) ? /^(value|input|field|)$/ : /^$/).test(aria(el, key).trim());
    });
  }
  // Whether a custom element around *el* gives it its secret name: what is typed into takes it where
  // it has no name of its own (a label is none, nor on an input or textarea is one of
  // `dom_census.EMPTY_NAMES`), and a one-letter box always. A list to choose from does not.
  function inShell(el) {
    if (!typedInto(el) || tagOf(el) === "select" || explicitRole(el) === "listbox" || (el.maxLength !== 1 && ownName(el))) return false;
    for (var n = boxParent(el); n; n = boxParent(n)) if (tagOf(n).includes("-") && secretNamed(n)) return true;
    return false;
  }
  // The `value` attribute as a name, or "" where it is a secret's. A pressed input draws it.
  function valueName(el) {
    var drawn = ["submit", "button", "reset"].includes(inputType(el));
    return drawn || !secretish(el) ? attrOf(el, "value") || "" : "";
  }
  // Whether *el*'s own `value` and attributes must never reach the model: its type or
  // its name/id/autocomplete says so. The text inside it is `secretField`'s question.
  function secretish(el) { return secretNamed(el) || inShell(el); }
  function secretNamed(el) {
    el = plain(el);
    if (inputType(el) === "password") return true;
    // A field the person filled through a quick ask (quick_ask.py marks it before the
    // write): whatever it holds now is theirs, whatever its type or name says.
    if (asked(el)) return true;
    var auto = String(el.getAttribute("autocomplete") || "").toLowerCase().split(/\s+/);
    for (var i = 0; i < SECRET_AUTOCOMPLETE.length; i++) {
      if (auto.indexOf(SECRET_AUTOCOMPLETE[i]) !== -1) return true;
    }
    var named = (el.getAttribute("name") || "") + "|" + (el.getAttribute("id") || "") + "|" +
      (el.getAttribute("autocomplete") || "");
    // As written, and split. The bar keeps two attributes from reading as one name.
    return SECRET_NAME_RE.test(named) || SECRET_NAME_RE.test(splitCamel(named));
  }

  // A same-origin frame's document, or null (a cross-origin frame, or not a frame).
  // The snapshot walks into the first; the gateway reads the second through its
  // own CDP session (`browser_harness/frames.py`).
  function frameDoc(el) { return isFrame(el) ? innerDoc(el) : null; }
  function innerDoc(el) {
    try { return el.contentDocument || null; } catch (e) { return null; }
  }

  function isFrame(el) {
    var tag = tagOf(el);
    return tag === "iframe" || tag === "frame";
  }

  // From an element's own document to this one's viewport: the content boxes of
  // the same-origin frames it sits in, so a ref inside one is clicked where it is.
  function docOffset(el) {
    var x = 0, y = 0, doc = el.ownerDocument, guard = 0;
    while (doc && doc !== document && guard++ < 8) {
      var fe = null;
      try { fe = doc.defaultView && doc.defaultView.frameElement; } catch (e) { fe = null; }
      if (!fe) break;
      var b = fe.getBoundingClientRect();
      var cs = fe.ownerDocument.defaultView.getComputedStyle(fe);
      x += b.left + fe.clientLeft + (parseFloat(cs.paddingLeft) || 0);
      y += b.top + fe.clientTop + (parseFloat(cs.paddingTop) || 0);
      doc = fe.ownerDocument;
    }
    return [x, y];
  }

  // A point of this page as input takes it: CSS pixels of what a pinch leaves in view.
  function inView(x, y) {
    var seen = window.visualViewport || { offsetLeft: 0, offsetTop: 0 };
    return [x - seen.offsetLeft, y - seen.offsetTop];
  }

  function labelText(el) {
    var p = plain(el), root = p.getRootNode();
    if (!root.getElementById) root = p.ownerDocument;
    var held = insideSecretEditable(el);
    // What a secret field holds has no name, whatever its tag. A native field in one (the
    // box a custom combobox is typed into) keeps the label that names it from outside.
    var part = held && holds(el, 0, null, el);
    if (part && !(["input", "textarea", "select"].includes(tagOf(el)) && typedInto(el))) return "";
    var lb = attrOf(el, "aria-labelledby");
    if (lb) {
      var parts = lb.split(/\s+/).map(function (id) {
        return openText(root.getElementById(id)).trim();
      }).filter(Boolean);
      if (parts.length) return parts.join(" ");
    }
    var al = attrOf(el, "aria-label");
    if (!part && al && al.trim()) return al.trim();
    var id = attrOf(el, "id");
    if (id) {
      var sel = "label[for=\"" + (window.CSS && CSS.escape ? CSS.escape(id) : id) + "\"]";
      var lab = openText(root.querySelector(sel)).trim();
      if (lab) return lab;
    }
    var wrap = openText(p.closest("label")).trim();
    if (wrap) return wrap;
    var attrs = part ? [] : ["alt", "title", "placeholder"];
    for (var i = 0; i < attrs.length; i++) {
      var v = attrOf(el, attrs[i]);
      if (v && v.trim()) return v.trim();
    }
    if (held) return part ? "" : valueName(el).trim();
    var own = valueName(el).trim() || openText(el).replace(/\s+/g, " ").trim();
    if (own || !p.querySelector("slot")) return own;
    return joinText(p.childNodes || [], 0).replace(/\s+/g, " ").trim();
  }

  function accName(el) {
    return cut(labelText(el));
  }

  function stateOf(el, role) {
    var st = {};
    if (el.disabled === true || isTrue(el, "aria-disabled")) st.disabled = true;
    // A native box says itself whether it is on; a page may leave aria-checked behind.
    var own = ["checkbox", "radio", "switch"].includes(role) && ["checkbox", "radio"].includes(el.type);
    if (own ? el.checked : aria(el, "aria-checked") === "true") st.checked = true;
    var ae = aria(el, "aria-expanded");
    if (ae === "true") st.expanded = true;
    else if (ae === "false") st.expanded = false;
    if (inputType(el) === "password") st.password = true;
    if (inputType(el) === "file") st.file = true;
    return st;
  }

  function assignRef(el) {
    if (el.__kcRef && refs.get(el.__kcRef) === el) return el.__kcRef;
    var r = "e" + (++window.__kcRefSeq);
    try { Object.defineProperty(el, "__kcRef", { value: r, configurable: true }); }
    catch (e) { try { el.__kcRef = r; } catch (e2) {} }
    refs.set(r, el);
    return r;
  }

  function lookup(ref) {
    var el = refs.get(ref);
    return el && el.isConnected ? el : null;
  }

  // The element that really holds focus. `document.activeElement` stops at a shadow HOST (a
  // web-component login form), which is a <div> and never a password input; the snapshot walks open
  // shadow roots, so the fields inside them get refs and must be judged by the same rule. Follow
  // `shadowRoot.activeElement` down as far as it goes (closed roots cannot be entered and stop at
  // the host, which the walker also never descends).
  //
  // Same-origin frames are followed the same way (their fields get refs too). A
  // cross-origin frame stops at its <iframe>: `activeField` says so, and the
  // gateway asks that frame itself.
  function deepActive() {
    var a = document.activeElement;
    var guard = 0;
    while (a && guard++ < 32) {
      if (a.shadowRoot && a.shadowRoot.activeElement) { a = a.shadowRoot.activeElement; continue; }
      var inner = frameDoc(a);
      if (inner && inner.activeElement && (inner.activeElement !== inner.body || inner.body.isContentEditable)) { a = inner.activeElement; continue; }
      break;
    }
    return a;
  }

  // Console capture: the Harness daemon drains CDP events into one shared
  // buffer, so console output is read in the page instead. The hook wraps the
  // console methods once per document and keeps the last CONSOLE_CAP entries.
  function installConsoleHook() {
    if (window.__kcConsoleDoc === document && Array.isArray(window.__kcConsole)) return;
    window.__kcConsole = [];
    window.__kcConsoleDoc = document;
    var buf = window.__kcConsole;
    function push(level, args) {
      var text = Array.prototype.map.call(args, function (a) {
        if (typeof a === "string") return a;
        try { return JSON.stringify(a); } catch (e) { return String(a); }
      }).join(" ");
      if (text.length > CONSOLE_TEXT_CAP) text = text.slice(0, CONSOLE_TEXT_CAP) + "\u2026";
      buf.push({ source: "console", level: level, text: text, ts: Date.now() });
      if (buf.length > CONSOLE_CAP) buf.splice(0, buf.length - CONSOLE_CAP);
    }
    ["log", "info", "warn", "error", "debug"].forEach(function (level) {
      var orig = console[level];
      if (typeof orig !== "function" || orig.__kcWrapped) return;
      var wrapped = function () { push(level, arguments); return orig.apply(console, arguments); };
      wrapped.__kcWrapped = true;
      try { console[level] = wrapped; } catch (e) {}
    });
    window.addEventListener("error", function (ev) {
      push("error", [String(ev && ev.message || "error")]);
    });
    window.addEventListener("unhandledrejection", function (ev) {
      push("error", ["Unhandled promise rejection: " + String(ev && ev.reason)]);
    });
  }
  // -- the reflex loop's observation (element table, change counters) ----------
  var TABLE_CAP = 250;
  var TABLE_TEXT_CAP = 3000;
  var READ_CAP = 4096;
  var TABLE_ROLES = {
    button: 1, link: 1, checkbox: 1, radio: 1, "switch": 1, tab: 1, menuitem: 1,
    menuitemradio: 1, option: 1, gridcell: 1, combobox: 1, textbox: 1, searchbox: 1,
    spinbutton: 1, slider: 1
  };
  var TABLE_SELECTOR = "a[href],button,input,textarea,select,summary,[contenteditable]," +
    Object.keys(TABLE_ROLES).map(function (r) { return "[role~=\"" + r + "\" i]"; }).join(",");
  var EDITABLE_ROLES = { textbox: 1, searchbox: 1, spinbutton: 1, combobox: 1 };
  // Change counters, once per document: DOM mutation records and animation frames.
  // A pipelined answer asked before the counter moved may be stale (`supersede`).
  function installCounters() {
    if (window.__kcTickDoc === document && window.__kcTick) return window.__kcTick;
    var tick = { m: 0, f: 0 };
    window.__kcTick = tick;
    window.__kcTickDoc = document;
    try {
      new MutationObserver(function (records) { tick.m += records.length; }).observe(
        document.documentElement, { subtree: true, childList: true, attributes: true, characterData: true }
      );
    } catch (e) {}
    (function frame() {
      tick.f++;
      try { requestAnimationFrame(frame); } catch (e) {}
    })();
    return tick;
  }
  // Media endings, once per document, for `media` below. An element's `ended` is true only until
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
  function hash(text) {
    // FNV-1a, two seeds: a short fingerprint, never sent as page text.
    var a = 2166136261, b = 5381;
    for (var i = 0; i < text.length; i++) {
      var c = text.charCodeAt(i);
      a = Math.imul(a ^ c, 16777619) >>> 0;
      b = ((b << 5) + b + c) >>> 0;
    }
    return a.toString(16) + b.toString(16);
  }
  function shown(el) {
    var p = plain(el);
    if (p.closest("[aria-hidden=\"true\" i],[inert]")) return false;
    return typeof p.checkVisibility === "function" ? p.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) : visible(el);
  }
  function inViewport(r) {
    var x = r.left + r.width / 2, y = r.top + r.height / 2;
    return r.width > 0 && r.height > 0 && x >= 0 && y >= 0 && x < innerWidth && y < innerHeight;
  }
  function tableRole(el) {
    var role = explicitRole(el);
    if (TABLE_ROLES[role]) return role;
    var tag = tagOf(el);
    if (tag === "summary") return "button";
    if (plain(el).isContentEditable && tag !== "input") return "textbox";
    if (tag === "input") {
      var t = inputType(el);
      if (t === "search") return "searchbox";
      if (t === "number") return "spinbutton";
      if (t === "range") return "slider";
      if (t === "image") return "button";
      if (["file", "hidden", "password", "color"].includes(t)) return "";
    }
    return roleFor(el);
  }
  function disabledEl(el) {
    var p = plain(el);
    return p.matches(":disabled") || !!p.closest("[aria-disabled=\"true\" i]");
  }
  function editable(el, role) {
    if (el.readOnly || isTrue(el, "aria-readonly")) return false;
    if (!EDITABLE_ROLES[role]) return false;
    var tag = tagOf(el);
    return role !== "combobox" || tag === "input" || tag === "textarea" || el.isContentEditable;
  }
  function heldText(o) { return secretsIn(o).length || holds(o, 0, null, plain(o).closest("select")); }
  function valueOf(el) {
    // A list's value is that of its first selected option.
    var from = tagOf(el) === "select" ? el.selectedOptions[0] : el;
    return el.value == null || !from || secretish(from) || heldText(from) ? "" : String(el.value);
  }
  function fieldValue(el, role) {
    if (secretish(el) || insideSecretEditable(el)) return "";
    if ("value" in el && tagOf(el) !== "button") return valueOf(el);
    if (el.isContentEditable || role === "combobox") return openText(el, "innerText").trim();
    return attrOf(el, "aria-valuenow") || "";
  }
  // The element's identity plus its meaning and its row/form/dialog context: an
  // answer about it is used only while this still matches.
  function guardOf(el, role) {
    var scope = plain(plain(el).closest("form,dialog,[role=\"dialog\"],article,li,tr,[role=\"row\"]") || plain(el).parentElement);
    return hash(JSON.stringify([
      el.__kcRef || "", role, labelText(el), fieldValue(el, role), !!el.checked, el.selectedIndex == null ? -1 : el.selectedIndex,
      disabledEl(el), attrOf(el, "aria-expanded"), attrOf(el, "aria-checked"),
      attrOf(el, "aria-selected"), attrOf(el, "href"),
      scope && scope.innerText ? scope.innerText.slice(0, 2000) : ""
    ]));
  }
  function tableRow(el, role) {
    var row = { ref: assignRef(el), role: role, name: accName(el) || role, ops: [] };
    var value = fieldValue(el, role);
    if (value) row.value = cut(value);
    ["checked", "selected", "expanded"].forEach(function (key) {
      var v = aria(el, "aria-" + key);
      if (["true", "false", "mixed"].includes(v)) row[key] = v;
    });
    if (["checkbox", "radio", "switch"].includes(role) && ["checkbox", "radio"].includes(el.type)) row.checked = String(el.checked);
    if (tagOf(el) === "select") {
      row.ops.push("select");
      row.options = [];
      for (var i = 0; i < el.options.length && row.options.length < 50; i++) {
        var o = el.options[i];
        if (o.selected || heldText(o) || o.disabled || (o.closest && o.closest("optgroup[disabled]"))) continue;
        row.options.push({ i: i, label: cut((o.label || o.textContent || "").trim()), value: secretish(o) ? "" : o.value });
      }
    } else {
      row.ops.push("click", "hover");
      if (editable(el, role)) row.ops.push("type");
    }
    // The row before the gateway cuts it: a risk answer is kept while this is the same.
    row.w = hash(JSON.stringify(row));
    row.g = guardOf(el, role);
    return row;
  }
  function regionRoot(selector) {
    if (!selector) return document.body || document.documentElement;
    if (probeSelectorBlocked(selector)) return null;
    try { return document.querySelector(String(selector)); } catch (e) { return null; }
  }
  function visibleText(root) {
    var words = [], length = 0, range = document.createRange();
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    var node;
    while ((node = walker.nextNode()) && length < TABLE_TEXT_CAP + CUT_AFTER) {
      var value = (node.textContent || "").trim();
      var parent = node.parentElement;
      if (!value || !parent || plain(parent).closest("script,style,noscript,template") || !shown(parent)) continue;
      if (plain(parent).closest("input,textarea,select") || insideSecretEditable(node)) continue;
      range.selectNodeContents(node);
      var r = range.getBoundingClientRect();
      if (r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth) {
        words.push(value);
        length += value.length;
      }
    }
    return cut(words.join("\n"), TABLE_TEXT_CAP);
  }
  // Declarative reads the agent names: never script. A field the outline would
  // withhold (password, secret-named) reads as null; READ_CAP caps the answer.
  function readProbe(probe) {
    var sel = probe && probe.sel, prop = String(probe && probe.prop || "text");
    var found;
    if (probeSelectorBlocked(sel)) return null;
    try { found = document.querySelectorAll(String(sel)); } catch (e) { return null; }
    if (prop === "count") return found.length;
    var el = found[0];
    if (!el) return null;
    // A secret field reads as null, another element with a secret name gives its text only.
    if (insideSecretEditable(el) || (prop !== "text" && secretish(el)) ) return null;
    if (prop === "text") return cut((openText(el, "innerText") || openText(el)).trim(), 200);
    el = plain(el);
    if (prop === "value") return cut(valueOf(el), 200);
    if (prop === "checked") return !!el.checked;
    if (prop === "box") {
      var b = el.getBoundingClientRect();
      return [Math.round(b.left), Math.round(b.top), Math.round(b.width), Math.round(b.height)];
    }
    if (prop.indexOf("attr:") === 0) {
      var name = prop.slice(5).toLowerCase(), v = el.getAttribute(prop.slice(5));
      // Nor a document that a frame carries in an attribute: its fields' values are in it.
      var scheme = ""; try { scheme = new URL(String(v)).protocol; } catch (e) { /* no scheme of its own */ }
      var carries = ["src", "data", "data-src"].includes(name) && ["data:", "javascript:", "vbscript:"].includes(scheme);
      if (RC_EMB.test(el.tagName) && (carries || name === "srcdoc")) return null;
      return v === null ? null : cut(v, 200);
    }
    return null;
  }
  // The frames (`iframe`, `frame`, `object`, `embed`) one walk from `start` (the top document by
  // default; an element counts itself) reaches through open shadow roots and readable frames: how
  // many, and how many of them have a document this world cannot read. Past depth 8 the walk stops
  // and counts one unreadable, so a guard refuses; `deep` counts those stops on their own, so
  // `read` can say text was left out for depth. `onRoot`, when given, is called with each open
  // shadow root and each readable iframe or frame document the walk enters.
  function scanFrames(start, onRoot) {
    var n = 0;
    var seen = 0;
    var deep = 0;
    function walkRoot(root, d) {
      var all = Array.prototype.slice.call(plain(root).querySelectorAll("*"));
      if (root.nodeType === 1) all.unshift(root);
      for (var j = 0; j < all.length; j++) {
        var el = all[j];
        var embeds = RC_EMB.test(el.tagName), inner = embeds ? innerDoc(el) : null;
        if (embeds) seen++;
        // An `object` or `embed` counts even when its document is readable: the
        // secret-field counts only walk into iframe and frame documents.
        if (embeds && (!inner || !isFrame(el))) n++;
        if (!rootOf(el) && !inner) continue;
        // Too deep to look: count it, so the guard refuses rather than passes.
        if (d >= 8) { n++; deep++; return; }
        if (rootOf(el)) {
          if (onRoot) onRoot(el.shadowRoot);
          walkRoot(el.shadowRoot, d + 1);
        }
        if (inner) {
          if (onRoot && isFrame(el)) onRoot(inner);
          walkRoot(inner, d + 1);
        }
      }
    }
    walkRoot(start || document, 0);
    return { unreadable: n, seen: seen, deep: deep };
  }
  // -- the `read` op: the page's content as text or HTML ------------------------
  // The gateway pages the result; past this the page side stops, so a huge page
  // cannot make the worker's reply line unbounded.
  var READ_PAGE_CAP = 2000000;
  // The worker refuses a reply whose JSON passes 4 MiB (helper_worker
  // REPLY_CAP_BYTES), and JSON escapes each non-ASCII UTF-16 unit as 6 bytes, so
  // the content is cut by its escaped size, with headroom for the envelope.
  var READ_JSON_BUDGET = 3670016;
  // Form controls are left out like `innerText` leaves them out of the light DOM.
  var READ_SKIP = { script: 1, style: 1, template: 1, noscript: 1, textarea: 1, input: 1 };
  // The longest prefix of `s` whose JSON-escaped size fits `budget` bytes.
  function capJsonSize(s, budget) {
    var used = 0;
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      used += jsonSize(c);
      if (used > budget) {
        if (i > 0 && c >= 0xdc00 && c <= 0xdfff) i--;
        return s.slice(0, i);
      }
    }
    return s;
  }
  function chosen(n) { return isTrue(n, "aria-selected") || isTrue(n, "aria-checked") || (tagOf(n) === "option" && n.selected); }
  function offers(field) { return ["combobox", "listbox"].includes(explicitRole(field)) && !plain(field).isContentEditable; }
  // What the walk up from *n* has met, after *how*: 0 no choice, 1 one offered, 2 one taken.
  function choice(n, how) { return chosen(n) ? 2 : how || +(explicitRole(n) === "option"); }
  // What names an element, by id or as an element a script gave: read for its root and the
  // open roots in it, where alone that can stand, when first asked. New for each api call.
  var pointers;
  function readPointers(root) {
    if (pointers.has(root)) return;
    pointers.set(root, []);
    [["activedescendant", "ActiveDescendantElement"], ["owns", "OwnsElements"], ["controls", "ControlsElements"]].forEach(function (name, kind) {
      root.querySelectorAll("[aria-" + name[0] + "]").forEach(function (from) {
        spaceWords(attrOf(from, "aria-" + name[0])).map(function (id) { return root.getElementById && root.getElementById(id); })
          .concat(plain(from)["aria" + name[1]]).forEach(function (to) {
            if (to) pointers.set(to, (pointers.get(to) || []).concat({ from: from, kind: kind }));
          });
      });
    });
    root.querySelectorAll("*").forEach(function (el) { if (rootOf(el)) readPointers(el.shadowRoot); });
  }
  // Whether something that points at *el* (the element, never its `plain` form) is a secret
  // field or a part of one. What is only controlled counts where a choice is taken.
  function pointed(el, how, seen, taken) {
    readPointers(plain(el).getRootNode());
    // The active choice is taken; what is owned is as a child is.
    return (pointers.get(el) || []).some(function (link) {
      return link.kind < 2 ? holds(link.from, link.kind ? how : 2, seen) : (taken || how === 2) && holds(link.from, 0, seen);
    });
  }
  // Whether *node* is, or sits in, what a secret field holds, but for a choice it only offers.
  function insideSecretEditable(node) { return holds(node, 0); }
  // The one walk that decides, up through slots, shadow hosts, frames and ids. *how*: see
  // `choice`. *seen*: from where, by *how*. *self*: a field asked about as part of another.
  function holds(node, how, seen, self) {
    seen = seen || [[], [], []];
    if (seen[how].includes(node)) return false;
    seen[how].push(node);
    for (var el = node; el; ) {
      var n = plain(el);
      if (n.nodeType === 1) {
        // What a native select has selected is a choice for what controls it, no further.
        var taken = how === 2;
        how = choice(n, taken && tagOf(n) === "select" ? 0 : how);
        if ((el !== self && secretOwner(n) && !(how === 1 && offers(n))) || pointed(el, how, seen, taken)) return true;
      }
      // A frame in a field is part of its value whole, with what it offers.
      if (n.nodeType === 9 && how === 1) how = 0;
      el = n.assignedSlot || n.parentNode || n.host || (n.nodeType === 9 && n.defaultView && n.defaultView.frameElement);
    }
    return false;
  }
  // The elements from *root* down whose text, slotted text included, is a secret's. For what is
  // *drawn* not a native field: nothing it holds is in `innerText`, but where the root has no box.
  function secretsIn(root, drawn) {
    return [root].concat(Array.from(plain(root).querySelectorAll("*"))).filter(function (raw) {
      var el = plain(raw);
      return el.nodeType === 1 && !(drawn && el.matches("textarea,input")) && ((secretField(el) && !inputType(el)) ||
        (chosen(el) ? insideSecretEditable(raw) : pointed(raw, choice(el, 0))) ||
        (el.shadowRoot && Array.from(el.childNodes).some(insideSecretEditable)));
    });
  }

  // *el*'s text (*prop*, or `textContent`) without what a secret field holds. Every
  // reader takes text here, or asks `insideSecretEditable` of each text node.
  function openText(el, prop) {
    if (!el || insideSecretEditable(el)) return "";
    var text = plain(el)[prop || "textContent"] || "";
    if (!text || !secretsIn(el, prop && plain(el).getClientRects().length).length) return text;
    if (prop) return renderedText(el);
    var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (text = ""; walker.nextNode(); ) if (!insideSecretEditable(walker.currentNode)) text += walker.currentNode.nodeValue;
    return text;
  }
  // A range can have rects even when its text is hidden. Match innerText's
  // exclusions across slots and shadow hosts, without requiring an element box.
  function textNodeShown(node) {
    var doc = node.ownerDocument || document;
    var range = doc.createRange ? doc.createRange() : null;
    if (!range || !range.getClientRects) return false;
    // Breaks and frames have no text contents; measure the element itself.
    if (node.localName === "br" || isFrame(node)) range.selectNode(node);
    else range.selectNodeContents(node);
    if (!range.getClientRects().length) return false;
    var parentStyle = true, child = node;
    for (var n = node; n; ) {
      var p = plain(n);
      if (p.nodeType === 1) {
        var style = getComputedStyle(n);
        // Visibility inherits, but a descendant can explicitly restore it.
        if (parentStyle && style.visibility !== "visible") return false;
        parentStyle = false;
        if (style.display === "none" || (style.contentVisibility === "hidden" && !["inline", "contents", "inline-table"].includes(style.display) && !["table", "ruby"].includes(style.display.split("-")[0]))) return false;
        if (p.localName === "details" && !p.hasAttribute("open")) {
          var summary = p.firstElementChild;
          while (summary && summary.localName !== "summary") summary = summary.nextElementSibling;
          // Only this details' first summary stays rendered when it is closed.
          if (!summary || child !== summary) return false;
        }
      } else if (p.nodeType === 9) {
        try { n = p.defaultView && p.defaultView.frameElement; } catch (e) { return false; }
        if (!n) break;
        if (!n.getClientRects().length) return false;
        // Visibility does not inherit into a frame document.
        parentStyle = true;
        continue;
      }
      child = n;
      n = p.assignedSlot || p.parentNode || p.host || null;
    }
    return true;
  }

  // The element *node*'s box is drawn in: across slots and shadow hosts.
  function boxParent(node) {
    node = plain(node);
    return node.assignedSlot || node.parentElement || (node.parentNode && node.parentNode.host);
  }
  // Whether *el* starts a line. A flex or grid item does even if its own display is inline.
  function readBlock(el, display) {
    var parent = boxParent(el);
    return ["block", "list-item", "table", "table-caption", "flow-root", "flex", "grid"].includes(display) ||
      !!parent && ["flex", "grid"].includes(getComputedStyle(parent).display.replace("inline-", ""));
  }
  // *text* of *el* as it is drawn after the character *before*: masked, or in the case its style
  // and language ask for. A word starts by the browser's own breaks.
  function drawnAs(text, el, style, before) {
    var how = style.textTransform, mark = { disc: "\u2022", circle: "\u25e6", square: "\u25a0" }[style.webkitTextSecurity];
    if (mark) return mark.repeat(text.length);
    if (!text || !["uppercase", "lowercase", "capitalize"].includes(how)) return text;
    // The language as the browser hands it down, through shadow roots and slots.
    var lang = (style.webkitLocale || "").replaceAll('"', "").toLowerCase().split("-")[0];
    if (!["tr", "az", "el", "lt"].includes(lang)) lang = "en";
    if (how !== "capitalize") return how === "uppercase" ? text.toLocaleUpperCase(lang) : text.toLocaleLowerCase(lang);
    var all = (before + text).split("");
    for (var word of new Intl.Segmenter("en", { granularity: "word" }).segment(all.join("").replaceAll("\u00a0", " "))) {
      var big = all[word.index].toUpperCase();
      if (word.index && big.length === 1) all[word.index] = big;
    }
    return all.slice(1).join("");
  }
  // What select-all + copy gives for *root*, the whole page and not only the viewport,
  // without what a secret field holds: the browser's own `innerText` for a box with no
  // secret; only the boxes around one are read node by node, by the plainest of its rules
  // (`walker_text_fuzz.js` compares the words). A shadow root has no `innerText`: a
  // paragraph takes one line break there, a cell a space, and blank lines are one.
  function renderedText(root) {
    // A frame's document can have no body: an SVG or XML one, or one still in its head.
    if (!root) return "";
    // `space`: white space that waits for the next word. `fresh`: at the start of a line,
    // or before a break, where it is not drawn. `breaks`: lines a box asks for. `last`: the character before.
    var out = "", space = false, fresh = true, breaks = 0, last = " ", shadow = root.nodeType === 11;
    function put(text) {
      out += (out && "\n".repeat(breaks)) + (space && !fresh ? " " : "") + text;
      breaks = 0;
      fresh = text.slice(-1) === "\n";
      space = false;
    }
    function edge(lines) {
      breaks = Math.max(lines, breaks);
      fresh = !(space = false);
    }
    function walk(node) {
      var held = insideSecretEditable(node), p = plain(node), tag = tagOf(node), type = p.nodeType;
      var el = type === 1 ? node : boxParent(node), style = el ? getComputedStyle(el) : null;
      if (type === 3) {
        var text = node.data;
        // Blank text can have no box, as at the end of a wrapped line, and parts two words.
        if (held || (text.trim() && !textNodeShown(node))) return;
        text = drawnAs(text, el, style, last);
        last = node.data.slice(-1) || last;
        var kept = style.whiteSpaceCollapse || style.whiteSpace, blank = kept === "preserve-breaks" || kept === "pre-line" ? " \t\r\f" : " \t\r\f\n";
        if (text && ["preserve", "break-spaces", "pre", "pre-wrap"].includes(kept)) return put(text);
        for (var i = 0; i < text.length; i++) {
          if (blank.includes(text[i])) space = true; else { if (text[i] === "\n") space = false; put(text[i]); }
        }
        return;
      }
      if (type !== 1 && type !== 11) return;
      var display = type === 1 ? style.display : "", kid = p.firstElementChild;
      var kids = READ_SKIP[tag] || (held && tag === "select") ? [] : p.childNodes;
      // Only an inline box with something in it stands inside a word.
      var part = !held && p.firstChild && ["inline", "contents"].includes(display);
      if (!part) last = " ";
      if (tag === "br") {
        if (held || !textNodeShown(node)) return;
        if (shadow) edge(Math.min(2, breaks + 1)); else { space = false; put("\n"); }
        return;
      }
      // A box whose contents the browser skips, as one far off the screen, gives nothing.
      if (display === "none" || (display && (style.contentVisibility || "visible") !== "visible" && (display !== "inline" || tag === "fieldset") &&
          p.innerText === "" && (!kid || (kid.checkVisibility && !kid.checkVisibility({ contentVisibilityAuto: true }))))) return;
      var block = display && display !== "contents" && style.visibility === "visible" &&
        ((tag === "p" && !shadow) || (tag === "select" ? !held && kid : readBlock(node, display)));
      var lines = block ? tag === "p" && !shadow ? 2 : 1 : 0;
      if (block || display.startsWith("table-")) edge(lines);
      if (!held && kids.length && (block || node === root) && display &&
          !secretsIn(node, true).length && p.getClientRects().length && typeof p.innerText === "string") { if (p.innerText) put(p.innerText); }
      else for (i = 0; i < kids.length; i++) walk(kids[i]);
      if (!part) last = " ";
      if (block || display.startsWith("table-")) edge(lines);
      // A cell ends in a tab and a row in a line, but for the last one.
      var more = p.nextElementSibling || (display === "table-row" && p.parentElement && p.parentElement.nextElementSibling);
      if (!more || node === root) return;
      if (display === "table-row") { if (shadow) edge(1); else put("\n"); }
      if (display === "table-cell") { put(shadow ? " " : "\t"); fresh = true; }
    }
    walk(root);
    return out;
  }
  // The root's text, then the text of every open shadow root and same-origin
  // frame under it, which `innerText` does not enter. A frame this world cannot
  // read (cross-origin, or an `object` / `embed`) is counted, never read; so is
  // a root nested past the walk's depth, apart, in `deepRoots`.
  function readText(root) {
    root = root || document.body || document.documentElement;
    var parts = [], size = 0;
    function add(node) {
      // Past the cap, not at it: one more root makes the content longer than the
      // cap, so `read` cuts it and says `truncated` instead of dropping it silently.
      if (size > READ_PAGE_CAP) return;
      if (node.nodeType === 9) {
        var frame;
        try { frame = node.defaultView && node.defaultView.frameElement; } catch (e) { return; }
        if (frame && (!frame.getClientRects().length || !textNodeShown(frame))) return;
      }
      var text = renderedText(node.nodeType === 9 ? node.body : node);
      // Do not trim indentation from a leading preformatted block.
      if (text.trim()) { parts.push(text); size += text.length; }
    }
    add(root);
    var scan = scanFrames(root, add);
    return { content: parts.join("\n\n"), skippedFrames: scan.unreadable - scan.deep, deepRoots: scan.deep };
  }

  // App recipes (`browser_harness/recipes.py`). An embedded document takes input with
  // no top-document event, and a custom element with no readable shadow root may hide
  // one, so neither counts as part of the matched element.
  var RC_EMB = /^(IFRAME|FRAME|OBJECT|EMBED)$/i;
  // `browser_sites.url_matches` for one entry: the exact origin (https, host, no
  // port), no escaped separator, and the path glob (`*`: any run) matched linearly.
  function rcSite(site) {
    var s = String(site || ""), i = s.indexOf("/", 8), p = location.pathname, c = s.slice(i).split("*"), h = c[0], t = c.pop(), n = h.length;
    if (i < 0 || location.origin !== s.slice(0, i) || /%2e|%2f|%5c|\\/i.test(p) || p.slice(0, n) !== h) return false;
    if (!c.length) return p === h;
    for (var k = 1; k < c.length; k++) if ((n = p.indexOf(c[k], n)) < 0) return false; else n += c[k].length;
    return p.length - t.length >= n && p.slice(p.length - t.length) === t;
  }
  function rcOk(el, n) {
    if (!n || RC_EMB.test(n.tagName) || (n !== el && /-/.test(n.tagName || "") && !n.shadowRoot)) return false;
    // Up the composed tree: a shadow root's parent is its host.
    for (; n; n = n.parentNode || n.host) if (n === el) return true;
    return false;
  }
  // The first match in the top document, shown inside the viewport, and the element
  // actually drawn at its centre (through open shadow roots, which document hit
  // testing retargets to their host). Never scrolls, reads no page text, never a
  // password box. With *click*, it then clicks that element itself (`el.click()`),
  // so nothing moved under the point takes the click; the event is untrusted.
  function rcFind(sel, click, site, sites) {
    var el;
    if (probeSelectorBlocked(sel)) return refuse("bad_selector");
    try { el = document.querySelector(String(sel)); } catch (e) { return refuse("bad_selector"); }
    if (!el) return refuse("not_found");
    if (inputType(el) === "password") return refuse("password_field");
    if (RC_EMB.test(el.tagName)) return refuse("covered");
    var r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (!visible(el) || !(r.width > 0 && r.height > 0) || x < 0 || y < 0 || x > innerWidth || y > innerHeight) return refuse("hidden");
    var hit = document.elementFromPoint(x, y), d;
    // A root that cannot hit-test makes the hit unknown: refused below.
    while (hit && (d = hit.shadowRoot) && (d = d.elementFromPoint ? d.elementFromPoint(x, y) : null) !== hit) hit = d;
    if (!rcOk(el, hit)) return refuse("covered");
    if (click) {
      // The recipe's site and the session's sites, judged in this same call, so a page
      // that moved after the gateway's checks gets no click.
      if (!rcSite(site) || !(sites || []).some(rcSite)) return refuse("wrong_site");
      el.click();
    }
    return { ok: true, x: x, y: y };
  }

  var api = {
    // `cap`: the node budget left (the gateway walks cross-origin frames after this
    // document and hands each the rest). Same-origin frames are walked in place;
    // each cross-origin one is a `slot` node the gateway fills in.
    snapshot: function (cap) {
      var limit = (typeof cap === "number" && cap >= 0) ? Math.min(cap, NODE_CAP) : NODE_CAP;
      var slots = [];
      window.__kcFrameSlots = slots;
      var out = [];
      function emit(el, depth) {
        var role = roleFor(el), control = interactive(el, role);
        if (!control && role !== "heading") return depth;
        var name = accName(el);
        if (control) {
          var st = stateOf(el, role);
          var why = st.password ? unaskable(el) : "";
          // A text box something lies over (a cookie or consent dialog) keeps its
          // ref -- typing and clicking still need it -- but says so: an ask on it
          // is refused "covered" until the agent closes what covers it.
          if (!st.password && /^(text|email|tel|search|url|number)$/.test(inputType(el))
              && unaskable(el) === "covered") {
            st.covered = true;
          }
          if (why) {
            // Listed with no ref, and why: "covered" is a dialog or banner the
            // agent can close; "hidden"/"disabled" a later step of the sign-in.
            st.unusable = why;
          }
          out.push({ depth: depth, role: role || "generic", name: name, ref: why ? undefined : assignRef(el), state: st });
          return depth + 1;
        }
        if (name) out.push({ depth: depth++, role: "heading", name: name });
        return depth;
      }
      var truncated = false;
      function walk(root, depth, frames) {
        var kids = plain(root).children || [];
        for (var i = 0; i < kids.length; i++) {
          if (out.length >= limit) { truncated = true; return; }
          var el = kids[i];
          var tag = tagOf(el);
          if (["script", "style", "noscript", "template", "head"].includes(tag)) continue;
          // A `display: contents` wrapper draws no box of its own (0 x 0, no
          // offsetParent), but its children do: walk through it, emitting nothing
          // for it, and let each child judge its own visibility. A login form
          // wrapped in one (Adobe, ok.ru, Notion) is otherwise cut whole.
          var cs = window.getComputedStyle(el);
          if (cs && cs.display === "contents") {
            walk(el, depth, frames);
            continue;
          }
          if (!visible(el)) {
            if (drawsChildren(el, cs)) walk(el, depth, frames);
            continue;
          }
          if (isFrame(el)) {
            // A frame inside a secret field is part of its value, whatever its origin: it
            // is one line with no name, and nothing of it is read. A click on its ref puts
            // the caret in it, and `type` then goes there.
            if (insideSecretEditable(el)) {
              out.push({ depth: depth, role: "iframe", name: "", ref: assignRef(el) });
              continue;
            }
            var title = (el.getAttribute("title") || el.getAttribute("name") || "").trim();
            var inner = frameDoc(el);
            if (inner && inner.body && frames < 8) {
              out.push({ depth: depth, role: "iframe", name: cut(title) });
              walk(inner.body, depth + 1, frames + 1);
            } else if (!inner && slots.length < FRAME_SLOT_CAP) {
              out.push({ depth: depth, role: "iframe", name: cut(title), slot: slots.length });
              slots.push(el);
            }
            continue;
          }
          walk(el, emit(el, depth), frames);
        }
        var shadow = plain(root).shadowRoot;
        if (shadow) walk(shadow, depth, frames);
      }
      var result = { url: location.href, title: document.title, nodes: out };
      try {
        walk(document.body || document.documentElement, 0, 0);
      } catch (e) {
        result.error = String(e && e.message);
        return result;
      }
      if (truncated) result.error = "page has more than " + limit + " elements; the outline stops there";
      return result;
    },

    // The page's content for the `read` op, scoped to `ref` when one is given:
    // its text, or with a `format` (ops.py passes "html" alone) its html, from the
    // reader `browser_harness/html_read.py` installs in this world once a document,
    // given this walker's own secret-field rule. Without that reader it refuses
    // `html_absent`. What the read gives rides along: `skippedFrames` counts the
    // frames left out and a text read's `deepRoots` the roots nested too deep to
    // read.
    // Kept short: every byte here rides on every walker call's IPC line.
    read: function (ref, format) {
      var root = null, html = format && window[Symbol.for("kc.html")];
      if (ref) {
        root = lookup(ref);
        if (!root) return refuse("ref_stale");
      }
      if (format && !html) return refuse("html_absent");
      var read = (html || readText)(root, insideSecretEditable), out = Object.assign({ ok: true, url: String(location.href), title: String(document.title) }, read);
      var capped = read.content.length > READ_PAGE_CAP ? read.content.slice(0, READ_PAGE_CAP) : read.content;
      capped = capJsonSize(capped, READ_JSON_BUDGET);
      out.content = capped;
      if (capped.length < read.content.length) out.truncated = true;
      return out;
    },

    // Scroll a ref into view (unless `scroll` is false) and return its centre, `inView`. `own`: that centre hits the element, not what
    // lies over it or what a scroll box around it shows in its place.
    resolve: function (ref, scroll) {
      var el = lookup(ref);
      if (!el) return refuse("ref_stale");
      if (scroll !== false) {
        try { el.scrollIntoView({ block: "center", inline: "center" }); } catch (e) {}
      }
      var r = el.getBoundingClientRect();
      if (!r || (r.width === 0 && r.height === 0)) return refuse("ref_stale");
      var off = docOffset(el);
      var x = r.left + r.width / 2, y = r.top + r.height / 2;
      var root = plain(el).getRootNode(), hit = root.elementFromPoint && root.elementFromPoint(x, y);
      var at = inView(off[0] + x, off[1] + y);
      return {
        ok: true,
        own: !!hit && plain(el).contains(hit),
        x: at[0],
        y: at[1],
        w: r.width,
        h: r.height,
        tag: tagOf(el),
        password: inputType(el) === "password"
      };
    },

    // Focus a ref and report whether focus actually landed and what it is.
    focus: function (ref) {
      var el = lookup(ref);
      if (!el) return refuse("ref_stale");
      if (inputType(el) === "password") return refuse("password_field");
      if (asked(el)) return refuse("asked_field");
      try { el.focus(); } catch (e) {}
      var active = deepActive();
      return {
        ok: true,
        focused: active === el,
        activeTag: tagOf(active),
        disabled: !!el.disabled,
        readOnly: !!el.readOnly
      };
    },

    // What holds focus now: the `type` op without a ref types into it.
    activeField: function () {
      var active = deepActive();
      var hasFocus = !!(document.hasFocus && document.hasFocus());
      var inside = insideSecretEditable(active);
      // Nothing focused, or focus went into a same-origin frame with nothing focused inside it.
      if (!active || (active === document.body && !active.isContentEditable) || frameDoc(active)) return { focused: false, password: false, asked: false, secret: inside, tag: "", ref: active && assignRef(active), hasFocus: hasFocus };
      // A cross-origin frame this page cannot see into (the gateway asks it).
      if (isFrame(active)) return { focused: true, frame: true, password: false, asked: false, secretish: inside, tag: "iframe", hasFocus: hasFocus };
      // A rich editor's own selection: `type` clears a non-empty one with a Delete
      // first, since some editors (Word on the web) keep only as many inserted
      // characters as the selection held. Text fields (input, textarea) replace
      // their selection on insert, so they never need it.
      var s = active.isContentEditable && plain(active).ownerDocument.getSelection();
      var pw = inputType(active) === "password", sec = secretish(active) || inside;
      return {
        focused: true,
        password: pw,
        asked: asked(active),
        // A filled field `secretish` names (an OTP, a token) that is not a password
        // box: a select or copy chord there would carry its value somewhere the
        // agent reads, as it would from an asked field. So would any in a frame that a secret field holds.
        secret: insideSecretEditable(active.ownerDocument) || !pw && !!active.value && (NO_VALUE_TYPES.includes(inputType(active)) ? inside : sec),
        // The same rule, filled or not: the turn replay keeps only the length of
        // what the agent types there.
        secretish: sec,
        selected: !!s && !s.isCollapsed && active.contains(s.anchorNode),
        tag: tagOf(active),
        // An `object` that shows an image.
        pageless: active.contentWindow === null || undefined,
        ref: assignRef(active),
        hasFocus: hasFocus
      };
    },

    // Paste into `ref`, or into what holds focus: `html` and `text` ride on a paste event, which
    // the page's editor reads as it would a clipboard paste, and the clipboard itself is never
    // written. A script's paste event inserts nothing on its own, so `handled` (the page cancelled
    // it, as an editor that takes the paste does, and as a field that blocks pasting does too)
    // tells the gateway whether the plain text still has to be typed.
    paste: function (ref, html, text) {
      var el = ref ? lookup(ref) : deepActive();
      if (!el) return refuse("ref_stale");
      // A cross-origin frame's field is reached through its frame ref, never its <iframe>.
      if (isFrame(el)) return refuse("focus_in_frame");
      var data = new DataTransfer();
      if (html) data.setData("text/html", html);
      data.setData("text/plain", text);
      var event = new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true, composed: true });
      return { ok: true, handled: !el.dispatchEvent(event) };
    },

    selectOption: function (ref, values) {
      var el = lookup(ref);
      if (!el) return refuse("ref_stale");
      if (tagOf(el) !== "select") return refuse("not_select");
      var set = {};
      for (var i = 0; i < values.length; i++) set[values[i]] = true;
      var selected = [];
      for (var j = 0; j < el.options.length; j++) {
        var opt = el.options[j];
        var match = !!(set[opt.value] || set[opt.label] || set[(opt.textContent || "").trim()]);
        opt.selected = match;
        if (match) selected.push(secretish(opt) || heldText(opt) ? "" : opt.value);
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return { ok: true, selected: selected };
    },

    // The `upload` op's target: a visible, enabled <input type=file>. With `node`
    // the element itself, or null, for the helper to hand to DOM.setFileInputFiles;
    // without it the verdict, so the gateway can say why it refused.
    fileInput: function (ref, node) {
      var el = lookup(ref);
      var code = !el ? "ref_stale"
        : inputType(el) !== "file" ? "not_file_input"
        : disabledEl(el) ? "disabled"
        : !visible(el) ? "not_visible" : "";
      if (node) return code ? null : el;
      return code ? refuse(code)
        : {
          ok: true,
          multiple: !!el.multiple,
          directory: !!el.webkitdirectory || el.hasAttribute("webkitdirectory"),
        };
    },

    textPresent: function (text) {
      return openText(document.body, "innerText").indexOf(text) !== -1;
    },

    // The element drawn at viewport point (x, y) of the top document, through open
    // shadow roots (an iframe answers as itself), with a ref the other methods take,
    // its box and its name: its drawn text (`drawnText`: no form field, secret field's
    // text, hidden or aria-hidden node, or script), else its own aria-label, title, alt
    // or placeholder. A field with a secret name, or a point inside one, answers
    // `password_field` and no ref; any other element answers, whatever it is called.
    pick: function (x, y) {
      var el = document.elementFromPoint(x, y), guard = 0;
      while (el && rootOf(el) && guard++ < 16) {
        var inner = el.shadowRoot.elementFromPoint(x, y);
        if (!inner || inner === el) break;
        el = inner;
      }
      if (!el || el === document.documentElement) return refuse("nothing_there");
      if ((secretish(el) && hostsField(el)) || insideSecretEditable(el)) return refuse("password_field");
      var text = drawnText(el, 0).replace(/\s+/g, " ").trim();
      var attrs = ["aria-label", "title", "alt", "placeholder"];
      for (var i = 0; !text && i < attrs.length; i++) text = String(attrOf(el, attrs[i]) || "").trim();
      var r = plain(el).getBoundingClientRect();
      return {
        ok: true,
        ref: assignRef(el),
        tag: tagOf(el),
        // Over the cap it is withheld whole: a cut could leave half a credential the
        // gateway's redaction does not recognise. The gateway cuts after redacting.
        text: text.length > PICK_TEXT_CAP ? "" : text,
        box: { x: r.left, y: r.top, w: r.width, h: r.height }
      };
    },

    // Where each text is drawn, in top-document viewport px: a box per visible
    // occurrence, every one in a text node, in the page and its open shadow roots,
    // at most `cap` per text across all of them. It searches only text `read` would
    // show: never a protected field, a form field or a script. Same-origin frames
    // are not searched, and a text split across elements ("$1<b>.99</b>") is not found.
    locate: function (texts, cap) {
      var roots = [];
      (function collect(root, depth) {
        roots.push(root);
        if (depth >= 8) return;
        var all = root.querySelectorAll("*");
        for (var i = 0; i < all.length; i++) if (rootOf(all[i])) collect(all[i].shadowRoot, depth + 1);
      })(document.body || document.documentElement, 0);
      var found = [];
      for (var t = 0; t < texts.length; t++) {
        var want = texts[t], boxes = [];
        for (var k = 0; k < roots.length && boxes.length < cap; k++) {
          var walker = document.createTreeWalker(roots[k], NodeFilter.SHOW_TEXT);
          for (var node = walker.nextNode(); node && boxes.length < cap; node = walker.nextNode()) {
            var parent = node.parentElement, value = node.nodeValue || "";
            // Drawn as text, as `read` judges it: a display:contents parent has no
            // box of its own, so its text is measured, not its element.
            // A shadow root's own text child has no parent element: only an
            // element parent can be one of the excluded tags.
            var searchable = textNodeShown(node) && !insideSecretEditable(node) &&
              !(parent && plain(parent).closest("script,style,noscript,template,input,textarea,select"));
            for (var at = searchable ? value.indexOf(want) : -1; at !== -1 && boxes.length < cap;
              at = value.indexOf(want, at + want.length)) {
              var range = document.createRange();
              range.setStart(node, at);
              range.setEnd(node, at + want.length);
              var b = range.getBoundingClientRect();
              if (b.width > 0 || b.height > 0) boxes.push({ x: b.left, y: b.top, w: b.width, h: b.height });
            }
          }
        }
        found.push({ text: want, boxes: boxes });
      }
      return { ok: true, found: found };
    },

    // Navigation commit tracking: stamp the CURRENT document, then poll
    // `state` until the stamp is gone (a new document) or the href matches.
    stamp: function (token) {
      window.__kcNavToken = token;
      return true;
    },
    state: function () {
      return {
        readyState: String(document.readyState),
        stale: window.__kcNavToken || "",
        href: String(location.href),
        title: String(document.title)
      };
    },

    back: function () {
      if (window.history.length <= 1) return refuse("no_history");
      window.history.back();
      return { ok: true };
    },

    consoleMessages: function (limit) {
      installConsoleHook();
      var buf = window.__kcConsole || [];
      return buf.slice(Math.max(0, buf.length - limit));
    },

    // How many fields the person filled through a quick ask still hold a value in
    // the top document, open shadow roots included (an ask may bind a field in
    // one): the agent's `screenshot` is refused while this is not 0.
    askedValues: function () {
      return countFields("[data-kc-asked]", function (el) { return !!el.value; });
    },

    // How many filled fields `secretish` names hold a value the pixels would show: an OTP, card
    // code or token typed into a text field during a takeover, which carries no quick-ask marker. A
    // password input is left out (it renders as dots) and so is `type=hidden` (it never renders).
    // `countFields` walks the same roots as for `askedValues`. The agent's `screenshot` is refused
    // while this is not 0.
    secretValues: function () {
      return countFields(HOLDS_VALUE, function (el) {
        var type = inputType(el);
        return heldFrame(el) || type !== "password" && type !== "hidden" && secretField(el) && !!el.value;
      });
    },

    // One frame a secret field may hold (`frames.held`); all it does, and the inputs that have
    // their name from the custom element around them, for the replay mask (`screencast.mask_rule`).
    holdsFrame: heldFrame, heldParts: function () {
      var held = [];
      countFields("iframe,frame,input,textarea", function (el) { if (heldFrame(el) || inShell(el)) held.push(el); });
      return held;
    },

    // How many frames in the top document (open shadow roots and same-origin frames included) this
    // world cannot read: a cross-origin frame has no `contentDocument` here. With no frame
    // inspector to count inside them, the screenshot guards refuse while this is not 0. Every such
    // frame counts, hidden or not: a page can show a hidden frame for the moment the image is taken
    // and hide it again before either count, so visibility is no proof it is absent from the
    // pixels. `object` and `embed` can load a page too, so they count like frames.
    unreadableFrames: function () {
      return scanFrames().unreadable;
    },

    // How many frames (and `object`/`embed`) this walk reached at all. A frame in
    // a closed shadow root is out of its reach; the gateway compares this with the
    // browser's own count of frame elements and refuses when the two differ.
    framesSeen: function () {
      return scanFrames().seen;
    },

    // How many password inputs have a box on the page, by the live view's mask rule (screencast.py
    // `_MASK_JS`): any `input[type=password]` with a non-empty box, open shadow roots included to
    // the same depth, plus the documents of same-origin frames -- and any filled field `secretish`
    // names (an OTP, a card code, a token), whose value the outline also withholds. The decision
    // hooks send no screenshot while this is not 0.
    passwordBoxes: function () {
      return countFields(HOLDS_VALUE, function (el) {
        var b = el.getBoundingClientRect();
        return (heldFrame(el) || inputType(el) === "password" || (secretField(el) && !!el.value)) && b.width > 0 && b.height > 0;
      });
    },

    // Whether an agent selector is refused because it could probe a filled secret
    // (`probeSelectorBlocked`): the gateway asks before a Harness helper runs one.
    selectorBlocked: function (selector) {
      return probeSelectorBlocked(selector);
    },

    recipeTarget: function (sel) {
      return rcFind(sel, false);
    },

    recipeClick: function (sel, site, sites) {
      return rcFind(sel, true, site, sites);
    },

    // Visible elements matching a CSS selector, as {t, x, y} (short text and the
    // box centre in CSS pixels): the `reflex` op's game/grid state. Read-only;
    // form fields are skipped so a typed value is never read back. A selector the
    // page rejects answers {ok:false}.
    cells: function (selector) {
      var found;
      if (probeSelectorBlocked(selector)) return refuse("bad_selector");
      try { found = document.querySelectorAll(String(selector)); } catch (e) { return refuse("bad_selector"); }
      var out = [];
      for (var i = 0; i < found.length && out.length < 400; i++) {
        var el = found[i];
        var tag = tagOf(el);
        if (tag === "input" || tag === "textarea" || tag === "select") continue;
        if (!visible(el)) continue;
        var b = plain(el).getBoundingClientRect();
        out.push({ t: openText(el).trim().slice(0, 40), x: b.left + b.width / 2, y: b.top + b.height / 2 });
      }
      return { ok: true, cells: out };
    },

    // Boxes of visible <canvas> elements in the viewport, CSS pixels
    // [left, top, width, height]: the only targets the screenshot locator may
    // click, because the outline cannot see inside them.
    canvasRects: function () {
      var out = [];
      var rects = { w: window.innerWidth, h: window.innerHeight, rects: out };
      var all = document.querySelectorAll("canvas");
      for (var i = 0; i < all.length && out.length < 32; i++) {
        var el = all[i];
        if (!visible(el)) continue;
        var b = el.getBoundingClientRect();
        if (b.width < 16 || b.height < 16) continue;
        if (b.right <= 0 || b.bottom <= 0 || b.left >= window.innerWidth || b.top >= window.innerHeight) continue;
        out.push([b.left, b.top, b.width, b.height]);
      }
      return rects;
    },

    // ONE atomic read for one `reflex` decision. `opts`: `region` (a CSS selector
    // the table and text are limited to), `table` (the indexed element table),
    // `text`, `read` (declarative probes), `until` (text to look for). Always
    // carries the change counters and a fingerprint of what it read.
    observe: function (opts) {
      opts = opts || {};
      var tick = installCounters();
      var root = regionRoot(opts.region);
      var out = {
        ok: !!root, url: String(location.href), title: String(document.title),
        w: innerWidth, h: innerHeight,
        scroll: { y: Math.round(scrollY), height: document.documentElement.scrollHeight },
        mut: tick.m, frames: tick.f
      };
      if (!root) return out;
      var semantic = [];
      if (opts.table) {
        var rows = [], omitted = 0, found = root.querySelectorAll(TABLE_SELECTOR);
        for (var i = 0; i < found.length; i++) {
          var el = found[i], role = tableRole(el);
          if (!role || disabledEl(el) || !shown(el)) continue;
          if (role === "gridcell" && el.querySelector("button,[role~=\"button\" i]")) continue;
          if (!inViewport(plain(el).getBoundingClientRect())) continue;
          if (rows.length >= TABLE_CAP) { omitted++; continue; }
          var row = tableRow(el, role);
          rows.push(row);
          semantic.push([row.ref, row.role, row.name, row.value || "", row.checked || "", row.expanded || ""]);
        }
        out.elements = rows;
        if (omitted) out.omitted = omitted;
      }
      if (opts.text) {
        out.text = visibleText(root);
        semantic.push(out.text);
      }
      if (Array.isArray(opts.read)) {
        var read = {}, size = 0;
        for (var j = 0; j < opts.read.length && j < 16; j++) {
          var value = readProbe(opts.read[j]);
          size += JSON.stringify(value === undefined ? null : value && value.cutHead || value).length;
          if (size > READ_CAP) { read.truncated = true; break; }
          read[String(opts.read[j].name || ("r" + j))] = value;
        }
        out.read = read;
        semantic.push(read);
      }
      if (opts.until) {
        out.until = api.textPresent(String(opts.until));
      }
      out.fp = hash(JSON.stringify([out.url, out.scroll.y, semantic]));
      return out;
    },

    // The executor's guard, just before input: the observed element still is what
    // the answer was about (same guard), is enabled, visible, in the viewport and
    // not covered at its centre; a typed-into field is editable and not secret; a
    // select still offers the option. Answers its centre, `inView`, or why not.
    check: function (ref, kind, guard, optionIndex) {
      var el = lookup(ref);
      if (!el) return refuse("gone");
      var role = tableRole(el);
      if (guard && guardOf(el, role) !== guard) return refuse("stale");
      if (disabledEl(el) || !shown(el)) return refuse("disabled");
      if (kind === "type" && secretish(el)) return refuse("password_field");
      if (kind === "type" && !editable(el, role)) return refuse("readonly");
      var r = plain(el).getBoundingClientRect();
      if (!inViewport(r)) return refuse("offscreen");
      var x = r.left + r.width / 2, y = r.top + r.height / 2;
      var hit = document.elementFromPoint(x, y);
      if (!hit || !(el === hit || plain(el).contains(hit))) return refuse("covered");
      if (kind === "select") {
        var opt = el.options && el.options[optionIndex];
        if (!opt || opt.disabled) return refuse("stale");
        return { ok: true, value: opt.value };
      }
      var at = inView(x, y);
      return { ok: true, x: at[0], y: at[1] };
    },

    // Focus a field and select its whole text, so the next typed text replaces it.
    selectText: function (ref) {
      var el = lookup(ref);
      if (!el) return refuse("gone");
      if (secretish(el)) return refuse("password_field");
      try { el.focus(); } catch (e) {}
      try {
        if (typeof el.select === "function") el.select();
        else if (el.isContentEditable) {
          var range = document.createRange();
          range.selectNodeContents(el);
          var sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
        }
      } catch (e) {}
      return { ok: deepActive() === el };
    },

    // The change counters alone, for the short settle after an action.
    ticks: function () {
      var tick = installCounters();
      return { m: tick.m, f: tick.f };
    },

    // Whether a combobox's suggestions are on screen (its aria-controls/owns lists,
    // else any visible role=option): the settle after typing into one waits for this.
    optionsShown: function (ref) {
      var el = lookup(ref);
      var ids = el ? ((el.getAttribute("aria-controls") || el.getAttribute("aria-owns") || "").split(/\s+/).filter(Boolean)) : [];
      var roots = ids.length ? ids.map(function (id) { return document.getElementById(id); }).filter(Boolean) : [document];
      for (var i = 0; i < roots.length; i++) {
        var options = roots[i].querySelectorAll("[role~=\"option\" i]");
        for (var j = 0; j < options.length; j++) {
          if (shown(options[j]) && inViewport(options[j].getBoundingClientRect())) return true;
        }
      }
      return false;
    },

    // A cheap read of what an action can change, taken before and after it
    // (`browser.report_changes`): the address and title, the in-page dialogs, the alert and status
    // text, the name of each field the page marks invalid (never its message), and a `role|name`
    // key for each visible control. It mints no refs and does not enter frames or shadow roots. A
    // field is named by its label, never by its value; a secret field, and anything inside a field,
    // is left out whole, and a name built from several elements is read whole or not at all.
    // `capped` names each list that stopped before the page did, so the gateway never reads a cut
    // list as a complete one.
    glance: function () {
      var out = { url: location.href, title: document.title, controls: [], dialogs: [],
                  alerts: [], invalid: [], truncated: false,
                  capped: { dialogs: false, alerts: false, invalid: false } };
      // Elements that are not text at all.
      var NOT_TEXT = { script: 1, style: 1, template: 1, noscript: 1, datalist: 1 };
      // Roles whose element shows its value as its own text, as any token of `role`.
      var FIELD_ROLES = ["textbox", "searchbox", "combobox", "spinbutton", "slider"];
      function fieldRole(n) {
        return roleTokens(n).some(function (r) { return FIELD_ROLES.includes(r); });
      }
      // Elements looked through in shadow roots, for the whole glance: a page past
      // it has its remaining shadow hosts counted as fields. Each host is looked
      // through once.
      var shadowBudget = GLANCE_SCAN_CAP * 4, hosts = new Map();
      // One line of *value*, whole, or null when it is longer than *cap*: a cut could
      // split a credential below the length the gateway's redaction matches.
      function clip(value, cap) {
        var text = squashSpace(String(value || ""));
        return text.length <= cap ? text : null;
      }
      // The one test of "this is a field", for the controls scan and for every text
      // read below: a native field, an editable region, an element with an input
      // role, or a shadow host whose open root holds one. What a field holds is a
      // value whatever its name says, so nothing inside one is ever read.
      function fieldish(n, depth) {
        var tag = tagOf(n);
        if (tag === "input") return !["button", "submit", "reset", "image"].includes(inputType(n));
        if (tag === "textarea" || tag === "select" || n.isContentEditable) return true;
        if (fieldRole(n)) return true;
        if (!rootOf(n)) return false;
        if (hosts.has(n)) return hosts.get(n);
        var holds = depth > 3;
        var all = holds ? [] : n.shadowRoot.querySelectorAll("*");
        shadowBudget -= all.length;
        if (shadowBudget < 0) holds = true;
        for (var i = 0; !holds && i < all.length; i++) holds = fieldish(all[i], depth + 1);
        hosts.set(n, holds);
        return holds;
      }
      function skipped(n) {
        return !!NOT_TEXT[tagOf(n)] || fieldish(n, 0);
      }
      // Whether *n*, or an element it sits in, is a field or not text: its text and
      // its attributes are then part of that field's value, and no name is read
      // from it. Checked before any name is read.
      function inField(n) {
        for (var up = n; up; up = plain(up).parentElement) if (skipped(up)) return true;
        return false;
      }
      // Whether the page starts a new line at element *n*, whose computed display is
      // *display*: a line break, or a block box in normal flow. Inline boxes (and an
      // element with no computed display), and flex and grid items, which sit side
      // by side, carry on the line.
      function newLine(n, display) {
        if (tagOf(n) === "br") return true;
        if (!display || display.indexOf("inline") === 0 || display.indexOf("ruby") === 0 || display === "contents") return false;
        var around = n.parentElement ? getComputedStyle(n.parentElement).display : "";
        return around.indexOf("flex") === -1 && around.indexOf("grid") === -1;
      }
      // Whether the page draws the text of an element whose computed style is
      // *style*: `visibility` is inherited, so a `visible` child of a hidden
      // element is drawn and its hidden parent's own text is not.
      function drawn(style) {
        return style.visibility !== "hidden" && style.visibility !== "collapse";
      }
      // The text *node* shows, leaving out every field inside it, in one pass. A node inside a
      // field (an id an attribute points at, an alert in an editor) is part of that field's value
      // and reads as nothing, and text the page does not draw (`display: none`, or
      // `visibility: hidden` or `collapse`) reads as nothing and starts no new line. Text is joined as the page
      // shows it: with the white space the page holds, and a space where a new line starts, so a
      // credential split across inline elements reaches redaction whole. Text longer than *cap*
      // reads as null, as in `clip`; the raw text looked at, spaces included, is bounded at four
      // times *cap*.
      function ownText(node, cap) {
        if (inField(node)) return "";
        // `inks` holds, for each entry of `stack`, whether its parent is drawn.
        var text = "", length = 0, gap = false, LINE_END = {}, stack = [], inks = [];
        var ink = drawn(getComputedStyle(node));
        for (var c = node.lastChild; c; c = c.previousSibling) { stack.push(c); inks.push(ink); }
        while (stack.length) {
          var n = stack.pop();
          ink = inks.pop();
          if (n === LINE_END) { gap = true; continue; }
          if (n.nodeType === 3) {
            if (!ink || insideSecretEditable(n)) continue;
            length += n.nodeValue.length;
            if (length > cap * 4) return null;
            text += (gap ? " " : "") + n.nodeValue;
            gap = false;
            continue;
          }
          if (n.nodeType !== 1 || skipped(n) || n.hidden) continue;
          var style = getComputedStyle(n);
          if (style.display === "none") continue;
          ink = drawn(style);
          if (ink && newLine(n, style.display)) { gap = true; stack.push(LINE_END); inks.push(true); }
          for (c = n.lastChild; c; c = c.previousSibling) { stack.push(c); inks.push(ink); }
        }
        return clip(text, cap);
      }
      // The text of the elements *el*'s *attr* lists by id, read whole or not at all:
      // null when the list names more ids than are read, or when a listed element
      // is inside a field or reads as too long, so a name is never assembled from
      // part of its pieces. An id with no element adds nothing, as on the page.
      function idsText(el, attr) {
        var parts = [];
        var ids = spaceWords(el.getAttribute(attr) || "");
        if (ids.length > GLANCE_ID_CAP) return null;
        for (var i = 0; i < ids.length; i++) {
          var n = document.getElementById(ids[i]);
          if (!n) continue;
          var part = inField(n) ? null : ownText(n, GLANCE_TEXT_CAP);
          if (part === null) return null;
          parts.push(part);
        }
        return clip(parts.join(" "), GLANCE_TEXT_CAP);
      }
      // A control's name from its labels and attributes; a field's own text and
      // value never count, and a button's or link's own text does.
      function nameOf(el, isField) {
        var named = idsText(el, "aria-labelledby") || clip(el.getAttribute("aria-label"), GLANCE_NAME_CAP);
        if (named) return named;
        if (el.labels && el.labels.length) {
          var l = ownText(el.labels[0], GLANCE_NAME_CAP);
          if (l) return l;
        }
        if (!isField) {
          var own = ownText(el, GLANCE_NAME_CAP) || clip(el.getAttribute("alt") || valueName(el), GLANCE_NAME_CAP);
          if (own) return own;
        }
        return clip(el.getAttribute("placeholder") || el.getAttribute("title") ||
                    el.getAttribute("name"), GLANCE_NAME_CAP);
      }
      var scanned = document.querySelectorAll(
        "a[href],button,input,select,textarea,[role],[tabindex],[contenteditable]");
      for (var i = 0; i < scanned.length; i++) {
        var el = scanned[i];
        if (i >= GLANCE_SCAN_CAP) { out.truncated = true; break; }
        var role = roleFor(el);
        if (!interactive(el, role) || !visible(el)) continue;
        // An element inside a field is part of its value: nothing of it is read.
        if (inField(el.parentElement)) continue;
        // A field is named by its labels only: its own text would be its value.
        var isField = fieldish(el, 0);
        if ((isField && secretish(el) && !NO_VALUE_TYPES.includes(inputType(el))) || insideSecretEditable(el)) continue;
        out.controls.push((role || "generic") + "|" + (clip(nameOf(el, isField), GLANCE_NAME_CAP) || ""));
      }
      var found = document.querySelectorAll("dialog[open],[role~=\"dialog\" i],[role~=\"alertdialog\" i]");
      for (var d = 0; d < found.length; d++) {
        if (!shown(found[d]) || inField(found[d].parentElement) || insideSecretEditable(found[d])) continue;
        if (out.dialogs.length >= GLANCE_LIST_CAP) { out.capped.dialogs = true; break; }
        var head = found[d].querySelector("h1,h2,h3,[role~=\"heading\" i]");
        out.dialogs.push(idsText(found[d], "aria-labelledby") ||
          clip(found[d].getAttribute("aria-label"), GLANCE_NAME_CAP) ||
          (head ? ownText(head, GLANCE_NAME_CAP) : "") || "dialog");
      }
      var live = document.querySelectorAll("[role~=\"alert\" i],[role~=\"status\" i],[aria-live=\"assertive\" i]");
      for (var a = 0; a < live.length; a++) {
        if (!shown(live[a])) continue;
        var said = ownText(live[a], GLANCE_TEXT_CAP);
        // A message too long to read whole is still a message: it is said to be there.
        if (said === null) said = "a message too long to show";
        else if (!said) continue;
        if (out.alerts.length >= GLANCE_LIST_CAP) { out.capped.alerts = true; break; }
        out.alerts.push(said);
      }
      // Native fields, and any element marked invalid that the one field test names
      // a field (a custom `role="textbox"`, an editable region).
      var fields = document.querySelectorAll("input,select,textarea,[aria-invalid]");
      for (var f = 0; f < fields.length; f++) {
        if (f >= GLANCE_SCAN_CAP) { out.capped.invalid = true; break; }
        var field = fields[f];
        var flagged = isTrue(field, "aria-invalid");
        if (!flagged) {
          try { flagged = field.matches(":user-invalid"); } catch (e) { flagged = false; }
        }
        // A secret field, and a field inside another, is left out whole here too, as
        // in the controls above.
        if (!flagged || !fieldish(field, 0) || !shown(field) || secretish(field) ||
            insideSecretEditable(field) || inField(field.parentElement)) continue;
        if (out.invalid.length >= GLANCE_LIST_CAP) { out.capped.invalid = true; break; }
        // Named only: a validation message can repeat what was typed in any form,
        // so none is read. The agent takes a snapshot when it needs the message.
        out.invalid.push(clip(nameOf(field, true), GLANCE_NAME_CAP) || "field");
      }
      return out;
    },

    // The owner's media buttons on an app's page (`browser_harness/media.py`): play,
    // pause, seek or set the volume of the tab's main <video>/<audio>, and report its
    // state. Top document only. The element is the one playing, else the largest
    // shown one. Runs in the isolated world, so a page script cannot swap the
    // methods it calls. Reads no page text: only the element's own playback state
    // (the page's address is compared in the page for `mediaEnds`, never returned).
    media: function (action, value) {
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
        kind: tagOf(pick),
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
    }
  };
  Object.keys(api).forEach(function (name) {
    var run = api[name];
    api[name] = function () { pointers = new Map(); return run.apply(api, arguments); };
  });
  return api;
})()
