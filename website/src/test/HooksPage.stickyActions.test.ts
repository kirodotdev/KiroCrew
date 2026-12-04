import { describe, expect, it } from 'vitest'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'

/**
 * The hooks table is an AUTO-layout table whose declared column widths exceed a
 * phone (and a rail-narrowed desktop pane), so Actions — the last column —
 * starts past the scroll edge at rest and Test/Edit/Delete cost a horizontal
 * scroll. The fix pins the Actions cells (header + body) `sticky right-0` on an
 * opaque background, with a seam (1px child div + `right-full` fade) gated on
 * the MEASURED overflow flag — same treatment as the Schedule jobs table,
 * adapted for auto layout where a wrapper-anchored cue cannot know the
 * pinned column's edge. The seam is a CHILD DIV and not `border-l`: under
 * Preflight's `border-collapse: collapse` a cell border belongs to the
 * collapsed table grid and paints at the cell's layout slot, so it stays behind
 * while the sticky cell travels.
 *
 * Load-bearing parts a later edit could lose separately:
 * 1. `sm:sticky right-0` + `bg-card` on BOTH cells (transparent cells show the
 *    scrolling columns through the pin). Below `sm` the column is NOT pinned:
 *    on a phone a pin takes most of the row and covers the name, so Actions
 *    scrolls with the rest (owner, 12-04), and the seam is hidden with it.
 * 2. The overflow gate on the seam (a permanent seam lies on a table that fits).
 * 3. The row-state overlay: even rows mirror `.table-striped`'s `--card-hl`
 *    zebra, odd rows mirror the hover tint via the named row group — losing it
 *    makes the pinned cell ignore zebra/hover while the rest of the row paints.
 * 4. The observed content node: auto layout means the rows set scrollWidth,
 *    which a ResizeObserver on the scroller's own box never reports, so
 *    without it the seam goes stale when the rendered content changes width.
 *
 * Comments are stripped before matching — the rationale in the page quotes the
 * class names being asserted.
 */
const PAGE = join(__dirname, '..', 'pages', 'HooksPage.tsx')

const loadSource = async () => {
  const raw = await readFile(PAGE, 'utf8')
  return raw.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\{\/\*[\s\S]*?\*\/\}/g, '').replace(/(^|[^:])\/\/[^\n]*/g, '$1')
}

