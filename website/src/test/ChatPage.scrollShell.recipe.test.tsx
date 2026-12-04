// Characterization net for ChatPage's transcript SCROLL SHELL — the region a
// later refactor moves behind the shared chat scroll components. Written
// against the CURRENT page and required to pass unmodified before and after
// that move: these tests describe reality, not intention, and editing them in
// the migration PR is itself a review red flag.
//
// Asserted against SOURCE TEXT (the dockClearance suite's technique) because
// most of the shell's load-bearing contracts are invisible to jsdom: it has no
// layout engine, so `overscrollBehavior`, `scrollbarGutter`, gradient
// geometry, and element ORDER inside the scroller can only be pinned where
// they are written. Each assertion cites why the token is load-bearing, so a
// legitimate future change knows what it is trading away.
//
// Companion: ChatPage.scrollShell.render.test.tsx pins the subset that IS
// meaningful to render; scripts/mutation-check-scroll-shell.mjs proves the two
// files together go red for every meaningful line mutation in the region.

import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'

// ChatPage composes owners under pages/chat/page/ (and its useChatPage* siblings), so the pins read the page and those owners.
const PAGE_FILES = [
  '../pages/ChatPage.tsx',
  ...readdirSync(resolve(__dirname, '../pages/chat/page'))
    .filter((f) => /\.tsx?$/.test(f) && !/\.test\./.test(f))
    .sort()
    .map((f) => `../pages/chat/page/${f}`),
  ...readdirSync(resolve(__dirname, '../pages'))
    .filter((f) => /^useChatPage.*\.ts$/.test(f) && !/\.test\./.test(f))
    .sort()
    .map((f) => `../pages/${f}`),
]
const PAGE = PAGE_FILES.map((f) => readFileSync(resolve(__dirname, f), 'utf8')).join('\n')
const FOCUS_ORDER = readFileSync(resolve(__dirname, '../pages/chat/ComposerFocusOrder.tsx'), 'utf8')

// The shell's source may live inline in ChatPage or in extracted components —
// the net follows the CODE, not the file: assertions are identical either way,
// and a migration retargets nothing here.
const SHELL_FILES = [
  ...PAGE_FILES,
  '../pages/chat/TranscriptScrollShell.tsx', // post-extraction home (absent pre-extraction)
  '../app-sdk/ChatScrollChrome.tsx',
]
const SRC = SHELL_FILES.map((f) => {
  // Fail LOUD on a missing file: a swallowed read would let a rename of any
  // shell file silently shrink every pin in this suite to the remaining files.
  return readFileSync(resolve(__dirname, f), 'utf8')
}).join('\n// ---- file boundary ----\n')

// The live region element is its own component; read it for the region's markup.
const REGION_SRC = readFileSync(resolve(__dirname, '../pages/chat/TranscriptLiveRegion.tsx'), 'utf8')

/** Slice the source between two unique anchors (inclusive of neither).
 *  Failing to find an anchor is itself a pin: renaming or deleting the
 *  anchored construct must turn this suite red, not silently shrink it. */
function between(startAnchor: string | RegExp, endAnchor: string | RegExp): string {
  const startMatch = typeof startAnchor === 'string' ? { index: SRC.indexOf(startAnchor), len: startAnchor.length } : (() => { const m = startAnchor.exec(SRC); return m ? { index: m.index, len: m[0].length } : { index: -1, len: 0 } })()
  expect(startMatch.index, `start anchor not found: ${startAnchor}`).toBeGreaterThanOrEqual(0)
  const rest = SRC.slice(startMatch.index + startMatch.len)
  const endIdx = typeof endAnchor === 'string' ? rest.indexOf(endAnchor) : (endAnchor.exec(rest)?.index ?? -1)
  expect(endIdx, `end anchor not found after start: ${endAnchor}`).toBeGreaterThanOrEqual(0)
  return rest.slice(0, endIdx)
}

/** Pins match against the concatenated shell sources: every pinned token is
 *  unique across them, so WHERE the code lives is free to change while WHAT
 *  it says is not. Ordering assertions hold because each ordered group lives
 *  (and moves) together in one file. */
const SHELL = SRC

