/**
 * At ONE column the page keeps the scroll axis.
 *
 * The gallery only has to own a scroller because `VirtuosoMasonry` can only own
 * one: its entire prop surface is columnCount / data / context / ItemContent /
 * initialItemCount / useWindowScroll, with no `customScrollParent`, and this
 * app's shell is `h-dvh` with `overflow-hidden` on body so `useWindowScroll` has
 * zero travel (measured on a real build: scrollHeight - clientHeight = 0).
 *
 * Handing the axis over is what forced everything else: the pre-gallery region
 * had to be capped into a scroller of its own (a bounded version of the very
 * dead-swipe the handover fixed), the chrome had to hide on scroll to win back
 * the 317px it pinned, and any section rendered AFTER the gallery was left
 * unreachable.
 *
 * None of that is needed at one column, because at one column there is no
 * waterfall to preserve — `Math.floor(clientWidth / 300)` is 1 for every phone
 * in portrait (two columns need ~620px of viewport). A single column of
 * variable-height cards is a LIST, and a list can be windowed against a scroller
 * it does not own: this app's own `useVirtualChat` takes `externalScrollerRef`.
 * So the narrow path points the gallery at the page column and the page column
 * scrolls, which tracks the finger 1:1 and needs no animation, no threshold and
 * no settle window.
 *
 * jsdom has no layout, so `clientWidth` is 0 and the column count comes from the
 * viewport seed in `useColumnCount` — which is what lets these tests drive both
 * layouts by setting `window.innerWidth`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, cleanup } from '@testing-library/react'
import ArtifactsPage, { VIRTUALIZE_AT } from '../pages/ArtifactsPage'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { readPageFamily } from './pageFamily'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'

vi.mock('../api/client')
vi.mock('@virtuoso.dev/masonry', () => ({ VirtuosoMasonry: () => <div data-testid="masonry" /> }))

/** Records what the virtualizer was handed, so the test can prove the page's own
 *  column was passed as its scroller rather than only that a list rendered. */
const listProps: { scrollerRef?: { current: HTMLElement | null }; followOutput?: boolean; sessionId?: string; initialPlacement?: string; eagerFirstMeasure?: boolean } = {}
vi.mock('../hooks/virtualizer/useVirtualChat', () => ({
  useVirtualChat: (opts: {
    externalScrollerRef?: { current: HTMLElement | null }
    followOutput?: boolean
    sessionId?: string
    initialPlacement?: string
    eagerFirstMeasure?: boolean
    items: unknown[]
  }) => {
    // Capture the REF, not its value: refs are populated after commit, and the
    // real hook reads it lazily from its effects for exactly that reason.
    listProps.scrollerRef = opts.externalScrollerRef
    listProps.followOutput = opts.followOutput
    listProps.sessionId = opts.sessionId
    listProps.initialPlacement = opts.initialPlacement
    listProps.eagerFirstMeasure = opts.eagerFirstMeasure
    return {
      scrollerRef: { current: null },
      contentRef: { current: null },
      topSentinelRef: { current: null },
      bottomSentinelRef: { current: null },
      // One mounted row, so tests can assert on the wrapper LibraryList
      // renders around a card (measure target, margin containment).
      virtualItems: opts.items.length
        ? [{ data: opts.items[0], index: 0, key: 'row0', mounted: true, height: 260 }]
        : [],
      farmIsMeasured: () => true,
      farmRecord: () => true,
      offsetBefore: 0,
      offsetAfter: 0,
      totalHeight: 0,
      isAtBottom: false,
      getFollow: () => true,
      scrollToIndex: () => {},
      scrollToBottom: () => {},
      mountIndex: () => false,
      measureRef: () => () => {},
    }
  },
}))

let mobile = true
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mobile }))

const artifact = (i: number) => ({
  slug: `demo-${i}`,
  name: `Demo ${i}`,
  kind: 'widget',
  version: 1,
  updated_at: new Date().toISOString(),
  created_at: new Date().toISOString(),
  tags: [],
  description: '',
  source: 'chat',
})

/** The page's scroll host — anchored on its test id, not on the page-gutter
 *  class, because the gutter lives on an inner wrapper now that the header has
 *  to sit INSIDE the scroller. */
function contentColumn(): HTMLElement {
  return screen.getByTestId('artifacts-scroll-host')
}

function setViewport(width: number) {
  Object.defineProperty(window, 'innerWidth', { value: width, configurable: true, writable: true })
}

async function renderWith(count: number, route?: string) {
  vi.mocked(api.artifacts).mockResolvedValue({
    artifacts: Array.from({ length: count }, (_, i) => artifact(i)),
  })
  vi.mocked(api).artifactSessionDocs = vi.fn().mockResolvedValue({ docs: [] })
  vi.mocked(api).artifact = vi.fn().mockResolvedValue(artifact(0))
  renderWithProviders(<ArtifactsPage />, route ? { route } : {})
  await waitFor(() => expect(contentColumn()).toBeTruthy())
}