describe('HooksPage table sticky Actions column', () => {
  it('measures the real scroller', async () => {
    const src = await loadSource()
    // The scroller ref is a wrapper that delegates to the hook's attach and
    // additionally measures the scroller's visible width for the expanded
    // last_error row; both must land on the same element.
    expect(src).toMatch(/<div ref=\{attachHooksScrollerMeasured\} className="overflow-x-auto">/)
    expect(src).toMatch(/const attachHooksScrollerMeasured = useCallback\(\(node: HTMLDivElement \| null\) => \{\s*attachHooksScroller\(node\)/)
  })

  it('pins the Actions header cell with an overflow-gated seam', async () => {
    const src = await loadSource()
    const header = src.match(/<th className="([^"]*)">\s*\{hooksTableEdges\.right &&/)
    expect(header, 'the Actions <th> moved or changed shape').toBeTruthy()
    const cls = header![1]
    expect(cls).toContain('sm:sticky')
    expect(cls.split(' '), 'pinned on a phone too, where it covers the name').not.toContain('sticky')
    expect(cls).toContain('right-0')
    expect(cls).toContain('bg-card')
  })

  it('pins the Actions body cell with the row-state overlay and gated seam', async () => {
    const src = await loadSource()
    // Anchored on the class shape: the cell deliberately carries NO aria-label
    // (the header names the column; a cell label would triple-name the ⋯
    // trigger for screen readers — see #4297).
    const cell = src.match(/<td className="(relative sm:sticky[^"]*)">/)
    expect(cell, 'the Actions <td> moved or changed shape').toBeTruthy()
    const cls = cell![1]
    expect(cls.split(' '), 'pinned on a phone too, where it covers the name').not.toContain('sticky')
    expect(cls).toContain('right-0')
    expect(cls).toContain('bg-card')
    // The row names the group the overlay listens to…
    // The row is wrapped in a keyed Fragment so its expandable last_error row
    // can follow it as a sibling, which is why the key sits on the Fragment.
    // Either class shape counts: the row's classes are static until something
    // makes them conditional, and what this pins is the group name, not the
    // quoting around it.
    expect(src).toMatch(/<Fragment key=\{h\.id\}>\s*<tr className=(?:"|\{`)group\/hookrow /)
    // …and the overlay mirrors zebra on even rows, hover on odd rows.
    const overlay = src.match(/<div aria-hidden className=\{`absolute inset-0 -z-10 ([^`]*)`\} \/>/)
    expect(overlay, 'the row-state overlay is gone from the Actions cell').toBeTruthy()
    expect(overlay![1]).toContain("i % 2 === 1 ? 'bg-[var(--card-hl)]' : 'group-hover/hookrow:bg-bg-hover'")
  })

  it('paints the seam and fade cues only while columns are hidden', async () => {
    const src = await loadSource()
    // Scope to each sticky cell's OWN markup: a seam div counted globally
    // could drift outside the cell and still pass, recreating the defect.
    const header = src.match(/<th className="[^"]*sticky[^"]*">([\s\S]*?)<\/th>/)
    const body = src.match(/<td className="relative sm:sticky[^"]*"[\s\S]*?<\/td>/)
    expect(header, 'the sticky Actions <th> moved or changed shape').toBeTruthy()
    expect(body, 'the sticky Actions <td> moved or changed shape').toBeTruthy()
    // The seam is the full literal: a seam that loses top-0/bottom-0 spans
    // only the text line, a distinct visual regression from losing it whole.
    const seamRe = /\{hooksTableEdges\.right && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 hidden w-px bg-border sm:block" \/>\}/
    expect(header![1], 'the header cell carries its gated 1px seam child (a border-l never travels under border-collapse)').toMatch(seamRe)
    expect(body![0], 'the body cell carries its gated 1px seam child').toMatch(seamRe)
    const headerFade = header![1].match(/\{hooksTableEdges\.right && <div aria-hidden="true" className="([^"]*)" \/>\}/g)?.filter(c => c.includes('right-full')) ?? []
    expect(headerFade.length, 'the header cell hangs its gated right-full fade just left of the pin, auto-layout safe').toBe(1)
    expect(headerFade[0]).toContain('pointer-events-none')
    expect(headerFade[0]).toContain('from-card')
    expect(headerFade[0], 'the fade belongs to the pin, which a phone does not have').toContain('hidden')
    // The body fade ramps toward the surface it abuts: hover tint on odd rows
    // (zebra outranks hover on even rows, so those keep from-card).
    const bodyFade = body![0].match(/\{hooksTableEdges\.right && <div aria-hidden="true" className=\{`([^`]*)`\} \/>\}/)
    expect(bodyFade, 'the body cell fade is gone or lost its row-state conditional').toBeTruthy()
    expect(bodyFade![1]).toContain('pointer-events-none')
    expect(bodyFade![1]).toContain('right-full')
    expect(bodyFade![1]).toContain('from-card')
    expect(bodyFade![1], 'a hovered odd row repaints to bg-hover; a fade still ramping toward card is a visible band')
      .toContain("i % 2 === 1 ? '' : 'group-hover/hookrow:from-bg-hover'")
  })

  it('observes the table as the content node', async () => {
    const src = await loadSource()
    // Auto layout: the ROWS set scrollWidth — filtering, a locale switch, a
    // webfont load — none of which resize the scroller's own box. The table's
    // border-box IS the overflow driver, so the hook observes it directly.
    expect(src).toMatch(/\[attachHooksScroller, hooksTableEdges, , attachHooksTable\] = useScrollEdges/)
    expect(src).toMatch(/<table ref=\{attachHooksTable\} className="w-full border-collapse table-striped">/)
  })
})