describe('scroll shell: header fade', () => {
  it('mounts the shared top fade anchored to the header row bottom edge', () => {
    // anchor="below" (not the overlay default): in-flow or top-anchored
    // variants consumed 24px of layout and pushed the pinned card off the
    // header. The gradient recipe itself is pinned in ChatScrollChrome's
    // consumer suites; what belongs to THIS page is the anchored mount.
    expect(SRC).toContain('<EdgeFade side="top" anchor="below" />')
  })

  it('mounts the phone fade at the fold sentinel, behind the pinned card', () => {
    // On phones (titleInTopbar) the fade must not hang from the bottom of the
    // pinned band: its opaque edge would sit under a one-line card and mask
    // the transcript line below it. It overlays from the fold sentinel in a
    // zero-height relative wrapper, and the pinned card paints above it.
    const page = PAGE
    expect(page).not.toContain('{titleInTopbar && <EdgeFade side="top" anchor="below" />}')
    const fold = page.indexOf('<div ref={pinFoldRef} aria-hidden className="h-0" />')
    expect(fold, 'fold sentinel not found').toBeGreaterThanOrEqual(0)
    const afterFold = page.slice(fold)
    const pinnedCard = afterFold.indexOf('<PinnedPrompt')
    expect(pinnedCard, 'pinned card mount not found after the fold').toBeGreaterThan(0)
    expect(afterFold.slice(0, pinnedCard)).toMatch(
      /\{titleInTopbar && \(\s*<div className="relative h-0">\s*<EdgeFade side="top" \/>\s*<\/div>\s*\)\}/,
    )
  })
})

describe('scroll shell: the scroller element contract', () => {
  const scroller = () => between('ref={scrollerRef}', '{/* Header spacer */}')

  it('is focusable for bar-unmount focus handoff without adding a tab stop', () => {
    expect(scroller()).toContain('tabIndex={-1}')
  })

  it('keeps the stable theming hook class', () => {
    // website/docs/theming-contract.md: third-party themes select on it.
    expect(scroller()).toContain('className="chat-container"')
  })

  it('owns the flexible column: flex 1 is what lets the transcript fill and shrink', () => {
    expect(scroller()).toContain('flex: 1,')
  })

  it('carries the floating dock clearance as host-owned padding', () => {
    // Pairs with TRANSCRIPT_TAIL_SPACER_PX; unlike the tail spacer it also
    // applies to a transcript too short to scroll (dockClearance pins the
    // wiring). HOST-owned geometry: the page supplies it, wherever the scroller
    // lives, as the dock's measured height plus a px constant.
    expect(SRC).toContain('paddingBottom: dockH + DOCK_CLEARANCE_PX')
  })

  it('pins overflow-x so one over-wide child cannot give the list a horizontal scrollbar', () => {
    expect(scroller()).toContain("overflowY: 'auto'")
    expect(scroller()).toContain("overflowX: 'hidden'")
  })

  it('reserves a stable scrollbar gutter so the thumb is not hidden behind the header', () => {
    expect(scroller()).toContain("scrollbarGutter: 'stable'")
  })

  it('keeps native scroll anchoring on for async resizes above the viewport', () => {
    expect(scroller()).toContain("overflowAnchor: 'auto'")
  })

  it('contains overscroll so edge momentum cannot drag the app shell', () => {
    expect(scroller()).toContain("overscrollBehavior: 'contain'")
  })

  it('names the scroller but does NOT make it a live region', () => {
    // The opening tag only — the sr-only announcer that DOES carry aria-live is
    // a child, and slicing to `onScroll=` is what keeps this pin honest about
    // which element the attribute sits on.
    const openingTag = between('ref={scrollerRef}', 'onScroll={onScroll}')
    expect(openingTag).toContain("aria-label={i18nT('pages.chatPage.chat_messages')}")
    // Load-bearing ABSENCE. The rows under this element are virtualized, so
    // scrolling inserts and removes DOM here; a live region cannot tell those
    // insertions from a new message and re-announces rows already spoken.
    // Restoring aria-live here is the regression this pin exists to catch.
    // Matched as an ATTRIBUTE (`aria-live=`) so the prose above the element,
    // which has to name the attribute to explain the absence, does not read as
    // the attribute itself.
    expect(openingTag).not.toContain('aria-live=')
    expect(openingTag).not.toContain('role=')
    // PAGE-owned wiring: the single scroll controller's handler reaches the
    // scroller no matter which file renders the element.
    expect(SRC).toContain('onScrollPin}')
  })

  it('carries exactly one live region, outside the virtualized rows', () => {
    // Before the header spacer, so it is a stable child the virtualizer never
    // unmounts — a remount would re-announce text the reader already heard.
    // The region element itself lives in TranscriptLiveRegion.
    const beforeRows = between('onScroll={onScroll}', '{/* Header spacer */}')
    expect(beforeRows).toContain("<TranscriptLiveRegion announcement={announcement ?? ''} />")
    expect(REGION_SRC).toContain('className="sr-only" aria-live="polite" aria-atomic="true"')
    // PAGE-owned wiring, same seam as `onScrollPin}` above: the region is inert
    // unless the page actually feeds it, and nothing else here would notice the
    // prop being dropped at the call site.
    expect(SRC).toContain('announcement={announcement}')
  })
})

