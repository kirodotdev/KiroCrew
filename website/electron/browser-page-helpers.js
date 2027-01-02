"use strict";

// Page-realm helpers the element-annotation overlay (browser-annotate.js)
// splices into the page: the ref map (`window.__kcRefs`, reset on a real
// navigation), `assignRef`, the accessible-name and role heuristics, and
// visibility. The `eN` an annotation writes into the chat draft is minted here.
//
// A FUNCTION BODY fragment: splice it into an IIFE, never evaluate it alone.
// No Electron import, no DOM access of its own; the module holds source text.

/** Accessible-name cap, in characters, before an ellipsis. */
const NAME_CAP = 120;

/** id of the element-annotation overlay's host node. A fixed identifier-shaped
 *  constant, so it is spliced into page-realm source as a plain quoted literal
 *  (no runtime serialisation of anything variable). */
const ANNOTATE_HOST_ID = "__kcAnnotateHost";

const PAGE_HELPERS_SOURCE = `
  var CAP = ${NAME_CAP};
  var INTERACTIVE_TAGS = { a: true, button: true, input: true, select: true, textarea: true };
  var INTERACTIVE_ROLES = { button:1, link:1, checkbox:1, radio:1, tab:1, menuitem:1, option:1, "switch":1, combobox:1, textbox:1 };

  // The ref map lives as long as the DOCUMENT object: a real navigation swaps
  // the document (and, normally, this whole JS realm), while an SPA route
  // change only rewrites the URL -- its elements, and any ref already handed
  // out for them (an annotation, an agent's last snapshot), stay valid.
  if (window.__kcRefDocObj !== document || !(window.__kcRefs instanceof Map)) {
    window.__kcRefs = new Map();
    window.__kcRefSeq = 0;
    window.__kcRefDocObj = document;
  }
  var refs = window.__kcRefs;
  // Refs are strong references. An SPA that re-renders subtrees across many
  // route changes would otherwise pin every element ever walked for the
  // document's lifetime; every consumer already rejects a disconnected ref
  // (resolveRef -> ref_stale, the overlay -> detached), so dropping those
  // entries here changes no answer and bounds the map to the live DOM.
  refs.forEach(function (el, r) { if (!el || !el.isConnected) refs.delete(r); });

  function visible(el) {
    var style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === "none" || style.visibility === "hidden") return false;
    var rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) return false;
    if (el.offsetParent === null && style.position !== "fixed") return false;
    return true;
  }

  // A control of a form can hide the form's own member of the same name, so what decides
  // about a secret is read from the element's own class.
  function own(el, key) { return Reflect.get(Element.prototype, key, el); }
  function attr(el, name) { return Element.prototype.getAttribute.call(el, name); }

  var FIELD_ROLES = ["textbox", "searchbox", "spinbutton", "combobox", "listbox"];
  function roleTokens(el) { return String(attr(el, "role") || "").toLowerCase().split(/\\s+/).filter(Boolean); }
  // The role in use: \`role\` can list several, and the first one known counts. The walker
  // knows the same ones, by a test.
  function explicitRole(el) {
    var roles = roleTokens(el);
    return roles.filter(function (r) { return r === "heading" || INTERACTIVE_ROLES[r] || FIELD_ROLES.indexOf(r) !== -1 || ["menuitemradio", "gridcell", "slider"].indexOf(r) !== -1; })[0] || roles[0] || "";
  }

  // What a secret field holds is no name. The rule is the page walker's
  // (snapshot_walker.js), and the word list is kept equal by a test: read as written,
  // and with camelCase split into words. Of its \`autocomplete\` tokens only cc-csc has no
  // word of the list in it.
  var SECRET_NAME_RE = /(^|[^a-z])(pass[-_ ]?(word|wd|code|phrase)|pwd|otp|totp|mfa|cvv|cvc|secret|token|api[-_ ]?key|one[-_ ]?time[-_ ]?code)([^a-z]|$)/i;
  function tagOf(el) { return String(own(el, "tagName")).toLowerCase(); }
  function inputType(el) { return tagOf(el) === "input" ? String(attr(el, "type") || "text").toLowerCase() : ""; }
  function secretish(el) { return secretNamed(el) || inShell(el); }
  function secretNamed(el) {
    if (inputType(el) === "password" || attr(el, "data-kc-asked") !== null) return true;
    if (String(attr(el, "autocomplete") || "").toLowerCase().split(/\\s+/).indexOf("cc-csc") !== -1) return true;
    var named = ["name", "id", "autocomplete"].map(function (a) { return attr(el, a) || ""; }).join("|");
    return SECRET_NAME_RE.test(named) ||
      SECRET_NAME_RE.test(named.replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2").replace(/([a-z0-9])([A-Z])/g, "$1 $2"));
  }
  function editingHost(el) {
    return ["", "true", "plaintext-only"].indexOf(String(attr(el, "contenteditable")).toLowerCase()) !== -1 || (tagOf(el) === "html" && el.ownerDocument.designMode === "on");
  }
  // A secret name on what a person types or chooses in: a value field, the host of an
  // editable region or an editable role.
  function secretField(el) { return secretish(el) && (attr(el, "data-kc-asked") !== null || typedInto(el)); }
  function typedInto(el) {
    var tag = tagOf(el);
    if (tag === "input") return ["checkbox", "radio", "submit", "button", "reset", "image"].indexOf(inputType(el)) === -1;
    return tag === "textarea" || tag === "select" || editingHost(el) ||
      roleTokens(el).some(function (r) { return FIELD_ROLES.indexOf(r) !== -1; });
  }
  // The node *n* is drawn in. It ends at the document: a form there can be named \`host\`.
  function up(n) {
    var type = own(n, "nodeType");
    return type === 9 ? null : type === 11 ? n.host : (type === 1 ? own(n, "assignedSlot") : n.assignedSlot) || own(n, "parentNode");
  }
  // These two as in the walker: whether *el* has a name of its own, and whether the custom
  // element around it gives it its secret name.
  var EMPTY_NAMES = ["", "value", "input", "field"];
  function ownName(el) {
    var empty = ["input", "textarea"].indexOf(tagOf(el)) !== -1 ? EMPTY_NAMES : [""];
    return ["name", "id", "autocomplete"].some(function (key) {
      return (key === "autocomplete" ? ["", "on", "off"] : empty).indexOf(String(attr(el, key) || "").trim().toLowerCase()) === -1;
    });
  }
  function inShell(el) {
    if (!typedInto(el) || tagOf(el) === "select" || explicitRole(el) === "listbox" || (el.maxLength !== 1 && ownName(el))) return false;
    for (var n = up(el); n; n = up(n)) if (own(n, "nodeType") === 1 && tagOf(n).indexOf("-") !== -1 && secretNamed(n)) return true;
    return false;
  }
  // Or a button that a role makes one: it has no value of its own, but holds a choice.
  function secretOwner(el) {
    return secretField(el) || (secretish(el) && roleTokens(el).some(function (r) { return FIELD_ROLES.indexOf(r) !== -1; }));
  }
  // Whether the browser takes an ARIA value as true: any but these, in any case.
  function isTrue(el, name) { return ["", "false", "undefined"].indexOf(String(attr(el, name) || "").toLowerCase()) === -1; }
  function chosen(el) { return isTrue(el, "aria-selected") || isTrue(el, "aria-checked") || (tagOf(el) === "option" && el.selected); }
  // Whether a field lists choices that are not its value, and is not typed into.
  function offers(field) {
    return ["combobox", "listbox"].indexOf(explicitRole(field)) !== -1 && !field.isContentEditable;
  }
  // What the walk up from *el* has met, from *how* before it, as in the walker: 0 no
  // choice, 1 one that is only offered, 2 one that is taken.
  function choice(el, how) { return chosen(el) ? 2 : how || (explicitRole(el) === "option" ? 1 : 0); }
  // What names an element, by id or as an element a script gave, as the walker reads it: for
  // its root and the open roots in it. Kept until this turn of the page's script ends.
  var pointers = null;
  function readPointers(root) {
    if (pointers.has(root)) return;
    pointers.set(root, []);
    root.querySelectorAll("[aria-activedescendant],[aria-owns],[aria-controls]").forEach(function (from) {
      [["aria-activedescendant", "ariaActiveDescendantElement"], ["aria-owns", "ariaOwnsElements"], ["aria-controls", "ariaControlsElements"]].forEach(function (name, kind) {
        var ids = String(attr(from, name[0]) || "").split(/\\s+/).map(function (id) { return id && root.getElementById ? root.getElementById(id) : null; });
        ids.concat(from[name[1]] || []).forEach(function (to) {
          if (to) pointers.set(to, (pointers.get(to) || []).concat({ from: from, kind: kind }));
        });
      });
    });
    root.querySelectorAll("*").forEach(function (el) { if (el.shadowRoot && el.shadowRoot.nodeType === 11) readPointers(el.shadowRoot); });
  }
  // The secret field that something pointing at *el* is, or sits in, as the walker reads it:
  // what is owned is as a child is, the active choice is taken, and what is only controlled
  // counts where a choice is taken.
  function pointingField(el, how, seen, taken) {
    if (!pointers) {
      pointers = new Map();
      Promise.resolve().then(function () { pointers = null; });
    }
    readPointers(Node.prototype.getRootNode.call(el));
    return (pointers.get(el) || []).reduce(function (found, link) {
      if (found || (link.kind === 2 && !taken && how !== 2)) return found;
      return secretAround(link.from, link.kind === 1 ? how : link.kind ? 0 : 2, seen);
    }, null);
  }
  // The outermost secret field that holds *node*, through slots and shadow roots, or by an
  // id that points at it. A choice that a combobox only offers is the page's own, as in the
  // walker. *how*: the choice that led here. *seen*: what already led here by id, by *how*.
  function secretAround(node, how, seen) {
    how = how || 0;
    var found = null, met = (seen = seen || [[], [], []])[how];
    if (met.indexOf(node) !== -1) return null;
    met.push(node);
    for (var n = node; n; ) {
      var type = own(n, "nodeType");
      if (type === 1) {
        // What a native select has selected is a choice for what controls it, no further.
        var taken = how === 2;
        how = choice(n, taken && tagOf(n) === "select" ? 0 : how);
        if (secretOwner(n) && !(how === 1 && offers(n))) found = n;
        found = pointingField(n, how, seen, taken) || found;
      }
      n = up(n);
    }
    return found;
  }
  // *el*'s text on one line, as far as a name takes it, without what a secret field in or
  // around it holds.
  function openText(el) {
    if (secretAround(el)) return "";
    var texts = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), out = "";
    while (out.length < CAP + 2 && texts.nextNode()) {
      if (!secretAround(texts.currentNode)) out = (out + texts.currentNode.nodeValue).replace(/\\s+/g, " ");
    }
    return out.trim();
  }

  function roleFor(el) {
    var role = explicitRole(el);
    if (role) return role;
    var tag = el.tagName.toLowerCase();
    if (tag === "a") return el.hasAttribute("href") ? "link" : "";
    if (tag === "button") return "button";
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "input") {
      var t = (el.getAttribute("type") || "text").toLowerCase();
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
    var tag = el.tagName.toLowerCase();
    if (tag === "a") return el.hasAttribute("href");
    if (INTERACTIVE_TAGS[tag]) {
      if (tag === "input" && (el.getAttribute("type") || "").toLowerCase() === "hidden") return false;
      return true;
    }
    if (el.isContentEditable) return true;
    var ti = el.getAttribute && el.getAttribute("tabindex");
    if (ti !== null && ti !== undefined && ti !== "-1" && ti !== "") return true;
    if (role && INTERACTIVE_ROLES[role]) return true;
    return false;
  }

  function labelText(el) {
    var around = secretAround(el);
    // A part of a secret field is part of its value, whatever its own attributes say.
    if (around && around !== el) return "";
    var root = Node.prototype.getRootNode.call(el);
    if (!root.getElementById) root = document;
    var lb = attr(el, "aria-labelledby");
    if (lb) {
      var parts = lb.split(/\\s+/).map(function (id) {
        var n = root.getElementById(id);
        return n ? openText(n) : "";
      }).filter(Boolean);
      if (parts.length) return parts.join(" ");
    }
    var al = attr(el, "aria-label");
    if (al && al.trim()) return al.trim();
    var id = attr(el, "id");
    var lab = id && root.querySelector("label[for=\\"" + (window.CSS && CSS.escape ? CSS.escape(id) : id) + "\\"]");
    if (lab && openText(lab)) return openText(lab);
    var wrap = Element.prototype.closest.call(el, "label");
    if (wrap && openText(wrap)) return openText(wrap);
    var attrs = ["alt", "title", "placeholder"];
    // A secret's \`value\` is no name, whatever element carries it. A pressed input draws
    // its value as its label, so that one stays.
    if (!secretish(el) || ["submit", "button", "reset"].indexOf(inputType(el)) !== -1) attrs.push("value");
    for (var i = 0; i < attrs.length; i++) {
      var v = attr(el, attrs[i]);
      if (v && v.trim()) return v.trim();
    }
    return openText(el);
  }

  function accName(el) {
    var n = labelText(el);
    if (n.length > CAP) n = n.slice(0, CAP) + "\\u2026";
    return n;
  }

  function stateOf(el, role) {
    var st = {};
    if (el.disabled === true || isTrue(el, "aria-disabled")) st.disabled = true;
    var ac = String(attr(el, "aria-checked") || "").toLowerCase();
    if (ac === "true") st.checked = true;
    else if ((role === "checkbox" || role === "radio") && el.checked === true) st.checked = true;
    var ae = String(attr(el, "aria-expanded") || "").toLowerCase();
    if (ae === "true") st.expanded = true;
    else if (ae === "false") st.expanded = false;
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


`;

module.exports = { ANNOTATE_HOST_ID, NAME_CAP, PAGE_HELPERS_SOURCE };