// The page and its owners: LibraryMasonry and MasonryGridItem live in
// ArtifactsPageGallery.tsx.
const src = () => readPageFamily('ArtifactsPage')
// WidgetThumb and its THUMB_HEIGHT_SPACE key space were extracted into the
// shared components/library/ArtifactThumbs.tsx module (so another page can render
// identical previews); the thumbnail-height assertions below read it there.
const thumbsSrc = () => readFileSync(join(__dirname, '..', 'components', 'library', 'ArtifactThumbs.tsx'), 'utf8')

describe('ArtifactsPage keeps the axis on the page at one column', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.artifacts).mockReset()
    listProps.scrollerRef = undefined
    mobile = true
    // Cleared first: the page reads four `mc-artifacts-*` keys (`view`,
    // `pinned-only`, `sort`, `session-docs-collapsed`) and this fixture seeds two,
    // so without the clear the other two carry over from whatever ran before —
    // the fixture would be only partly determined by itself.
    localStorage.clear()
    localStorage.setItem('mc-artifacts-view', 'grid')
    localStorage.setItem('mc-artifacts-pinned-only', '0')
  })
  afterEach(cleanup)

  it('renders the gallery as a list, pointed at the page column', async () => {
    setViewport(390)
    await renderWith(VIRTUALIZE_AT + 5)
    await waitFor(() => expect(screen.getByTestId('artifacts-gallery-list')).toBeTruthy())
    // Not the masonry: at one column the two render the same thing, and only a
    // list can be windowed against a scroller it does not own.
    expect(screen.queryByTestId('masonry')).toBeNull()
    // The crux. Without an external scroller the virtualizer creates its own and
    // the page is back to two same-axis scrollers.
    expect(listProps.scrollerRef?.current).toBe(contentColumn())
    // A gallery is not a transcript: an append must not pull the viewport down.
    expect(listProps.followOutput).toBe(false)
    // And it opens at the HEAD. The hook's default is the chat contract —
    // tail window + bottom pin on slot entry — which lands the gallery at its
    // last card and, with every unmeasured card then sitting ABOVE the
    // viewport, turns each height measurement into a scrollTop compensation
    // write (visible as mount-time flicker).
    expect(listProps.initialPlacement).toBe('top')
    // Mixed-height cards (HTML/GIF/image) around one estimate: first
    // measurements must not ride the starvable debounce, or every spacer
    // handoff during a downward scroll bounces by (real − estimate).
    expect(listProps.eagerFirstMeasure).toBe(true)
    // The measured wrapper must contain its card's bottom margin (flow-root =
    // a BFC). Without it the mb-3 gap collapses through the wrapper, every
    // row measures 12px short, and the accumulated offset error surfaces as a
    // fixed-position bounce on engines without scroll anchoring (iOS Safari).
    const wrapper = screen.getByTestId('artifacts-gallery-list')
      .querySelector('div[class*="flow-root"]')
    expect(wrapper).not.toBeNull()
  })

  it('leaves the page column scrolling, so the chrome scrolls away by physics', async () => {
    setViewport(390)
    await renderWith(VIRTUALIZE_AT + 5)
    await waitFor(() => expect(screen.getByTestId('artifacts-gallery-list')).toBeTruthy())
    const col = contentColumn()
    expect(col.className).toMatch(/overflow-y-auto/)
    expect(col.className).not.toMatch(/overflow-hidden/)
  })

  it('drops the pre-gallery cap, so no sibling scroller is left behind', async () => {
    setViewport(390)
    await renderWith(VIRTUALIZE_AT + 5)
    await waitFor(() => expect(screen.getByTestId('artifacts-gallery-list')).toBeTruthy())
    // The cap existed only to stop a tall folder stack from squeezing a
    // `flex-1` gallery to 0px inside an `overflow-hidden` column. With the
    // column scrolling there is nothing to squeeze, and the cap would be a
    // ~64px-travel scroller sitting in the top 45% of the viewport.
    expect(document.querySelector('[class*="max-h-["]')).toBeNull()
  })

  it('gives a desktop the card grid in page flow, with one scroller', async () => {
    setViewport(1280)
    mobile = false
    // A desktop opens on Home; the gallery is the "All artifacts" view.
    await renderWith(VIRTUALIZE_AT + 5, '/artifacts?scope=all')
    await waitFor(() => expect(screen.getByTestId('artifacts-card-grid')).toBeTruthy())
    // The equal-height grid is not virtualized, so it never owns a scroller:
    // the page column scrolls and nothing above the cards is capped.
    expect(screen.queryByTestId('masonry')).toBeNull()
    const col = contentColumn()
    expect(col.className).toMatch(/overflow-y-auto/)
    expect(col.className).not.toMatch(/overflow-hidden/)
    expect(document.querySelector('[class*="max-h-["]')).toBeNull()
  })

  it('puts the page header inside the scroller, without doubling the gutter', async () => {
    setViewport(390)
    await renderWith(VIRTUALIZE_AT + 5)
    await waitFor(() => expect(screen.getByTestId('artifacts-gallery-list')).toBeTruthy())
    const host = contentColumn()
    const header = screen.getByTestId('page-header')
    // Outside the scroller the title cannot scroll away, and with the collapse
    // gated off at one column it would pin ~130px of a 844px viewport forever —
    // worse than the collapse it replaces.
    expect(host.contains(header)).toBe(true)
    // `PageHeader` carries the page gutter itself, so the scroll host must not:
    // nested paddings put the title 32px in while the cards it labels stay at 16.
    expect(host.className).not.toMatch(/px-4/)
    expect(header).toHaveClass('pl-rail-offset-4', 'pr-rail-offset-4')
  })

  it('reserves the cached height for a thumbnail instead of the ceiling', async () => {
    // The seed is what decides whether a card corrects on arrival. Seeding from
    // VIEWPORT_H makes every thumbnail start at the MAXIMUM and shrink when the
    // iframe reports, so the error is one-way and the corrections accumulate
    // into a scroller that keeps getting shorter as you scroll. Measured over
    // eight swipes: 4530px of height change on the pre-change build, 1188px with
    // the cache warm, and the scroller's total drift 1332px -> 181px.
    const text = thumbsSrc()
    const thumb = text.slice(text.indexOf('function WidgetThumb('), text.indexOf('function ContentThumb('))
    // Cache first, then the median of the SAME key space, then the ceiling.
    expect(thumb).toMatch(/getWidgetHeight\(heightKey\) \?\? Math\.min\(VIEWPORT_H, estimateWidgetHeight\(THUMB_HEIGHT_SPACE, VIEWPORT_H\)\)/)
    // ...and the measurement has to be written back, or the cache never warms.
    expect(thumb).toMatch(/setWidgetHeight\(heightKey, next\)/)
    // A separate key space: thumbnails measure at BASE_W and clamp to
    // VIEWPORT_H, a full-width frame does neither, so sharing entries would
    // reserve frame-sized boxes for thumbnails.
    expect(text).toMatch(/const THUMB_HEIGHT_SPACE = 'thumb900'/)
  })

  it('gives the thumbnail frame its own compositing layer without losing its scale', async () => {
    // Fourth consumer of `useSandboxDoc`, and the one a First Principles review
    // caught this PR miscounting. The thumb loads the same minted document
    // behind the same opacity-on-load reveal as the other three frames, so it
    // needs the same promotion -- but its transform is load-bearing geometry,
    // so the 3D form has to be COMPOSED onto the scale rather than replace it.
    // A 2D scale alone makes a stacking context and does not promote.
    //
    // Asserted at source level like its siblings above, because the regression
    // is invisible in Chromium and in a jsdom mount: nothing else here would
    // catch the property being dropped or the scale being clobbered.
    const text = thumbsSrc()
    const thumb = text.slice(text.indexOf('function WidgetThumb('), text.indexOf('function ContentThumb('))
    expect(thumb).toMatch(/transform: `scale\(\$\{scale\}\) translateZ\(0\)`/)
    // The scale must survive: a bare translateZ(0) here would render every
    // thumbnail at full width inside a column-width box.
    expect(thumb).not.toMatch(/transform: `translateZ\(0\)`/)
  })

  it('reserves ONE box for a thumbnail, before and after the iframe exists', async () => {
    // A different placeholder height that is swapped once the blob URL resolves
    // is a SECOND height change per card, on top of the report — and in a
    // virtualized list every one of those re-lays out everything below it.
    const text = thumbsSrc()
    const thumb = text.slice(text.indexOf('function WidgetThumb('), text.indexOf('function ContentThumb('))
    expect(thumb).toMatch(/style=\{\{ height: scaledH \}\}/)
    expect(thumb).not.toMatch(/height: blobUrl \? scaledH/)
  })

  it('does not let the gallery measure the width a second time', async () => {
    // `FolderCardGrid` legitimately measures its own element — it aligns folder
    // cards column-for-column with the gallery — and it decides nothing about
    // scrolling. What must not happen is the GALLERY measuring independently of
    // the page: the page reads the count to decide who owns the axis, so a
    // disagreement at a boundary width would have the page yield while the
    // gallery renders a list that also scrolls, which is two same-axis
    // scrollers again at that one width.
    const text = src()
    const body = text.slice(
      text.indexOf('function LibraryMasonry('),
      text.indexOf('function MasonryGridItem('),
    )
    expect(body).not.toMatch(/useColumnCount\(/)
    expect(body).toMatch(/cols: number/)
    expect(text).toMatch(/const \[galleryWidthRef, cols\] = useColumnCount\(/)
  })

  it('ties the axis handover to the column count, not just the item count', async () => {
    // `galleryOwnsScroll` gates the cap, the collapse hook and the column's own
    // overflow. Dropping `cols > 1` re-enables all three on a phone.
    expect(src()).toMatch(/galleryOwnsScroll =[^\n]*VIRTUALIZE_AT && cols > 1/)
  })
})
