# Charts with Observable Plot

A kit body that names `KC.chart` or `Plot.` gets `Plot` and `d3`. Draw into a
host element with `KC.chart`. It sets the width, the font, a transparent
background, the theme's grid color and the theme's series colors, and redraws
when the width changes.

```html
<div class="kc">
  <div class="card">
    <h3>Failure rate, last 30 days</h3>
    <div class="chart" id="fail-rate"></div>
  </div>
</div>
<script>
const days = [0.04, 0.06, 0.03, 0.09, 0.05, 0.04, 0.02]
  .map((rate, i) => ({d: new Date(Date.UTC(2026, 11, 1 + i)), rate}))
KC.chart('#fail-rate', (Plot, t) => ({
  height: 220,
  y: {grid: true, tickFormat: '%', label: null},
  x: {label: null},
  marks: [
    Plot.areaY(days, {x: 'd', y: 'rate', fill: t.palette[0], fillOpacity: 0.15}),
    Plot.lineY(days, {x: 'd', y: 'rate', stroke: t.palette[0], strokeWidth: 2}),
    Plot.ruleY([0]),
    Plot.tip(days, Plot.pointerX({x: 'd', y: 'rate'}))
  ]
}))
</script>
```

`KC.chart(el, spec)` takes an element or a selector. `spec` is Plot options, or
a function `(Plot, t) => options`. It returns `{update(nextSpec?), el}`; call
`update` to redraw, with a new spec or the same one.

`t` holds the theme as colors Plot can use: `t.palette` (six series colors),
`t.text`, `t.dim`, `t.line`, `t.ok`, `t.warn`, `t.danger`, `t.accent`, and
`t.width` (the host's width). Plot cannot read a CSS variable, so pass these,
not `var(--…)`.

## Defaults that look right

- Height 180 to 260 for one chart; 120 to 160 for small multiples.
- `y: {grid: true}`, no x grid. Drop an axis label the title already says
  (`label: null`).
- Add a tip: `tip: true` on bars and dots, or
  `Plot.tip(data, Plot.pointerX(...))` for lines.
- Series color: `fill: 'series'` takes the palette by itself. A status chart
  uses `t.ok`, `t.warn` and `t.danger` by name.
- Bars: `Plot.barY(data, {x, y, fill, rx: 3})` and `Plot.ruleY([0])`. A ranking:
  `Plot.barX(data, {y: 'name', x: 'value', sort: {y: '-x'}})`, with a
  `marginLeft` wide enough for the labels (the default is 44).
- With one to three series, label the end of a line or a key bar with
  `Plot.text`. With more, put a `.legend` row above the chart:
  `<div class="legend"><span><i style="background:var(--c1)"></i>This week</span></div>`.
- Percent: `tickFormat: '%'`. Durations: say the unit in the title.
- Put one or two `.stat` numbers next to the chart: the chart shows the shape,
  the stat says the answer.
- Dates in data are strings; turn them into `Date` objects before Plot.
- Write `<` inside embedded data as `\u003c`.

## Choosing a mark

| Question | Mark |
|---|---|
| Change over time | `lineY`, `areaY` |
| Compare categories | `barX` sorted, or `barY` for a few |
| Part of a whole | a one-row stacked `barX`, or a `cell` waffle; no pie past 4 slices |
| Distribution | `rectY(data, Plot.binX({y: 'count'}, {x: 'value'}))` |
| Two measures | `dot` with `tip` |
| Timeline, durations | `barX` with `x1` and `x2`, `y` the item |
| Heatmap by day and hour | `cell` with `fill` |

A chart outside a `kc` root gets no Plot: the script throws and the lint
reports a `script-error`.
