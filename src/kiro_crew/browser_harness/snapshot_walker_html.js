// The `read` op's html format for `snapshot_walker.js`: a scrubbed copy of one
// document's light DOM. Not a script on its own: for an html read alone, ops.py
// `_load_walker` splices it into the walker at the walker's include line (the
// whole walker rides on every call's 64 KiB IPC line, so the other calls skip
// it). It runs in the walker's closure and uses its helpers (`SECRET_NAME_RE`,
// `splitCamel`, `inputType`, `scanFrames`). Keep it to function and `var`
// declarations.
  // A query or fragment parameter that can carry a credential: a signed URL's
  // signature, a session, an OAuth code, an API key.
  function secretParam(name) {
    var n = String(name);
    if (SECRET_NAME_RE.test(n) || SECRET_NAME_RE.test(splitCamel(n))) return true;
    if (/csrf|signature|credential|auth|session|^x-amz-/i.test(n)) return true;
    var words = splitCamel(n).toLowerCase().split(/[^a-z0-9]+/);
    return words.indexOf("sig") !== -1 || words.indexOf("key") !== -1 || words.indexOf("code") !== -1;
  }

  // A value with every credential-carrying `name=value` blanked wherever the
  // name starts: a query (`?`, `&`), a fragment (`#`), a path parameter (`;`),
  // or a later URL of a list (`srcset`, a `data-` attribute holding several,
  // after a comma or a space). A credential's value runs to the next `?`, `&`,
  // `#`, `;` or space; any other value is scanned on, so a URL nested in it is
  // scrubbed too. The rest is kept, so a link still says where it goes.
  function scrubUrl(v) {
    var re = /[?&#;,\s]([^=&#;,?\s]+)=/g, out = "", from = 0, m;
    while ((m = re.exec(v))) {
      var key = m[1], decoded = key;
      try { decoded = decodeURIComponent(key.replace(/\+/g, " ")); } catch (e) {}
      if (!secretParam(decoded)) continue;
      var start = re.lastIndex, len = v.slice(start).search(/[?&#;\s]/);
      var end = len === -1 ? v.length : start + len;
      out += v.slice(from, start);
      from = re.lastIndex = end;
    }
    return out + v.slice(from);
  }

  // Any value carrying `?name=` or `#name=` parameters, relative URLs included
  // (`/file?sig=...`): `scrubUrl` blanks only credential parameters, so plain
  // text and other parameters come back as they were.
  function signedUrlish(v) {
    return /[?#][^\s]*=/.test(v);
  }

  var URL_ATTRS = { href: 1, src: 1, srcset: 1, action: 1, formaction: 1, poster: 1, data: 1 };
  var VALUE_KEPT_TYPES = { submit: 1, button: 1, reset: 1 };
  var RAW_TEXT_TAGS = {
    script: 1, style: 1, xmp: 1, iframe: 1, noembed: 1,
    noframes: 1, noscript: 1, plaintext: 1, textarea: 1
  };
  function owns(table, key) { return Object.prototype.hasOwnProperty.call(table, key); }
  // Attribute names reach the scrub lowercased, so a secret word is matched
  // anywhere in the name once separators are dropped: `data-apitoken` has no
  // boundary to split on, and `data-api-key` reads as `dataapikey`. The words
  // match `secretParam`'s, so a harmless name (`data-author`) is blanked too.
  var SECRET_ATTR_RE = /password|passwd|pwd|otp|totp|mfa|cvv|cvc|secret|token|key|csrf|credential|session|auth|signature/;
  // `meta` content is kept only for names that describe the page; any other name
  // (`apiToken`, `x-session`, a vendor key) may carry a credential, however spelt.
  var PUBLIC_META_RE = /^(description|keywords|author|viewport|robots|googlebot|theme-color|color-scheme|referrer|generator|application-name|format-detection|og:.*|twitter:.*|article:.*|content-type|content-language|default-style|x-ua-compatible)$/i;
  function publicMeta(el) {
    var keys = ["name", "property", "http-equiv", "itemprop"], named = false;
    for (var k = 0; k < keys.length; k++) {
      var v = el.getAttribute(keys[k]);
      if (v == null) continue;
      named = true;
      if (!PUBLIC_META_RE.test(v.trim())) return false;
    }
    return named;
  }

  // Scrub one copied subtree in place: what a person typed, credentials in
  // `meta`, in attributes named for a secret and in URLs, script and style
  // bodies, comments, and the same inside every `template`'s content.
  function scrubCopy(top) {
    var els = Array.prototype.slice.call(top.querySelectorAll("*"));
    if (top.nodeType === 1) els.unshift(top);
    for (var i = 0; i < els.length; i++) {
      var el = els[i], tag = (el.tagName || "").toLowerCase();
      // A page can mirror live control state into these attributes. Blank it
      // without first guessing whether the field is secret. Only an input whose
      // value is its visible button label keeps that attribute.
      if (el.hasAttribute("value") &&
          !(tag === "input" && owns(VALUE_KEPT_TYPES, inputType(el)))) {
        el.setAttribute("value", "");
      }
      if (el.hasAttribute("aria-valuenow")) el.setAttribute("aria-valuenow", "");
      if (el.hasAttribute("aria-valuetext")) el.setAttribute("aria-valuetext", "");
      // The HTML parser keeps fallback markup in raw-text bodies as one text
      // node, so a field-by-field scrub cannot reach credentials inside it.
      // `blankProtected` cannot reach `template` content, so a field there is
      // judged by its own attributes, as `secretEditable` reads them.
      if (owns(RAW_TEXT_TAGS, tag) || secretEditable(el)) {
        el.textContent = "";
      }
      // Native select state is carried by option values, option text and the
      // displayed labels of options and groups. A secret-named select loses all
      // of them, including inside template content.
      if (tag === "option" || tag === "optgroup") {
        var select = el.closest("select");
        if (select && secretish(select)) {
          if (tag === "option") el.textContent = "";
          el.removeAttribute("label");
        }
      }
      if (tag === "meta") {
        if (!publicMeta(el) && el.hasAttribute("content")) el.setAttribute("content", "");
      }
      var attrs = Array.prototype.slice.call(el.attributes || []);
      for (var a = 0; a < attrs.length; a++) {
        var name = attrs[a].name.toLowerCase();
        if (SECRET_ATTR_RE.test(name.replace(/[-_.:]/g, ""))) el.setAttribute(attrs[a].name, "");
        // A frame's own document is out of the HTML read, `srcdoc` included: the
        // markup in it is never scrubbed field by field.
        else if (name === "srcdoc") el.setAttribute(attrs[a].name, "");
        // A signed URL rides in any attribute (`data-url`, `xlink:href`, a
        // `param`'s `value`), so every value with a query or fragment goes
        // through the same scrub as `href`.
        else if (owns(URL_ATTRS, name) || signedUrlish(attrs[a].value)) {
          el.setAttribute(attrs[a].name, scrubUrl(attrs[a].value));
        }
      }
      if (tag === "template" && el.content) scrubCopy(el.content);
    }
    var doc = top.ownerDocument || top;
    var comments = [], walk = doc.createTreeWalker(top, 128);
    while (walk.nextNode()) comments.push(walk.currentNode);
    for (var c = 0; c < comments.length; c++) comments[c].parentNode.removeChild(comments[c]);
  }

  // The root serialized from a copy in a document with no window: nothing in the
  // copy loads, runs or upgrades, and the live DOM is never touched. The copy is
  // scrubbed first (`scrubCopy`). It is the light DOM of one document: shadow
  // roots and frame documents are not in it, and `skippedFrames` counts the
  // frames left out.
  // Empty every copied node the text read withholds: text inside a secret-named
  // editable field, slotted into one, or under one through an inherited
  // `contenteditable`. Decided on the live node, since the copy has no layout
  // or shadow roots; the deep copy walks in the same order as the original.
  function blankProtected(live, copy) {
    var a = document.createTreeWalker(live, 5), b = copy.ownerDocument.createTreeWalker(copy, 5);
    var hits = [];
    for (var n = a.currentNode, m = b.currentNode; n && m; n = a.nextNode(), m = b.nextNode()) {
      if (insideSecretEditable(n)) hits.push(m);
    }
    hits.forEach(function (x) { x.textContent = ""; });
  }

  function readHtml(root) {
    root = root || document.documentElement;
    var copy = document.implementation.createHTMLDocument("").importNode(root, true);
    blankProtected(root, copy);
    scrubCopy(copy);
    return { content: copy.outerHTML || "", skippedFrames: scanFrames(root).seen };
  }
