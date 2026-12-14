import { describe, expect, it } from 'vitest'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'

/**
 * The jobs table on SchedulePage is `table-fixed`, so its column widths are a
 * contract the browser does not renegotiate: a column that ends up with no width
 * does not shrink its content, it draws it over the next cell.
 *
 * Message is deliberately the ONE column with no declared width — it absorbs the
 * spare width, because a cron message has no natural length. That only works
 * while the OTHER nine columns cannot eat the spare width themselves, which is
 * what the first suite pins. With the earlier 15%/13%/12% widths the residual
 * was `0.6 x tableWidth - 540px`: zero at the table's own 900px min-width, so at
 * phone widths (and on a 1280px desktop with the nav rail open) the Message
 * chevron and preview rendered on top of the Status badge.
 *
 * The second suite pins the sticky Actions treatment: the table's
 * min-width is wider than a phone, so Actions — the LAST of ten columns —
 * starts past the scroll edge at narrow widths and every Run/Delete costs a
 * horizontal scroll. The fix pins the Actions cell (header + body) with
 * `sticky right-0` on an opaque background, so row actions stay reachable while
 * the other columns scroll under them. Three parts of that treatment are
 * load-bearing and easy to lose separately:
 *
 * 1. `sticky right-0` on BOTH the header and body cell — dropping either one
 *    leaves half the column scrolling away.
 * 2. An OPAQUE background on the pinned cells. The default cell background is
 *    transparent, so without it the scrolling columns show through the pinned
 *    cell. `bg-card` is the Card surface the table sits on.
 * 3. The row-state overlay. The row's hover/selected tints live on the <tr>,
 *    which the opaque base hides under the pinned cell; the overlay re-applies
 *    the same tokens above the base. Losing it makes the pinned cell ignore
 *    hover and selection while the rest of the row highlights.
 *
 * Sticky changes paint position, not column width, so the `w-[176px]` width
 * declaration must survive alongside it (the min-width arithmetic counts it).
 *
 * Comments are stripped before matching — the rationale in the page quotes the
 * class names being asserted, and a negative match would hit the prose.
 */
const PAGE = join(__dirname, '..', 'pages', 'SchedulePage.tsx')

const loadSource = async () => {
  const raw = await readFile(PAGE, 'utf8')
  return raw.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/[^\n]*/g, '$1')
}

/**
 * Chevron (14px) + gap + a readable one-line preview, INCLUDING the cell's own
 * `p-2`: Tailwind's preflight makes every cell `border-box`, so a declared
 * width already contains its padding (verified against the built page — the ten
 * rendered column widths sum to the table width exactly).
 */
const MESSAGE_FLOOR = 176

const loadHeaderRow = async () => {
  const src = await loadSource()
  const start = src.indexOf('<Table className="table-fixed')
  const end = src.indexOf('</TableHeader>', start)
  expect(start, 'the jobs Table opening tag moved or changed shape').toBeGreaterThan(-1)
  expect(end, 'the jobs TableHeader moved or changed shape').toBeGreaterThan(start)
  return { src, header: src.slice(start, end) }
}

