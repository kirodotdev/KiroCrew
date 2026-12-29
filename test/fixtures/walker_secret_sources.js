// Every place a text can come from, on every kind of element, by how a secret field holds
// that element, read by every reader of the page walker and by the desktop overlay's namer.
// `test_browser_walker_secret_fields.py` runs it in a real Chromium, and
// `snapshotWalker.secretFields.test.ts` in happy-dom.
// The two hold one rule: the overlay is one reader more, for what it shows and what it loses.
//
// An expression: `(walker, overlayName, skip, only) => { cells, shown, leaks, losses }`.
//   leaks:  the field holds the element, and a reader shows the text.
//   losses: the field only offers the element, and a reader shows less than it shows for
//           the same page with an ordinary name.
//   shown:  how many cells show the text on the page with an ordinary name.
(walker, overlayName, skip = () => false, only = () => true) => {
  const SECRET = "493021";
  // @A: the source's attributes, @T: its text or children.
  const kinds = {
    button: "<button @A>@T</button>", link: '<a href="#r" @A>@T</a>', div: "<div @A>@T</div>", "focusable div": '<div tabindex="0" @A>@T</div>',
    span: "<span @A>@T</span>", li: "<li @A>@T</li>", heading: "<h3 @A>@T</h3>", summary: "<details open><summary @A>@T</summary></details>",
    label: "<label @A>@T</label>", dialog: '<div role="dialog" tabindex="0" @A>@T</div>', form: '<form tabindex="0" @A>@T<input name="contains"></form>', "custom element": '<x-chip tabindex="0" @A>@T</x-chip>', checkbox: '<div role="checkbox" tabindex="0" @A>@T</div>',
    "another secret field": '<div role="textbox" data-kc-asked @A>@T</div>', "text input": "<input @A>", "checkbox input": '<input type="checkbox" @A>', "button input": '<input type="button" @A>',
    textarea: "<textarea @A>@T</textarea>", select: "<select @A><option selected>First</option><option>@T</option></select>",
    image: '<img width="9" height="9" @A>', svg: '<svg width="9" height="9" tabindex="0" @A>@T</svg>', frame: "<iframe @A></iframe>",
  };
  const VOID = ["text input", "checkbox input", "button input", "image", "frame"];
  const attribute = (name) => ({ attrs: `${name}="${SECRET}"`, probe: name });
  const inside = (html) => ({ text: html, inside: true });
  const sources = {
    "own text": inside(SECRET), "a child's text": inside(`<b>${SECRET}</b>`), "a child's aria-label": inside(`<i aria-label="${SECRET}">x</i>`),
    "a child image's alt": inside(`<img alt="${SECRET}" width="9" height="9">`), "a child button's title": inside(`<button title="${SECRET}"></button>`),
    "an svg title": inside(`<svg width="9" height="9"><title>${SECRET}</title></svg>`),
    "aria-labelledby": { attrs: 'aria-labelledby="named"', beside: `<i id="named">${SECRET}</i>` },
    "aria-describedby": { attrs: 'aria-describedby="named"', beside: `<i id="named">${SECRET}</i>` },
    "a label around it": { around: `<label>${SECRET} @</label>` },
    "a label for it": { attrs: 'id="part"', beside: `<label for="part">${SECRET}</label>` },
    ...Object.fromEntries(["aria-label", "aria-description", "aria-valuetext", "aria-valuenow", "aria-placeholder", "aria-roledescription",
      "title", "alt", "placeholder", "value", "name", "data-code"].map((name) => [name, attribute(name)])),
  };
  // How the field holds it: @N is the field's name, @ the element, and a `<template>` the
  // open shadow root of the element around it. With *itself* the
  // element is the choice, not something in one.
  const chosen = 'role="option" aria-selected="true"', list = `<div role="listbox" id="list"><div ${chosen}>@</div></div>`;
  const ninth = (html) => "<div><template>".repeat(9) + html + "</template></div>".repeat(9);
  const slotted = '<div><template><input role="combobox" aria-controls="list" @N><div role="listbox" id="list"><slot></slot></div></template>';
  const holders = {
    "in an editable region": '<div contenteditable="true" @N>@</div>',
    "in a text box": '<div role="textbox" @N>@</div>',
    "chosen in a combobox": `<div role="combobox" @N><div ${chosen}>@</div></div>`,
    "ticked in a combobox": '<div role="combobox" @N><div role="option" aria-checked="true">@</div></div>',
    "shown by a combobox": '<div role="combobox" @N>@<div role="option">Other</div></div>',
    "chosen in a list the field controls": `<input role="combobox" aria-controls="list" @N>${list}`,
    "chosen in a list the field owns": `<div role="combobox" aria-owns="list" @N></div>${list}`,
    "chosen in a list that is a form": `<input role="combobox" aria-controls="list" @N><form role="listbox" id="list"><input name="contains"><div ${chosen}>@</div></form>`,
    "offered by a combobox that is typed into": '<div role="combobox" contenteditable="true" @N><div role="option">@</div></div>',
    "chosen in a list a part of the field controls": `<div role="combobox" @N><input aria-controls="list"></div>${list}`,
    "the active choice": '<input role="combobox" aria-controls="list" aria-activedescendant="active" @N><div role="listbox" id="list"><div role="option" id="active">@</div></div>',
    "owned by a text box": '<div role="textbox" aria-owns="value" @N></div><div id="value">@</div>',
    "owned by a part of a text box": '<div role="textbox" @N><input aria-owns="value"></div><div id="value">@</div>',
    "shown by what a part of a combobox owns": '<div role="combobox" @N><button aria-owns="value"></button></div><div id="value">@<div role="option">Other</div></div>',
    "chosen in a list a part of the field owns": `<div role="combobox" @N><input aria-owns="list"></div>${list}`,
    "owned by what the field owns": '<div role="textbox" aria-owns="one" @N></div><div id="value">@</div><div id="one"><i aria-owns="value"></i></div>',
    "owned round in a ring": '<div role="textbox" @N><i aria-owns="one"></i></div><div id="one" aria-owns="value"></div><div id="value" aria-owns="one">@</div>',
    "offered in a list a part of a text box owns": '<div role="textbox" @N><div role="combobox" aria-owns="list"></div></div><div role="listbox" id="list"><div role="option">@</div></div>',
    "itself owned by a part of a text box": '<div role="textbox" @N><input aria-owns="active"></div>@',
    "itself the choice in a combobox": '<div role="combobox" @N>@</div>',
    "itself the choice in a list the field controls": '<input role="combobox" aria-controls="list" @N><div role="listbox" id="list">@</div>',
    "itself owned by a text box": '<div role="textbox" aria-owns="active" @N></div>@',
    "itself the active choice": '<input role="combobox" aria-activedescendant="active" @N><div role="listbox">@</div>',
    "chosen in the shadow root of a list the field controls": `<input role="combobox" aria-controls="list" @N><div role="listbox" id="list"><template><div ${chosen}>@</div></template></div>`,
    "chosen, in a slot of a list the field controls": `${slotted}<div ${chosen}>@</div></div>`,
    "chosen in what a list the field controls owns": `<input role="combobox" aria-controls="list" @N><div role="listbox" id="list"><i aria-owns="value"></i></div><div id="value"><div ${chosen}>@</div></div>`,
    "the active choice of a list the field controls": '<input role="combobox" aria-controls="list" @N><div role="listbox" id="list" aria-activedescendant="active"><div role="option" id="active">@</div></div>',
    "an option in the one chosen in a combobox": `<div role="combobox" @N><div ${chosen}><div role="option">@</div></div></div>`,
    "owned in the ninth root down": ninth('<div role="textbox" aria-owns="value" @N></div><div id="value">@</div>'),
    "chosen in capitals in a combobox": '<div role="combobox" @N><div role="option" aria-selected="TRUE">@</div></div>',
    "chosen by another word in a list the field controls": '<input role="combobox" aria-controls="list" @N><div role="listbox" id="list"><div role="option" aria-selected="1">@</div></div>',
    "ticked in part in a combobox": '<div role="combobox" @N><div role="option" aria-checked="Mixed">@</div></div>',
    "the active choice, by a script": '<input role="combobox" data-active @N><div role="listbox"><div role="option" class="choice">@</div></div>',
    "the active choice around the field's root, by a script": '<div><template><input role="combobox" data-active @N></template><p></p></div><div role="listbox"><div role="option" class="choice">@</div></div>',
    "chosen in a list that a button names": `<input type="button" role="combobox" aria-controls="list" @N>${list}`,
    "chosen in a list that is the field": '<div role="listbox" @N><div role="option" aria-selected="true">@</div></div>',
    // Not held: a choice the field only offers.
    "offered in a list that is the field": '<div role="listbox" @N><div role="option">@</div></div>',
    "offered, marked so in capitals": '<div role="combobox" @N><div role="option" aria-selected="FALSE" aria-checked="undefined">@</div></div>',
    "offered in the shadow root of a list the field controls": '<input role="combobox" aria-controls="list" @N><div role="listbox" id="list"><template><div role="option">@</div></template></div>',
    "offered, in a slot of a list the field controls": `${slotted}<div role="option">@</div></div>`,
    "offered itself by a combobox": '<div role="combobox" @N>@</div>',
    "offered itself, owned by its id": '<div role="combobox" aria-owns="active" @N></div>@',
    "offered by a combobox": '<div role="combobox" @N><div role="option">@</div></div>',
    "offered in a list the field controls": '<input role="combobox" aria-controls="list" @N><div role="listbox" id="list"><div role="option">@</div></div>',
    "offered in a list the field owns": '<div role="combobox" aria-owns="list" @N></div><div role="listbox" id="list"><div role="option">@</div></div>',
    "offered in a list a part of a combobox owns": '<div role="combobox" @N><input aria-owns="list"></div><div role="listbox" id="list"><div role="option">@</div></div>',
    "offered in a list what the field owns owns": '<div role="combobox" aria-owns="one" @N></div><div id="one"><i aria-owns="list"></i></div><div role="listbox" id="list"><div role="option">@</div></div>',
    // Nor what the field, or a part of it, only controls, or what an element that is no
    // field owns whatever it is called.
    "in a panel the field controls, of its own": '<input role="combobox" aria-controls="panel" @N><div id="panel">@</div>',
    "in a panel a part of the field controls, of its own": '<div role="textbox" @N><button aria-controls="panel"></button></div><div id="panel">@</div>',
    "owned by a plain element, of its own": '<section aria-owns="value" @N></section><div id="value">@</div>',
    "chosen in a list of its own": `<input role="combobox" @N>${list}`,
  };
  const itself = {
    "itself the choice in a combobox": chosen, "itself the choice in a list the field controls": chosen,
    "itself the active choice": 'id="active" role="option"', "offered itself by a combobox": 'role="option"',
    "itself owned by a text box": 'id="active"', "itself owned by a part of a text box": 'id="active"', "offered itself, owned by its id": 'id="active" role="option"',
  };
  const free = (holder) => (holder.startsWith("offered") && !holder.endsWith("typed into") && !holder.endsWith("text box owns")) || holder.endsWith("of its own");

  function draw(kind, source, holder, name) {
    let html = kinds[kind].replace("@A", `class="c" ${source.attrs ?? ""} ${itself[holder] ?? ""}`).replace("@T", source.text ?? "Words");
    html = (source.around ?? "@").replace("@", html) + (source.beside ?? "");
    const page = holders[holder].replace("@N", `id="${name}" aria-label="Field"`).replace(/@/, () => html);
    document.body.replaceChildren(...new DOMParser().parseFromString(`<body>${page}</body>`, "text/html").body.childNodes);
    const roots = [document];
    for (const root of roots) for (const template of root.querySelectorAll("template")) {
      const host = template.parentNode, shadow = host.attachShadow({ mode: "open" });
      shadow.append(template.content);
      template.remove();
      roots.push(shadow);
      // happy-dom does not tell a node its slot.
      const slot = shadow.querySelector("slot");
      if (slot) for (const node of host.childNodes) if (!node.assignedSlot) Object.defineProperty(node, "assignedSlot", { get: () => slot });
    }
    const find = (selector) => roots.map((root) => root.querySelector(selector)).find(Boolean);
    const field = find("[data-active]");
    if (field) {
      field.ariaActiveDescendantElement = find(".choice");
      // happy-dom has no such property, and leaves the attribute out.
      if (!field.hasAttribute("aria-activedescendant")) field.setAttribute("aria-activedescendant", "");
    }
    return find(".c");
  }

  const readers = {
    outline: () => walker.snapshot().nodes,
    table: () => walker.observe({ table: true }).elements.map(({ g, ...row }) => row),
    text: () => walker.observe({ text: true }).text,
    "probe text": () => walker.observe({ read: [{ name: "p", sel: ".c", prop: "text" }] }).read.p,
    "probe attribute": (el, source) => walker.observe({ read: [{ name: "p", sel: ".c", prop: source.probe ? "attr:" + source.probe : "value" }] }).read.p,
    cells: () => walker.cells(".c").cells.map((c) => c.t),
    present: () => walker.textPresent(SECRET) && SECRET,
    until: () => walker.observe({ until: SECRET }).until && SECRET,
    read: () => walker.read(null).content,
    locate: () => walker.locate([SECRET], 5).found.filter((f) => f.boxes.length).map((f) => f.text),
    pick: (el) => { const b = el.getBoundingClientRect(); return walker.pick(b.left + b.width / 2, b.top + b.height / 2).text ?? ""; },
    glance: () => walker.glance(),
    overlay: (el) => overlayName(el),
  };
  const read = (kind, source, holder, name) => {
    const el = draw(kind, source, holder, name), seen = {};
    for (const reader of Object.keys(readers)) if (!skip(reader, kind, holder)) seen[reader] = (JSON.stringify(readers[reader](el, source)) ?? "").includes(SECRET);
    return seen;
  };

  const NAMERS = ["outline", "table", "glance", "overlay", "pick", "probe attribute"];
  let cells = 0, shown = 0;
  const leaks = [], losses = [];
  for (const kind of Object.keys(kinds).filter(only)) for (const [id, source] of Object.entries(sources)) for (const holder of Object.keys(holders)) {
    if (source.inside && VOID.includes(kind)) continue;
    // A frame is slow to make and takes its name from these alone.
    if (kind === "frame" && !["title", "name", "aria-label", "aria-labelledby"].includes(id)) continue;
    // One element has one id, and HTML in an svg, or a button in a button, ends the first.
    if (itself[holder]?.includes("id=") && id === "a label for it") continue;
    if ((kind === "button" && id === "a child button's title") || (kind === "svg" && id.startsWith("a child"))) continue;
    // A label beside a choice in a list elsewhere is not held: the page's text shows it,
    // and it may name a native field. The choice itself still takes no name from it.
    const outside = (source.beside || source.around) && itself[holder] && !free(holder) && holder !== "itself the choice in a combobox";
    if (outside && ["text input", "textarea", "select", "form"].includes(kind)) continue;
    // Beside a choice in the field itself, a label is the field's; a checkbox, a dialog
    // or another secret field there is no choice, and a form holds no form.
    if (holder.startsWith("offered itself") && (source.beside || source.around || ["checkbox", "dialog", "another secret field"].includes(kind))) continue;
    if (kind === "form" && holder.endsWith("is a form")) continue;
    const named = read(kind, source, holder, "otp"), ordinary = read(kind, source, holder, "row");
    for (const reader of Object.keys(named)) {
      if (outside && !NAMERS.includes(reader)) continue;
      cells++;
      if (ordinary[reader]) shown++;
      const key = [kind, id, holder, reader].join(" | ");
      if (!free(holder)) { if (named[reader]) leaks.push(key); }
      else if (ordinary[reader] && !named[reader]) losses.push(key);
    }
  }
  document.body.replaceChildren();
  return { cells, shown, leaks, losses };
}
