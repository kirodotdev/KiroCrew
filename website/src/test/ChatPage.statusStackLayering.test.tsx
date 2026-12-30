import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { readIndexCss } from './indexCssSource'

/**
 * The composer dock is one positioned box floating over the bottom of the
 * transcript scroller, and everything in it — the status stack's bars, the queue
 * cards, the composer — is layered by explicit z-indexes. Three things have to
 * stay true for those layers to mean anything, and each is cheap to lose:
 *
 *  1. Neither the dock root nor the status-stack wrapper may form a stacking
 *     context. One z-index on either would be the tempting shortcut that fixes
 *     every child at once — and would also CONFINE SubagentProgressBar's `z-[46]`,
 *     which exists to clear theme-experience overlays rendered OUTSIDE this
 *     subtree. Positioning plus z-index is what creates the context; the dock
 *     root is positioned (it has to float), so its z-index must stay `auto`.
 *  2. QueueStack stays below the composer's own layer: the collapsed front card
 *     carries a -OVERLAP margin so it fuses with the input box, and at or above
 *     the composer's z-index it would surface ON TOP of the box instead.
 *  3. The stack renders exactly the children this file has checked. A sixth bar
 *     lands here first and has to declare its own layer before this goes green.
 *
 * Asserted against SOURCE TEXT: the numbers live in five files, several as
 * Tailwind classes jsdom cannot resolve into a paint order, and the invariant is
 * the comparison BETWEEN them.
 */
const SRC = (p: string) => readFileSync(resolve(__dirname, '..', p), 'utf8')
// ChatPage composes owners under pages/chat/page/ (and its useChatPage* siblings), so the pins read the page and those owners.
const CHAT_PAGE = [
  SRC('pages/ChatPage.tsx'),
  ...readdirSync(resolve(__dirname, '..', 'pages/chat/page'))
    .filter(f => /\.tsx?$/.test(f) && !/\.test\./.test(f))
    .sort()
    .map(f => SRC(`pages/chat/page/${f}`)),
  ...readdirSync(resolve(__dirname, '..', 'pages'))
    .filter(f => /^useChatPage.*\.ts$/.test(f) && !/\.test\./.test(f))
    .sort()
    .map(f => SRC(`pages/${f}`)),
].join('\n')

/** The dock root: the one positioned box that floats over the scroller. Its
 *  className has two branches, the opt-in top-down layout (`[1]`, anchored to
 *  the scroller's top edge) and the default bottom layout (`[2]`). */
