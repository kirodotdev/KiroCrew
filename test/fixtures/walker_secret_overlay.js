// What the desktop annotation overlay hands over for a picked element, by the kind of
// secret field on the page and by where the pick lands: on the field, around it, in it,
// or on what is named by it. The overlay is the real one, driven by its own mouse events.
//
// An expression: `(source, hit, poll) => rows`, a row being `{ key, items, hover, name }`:
// what the overlay reports, what it draws beside the pointer, and the name the pick should
// have. *source* installs the overlay; *hit* tells a page with no layout what lies under
// the pointer.
(source, hit = () => {}, poll = () => window.__kcAnnotate.poll()) => {
  const SECRET = "493021", ID = 'id="otp"';
  // A part of the field that also carries the secret in its attributes.
  const part = `<b class="part" id="k${SECRET}" data-testid="${SECRET}" aria-label="${SECRET}" title="${SECRET}">${SECRET}</b>`;
  const fields = {
    "editable region": `<div contenteditable="true" name="otp" @F>${part}</div>`,
    "editable role": `<div role="textbox" ${ID} @F>${part}</div>`,
    "list of roles": `<div role="searchbox textbox" ${ID} @F>${part}</div>`,
    "unknown role first": `<div role="codebox textbox" ${ID} @F>${part}</div>`,
    "custom select": `<div role="combobox" ${ID} @F><div role="option" aria-selected="true">${part}</div></div>`,
    "filled by a quick ask": `<div data-kc-asked @F>${part}</div>`,
    "card code": `<div role="textbox" autocomplete="cc-csc" @F>${part}</div>`,
    textarea: `<textarea ${ID} @F>${SECRET}</textarea>`,
    select: `<select ${ID} @F><option selected>${SECRET}</option></select>`,
    input: `<input name="passcode" value="${SECRET}" @F>`,
    password: `<input type="password" value="${SECRET}" @F>`,
  };
  const words = "Enter the code";
  const places = {
    "the field": { html: "@", at: ".f", name: "" },
    "a box around it": { html: `<section class="around">${words} @</section>`, at: ".around", name: words },
    "the field in its label": { html: `<label>${words} @</label>`, at: ".f", name: words },
    "a part of it": { html: `<section>@</section>`, at: ".part", name: "" },
    "what it labels": { html: `@<p class="around" aria-labelledby="otp">${words}</p>`, at: ".around", name: words },
    "a component around it": { html: "<x-box>@</x-box>", at: ".inner", name: words, root: `<div class="inner" style="padding:20px">${words} <slot></slot></div>` },
    "a field in a component": { html: `<x-box></x-box>`, at: ".f", name: "", root: "@" },
    "a list of its choices elsewhere": { html: `<input role="combobox" ${ID} aria-controls="list"><div role="listbox" id="list" class="around">${words} <div role="option" aria-selected="true">${SECRET}</div></div>`, at: ".around", name: words, once: true },
    "the choice taken in it": { html: `<input role="combobox" ${ID} aria-controls="list"><div role="listbox" id="list"><div role="option" aria-selected="true" class="around" title="${SECRET}">${SECRET}</div></div>`, at: ".around", name: "", once: true },
    "a choice the field offers": { html: `<div role="combobox" ${ID}><div role="option" class="around">Red</div><div role="option" aria-selected="true">${SECRET}</div></div>`, at: ".around", name: "Red", once: true },
    "a slot in the field": { html: `<section class="around">${words} <x-box>${SECRET}</x-box></section>`, at: ".around", name: words, root: `<div role="textbox" ${ID}><slot></slot></div>`, once: true },
  };
  const rows = [];
  for (const [kind, field] of Object.entries(fields)) for (const [place, { html, at, name, root, once }] of Object.entries(places)) {
    if (at === ".part" && !field.includes('class="part"')) continue;
    if (once && kind !== "editable role") continue;
    const filled = field.replace("@F", 'class="f"');
    window.__kcAnnotate?.teardown();
    document.body.replaceChildren(...new DOMParser().parseFromString(`<body>${html.replace("@", filled)}</body>`, "text/html").body.childNodes);
    const style = document.createElement("style");
    style.textContent = ".around { display: block; padding: 20px }";
    document.body.append(style);
    const host = document.querySelector("x-box");
    if (host && root) {
      const inner = new DOMParser().parseFromString(root.replace("@", filled), "text/html").body.childNodes;
      const shadow = host.attachShadow({ mode: "open" });
      shadow.append(...inner);
      // happy-dom does not tell a node its slot.
      for (const node of host.childNodes) if (!node.assignedSlot) Object.defineProperty(node, "assignedSlot", { get: () => shadow.querySelector("slot") });
    }
    const el = document.querySelector(at) ?? host.shadowRoot.querySelector(at), box = el.getBoundingClientRect();
    const point = [".around", ".inner"].includes(at) ? [box.left + 4, box.top + 4] : [box.left + Math.min(8, box.width / 2), box.top + box.height / 2];
    (0, eval)(source);
    hit(el);
    window.__kcAnnotate.start({});
    const send = (type) => document.body.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, composed: true, clientX: point[0], clientY: point[1] }));
    send("mousemove");
    const hover = document.getElementById("__kcAnnotateHost").textContent;
    send("click");
    rows.push({ key: [kind, place].join(" | "), items: poll().items, hover, name });
  }
  window.__kcAnnotate?.teardown();
  document.body.replaceChildren();
  return rows;
}
