// One secret field beside ordinary content: what the page reads as must be what it reads
// as when the field has an ordinary name and is empty. `test_browser_walker_secret_fields.py`
// runs every pair in a real Chromium; `snapshotWalker.secretFields.test.ts` runs them on
// every CI host, for the readers happy-dom can answer.
//
// An expression: `(walker, skip, only) => { pages, native, leaks, changed, differs }`.
//   native:  pages on which `read` gives the browser's own `innerText` of the twin page.
//   leaks:   a reader shows what the field holds.
//   changed: a reader gives another text than on the twin page.
//   differs: `read` gives another text than that `innerText`.
(walker, skip = () => false, only = () => true) => {
  const SECRET = "493021";
  // Ordinary content; @S marks where a secret field can sit inside it.
  const ordinary = {
    paragraphs: "<p>First  words</p>@S<p>Next words</p>",
    heading: "<h2>Plain title</h2>",
    select: "<select><option>Canada</option><option>France</option></select>",
    "select, groups and a disabled option": '<select><optgroup label="North"><option>Canada</option></optgroup><option disabled>France</option></select>',
    "select, several": '<select multiple size="3"><option selected>Canada</option><option>France</option></select>',
    textarea: "<textarea>Plain notes</textarea>",
    input: '<input value="Plain input">',
    button: "<button>Send it</button>",
    link: 'Read <a href="#r">the rules</a>, then go on',
    table: "<table><caption>Prices</caption><tr><th>Item</th><th>Cost</th></tr><tr><td>Tea</td><td>@S3 coins</td></tr></table>",
    list: "<ul><li>One</li><li>Two @S</li></ul><ol><li>Three</li></ol>",
    "definition list": "<dl><dt>Term</dt><dd>Meaning @S</dd></dl>",
    "line breaks": "One line<br>two lines<br><br>@Sfour lines",
    preformatted: "<pre>  let  x = 1;\n    y@S\n</pre>",
    "preformatted, a space of its own": "<pre>let<b> </b>x @S</pre>",
    "pre-wrap": '<div style="white-space:pre-wrap">two  spaces\n  next@S</div>',
    "white space around inline elements": "<div> a <b> bold </b> word@S <i>and</i>\n more </div>",
    "a word split over elements": "<div>cre<b>dit</b><i>ing</i> now@S</div>",
    hidden: '<div hidden>Not drawn</div><p style="display:none">Nor this</p><p style="visibility:hidden">Nor that <b style="visibility:visible">but this</b></p>',
    "closed details": "<details><summary>More</summary><p>Folded away @S</p></details>",
    "open details": "<details open><summary>More</summary><p>Unfolded @S</p></details>",
    uppercase: '<p style="text-transform:uppercase">next step @S</p>',
    lowercase: '<p style="text-transform:lowercase">Next STEP @S</p>',
    capitalize: '<p style="text-transform:capitalize">next<b>step</b> two-fold <i>and</i> more @S</p>',
    "flex row": '<div style="display:flex"><span>Left</span><span>Right</span>@S</div>',
    "inline blocks": '<div><span style="display:inline-block">Left</span> <span style="display:inline-block">Right</span>@S</div>',
    "no box of its own": '<div style="display:contents">Loose <p>words @S</p></div>',
    "an image in a line": '<div>Look <img alt="a cat" width="9" height="9"> here @S</div>',
    "a control in a line": '<div>Give <input value="Plain input"> or <button>Send it</button> now @S</div>',
    script: "<script type=\"text/plain\">not a word</script><style>.none { color: red }</style><p>Seen</p>",
  };
  // A field: its markup with its name and what it holds, or an ordinary name and nothing.
  const field = (html) => (secret) => html.replace("@N", secret ? 'id="otp"' : 'id="row"').replace("@V", secret ? SECRET : "");
  const secrets = {
    input: field('<input @N value="@V">'),
    "password input": (secret) => (secret ? `<input type="password" value="${SECRET}">` : "<input>"),
    textarea: field("<textarea @N>@V</textarea>"),
    select: (secret) => (secret ? `<select id="otp"><option>${SECRET}</option></select>` : '<select id="row"></select>'),
    "editing host": field('<div contenteditable="true" @N>@V</div>'),
    "inline text box": field('<span role="textbox" @N>@V</span>'),
    "nested text box": field('<section><div><div role="textbox" @N>@V</div></div></section>'),
    "chosen option": field('<div role="combobox" @N><div role="option" aria-selected="true">@V</div></div>'),
    "slotted text": (secret) => `<x-field>${secret ? SECRET : ""}</x-field>`,
  };
  const places = {
    before: (o, s) => s + o,
    after: (o, s) => o + s,
    between: (o, s) => o + s + "<p>Last words</p>",
    "nested apart": (o, s) => `<main><div>${o}</div><aside><div>${s}</div></aside></main>`,
    "ordinary in a label": (o, s) => `<label>Choose ${o}</label>${s}`,
    "ordinary in a slot": (o, s) => `<x-card>${o}</x-card>${s}`,
    inside: null,
  };

  function draw(page, secret) {
    document.body.replaceChildren(...new DOMParser().parseFromString(`<body>${page}</body>`, "text/html").body.childNodes);
    const root = (host, html) => {
      const shadow = host.attachShadow({ mode: "open" });
      shadow.replaceChildren(...new DOMParser().parseFromString(html, "text/html").body.childNodes);
      // happy-dom does not tell a text node its slot.
      for (const node of host.childNodes) if (!node.assignedSlot && node.nodeType === 3) Object.defineProperty(node, "assignedSlot", { get: () => shadow.querySelector("slot") });
    };
    for (const host of document.querySelectorAll("x-card")) root(host, "<div><slot></slot></div>");
    for (const host of document.querySelectorAll("x-field")) root(host, `<span role="textbox" id="${secret ? "otp" : "row"}"><slot></slot></span>`);
  }

  const words = ["First words", "Next words", "Canada", "France", "Send it", "the rules", "Tea", "3 coins", "Two", "two lines", "crediting",
    "but this", "Not drawn", "Folded away", "Unfolded", "NEXT STEP", "next step", "Left", "Right", "Loose", "not a word", "Seen", "Last words"];
  const said = (nodes, own) => nodes.filter((n) => !own(n)).map((n) => [n.role, n.name, n.value ?? "", (n.options ?? []).map((o) => o.label)]);
  const isField = (n) => ["combobox", "textbox", "generic", "option"].includes(n.role) && ["", n.role].includes(n.name) && !(n.options ?? []).length;
  const readers = {
    read: () => walker.read(null).content,
    present: () => words.filter((w) => walker.textPresent(w)),
    until: () => words.filter((w) => walker.observe({ until: w }).until),
    "probe text": () => walker.observe({ read: [{ name: "p", sel: "body", prop: "text" }] }).read.p,
    text: () => walker.observe({ text: true }).text,
    cells: () => walker.cells("body > *").cells.map((c) => c.t).filter(Boolean),
    outline: () => said(walker.snapshot().nodes, isField),
    table: () => said(walker.observe({ table: true }).elements, isField),
  };
  // Not compared: white space at the end of a line, beside hidden text or on both sides of
  // an image or a control, and the capitals `capitalize` draws.
  const single = (text) => text.replace(/ +/g, " ");
  const loose = { hidden: (text) => text.replace(/\s/g, ""), "an image in a line": single, "a control in a line": single, capitalize: (text) => text.toLowerCase() };
  const tidy = (text, kind) => (loose[kind]?.(text) ?? text).replace(/ +(?=\n|$)/g, "");
  const all = (page, kind) => {
    const out = {};
    for (const reader of Object.keys(readers)) if (!skip(reader, kind) && !(kind === "capitalize" && ["present", "until"].includes(reader))) {
      const value = readers[reader]();
      out[reader] = JSON.stringify(typeof value === "string" ? tidy(value, kind) : value);
    }
    return out;
  };

  let pages = 0, native = 0;
  const leaks = [], changed = [], differs = [];
  for (const [kind, html] of Object.entries(ordinary)) for (const [name, make] of Object.entries(secrets)) for (const [place, join] of Object.entries(places)) {
    if ((!join && !html.includes("@S")) || !only(kind, name, place)) continue;
    const page = (secret) => (join ? join(html.replace("@S", ""), make(secret)) : html.replace("@S", make(secret)));
    const key = [kind, name, place].join(" | ");
    draw(page(false), false);
    const inner = tidy(document.body.innerText, kind), twin = all(page, kind);
    draw(page(true), true);
    const seen = all(page, kind);
    pages++;
    for (const reader of Object.keys(seen)) {
      if (seen[reader].includes(SECRET)) leaks.push([key, reader]);
      if (seen[reader] !== twin[reader]) changed.push([key, reader, twin[reader], seen[reader]]);
    }
    if (seen.read === JSON.stringify(inner)) native++;
    else if (seen.read !== undefined) differs.push([key, inner, seen.read]);
  }
  document.body.replaceChildren();
  return { pages, native, leaks, changed, differs };
}