const DOCK = /<div ref=\{dockRef\} className=\{topDown \? '([^']*)' : '([^']*)'\} style=\{topDown \? \{ right: dockGutter, top: topDownDockTop\(dockTop\), maxHeight: topDownDockMaxHeight\(dockTop\), minHeight: TOP_DOWN_DOCK_MIN_H \} : \{ right: dockGutter \}\} data-testid="composer-dock-root"[^>]*>/.exec(CHAT_PAGE)
/** The composer's own layer, per layout (`[1]` top-down, `[2]` bottom). A bar at
 *  or above it would paint over the input box, and QueueStack's -OVERLAP fuse
 *  would surface ON TOP of the composer. */
const COMPOSER_Z = /<div ref=\{inputAreaRef\} className=\{topDown \? 'relative z-(\d+) dock-inert[^']*' : 'relative z-(\d+) dock-inert'\}>/.exec(CHAT_PAGE)
/** The stack wrapper's className per layout (`[1]` top-down, `[2]` bottom), and
 *  the JSX block it encloses (`[3]`). */
const STACK = /<div ref=\{composerBandRef\} className=\{topDown \? '([^']*)' : '([^']*)'\} data-testid="composer-status-stack">([\s\S]*?)\n {14}<\/div>/.exec(CHAT_PAGE)

/** Every component the stack renders, paired with the z-index its own outermost
 *  wrapper declares. Each value is read out of that component's real source. */
const CHILDREN: Record<string, RegExp> = {
  McpLoadingBar: /<div className="px-4 mx-auto w-full relative z-\[(\d+)\]" style=\{\{ maxWidth: 'var\(--mc-content-width, 900px\)' \}\}>/,
  TaskProgressBar: /<div className="px-4 mx-auto w-full relative z-\[(\d+)\]" style=\{\{ maxWidth: 'var\(--mc-content-width, 900px\)' \}\}>/,
  // The merged sub-agent and background-task pane; with no task it renders the
  // sub-agent chip alone, whose own layer is pinned below.
  ActivityDock: /<div className=\{`px-4 mx-auto w-full relative z-\[(\d+)\]\$\{shown \? '' : ' hidden'\}`\} style=\{\{ maxWidth: 'var\(--mc-content-width, 900px\)' \}\} data-testid=\{ours \? 'activity-dock' : undefined\}>/,
  WorkflowProgressBar: /<div className="px-4 mx-auto w-full relative z-\[(\d+)\]" style=\{\{ maxWidth: 'var\(--mc-content-width, 900px\)' \}\}>/,
  SubagentDeliveryProgress: /className="relative z-\[(\d+)\] mx-auto w-full px-4"/,
  KiroSignInPrompt: /<div className="px-4 mx-auto w-full relative z-\[(\d+)\]" style=\{\{ maxWidth: 'var\(--mc-content-width, 900px\)' \}\}>/,
  QueueStack: /className="px-4 mx-auto w-full relative" style=\{\{ maxWidth: 'var\(--mc-content-width, 900px\)', zIndex: (\d+) \}\}/,
}
const FILES: Record<keyof typeof CHILDREN | string, string> = {
  McpLoadingBar: 'pages/chat/McpLoadingBar.tsx',
  TaskProgressBar: 'pages/chat/TaskProgressBar.tsx',
  ActivityDock: 'pages/chat/backgroundTasks/ActivityDock.tsx',
  WorkflowProgressBar: 'pages/chat/WorkflowProgressBar.tsx',
  SubagentDeliveryProgress: 'components/QueueStack.tsx',
  KiroSignInPrompt: 'components/KiroSignInPrompt.tsx',
  QueueStack: 'components/QueueStack.tsx',
}

describe('composer dock layering', () => {
  it('anchors the invariant: every value it compares was actually found', () => {
    // A regex that silently stopped matching would make the assertions below
    // pass on `undefined` vacuity, so failing loudly here is what gives the rest
    // of the file its meaning.
    expect(DOCK, 'composer-dock-root not found in ChatPage.tsx').not.toBeNull()
    expect(COMPOSER_Z, 'inputAreaRef wrapper not found in ChatPage.tsx').not.toBeNull()
    expect(STACK, 'composer-status-stack block not found in ChatPage.tsx').not.toBeNull()
  })

  it('renders exactly the children this file has checked, and no others', () => {
    const rendered = [...STACK![3].matchAll(/<([A-Z][A-Za-z]*)\b/g)].map(m => m[1])
    expect(new Set(rendered)).toEqual(new Set(Object.keys(CHILDREN)))
  })

  for (const [name, re] of Object.entries(CHILDREN)) {
    it(`${name} declares its own layer`, () => {
      const m = re.exec(SRC(FILES[name]))
      expect(m, `${name}'s outermost wrapper did not match its pinned shape`).not.toBeNull()
      expect(Number(m![1])).toBeGreaterThan(0)
    })
  }

  it('keeps the sub-agent chip its own layer, which ActivityDock renders alone', () => {
    const m = /<div className="px-4 mx-auto w-full relative z-\[(\d+)\]" style=\{\{ maxWidth: 'var\(--mc-content-width, 900px\)' \}\}>/.exec(SRC('pages/chat/SubagentProgressBar.tsx'))
    expect(m).not.toBeNull()
    expect(Number(m![1])).toBeGreaterThan(0)
  })

  it('keeps QueueStack below the composer, so its fuse slides under the input box', () => {
    // Deliberately not asserted for the rest: they end where the composer
    // begins, so their z-index against it never decides a pixel — and
    // SubagentProgressBar's is legitimately 46, above the composer, because it
    // has to clear theme-experience overlays.
    const m = CHILDREN.QueueStack.exec(SRC(FILES.QueueStack))
    for (const z of [COMPOSER_Z![1], COMPOSER_Z![2]]) expect(Number(m![1])).toBeLessThan(Number(z))
  })

  it('leaves the stack wrapper without a z-index or position, so it forms no stacking context', () => {
    for (const cls of [STACK![1], STACK![2]]) {
      expect(cls).not.toMatch(/\bz-\[?\d/)
      expect(cls).not.toMatch(/\b(relative|absolute|fixed|sticky)\b/)
    }
  })

  it('floats the dock root with z-index auto, so it forms no stacking context either', () => {
    // It MUST be positioned (that is what makes it float over the scroller), so
    // the only thing keeping it from becoming a context is the absent z-index.
    // Both layouts: the top-down branch only moves the anchor edge.
    for (const cls of [DOCK![1], DOCK![2]]) {
      expect(cls).toMatch(/\babsolute\b/)
      expect(cls).not.toMatch(/\bz-\[?\d/)
    }
    expect(DOCK![2]).toMatch(/\bbottom-0\b/)
    expect(DOCK![1]).not.toMatch(/\bbottom-0\b/)
  })

  it('lets input fall through the dock root and only the control boxes catch it', () => {
    // The root and both wrapper boxes span the pane's full width; only their
    // children — each its own content column — catch input, so the empty
    // width beside the column scrolls the transcript beneath.
    for (const cls of [DOCK![1], DOCK![2]]) expect(cls).toMatch(/\bpointer-events-none\b/)
    for (const cls of [STACK![1], STACK![2]]) {
      expect(cls).toMatch(/\bdock-inert\b/)
      expect(cls).not.toMatch(/\bpointer-events-auto\b/)
    }
    expect(CHAT_PAGE).toMatch(/<div ref=\{inputAreaRef\} className=\{topDown \? 'relative z-\d+ dock-inert[^']*' : 'relative z-\d+ dock-inert'\}>/)
    expect(readIndexCss()).toMatch(/\.dock-inert\{pointer-events:none\}\.dock-inert>\*\{pointer-events:auto\}/)
    // The top-down card box and pane composer row are `dock-inert` boxes inside
    // the input area: a more specific rule keeps them inert, and it comes before
    // the overflow mark so an overflowing nested box still catches input.
    const css = readIndexCss()
    expect(css).toMatch(/\.dock-inert>\.dock-inert\{pointer-events:none\}/)
    expect(css.indexOf('.dock-inert>.dock-inert{')).toBeLessThan(css.indexOf('.dock-inert[data-overflowing="true"]{'))
    // The stack is a scroll box: while it overflows its cap, its own scrollbar
    // must be a hit target, and a scrollbar belongs to the box, not a child. The
    // band observer marks the crossing and the stylesheet lifts the pass-through.
    expect(readIndexCss()).toMatch(/\.dock-inert\[data-overflowing="true"\]\{pointer-events:auto\}/)
    expect(SRC('pages/chat/useChatPageTranscriptController.tsx')).toMatch(/el\.dataset\.overflowing = el\.scrollHeight > el\.clientHeight \? 'true' : 'false'/)
  })
})
