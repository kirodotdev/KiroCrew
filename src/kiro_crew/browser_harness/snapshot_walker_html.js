// The `read` op's html format for `snapshot_walker.js`: a scrubbed copy of one
// document's light DOM. Not a script on its own: for an html read alone, ops.py
// `_load_walker` splices it into the walker at the walker's include line (the
// whole walker rides on every call's 64 KiB IPC line, so the other calls skip
// it). It runs in the walker's closure and uses its helpers (`inputType`,
// `scanFrames`, `secretish`, `secretEditable`, `insideSecretEditable`). Keep it
// to function and `var` declarations.
  // A value with every tab, LF and CR removed, as the URL parser removes them
  // anywhere in a URL (`u:p&#10;w@host` is `u:pw@host` to a browser).
  function stripUrlTabs(v) { return v.replace(/[\t\n\r]/g, ""); }

  // A parsed path with the value of each `;name=value` path parameter
  // (`;jsessionid=`) blanked up to the next `/` or `;`, and everything after a
  // percent-encoded `?` or `#` (any depth: `%3F`, `%253F`) dropped, since the
  // parser leaves an encoded query inside the path, `&` and `=` encoded too.
  function scrubPath(p) {
    var m = /%(25)*(3f|23)/i.exec(p);
    if (m) p = p.slice(0, m.index + m[0].length);
    return p.replace(/;([^=\/;]*)=[^\/;]*/g, ";$1=");
  }

  // The names of a query or fragment, each with an empty value, joined by `&`.
  // Only a component holding `=` keeps its name: a bare component
  // (`?BARETOKEN`, `#section`) may be the value itself.
  function paramNames(s) {
    return s.split("&").filter(function (c) {
      return c.indexOf("=") > 0;
    }).map(function (c) {
      var n = "";
      new URLSearchParams(c).forEach(function (_v, k) { n = k; });
      return encodeURIComponent(n) + "=";
    }).join("&");
  }

  // A URL as the browser's own parser reads it against `base`, the base URL
  // of the read root's own document, so every spelling it accepts (`\` for
  // `/`, tabs, leading controls, `@` inside a password) is read the same way
  // here. An `http:` or
  // `https:` URL comes back absolute with its host, its path (`scrubPath`) and
  // its query and fragment parameter names (`paramNames`); every value and the
  // userinfo are dropped. Any other scheme (`data:`, `javascript:`, `blob:`,
  // `mailto:`) keeps only the scheme and its colon, since the rest is the
  // payload. A value the parser refuses is blanked whole.
  function scrubUrl(v, base) {
    var u;
    try { u = new URL(v, base); } catch (e) { return ""; }
    if (u.protocol !== "http:" && u.protocol !== "https:") return u.protocol;
    var out = u.protocol + "//" + u.host + scrubPath(u.pathname);
    if (u.search !== "") out += "?" + paramNames(u.search.slice(1));
    if (u.hash !== "") out += "#" + paramNames(u.hash.slice(1));
    return out;
  }

  // A candidate list (`srcset`, `imagesrcset`, a lazy-load `data-srcset`) read
  // one entry at a time as the HTML srcset grammar reads it: a URL runs to the
  // first whitespace (trailing commas end it), its descriptor to the next
  // comma. Each URL goes through `scrubUrl`; a descriptor is kept only when it
  // is a width or density (`100w`, `1.5x`).
  function scrubSrcset(v, base) {
    var out = [], i = 0, n = v.length;
    while (i < n) {
      while (i < n && /[\s,]/.test(v.charAt(i))) i++;
      if (i >= n) break;
      var j = i;
      while (j < n && !/\s/.test(v.charAt(j))) j++;
      var url = v.slice(i, j), desc = "";
      if (/,$/.test(url)) url = url.replace(/,+$/, "");
      else {
        var k = v.indexOf(",", j);
        if (k === -1) k = n;
        desc = v.slice(j, k);
        j = k;
      }
      i = j;
      out.push(scrubUrl(url, base) + (/^\s*\d+(\.\d+)?[wx]\s*$/.test(desc) ? " " + desc.trim() : ""));
    }
    return out.join(", ");
  }

  // Whether a value in an attribute that is not a URL attribute is a URL to
  // scrub, decided by the browser's own parse against `base`, never by a
  // pattern: it parses and has userinfo, a query, a `name=` fragment, a
  // `;name=` path parameter, a percent-encoded `?` or `#` in its path (a
  // wholly encoded URL parses as a relative path), or a payload scheme. A
  // value the parser refuses, and plain words, which parse as a bare relative
  // path, are not.
  function urlToScrub(v, base) {
    var u;
    try { u = new URL(stripUrlTabs(v), base); } catch (e) { return false; }
    return u.username !== "" || u.password !== "" || u.search !== "" ||
      u.hash.indexOf("=") > 0 || /;[^\/;]*=|%(25)*(3f|23)/i.test(u.pathname) ||
      /^(data|javascript|vbscript|blob|file):$/.test(u.protocol);
  }

  // Whether a value holds a URL whose scheme carries its payload in the path
  // (`data:`, `javascript:`, `vbscript:`, `blob:`, `file:`), at its start or
  // after a list separator (`data-srcset`), read after leading spaces and
  // controls and every tab and newline are dropped, as the URL parser drops
  // them. Any other `word:` (`color:red`, `note: plain`) is not a URL here.
  function payloadSchemeUrl(v) {
    return /(^|[\s,])(data|javascript|vbscript|blob|file):/i
      .test(stripUrlTabs(v).replace(/^[\x00-\x20]+/, ""));
  }

  // Attributes whose value is a URL, matched on the local name (the part after
  // the last `:`), so `xlink:href` is read as `href`.
  var URL_ATTRS = {
    href: 1, src: 1, srcset: 1, imagesrcset: 1, action: 1, formaction: 1, poster: 1, data: 1
  };
  var VALUE_KEPT_TYPES = { submit: 1, button: 1, reset: 1 };
  var RAW_TEXT_TAGS = {
    script: 1, style: 1, xmp: 1, iframe: 1, noembed: 1,
    noframes: 1, noscript: 1, plaintext: 1, textarea: 1
  };
  function owns(table, key) { return Object.prototype.hasOwnProperty.call(table, key); }
  // Attribute names reach the scrub lowercased, so a secret word is matched
  // anywhere in the name once separators are dropped: `data-apitoken` has no
  // boundary to split on, and `data-api-key` reads as `dataapikey`. Matching
  // inside a name also blanks a harmless one (`data-author`).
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
  function scrubCopy(top, base) {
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
      // Write through the Attr node, never `setAttribute(name)`: the HTML parser
      // accepts names such as `@keydown` that an engine checking the XML Name
      // rule refuses in `setAttribute`, which would fail the whole read.
      var attrs = Array.prototype.slice.call(el.attributes || []);
      for (var a = 0; a < attrs.length; a++) {
        var name = attrs[a].name.toLowerCase();
        if (SECRET_ATTR_RE.test(name.replace(/[-_.:]/g, ""))) attrs[a].value = "";
        // A frame's own document is out of the HTML read, `srcdoc` included: the
        // markup in it is never scrubbed field by field.
        else if (name === "srcdoc") attrs[a].value = "";
        // A URL rides in any attribute (`data-url`, a `param`'s `value`): a URL
        // attribute by local name, and any value the parser reads as a URL to
        // scrub (`urlToScrub`), is scrubbed as one URL; a candidate list
        // (`srcset`), and a payload scheme later in any other value
        // (`data-srcset`), entry by entry.
        else {
          var local = name.slice(name.lastIndexOf(":") + 1), v = attrs[a].value;
          if (local === "srcset" || local === "imagesrcset") attrs[a].value = scrubSrcset(v, base);
          else if (owns(URL_ATTRS, local) || urlToScrub(v, base)) attrs[a].value = scrubUrl(v, base);
          else if (payloadSchemeUrl(v)) attrs[a].value = scrubSrcset(v, base);
        }
      }
      if (tag === "template" && el.content) scrubCopy(el.content, base);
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
    var a = (live.ownerDocument || document).createTreeWalker(live, 5), b = copy.ownerDocument.createTreeWalker(copy, 5);
    var hits = [];
    for (var n = a.currentNode, m = b.currentNode; n && m; n = a.nextNode(), m = b.nextNode()) {
      if (insideSecretEditable(n)) hits.push(m);
    }
    hits.forEach(function (x) { x.textContent = ""; });
  }

  // Every URL resolves against the root's own document, so a ref inside a
  // same-origin frame reads that frame's links against the frame's base URL.
  function readHtml(root) {
    root = root || document.documentElement;
    var copy = document.implementation.createHTMLDocument("").importNode(root, true);
    blankProtected(root, copy);
    scrubCopy(copy, (root.ownerDocument || document).baseURI);
    return { content: copy.outerHTML || "", skippedFrames: scanFrames(root).seen };
  }
  // This half is spliced in only for an html read, so on this walker `read`
  // serializes instead of reading text.
  readText = readHtml;
