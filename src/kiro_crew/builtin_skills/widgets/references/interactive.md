# Interaction

The `KC` runtime wires these inside a `kc` root. It sends nothing to the
dashboard, stores nothing and fetches nothing: a reload starts the widget
fresh.

## Tabs

```html
<div data-tabs id="view">
  <div class="seg"><button data-tab="week">This week</button><button data-tab="month">This month</button></div>
  <div data-panel="week">…</div>
  <div data-panel="month">…</div>
</div>
```

The first tab is chosen, or the one with `aria-selected="true"`. A click shows
the matching panel. When a chart must redraw, listen:
`document.getElementById('view').addEventListener('kc:tab', e => …)`, where
`e.detail` is the tab's key.

## Stepper (one step at a time)

```html
<div class="stack" data-stepper id="tour" data-interval="2800">
  <div class="canvas">…a diagram that reacts to the step…</div>
  <div data-step>…step 1…</div>
  <div data-step>…step 2…</div>
  <div class="row between">
    <div class="row"><span class="small muted" data-step-label></span><span class="dots"></span></div>
    <div class="row">
      <button class="btn ghost" data-play data-play-text="Play" data-pause-text="Pause"><i data-lucide="play"></i><span data-play-label>Play</span></button>
      <button class="btn" data-prev><i data-lucide="chevron-left"></i>Back</button>
      <button class="btn primary" data-next>Next<i data-lucide="chevron-right"></i></button>
    </div>
  </div>
</div>
```

- The stepper itself has no layout; `.stack` spaces its parts.
- Only the current `[data-step]` shows. `[data-step-label]` reads `1 / 4`, and
  an empty `.dots` gets one dot per step.
- `data-prev` and `data-next` turn off at the ends.
- `data-goto="0"` jumps to a step, counted from 0. Put such buttons in a `.seg`
  for clickable step chips; the current one gets `.active`.
- `data-play` plays and pauses, one step per `data-interval` ms (2600 by
  default), and stops at the last step. The runtime has no text of its own:
  give the button `data-play-text` and `data-pause-text` in the user's
  language, and it writes them into the `[data-play-label]` inside.
- `data-autoplay` on the stepper starts it playing, except when the reader
  prefers reduced motion.
- React to a change: `tour.addEventListener('kc:step', e => { const i = e.detail.index; … })`.
  `e.detail.step` is the step element. Highlight the active part of the diagram
  there.

## Controls driving a chart

```html
<div class="kc">
  <div class="card" id="pricing">
    <div class="controls">
      <label class="field">Users per month <input type="range" name="users" min="10" max="5000" step="10" value="500"><output data-out="users" data-format="int"></output></label>
      <label class="field">Plan <select name="plan"><option value="pro">Pro</option><option value="team">Team</option></select></label>
    </div>
    <div class="grid"><div class="stat"><span class="stat-label">Monthly cost</span><span class="stat-value" id="cost"></span></div></div>
    <div class="chart" id="cost-chart"></div>
  </div>
</div>
<script>
const chart = KC.chart('#cost-chart', () => ({marks: []}))
KC.bind('#pricing', v => {
  const total = v.users * (v.plan === 'team' ? 8 : 5) // illustrative monthly price per user
  document.getElementById('cost').textContent = '$' + total.toLocaleString()
  chart.update((Plot, t) => ({height: 220, y: {grid: true, label: 'Monthly cost ($)'},
    marks: [Plot.barY([{plan: v.plan, cost: total}], {x: 'plan', y: 'cost', fill: t.accent})]}))
})
</script>
```

- `KC.bind(root, fn)` calls `fn(values)` once at the start and on every change.
  Values are keyed by `name`: a number for a range or number input, a boolean
  for a checkbox, the chosen value for a radio group, an array for a multiple
  select, text otherwise.
- `[data-out="name"]` shows a value. `data-format="int"` rounds it with
  thousands marks; a template like `"{} users"` puts it in text.
- A range input's track fills up to its value by itself.
- Mark the current answer: a `tr.hl` row, a `Plot.ruleX` at the chosen value,
  or `.card.accent` on the winning option.

## Hand the next step to the user

A button with `data-action` pre-fills the composer; the user sends it. See
"Interaction" in `SKILL.md`. Offer one or two, only for a real next step.

## Tooltips

`data-tooltip="12m 10s · 3 failed"` on any element inside the root shows on
hover and on keyboard focus.
