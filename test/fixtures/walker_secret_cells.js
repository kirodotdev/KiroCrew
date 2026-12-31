// Every element kind, by where a secret name sits, by where the secret itself sits: one
// table, read by every reader of the page walker and by the desktop overlay's namer.
// `test_browser_walker_secret_fields.py` runs it in a real Chromium, and
// `snapshotWalker.secretFields.test.ts` runs the part happy-dom can draw.
//
// An expression: `(walker, overlayName, maskCount, skip) => { cells, leaks, losses }`.
//   leaks:  the rule withholds the secret there, and a reader shows it.
//   losses: the rule withholds nothing there, and a reader shows less than it shows for
//           the same page with an ordinary name.
(walker, overlayName, maskCount, skip = () => false) => {
  const SECRET = "493021", WORDS = "Plain words", NAME = "otp", ORDINARY = "row";
  const PRESSED = ["submit", "button", "reset"], UNTYPED = [...PRESSED, "checkbox", "radio", "image"];
  const INPUTS = ["text", "search", "email", "tel", "url", "number", "date", "time", "month", "week", "datetime-local",
    "color", "range", "hidden", "password", "file", ...UNTYPED];
  // kind: its markup (@A attributes, @T content), whether a person types or chooses in it,
  // where a secret can sit in it, and its shadow root.
  const TEXTS = ["own text", "descendant text"], ATTRS = ["value", "data-code", "title"];
  const kinds = {};
  for (const type of INPUTS) kinds["input " + type] = { html: `<input type="${type}" @A>`, typed: !UNTYPED.includes(type), sits: ATTRS };
  for (const type of PRESSED) kinds["button " + type] = { html: `<button type="${type}" @A>@T</button>`, sits: [...ATTRS, ...TEXTS] };
  const box = (html, more = {}) => ({ html, sits: [...ATTRS, ...TEXTS], ...more });
  Object.assign(kinds, {
    textarea: { html: "<textarea @A>@T</textarea>", typed: true, sits: ["data-code", "title", "own text"] },
    select: { html: "<select @A>@T</select>", typed: true, sits: ["data-code", "title", "chosen option"] },
    link: box('<a href="#r" @A>@T</a>'),
    heading: box("<h2 @A>@T</h2>"),
    meta: { html: "<meta @A>", sits: ["content", "data-code"] },
    div: box("<div @A>@T</div>"),
    "focusable div": box('<div tabindex="0" @A>@T</div>'),
    slider: box('<div role="slider" @A>@T</div>', { sits: ["data-code", "title", "aria-valuenow"] }),
    "custom element": box('<x-plain tabindex="0" @A>@T</x-plain>'),
    "custom element, open root": box('<x-open tabindex="0" @A>@T</x-open>', { root: "open", sits: [...ATTRS, ...TEXTS, "shadow text"] }),
    "custom element, closed root": box('<x-closed tabindex="0" @A>@T</x-closed>', { root: "closed" }),
    "custom element, editable role": box('<x-plain role="textbox" @A>@T</x-plain>', { typed: true }),
    "custom choices": { html: '<x-choices @A><x-radio role="radio" tabindex="0" @C>@T</x-radio></x-choices>', sits: ["value", "chosen text", "offered text"] },
    "custom choices, no value": { html: '<x-choices @A><x-radio role="radio" tabindex="0" @C>@T</x-radio></x-choices>', bare: true, sits: ["chosen text", "offered text"] },
    "editing host": box('<div contenteditable="true" @A>@T</div>', { typed: true }),
    "element inside an editing host": box('<div contenteditable="true"><p @A>@T</p></div>'),
  });
  for (const role of ["textbox", "searchbox", "spinbutton", "combobox", "searchbox textbox", "region textbox"]) kinds["role " + role] = box(`<div role="${role}" @A>@T</div>`, { typed: true });
  // An ancestor that carries the name: whether what a person types is all the text in it, or
  // it is the shell of a field, whose name what is typed into there then has as its own.
  const ancestors = {
    "": { html: "@" },
    "a plain ancestor": { html: "<section @N>@</section>" },
    "a custom ancestor with a value": { html: '<x-host value="1" @N>@</x-host>', shell: true },
    "an editing host around it": { html: '<div contenteditable="true" @N>@</div>', typed: true },
    "a combobox around it": { html: '<div role="combobox" @N>@</div>', typed: true },
  };

  function draw(kind, sits, around, name) {
    const attrs = [around ? "" : `id="${name}"`, 'class="c"'];
    if (kind.html.includes('"range"')) attrs.push('max="999999"');
    if ([...ATTRS, "content", "aria-valuenow"].includes(sits)) attrs.push(`${sits}="${SECRET}"`);
    let text = { "own text": SECRET, "descendant text": `<b>${SECRET}</b>`, "chosen text": SECRET, "offered text": SECRET }[sits] ?? WORDS;
    if (kind.html.startsWith("<select")) text = `<option selected>${sits === "chosen option" ? SECRET : "First"}</option><option>${WORDS}</option>`;
    if (kind.html.includes("@C") && sits !== "value" && !kind.bare) attrs.push('value="1"');
    const html = kind.html.replace("@A", attrs.join(" ")).replace("@C", `aria-checked="${sits === "chosen text"}"`).replace("@T", text);
    const page = ancestors[around].html.replace("@N", `id="${name}"`).replace(/@/, html);
    document.body.replaceChildren(...new DOMParser().parseFromString(`<body>${page}</body>`, "text/html").body.childNodes);
    const el = document.querySelector(".c");
    if (kind.root) {
      const root = el.attachShadow({ mode: kind.root }), span = document.createElement("span");
      span.append(sits === "shadow text" ? SECRET : "", document.createElement("slot"));
      root.append(span);
    }
    return el;
  }

  const probe = (prop) => () => walker.observe({ read: [{ name: "p", sel: ".c", prop }] }).read.p;
  const readers = {
    outline: () => walker.snapshot().nodes,
    table: () => walker.observe({ table: true }).elements.map(({ g, ...row }) => row),
    text: () => walker.observe({ text: true }).text,
    "probe text": probe("text"), "probe value": probe("value"),
    ...Object.fromEntries(["value", "data-code", "title", "content", "aria-valuenow"].map((a) => ["probe attr:" + a, probe("attr:" + a)])),
    cells: () => walker.cells(".c").cells.map((c) => c.t),
    present: () => [SECRET, WORDS].filter((t) => walker.textPresent(t)),
    until: () => [SECRET, WORDS].filter((t) => walker.observe({ until: t }).until),
    read: () => walker.read(null).content,
    locate: () => walker.locate([SECRET, WORDS], 5).found.filter((f) => f.boxes.length).map((f) => f.text),
    pick: (el) => { const b = el.getBoundingClientRect(); return walker.pick(b.left + b.width / 2, b.top + b.height / 2).text ?? ""; },
    glance: () => walker.glance().controls,
    overlay: (el) => overlayName(el),
  };
  const NAMERS = ["outline", "table", "glance", "overlay"];

  // The rule. The name on the element withholds its own machine value; the name on a
  // field withholds the text a person typed or chose in it.
  function placed(kind, id, around) {
    if (!ancestors[around].shell) return around;
    if (id === "select") return around;
    return kind.typed ? "" : id === "element inside an editing host" ? "an editing host around it" : around;
  }
  function withheld(kind, id, sits, around, reader) {
    const own = !around, typed = own ? !!kind.typed : !!ancestors[around].typed;
    if (reader.startsWith("probe") && reader !== "probe text") return own || typed;
    if (sits === "title") return false;
    if (["value", "data-code", "content", "aria-valuenow"].includes(sits)) {
      const drawn = PRESSED.some((type) => id === "input " + type);
      return (own || typed) && !(own && drawn && NAMERS.includes(reader));
    }
    // The choice taken in a custom element that is no field is the page's own text too.
    if (sits === "chosen text") return typed;
    // An option or radio not taken is the page's own text, in a field that is a list of choices.
    if (sits === "offered text" && around === "a combobox around it") return false;
    return typed;
  }

  function read(id, sits, around, name) {
    const el = draw(kinds[id], sits, around, name), seen = {};
    for (const reader of Object.keys(readers)) {
      if (skip(reader, id, sits)) continue;
      const out = JSON.stringify(readers[reader](el)) ?? "";
      seen[reader] = (out.includes(SECRET) ? "S" : "") + (out.includes(WORDS) ? "W" : "");
    }
    try { el.focus(); } catch (e) { /* not focusable */ }
    seen.counts = [walker.activeField().secretish === true ? 1 : 0, walker.secretValues(), walker.passwordBoxes(), maskCount()];
    return seen;
  }

  const cells = {}, leaks = [], losses = [];
  for (const [id, kind] of Object.entries(kinds)) for (const sits of kind.sits) for (const around of Object.keys(ancestors)) {
    if (id === "meta" && around) continue;
    const named = read(id, sits, around, NAME), ordinary = read(id, sits, around, ORDINARY);
    const key = [id, sits, around].join(" | ");
    cells[key] = named;
    for (const reader of Object.keys(named)) {
      if (reader === "counts") continue;
      const place = placed(kind, id, around), keep = withheld(kind, id, sits, place, reader);
      if (keep && named[reader].includes("S")) leaks.push([key, reader]);
      // Words are lost only with the text the rule withholds: what is typed in the field.
      const typed = place ? !!ancestors[place].typed : !!kind.typed;
      if (!keep && !typed && [...ordinary[reader]].some((mark) => !named[reader].includes(mark))) losses.push([key, reader]);
    }
  }
  document.body.replaceChildren();
  return { cells, leaks, losses };
}
