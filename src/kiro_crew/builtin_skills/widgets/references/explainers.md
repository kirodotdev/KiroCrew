# Explainers ("how does X work", for a newcomer)

Shape: a header, one everyday comparison, a stepper over a diagram, three
things to remember, one practical tip.

- **The diagram is the main part.** Draw the actors as large `.icon-tile`s in a
  `.flow`, or as a small inline SVG on a `.canvas`. Show what travels between
  them as a labelled arrow or a moving dot.
- **Each step changes the diagram.** Mark the actor who acts (`.node.active`, a
  class you toggle), show what is sent, dim what is done. Listen for `kc:step`
  (`references/interactive.md`).
- **One step** is a title of 4 to 8 words, one plain sentence, and an optional
  `.small.muted` technical name (for example `Client Hello`). Use 4 to 6 steps.
- **The comparison** appears once, in a `.callout`. Keep the steps literal.
- **End** with a `.grid` of three short `.card`s, each an `.icon-tile`, a title
  and one line.
- **Name the buttons** in the user's language: the runtime has no text of its
  own (`data-play-text`, `data-pause-text`).

SVG rules:

- `viewBox` and `width="100%"`, never a fixed pixel width.
- Colors from `currentColor`, `var(--c1)`, `var(--accent)`, `var(--dim)`,
  `var(--surface-2)`.
- Keep SVG text at least 8.5px **as rendered at the narrowest layout**. A
  700-unit viewBox needs at least 17-unit text when its rendered width is
  358px (the 390px frame minus its padding). Inside a narrower card, increase
  the font size: `font-size >= 8.5 * viewBox-width / rendered-width`.
- Animate with CSS transitions on classes you change on `kc:step`. Under
  reduced motion skip the movement and keep the change.

```html
<div class="kc">
  <div class="header"><div class="eyebrow">HTTPS</div><h1>How your browser talks to a site privately</h1></div>
  <div class="callout"><i data-lucide="mail"></i><div>Like a letter in a locked box that only the site can open.</div></div>
  <div class="stack" data-stepper id="tour" data-interval="3000">
    <div class="flow">
      <div class="node" data-actor="0"><strong>Your browser</strong></div>
      <i class="arrow" data-lucide="arrow-right"></i>
      <div class="node" data-actor="1"><strong>The site</strong></div>
    </div>
    <div data-step data-actor="0"><span class="title">The browser says hello</span><p>It lists the locks it knows.</p><p class="small muted">Client Hello</p></div>
    <div data-step data-actor="1"><span class="title">The site shows its ID</span><p>A trusted authority signed it.</p><p class="small muted">Certificate</p></div>
    <div class="row between">
      <div class="row"><span class="small muted" data-step-label></span><span class="dots"></span></div>
      <div class="row">
        <button class="btn ghost" data-play data-play-text="Play" data-pause-text="Pause"><i data-lucide="play"></i><span data-play-label>Play</span></button>
        <button class="btn" data-prev><i data-lucide="chevron-left"></i>Back</button>
        <button class="btn primary" data-next>Next<i data-lucide="chevron-right"></i></button>
      </div>
    </div>
  </div>
</div>
<script>
document.getElementById('tour').addEventListener('kc:step', e => {
  const actor = e.detail.step.dataset.actor
  document.querySelectorAll('#tour .node').forEach(n => n.classList.toggle('active', n.dataset.actor === actor))
})
</script>
```