describe('SchedulePage jobs table column contract', () => {
  it('declares no percentage column width', async () => {
    const { header } = await loadHeaderRow()
    const pct = header.match(/w-\[\d+(?:\.\d+)?%\]/g) ?? []
    expect(pct, 'a percentage column grows with the table and starves the Message column').toEqual([])
  })

  it('leaves exactly one column — Message — without a width', async () => {
    const { header } = await loadHeaderRow()
    // Every header cell is a TableHead, a SortableTableHead or a
    // ResizableTableHead. Match
    // the OPENING TAG (widths live in the className attribute) plus its
    // immediate text child (which names the column); matching into element
    // children would truncate at the first self-closing child (the Actions
    // seam div, the checkbox input) and silently couple the count to child
    // order.
    const cells = header.match(/<(?:Sortable|Resizable)?TableHead\b[^>]*>[^<]*/g) ?? []
    expect(cells.length, 'expected the ten jobs columns').toBe(10)
    const unsized = cells.filter(c => !/\bw-\[\d+px\]/.test(c))
    expect(unsized).toHaveLength(1)
    expect(unsized[0]).toContain('schedulePage.message')
  })

  it('reserves the Message floor in the table min-width', async () => {
    const { src, header } = await loadHeaderRow()
    const minW = src.match(/<Table className="table-fixed min-w-\[(\d+)px\]/)
    expect(minW, 'the table lost its min-width, so every column is squeezed').toBeTruthy()
    const declared = [...header.matchAll(/(?<!min-)\bw-\[(\d+)px\]/g)].map(m => Number(m[1]))
    expect(declared).toHaveLength(9)
    const residual = Number(minW![1]) - declared.reduce((sum, w) => sum + w, 0)
    expect(residual, `Message gets ${residual}px at the table's own min-width`)
      .toBeGreaterThanOrEqual(MESSAGE_FLOOR)
  })
})

describe('SchedulePage jobs table sticky Actions column', () => {
  it('pins the Actions header cell on an opaque background, keeping its width', async () => {
    const src = await loadSource()
    const header = src.match(/<TableHead className="([^"]*)">\s*\{jobsTableEdges\.right &&/)
    expect(header, 'the Actions TableHead moved or changed shape').toBeTruthy()
    const cls = header![1]
    expect(cls).toContain('sticky')
    expect(cls).toContain('right-0')
    expect(cls).toContain('bg-card')
    expect(cls, 'w-[176px] is counted by the table min-width arithmetic').toContain('w-[176px]')
  })

  it('pins the Actions body cell on the same opaque background', async () => {
    const src = await loadSource()
    const cell = src.match(/<TableCell className="([^"]*)" onClick=\{e => e\.stopPropagation\(\)\}>\s*<div aria-hidden/)
    expect(cell, 'the Actions TableCell moved or changed shape').toBeTruthy()
    const cls = cell![1]
    expect(cls).toContain('sticky')
    expect(cls).toContain('right-0')
    expect(cls).toContain('bg-card')
  })

  it('seams the pinned edge with a travelling child, gated on measured overflow', async () => {
    const src = await loadSource()
    // The seam is a CHILD DIV of each sticky cell, not `border-l`: under
    // Preflight's `border-collapse: collapse` a cell border belongs to the
    // collapsed table grid and paints at the cell's LAYOUT slot, so it stays
    // behind while the sticky cell travels. A child div rides along, and its
    // default z paints above the body cell's -z-10 row-state overlay.
    // Scope to each sticky cell's OWN markup: a seam div counted globally
    // could drift outside the cells and still pass, recreating the defect.
    const seamRe = /\{jobsTableEdges\.right && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" \/>\}/
    const header = src.match(/<TableHead className="[^"]*sticky[^"]*">([\s\S]*?)<\/TableHead>/)
    expect(header, 'the sticky Actions TableHead moved or changed shape').toBeTruthy()
    expect(header![1], 'the header cell carries its gated 1px seam child').toMatch(seamRe)
    const body = src.match(/<TableCell className="[^"]*sticky[^"]*" onClick=\{e => e\.stopPropagation\(\)\}>[\s\S]*?<\/TableCell>/)
    expect(body, 'the sticky Actions TableCell moved or changed shape').toBeTruthy()
    expect(body![0], 'the body cell carries its gated 1px seam child').toMatch(seamRe)
  })

  it('paints the seam cue only while the scroller hides columns', async () => {
    const src = await loadSource()
    // The measurement must read the box the sticky cells resolve against — the
    // shadcn Table wrapper is the table's parentElement — through a STABLE ref
    // (an inline arrow detaches/reattaches every render and loops edge-state).
    expect(src).toMatch(/attachJobsScroller\(el\?\.parentElement \?\? null\)/)
    // `[^>]*` admits the resize min-width `style` after the ref; the ref itself
    // must stay the stable wrapper.
    expect(src).toMatch(/<Table className="table-fixed[^"]*"[^>]*\{\.\.\.uiLocation\('schedule\.job-list', attachJobsTable\)\}[^>]*>/)
    // The cue is gated on the MEASURED right-overflow flag, never painted
    // unconditionally: a permanent seam lies on a full-width desktop table.
    const cue = src.match(/\{jobsTableEdges\.right && \(\s*<div aria-hidden="true" data-testid="jobs-table-cue-right" className="([^"]*)"/)
    expect(cue, 'the pinned-edge seam cue is gone (or no longer overflow-gated)').toBeTruthy()
    const cls = cue![1]
    expect(cls).toContain('pointer-events-none')
    expect(cls, 'the cue anchors at the pinned column left edge').toContain('right-[176px]')
    expect(cls, 'the cue blends clipped content into the pinned cell surface').toContain('from-card')
  })

  it('re-applies the row hover/selected tints inside the pinned cell', async () => {
    const src = await loadSource()
    // The row must name the group the overlay listens to…
    expect(src).toMatch(/<TableRow key=\{j\.id\} className=\{`group\/jobrow /)
    // …and the overlay must mirror every row-state background: hover plus both
    // selection tints, with the same conditions the <tr> uses.
    const overlay = src.match(/<div aria-hidden className=\{`([^`]*)`\}/)
    expect(overlay, 'the row-state overlay is gone from the Actions cell').toBeTruthy()
    const cls = overlay![1]
    expect(cls).toContain('absolute inset-0')
    expect(cls).toContain('group-hover/jobrow:bg-bg-hover')
    expect(cls).toContain("selected?.id === j.id ? 'bg-accent-subtle' : ''")
    expect(cls).toContain("selectedIds.has(j.id) ? 'bg-accent-subtle/60' : ''")
  })
})

/**
 * The px columns are user-resizable (`useTableColumnWidths`). That adds two
 * numbers which RESTATE what the classes above declare — each column's `base`,
 * and the table's min-width as a constant the resize can add to — and a
 * restated number is only safe while something holds it equal to its source.
 * A drifted `base` is invisible until the first drag, which then starts from a
 * width the column never had and moves min-width by the wrong amount: the
 * difference comes out of Message, the exact defect the first suite exists for.
 */
describe('SchedulePage jobs table resizable columns', () => {
  const loadSpecs = async () => {
    const src = await loadSource()
    const block = src.match(/const JOB_COLUMNS = \{([\s\S]*?)\} satisfies/)
    expect(block, 'JOB_COLUMNS moved or changed shape').toBeTruthy()
    return Object.fromEntries(
      [...block![1].matchAll(/(\w+): \{ base: (\d+), min: (\d+), max: (\d+) \}/g)]
        .map(m => [m[1], { base: Number(m[2]), min: Number(m[3]), max: Number(m[4]) }]),
    )
  }

  it('keeps the min-width constant equal to the declared class', async () => {
    const src = await loadSource()
    const cls = src.match(/<Table className="table-fixed min-w-\[(\d+)px\]/)
    const constant = src.match(/const JOBS_TABLE_MIN_WIDTH = (\d+)/)
    expect(cls && constant, 'the min-width class or its constant is gone').toBeTruthy()
    expect(Number(constant![1])).toBe(Number(cls![1]))
  })

  it('moves the table min-width by exactly the resized amount', async () => {
    const src = await loadSource()
    expect(src).toMatch(/style=\{jobCols\.extra \? \{ minWidth: JOBS_TABLE_MIN_WIDTH \+ jobCols\.extra \} : undefined\}/)
  })

  it("declares each resizable base equal to that column's width class", async () => {
    const specs = await loadSpecs()
    const { header } = await loadHeaderRow()
    const keys = Object.keys(specs)
    expect(keys.length, 'expected the seven resizable columns').toBe(7)
    for (const key of keys) {
      // A header cell is resizable iff it carries `jobCols.style('<key>')`;
      // its width class is in the same opening tag.
      const tag = header.match(new RegExp(`<(?:Sortable|Resizable)?TableHead\\b[^>]*jobCols\\.style\\('${key}'\\)[^>]*>`))
      expect(tag, `no header cell is wired to the '${key}' column`).toBeTruthy()
      const width = tag![0].match(/\bw-\[(\d+)px\]/)
      expect(width, `the '${key}' header lost its width class`).toBeTruthy()
      expect(specs[key].base, `'${key}' base drifted from its w-[Npx] class`).toBe(Number(width![1]))
      // The grip is a prop on SortableTableHead and a child of a plain
      // TableHead, so it is looked for in the row, not the opening tag.
      expect(header, `the '${key}' header has a width override but no grip`).toContain(`jobCols.resizer('${key}')`)
      // The grip is absolutely positioned, so its host cell must establish the
      // positioning context. It is spelled literally at the call site (not
      // concatenated by the header component) because
      // `shadcn/require-static-classes` rejects a className a design-system
      // component builds from an opaque value -- so this assertion, not the
      // component, is what keeps a resizable header from losing it.
      expect(tag![0], `the '${key}' header must carry 'relative' for its grip`).toMatch(/\brelative\b/)
      expect(specs[key].min).toBeLessThanOrEqual(specs[key].base)
      expect(specs[key].max).toBeGreaterThan(specs[key].base)
    }
  })

  it('leaves the residual, the gutter and the pinned column fixed', async () => {
    const { header } = await loadHeaderRow()
    const wired = [...header.matchAll(/jobCols\.style\('(\w+)'\)/g)].map(m => m[1])
    expect(wired.sort()).toEqual(['id', 'lastRun', 'name', 'nextRun', 'schedule', 'status', 'type'])
    // Actions: the overflow cue anchors on its literal 176px.
    const actions = header.match(/<TableHead className="[^"]*sticky[^"]*"[^>]*>/)
    expect(actions![0]).not.toContain('jobCols')
  })

  it('re-measures the overflow cue when a resize moves the table width', async () => {
    const src = await loadSource()
    expect(src).toMatch(/useEffect\(\(\) => \{ remeasureJobsEdges\(\) \}, \[jobCols\.extra, remeasureJobsEdges\]\)/)
  })
})

/**
 * Run, Cancel, Resume and Delete are different words, so a flex row of them
 * gave every row a different width and the buttons after the first drifted
 * sideways from row to row. The fix gives the first button a fixed grid track
 * and lets it fill that track, and the folder row's overflow trigger takes the
 * same box as a job row's. jsdom has no layout engine, so the classes that
 * carry the alignment are pinned here as source. Comments are stripped first.
 */
const FOLDER_HEADER = join(__dirname, '..', 'components', 'CronFolderHeader.tsx')

const stripComments = (raw: string) =>
  raw.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/[^\n]*/g, '$1')

describe('SchedulePage Actions column alignment', () => {
  it('lays the row actions out on a grid whose first track is a fixed width', async () => {
    const src = await loadSource()
    const grid = src.match(/<div className="grid grid-cols-\[(\d+(?:\.\d+)?rem)_1fr_auto\][^"]*">/)
    expect(grid, 'the row actions must sit on a grid with a fixed first track, not a flex row').not.toBeNull()
  })

  it('makes both the Run and the Cancel button fill that first track', async () => {
    const src = await loadSource()
    const row = src.slice(src.indexOf('grid-cols-[3.6rem_1fr_auto]'))
    const end = row.indexOf('<CronRowActions')
    expect(end).toBeGreaterThan(-1)
    const buttons = row.slice(0, end)
    const filled = buttons.match(/relative w-full justify-center !px-2 aria-disabled:cursor-progress/g) ?? []
    expect(filled, 'Cancel and Run must both carry w-full justify-center').toHaveLength(2)
  })

  it('anchors Delete at the start of its track so it does not follow the first button width', async () => {
    const src = await loadSource()
    expect(src).toMatch(/aria-busy=\{isDeleting\(j\.id\) \|\| undefined\} className="relative justify-self-start !px-2 /)
  })

  it('gives the folder overflow trigger the same box as the job overflow trigger', async () => {
    const folder = stripComments(await readFile(FOLDER_HEADER, 'utf8'))
    const job = stripComments(await readFile(join(__dirname, '..', 'components', 'CronRowActions.tsx'), 'utf8'))
    expect(job).toContain('className="!px-1.5"')
    expect(folder, 'the folder trigger needs the job trigger padding').toMatch(/className="!px-1\.5 !border-transparent ml-auto"/)
    expect(folder, 'the earlier !p-1 !border-none box made the two menus differ in width').not.toContain('!p-1 !border-none')
  })
})