describe('scroll shell: element order inside the scroller', () => {
  it('keeps the SKELETON sequence that moves as one unit: header spacer, top sentinel, loading, top spacer, bottom spacer, bottom sentinel', () => {
    // Order is the contract the virtualizer's IO wiring assumes; a reorder can
    // compile, render, and still break window expansion. Anchors here are the
    // skeleton pieces that live (and move) TOGETHER, so the pin holds whether
    // the skeleton sits inline in ChatPage or in an extracted shell component.
    // Cross-boundary order (earlier bar above the rows, footer below them) is
    // pinned by ChatPage.scrollShell.render.test.tsx, which mounts the shell
    // and asserts the scroller's actual child order plus which call-site slot
    // each piece of page content lives in.
    const anchors = [
      '<div className="h-16" />',
      'ref={virt.topSentinelRef}',
      'data-testid="older-messages-loading"',
      'height: Math.round(virt.offsetBefore)',
      'height: virt.offsetAfter',
      'ref={virt.bottomSentinelRef}',
    ]
    let cursor = -1
    for (const a of anchors) {
      const idx = SHELL.indexOf(a, cursor + 1)
      expect(idx, `out of order or missing: ${a}`).toBeGreaterThan(cursor)
      cursor = idx
    }
  })

  it('keeps the page-owned tail composition: footer, survey width cap, px tail spacer', () => {
    expect(SHELL).toContain('<ChatFooter')
    expect(SHELL).toContain('<SessionPulseSurveyCard')
    expect(SHELL).toContain('<div style={{ height: TRANSCRIPT_TAIL_SPACER_PX }} />')
  })

  it('keeps both sentinels 1px, decorative, and bound to the virtualizer refs', () => {
    expect(SHELL).toContain('<div ref={virt.topSentinelRef} aria-hidden style={{ height: 1 }} />')
    expect(SHELL).toContain('<div ref={virt.bottomSentinelRef} aria-hidden style={{ height: 1 }} />')
  })

  it('keeps both window spacers exempt from browser scroll anchoring', () => {
    // The spacers resize as the window moves; letting the browser anchor on
    // them (rather than real content) is the mid-fetch jump this exempts.
    // They also carry the skeleton class and the transcript's own column
    // width: an unmounted region rendered as a blank void reads as content
    // that vanished rather than content not yet drawn.
    // The top spacer renders at a whole pixel: Chromium's scroll anchoring
    // moves scrollTop only by whole pixels, so a fractional re-price above a
    // reader sitting still (the measure farm's sweep) would shift the text by
    // the remainder. Below the reader nothing on screen moves, so the bottom
    // one stays exact.
    expect(SHELL).toContain("<div aria-hidden className=\"vc-spacer-skeleton mx-auto w-full\" style={{ height: Math.round(virt.offsetBefore), maxWidth: 'var(--mc-content-width, 900px)', overflowAnchor: 'none' }} />")
    expect(SHELL).toContain("<div aria-hidden className=\"vc-spacer-skeleton mx-auto w-full\" style={{ height: virt.offsetAfter, maxWidth: 'var(--mc-content-width, 900px)', overflowAnchor: 'none' }} />")
  })

  it('gates the earlier-messages bar on the cursor belonging to the active slot', () => {
    // Mid-switch slotHasMore still describes the OUTGOING chat; the cursor key
    // gate mirrors the paging thunk's own precondition.
    expect(SHELL).toContain('{slotHasMore && cursorIsForActiveSlot && (')
  })

  it('keeps the loading spinner an ABSOLUTE overlay below the header, anchor-exempt, badge-backed', () => {
    // Slice the WHOLE conditional block (gate to the next skeleton comment) so
    // the class is bound to the spinner element itself — a SHELL-wide contain
    // would stay green with the literal parked in a comment anywhere.
    //
    // ABSOLUTE, not sticky: a sticky element still owns flow space, so
    // mounting/unmounting it on every loadingOlder flip inserted/removed its
    // own ~32px above the content — ±32px content twitches for a reader parked
    // at the top, once per landing (momentum rig). The opaque background moved
    // from the box to an inner badge, since a zero-footprint overlay now sits
    // OVER transcript text and the glyph has to stay legible.
    const spinner = between('{loadingOlder && spinnerNearTop !== false && (', '{/* Top spacer')
    expect(spinner).toContain('className="absolute top-16 inset-x-0 z-[1] flex justify-center py-2 pointer-events-none"')
    expect(spinner).toContain('data-testid="older-messages-loading"')
    expect(spinner).toContain("overflowAnchor: 'none'")
    expect(spinner).toContain("background: 'var(--bg)'")
    expect(spinner).toContain('<Loader size={16} className="animate-spin text-muted" />')
    // The overlay has no flow footprint, so its class must not go sticky
    // again. Asserted against the className ATTRIBUTE, not the whole slice:
    // the block's own comment explains why sticky was wrong, and a slice-wide
    // negative would read that prose as the violation.
    expect(spinner).not.toMatch(/className="[^"]*sticky/)
  })
})

