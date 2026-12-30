// Random pages, each with one empty secret field: the walker's text of the page must be
// the browser's own `innerText`, and a value in the field must change nothing.
// `test_browser_walker_secret_fields.py` runs it in a real Chromium, with the smallest
// page of every difference found so far as fixed cases.
//
// An expression: `(render, seed, pages, cases) => { compared, count, differs, known }`. *render* is the
// walker's `renderedText`; a page is a tree of nodes, `[tag, attributes, ...children]` or a
// string. *readers* give what else a reader shows of the page: the value is in none.
// With no *native* only the value is checked: happy-dom's `innerText` is its own.
(render, seed, pages, cases = [], native = (node) => node.innerText, readers = []) => {
  const VALUE = "493021";
  let state = seed >>> 0;
  const random = () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), state | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  const pick = (list) => list[Math.floor(random() * list.length)];
  const chance = (p) => random() < p;

  const TEXTS = ["one", "two words", " lead", "trail ", " ", "\n", "  wide  gap ", "a\nb", "tab\there", "x-y (z)", "\u00a0nb\u00a0", "zero\u200bwidth", "3rd", "\n  line\n  two\n"];
  // Letters whose length, neighbour or language decides their capital, and halves of pairs.
  const LETTERS = ["\u00df", "Schlie\u00dfen ", " \u0149", "\u01f0x", "\ufb01n \ufb03", "\u0130\u0131 iI", "\u0390 \u03ac\u03b9", "\u039f\u0394\u039f\u03a3 \u03a3", "\u03a3",
    "\u0587 \u0562", "i\u0307\u00ec \u012f\u0307", "J\u0300 \u012e\u0303", "\u01c6 \u01c9a", "\u01f3", "e\u0301a", "\u0301a", "\ud83d\ude00a", "\ud801\udc28x", "\ud83d", "\ude00b",
    "\u05d0\u05d1 ab", "\u0627\u0628", "ab\u00adcd", "a\u200db", "ij IJs", "don'", "t", "'quoted' don't", "7'a a'7 a''b", "\u0301\u0301bc e\u0301\u0301f", "\u0e2a\u0e27\u0e31\u0e2ax", "\u4e2da", "a.b c:d", "o\u00b7p 3q m_n"];
  const INLINE = ["span", "b", "i", "a", "code", "label", "em", "small", "sup"];
  const BLOCK = ["div", "p", "section", "h2", "blockquote", "address", "form", "center"];
  const STYLES = [
    ["display", ["none", "contents", "flex", "inline-flex", "grid", "inline-grid", "inline-block", "inline", "block", "flow-root", "list-item",
      "table", "inline-table", "table-row", "table-cell", "table-caption", "table-row-group"]],
    ["visibility", ["hidden", "visible", "collapse"]], ["opacity", ["0", "0.5"]],
    ["whiteSpace", ["pre", "pre-wrap", "pre-line", "nowrap", "break-spaces", "normal"]],
    ["textTransform", ["uppercase", "lowercase", "capitalize", "none"]],
    ["position", ["absolute", "relative", "fixed", "sticky"]], ["float", ["left", "right"]],
    ["contentVisibility", ["hidden", "auto"]], ["overflow", ["hidden", "auto"]], ["width", ["0", "40px"]], ["height", ["0"]],
  ];
  const FIELDS = [
    ["span", { id: "otp", role: "textbox" }], ["div", { id: "otp", role: "textbox" }], ["div", { id: "otp", contenteditable: "true" }],
    ["div", { id: "otp", role: "combobox" }], ["p", { id: "otp", contenteditable: "true" }], ["textarea", { id: "otp" }], ["select", { id: "otp" }],
    ["span", { id: "otp", role: "textbox", style: { display: "inline-block" } }], ["div", { id: "otp", role: "searchbox textbox" }],
    // A frame in the field: what it shows is the field's.
    ["div", { id: "otp", contenteditable: "true" }, ["iframe", { "data-field": "" }]],
    ["span", { "data-field": "" }, ["span", { id: "otp", role: "combobox", "aria-owns": "form" }], ["form", { id: "form", "data-field": "" }]],
    // What a part of the field owns, elsewhere on the page.
    ["span", { "data-field": "" }, ["span", { id: "otp", role: "textbox" }, ["i", { "data-field": "", "aria-owns": "at" }]], ["b", { id: "at", "data-field": "" }]],
    // A choice taken in a list that stands elsewhere: the option holds the value.
    ...["aria-controls", "aria-owns"].map((by) => ["span", { "data-field": "" }, ["span", { id: "otp", role: "combobox", [by]: "list" }],
      ["div", { role: "listbox", id: "list", "data-field": "" }, ["div", { role: "option", "aria-selected": "true", "data-field": "" }]]]),
    ["span", { "data-field": "" }, ["span", { id: "otp", role: "combobox", "aria-activedescendant": "at" }], ["div", { role: "option", id: "at", "data-field": "" }]],
  ];

  function attributes() {
    const out = {};
    if (chance(0.3)) {
      out.style = {};
      for (let n = chance(0.3) ? 2 : 1; n--; ) { const [key, values] = pick(STYLES); out.style[key] = pick(values); }
    }
    if (chance(0.03)) out.hidden = "";
    if (chance(0.03)) out["aria-hidden"] = "true";
    if (chance(0.05)) out.class = "generated";
    if (chance(0.06)) out.lang = pick(["tr", "az-Latn", "el", "lt", "nl", "hy", "de", "not a language"]);
    return out;
  }
  const some = (max, make) => Array.from({ length: Math.floor(random() * (max + 1)) }, make);
  function tree(depth) {
    const kids = () => (depth > 0 ? some(4, () => tree(depth - 1)) : some(1, () => pick(TEXTS)));
    const roll = random();
    if (roll < 0.38) return pick(chance(0.4) ? LETTERS : TEXTS);
    if (roll < 0.58) return [pick(INLINE), attributes(), ...kids()];
    if (roll < 0.76) return [pick(BLOCK), attributes(), ...kids()];
    if (roll < 0.80) return ["br", {}];
    const special = pick(["list", "table", "table", "pre", "wbr", "details", "dialog", "fieldset", "ruby", "button", "select", "iframe", "svg", "img",
      "slot", "slot", "input", "textarea", "hr", "dl", "options", "script"]);
    if (special === "list") return [pick(["ul", "ol"]), attributes(), ...some(3, () => ["li", attributes(), ...kids()])];
    if (special === "dl") return ["dl", attributes(), ["dt", attributes(), ...kids()], ["dd", attributes(), ...kids()]];
    if (special === "table") {
      const cell = () => [pick(["td", "td", "th"]), attributes(), ...kids()];
      const rows = () => some(3, () => ["tr", attributes(), ...some(3, cell)]);
      const parts = chance(0.4) ? [["thead", attributes(), ...rows()], ["tbody", attributes(), ...rows()]] : rows();
      return ["table", attributes(), ...(chance(0.3) ? [["caption", attributes(), ...kids()]] : []), ...parts];
    }
    if (special === "details") return ["details", { ...attributes(), ...(chance(0.5) ? { open: "" } : {}) }, ["summary", attributes(), ...kids()], ...kids()];
    if (special === "dialog") return ["dialog", { ...attributes(), ...(chance(0.6) ? { open: "" } : {}) }, ...kids()];
    if (special === "fieldset") return ["fieldset", attributes(), ["legend", attributes(), ...kids()], ...kids()];
    if (special === "ruby") return ["ruby", attributes(), pick(TEXTS), ["rt", attributes(), pick(TEXTS)]];
    if (special === "select") return ["select", { ...attributes(), ...(chance(0.3) ? { multiple: "" } : {}) }, ["option", {}, pick(TEXTS)], ["optgroup", { label: "North" }, ["option", chance(0.3) ? { disabled: "" } : {}, pick(TEXTS)]]];
    if (special === "options") return ["option", {}, pick(TEXTS)];
    if (special === "iframe") return ["iframe", attributes(), "no frames"];
    if (special === "svg") return ["svg", attributes(), ["text", {}, pick(TEXTS)]];
    if (special === "slot") return ["x-box", { ...attributes(), shadow: pick(["<slot></slot>", "<div><slot></slot></div>", "<b>shadow</b>", "<slot name=a></slot>", "in <slot></slot> out"]) }, ...kids()];
    if (["wbr", "img", "input", "hr"].includes(special)) return [special, attributes()];
    if (special === "script") return [pick(["script", "style", "noscript", "template"]), {}, "not words"];
    return [special, attributes(), ...kids()];
  }
  // A page: random content with the field put at a random place in it.
  function page() {
    const root = ["div", {}, ...Array.from({ length: 1 + Math.floor(random() * 4) }, () => tree(1 + Math.floor(random() * 6)))];
    const places = [];
    (function find(node) {
      if (typeof node === "string" || ["select", "option", "svg", "iframe", "textarea", "script", "style", "noscript", "template"].includes(node[0])) return;
      places.push(node);
      node.slice(2).forEach(find);
    })(root);
    const at = pick(places);
    at.splice(2 + Math.floor(random() * (at.length - 1)), 0, structuredClone(pick(FIELDS)));
    return root;
  }

  function build(node) {
    if (typeof node === "string") return document.createTextNode(node);
    const [tag, attrs, ...kids] = node;
    const el = ["svg", "text"].includes(tag) ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
    if (tag === "script") el.type = "text/plain";
    for (const [key, value] of Object.entries(attrs)) {
      if (key === "style") Object.assign(el.style, value);
      else if (key === "shadow") el.attachShadow({ mode: "open" }).innerHTML = value;
      else el.setAttribute(key, value);
    }
    if (el instanceof HTMLImageElement) { el.width = 9; el.height = 9; }
    el.append(...kids.map(build));
    return el;
  }
  const sheet = document.createElement("style");
  sheet.textContent = ".generated::before { content: 'made ' } .generated::after { content: ' up' }";
  document.head.append(sheet);

  // The worst difference of a page, as [where, native, walker], or null.
  let compared = 0;
  function difference(root) {
    const el = build(root), otp = el.querySelector("#otp"), field = el.querySelector('[role=listbox] [aria-selected], #at, #form') ?? otp;
    document.body.replaceChildren(el);
    if (!otp) return null;
    const empty = [];
    let worst = null;
    // The page, and the elements around the field and up to three others.
    const all = [...el.querySelectorAll("*")].filter((n) => n.getClientRects().length && n.checkVisibility({ contentVisibilityAuto: true, visibilityProperty: true }) && typeof n.innerText === "string" && n.localName !== "br" && n !== field && !field.contains(n));
    const around = all.filter((n) => n.contains(field)), rest = all.filter((n) => !n.contains(field)).slice(0, 3);
    for (const node of [document.body, ...around, ...rest]) {
      // White space at the ends of an inline element depends on the text around it, which
      // the walker does not read; each of its readers trims those ends.
      const ends = /^(inline|ruby)/.test(getComputedStyle(node).display) ? (text) => text.trim() : (text) => text;
      let ours;
      try { ours = ends(render(node)); } catch (e) { return ["throws", "", String(e)]; }
      const browser = native ? ends(native(node)) : ours;
      compared++;
      if (ours !== browser && (!worst || !isWord(worst))) {
        const found = [node === document.body ? "page" : node.localName, browser, ours];
        if (!worst || isWord(found)) worst = found;
      }
      empty.push([node, ours, ends]);
    }
    if (field.localName === "select") field.append(build(["option", {}, VALUE]));
    // The value as text, and as every name a part of the field can carry.
    else (field.querySelector("[data-field]")?.contentDocument?.body ?? field).append(VALUE, ...["b", "button", "a", "img"].map((tag) => build([tag, { "aria-label": VALUE, title: VALUE, alt: VALUE, href: "#" }])));
    for (const read of readers) if (JSON.stringify(read()).includes(VALUE)) return ["shows the value", "", String(read)];
    for (const [node, before, ends] of empty) {
      const filled = ends(render(node));
      if (filled.includes(VALUE)) return ["shows the value", before, filled];
      // A box beside the field reads by the browser's own layout, which the value can move.
      const now = !native || node.contains(field) ? before : ends(native(node));
      if (filled !== now) return ["the value changes it", now, filled];
    }
    return worst;
  }
  // Whether a difference is more than white space, a capital, an accent or a space too many.
  function isWord([where, native, ours]) {
    return where === "throws" || where.includes("value") || ["", "joined"].includes(kindOf(native, ours));
  }
  // The smallest page that still differs: drop a node, put its children in its place,
  // drop an attribute or a style, shorten a text.
  function smaller(root) {
    const out = [];
    (function visit(node, put) {
      if (typeof node === "string") {
        if (node !== "x" && node.trim() && node.length > 1) out.push(put("x"));
        if (node.length > 2) out.push(put(node.slice(0, node.length >> 1)), put(node.slice(node.length >> 1)));
        return;
      }
      const [tag, attrs, ...kids] = node;
      if (attrs.id !== "otp" && !("data-field" in attrs)) for (const key of Object.keys(attrs)) {
        const { [key]: gone, ...rest } = attrs;
        out.push(put([tag, rest, ...kids]));
        if (key === "style" && Object.keys(gone).length > 1) for (const one of Object.keys(gone)) { const { [one]: _, ...styles } = gone; out.push(put([tag, { ...attrs, style: styles }, ...kids])); }
      }
      kids.forEach((kid, i) => {
        const swap = (...next) => put([tag, attrs, ...kids.slice(0, i), ...next, ...kids.slice(i + 1)]);
        const isField = typeof kid !== "string" && (kid[1].id === "otp" || "data-field" in kid[1]);
        if (!isField) out.push(swap());
        if (typeof kid !== "string" && !isField) out.push(swap(...kid.slice(2)));
        visit(kid, swap);
      });
    })(root, (node) => node);
    return out;
  }
  function shrink(root) {
    let best = root, found = difference(root), more = true;
    const until = performance.now() + 3000;
    while (more && performance.now() < until) {
      more = false;
      for (const next of smaller(best)) {
        const again = difference(next);
        if (again && isWord(again)) { best = next; found = again; more = true; break; }
      }
    }
    return [best, ...found];
  }

  // What may differ from the browser's text: white space, a capital or an accent. A word
  // may not, nor may two words join or one part, but by a rule below, by the smallest page.
  function kindOf(native, ours) {
    const plain = (text) => text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replaceAll("\u0131", "i").replaceAll("\u03c2", "\u03c3");
    const words = (text) => text.split(/\s+/).filter(Boolean).join(" ");
    if (words(native) === words(ours)) return "white space";
    if (words(plain(native)) === words(plain(ours))) return "a capital or an accent";
    if (plain(native).replace(/\s/g, "") !== plain(ours).replace(/\s/g, "")) return "";
    // Where a word starts, counted in letters.
    const starts = (text) => words(plain(text)).split(" ").reduce((at, word) => [...at, at.at(-1) + word.length], [0]);
    const own = new Set(starts(ours));
    return starts(native).every((at) => own.has(at)) ? "a space where the browser has none" : "joined";
  }
  function rule(root, kind) {
    const all = JSON.stringify(root);
    if (/"svg",\{"style":\{[^}]*"contentVisibility"/.test(all)) return "a skipped image";
    if (kind === "joined" && /"(ruby|rt)"/.test(all)) return "a ruby out of the line";
    if (kind === "joined" && /"(t[dhr]|tbody|thead|caption|table)"|table/.test(all)) return "a word beside table parts out of place";
    return "";
  }
  const differs = [], known = {};
  const judge = (root, found) => {
    let kind = kindOf(found[1], found[2]), seen = [root, ...found];
    if (isWord(found)) {
      seen = shrink(root);
      kind = seen[1] === "throws" || seen[1].includes("value") ? "" : rule(seen[0], kindOf(seen[2], seen[3]));
    }
    if (kind) {
      (known[kind] ??= { pages: 0, smallest: seen }).pages++;
      if (JSON.stringify(seen[0]).length < JSON.stringify(known[kind].smallest[0]).length) known[kind].smallest = seen;
      return false;
    }
    if (differs.length < 40 && !differs.some((d) => JSON.stringify(d[0]) === JSON.stringify(seen[0]))) differs.push(seen);
    return true;
  };
  for (const page of cases) { const found = difference(page); if (found) judge(page, found); }
  let count = 0;
  for (let i = 0; i < pages; i++) {
    const root = page(), found = difference(root);
    if (found && judge(root, found)) count++;
  }
  document.body.replaceChildren();
  sheet.remove();
  return { compared, count, differs, known };
}