describe('scroll shell: row wrapper contract (what the shell must pass through)', () => {
  // Rows themselves are content, but their WRAPPERS are the virtualizer's
  // render contract: identity key, measureRef, the debug index, and the
  // unmounted-row placeholder. A migration that re-wraps rows must keep these.
  it('mounts only windowed rows; unmounted rows render null (spacers stand in)', () => {
    expect(SHELL).toContain('if (!vi.mounted) return null')
  })

  it('keeps key + measureRef + data-display-index on BOTH row shapes (turn and single)', () => {
    const wrappers = SHELL.match(/key=\{vi\.key\} ref=\{virt\.measureRef\(vi\.index\)\} data-display-index=\{displayIdx\}/g) ?? []
    expect(wrappers.length).toBe(2)
  })

  it('caps single rows at the theme content width', () => {
    expect(SHELL).toContain("maxWidth: 'var(--mc-content-width, 900px)'")
  })
})

describe('scroll shell: extraction wiring (the seams the split created)', () => {
  // Each of these lines compiles away silently if deleted — the type system
  // accepts a shell that ignores a prop — but the transcript then breaks at
  // runtime (no rows, no follow, no paging). The pins make every seam a test.
  it('shell renders all three slots in skeleton order and preserves host geometry', () => {
    const shellOrder = ['{aboveRows}', 'height: Math.round(virt.offsetBefore)', '{children}', 'height: virt.offsetAfter', '{belowRows}']
    let cursor = -1
    for (const a of shellOrder) {
      const idx = SHELL.indexOf(a, cursor + 1)
      expect(idx, `out of order or missing: ${a}`).toBeGreaterThan(cursor)
      cursor = idx
    }
    expect(SHELL).toContain('...(liveEdgeAtTop ? scrollerStyleWithoutTopPadding : scrollerStyle),')
    // onScroll must be ON THE SCROLLER ELEMENT, not merely present somewhere:
    // relocated onto any other element, follow/pin/paging all die at runtime
    // while a whole-source contain() stays green. Slice the scroller's own
    // attribute span (its ref up to the first child) and pin it there. The
    // render suite additionally proves it fires (dispatch a scroll event).
    expect(between('ref={scrollerRef}', '{/* Header spacer */}')).toContain('onScroll={onScroll}')
  })

  it('page threads the controller wiring onto the shell call', () => {
    // The import IS the extraction: its deletion is the "silently undone"
    // mutation, and a collection failure alone names no pin.
    expect(SRC).toContain("import TranscriptScrollShell from '../TranscriptScrollShell'")
    expect(SRC).toContain("import { useTranscriptWidth } from './chat/TranscriptScrollShell'")
    expect(SRC).toContain('scrollerRef={scrollerRef}')
    expect(SRC).toContain('virt={virt}')
    // Two consumers thread loadingOlder (the pinned-banner row props and the
    // shell call); a bare contain() would let either deletion hide behind the
    // other, so pin the count.
    expect((SRC.match(/loadingOlder=\{loadingOlder\}/g) ?? []).length).toBeGreaterThanOrEqual(2)
  })
})

describe('scroll shell: floating dock and jump pill', () => {
  it('keeps the floating dock above the scroller while top-down focus reaches it first', () => {
    // The top-down branch moves the keyed dock slot before the transcript for
    // focus. The zero-height flex slot paints last through `order-last`, so the
    // absolute dock still paints over transcript rows without a z-index.
    expect(PAGE).toContain('<ComposerFocusOrder')
    expect(FOCUS_ORDER).toMatch(/topDown \? \[dockSlot, transcriptSlot\] : \[transcriptSlot, dockSlot\]/)
    expect(FOCUS_ORDER).toMatch(/className=\{topDown \? 'order-last' : 'contents'\}/)
    // No bottom fade under the floating dock: the transcript reads through the
    // glass. Scoped to the page — the shared <EdgeFade side="bottom"> in
    // ChatScrollChrome stays for its other consumers (ChatPane).
    const page = PAGE
    expect(page).not.toContain('<EdgeFade side="bottom"')
    expect(page).not.toContain('bg-gradient-to-t from-bg')
  })

  it('mounts the shared jump pill: visible only away from the bottom of a non-empty transcript, jump = forced pin through the single scroll controller', () => {
    // The pill's own markup (geometry, classes, catalog label) is pinned by
    // the ChatScrollChrome consumers' suites; what belongs to THIS page is the
    // visibility gate and the controller wiring.
    expect(SRC).toContain('<JumpToBottomButton visible={!isAtBottom && messages.length > 0} onClick={() => scrollBottom(true)} />')
  })
})
