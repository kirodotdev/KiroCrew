// @vitest-environment happy-dom
/**
 * The heading-id pass: repeated headings get GitHub's `-1`/`-2` suffixes, and
 * the pass that writes them runs only when the rendered markdown can differ.
 *
 * Both halves are pinned here. The BEHAVIOUR half is that every heading keeps a
 * unique id, that the suffixes survive a re-render the content did not cause,
 * and that a content change re-dedupes. The COST half is structural, not timed:
 * it counts the pass's own `querySelectorAll` over re-renders whose content is
 * unchanged, because on a long document the pass is one full-document query
 * plus one `id` write per heading, and a dependency-less layout effect paid
 * that on every render — including the renders an unstable callback prop from
 * a parent causes, which is the only thing between this component and a
 * full-document pass per parent frame.
 */
import { useCallback, useState } from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { __resetPathKindCache } from '../hooks/usePathKind'

/** The selector the heading-id pass uses, and nothing else does. */
const ID_SELECTOR = 'h1[id],h2[id],h3[id],h4[id],h5[id],h6[id]'

let passes = 0
const realQueryAll = Element.prototype.querySelectorAll

beforeEach(() => {
  __resetPathKindCache()
  passes = 0
  // Counted on the prototype because the pass queries the renderer's own root,
  // which no test can reach before the first commit. Every call is delegated,
  // so only the count changes; no other reader uses this selector.
  vi.spyOn(Element.prototype, 'querySelectorAll').mockImplementation(function (
    this: Element,
    selector: string,
  ) {
    if (selector === ID_SELECTOR) passes++
    return realQueryAll.call(this, selector) as ReturnType<Element['querySelectorAll']>
  })
})
afterEach(() => { vi.restoreAllMocks() })

const TWO_SETUPS = '## Setup\n\nfirst\n\n## Setup\n\nsecond\n'

const ids = (container: HTMLElement) =>
  Array.from(container.querySelectorAll('h1,h2,h3,h4,h5,h6')).map(h => h.id)

/** A parent that re-renders the memoized renderer with a NEW callback prop on
 *  every click, leaving `content` untouched. */
function Host({ content }: { content: string }) {
  const [frame, setFrame] = useState(0)
  // A deliberately unstable prop: the identity changes on every render, which
  // is what defeats the renderer's memo.
  const onFileOpen = useCallback((path: string) => { void path; void frame }, [frame])
  return (
    <div>
      <button onClick={() => setFrame(f => f + 1)}>frame</button>
      <MarkdownRenderer content={content} onFileOpen={onFileOpen} />
    </div>
  )
}

describe('MarkdownRenderer heading-id pass', () => {
  it('dedupes repeated headings and keeps those ids across renders the content did not cause', async () => {
    const user = (await import('@testing-library/user-event')).default.setup()
    const { container } = render(<Host content={TWO_SETUPS} />)
    expect(ids(container)).toEqual(['setup', 'setup-1'])
    const afterMount = passes

    const frame = screen.getByRole('button', { name: 'frame' })
    await user.click(frame)
    await user.click(frame)
    await user.click(frame)

    // The ids a reader's `#setup-1` link lands on are unchanged.
    expect(ids(container)).toEqual(['setup', 'setup-1'])
    // And no render re-walked the document: three parent frames with a new
    // callback each, unchanged content, cost zero further passes.
    expect(passes).toBe(afterMount)
  })

  it('re-dedupes when the content changes', () => {
    const { container, rerender } = render(<MarkdownRenderer content={TWO_SETUPS} />)
    expect(ids(container)).toEqual(['setup', 'setup-1'])
    rerender(<MarkdownRenderer content={`${TWO_SETUPS}\n## Setup\n\nthird\n`} />)
    expect(ids(container)).toEqual(['setup', 'setup-1', 'setup-2'])
  })

  it('re-dedupes the rendered tree that mounts again after a raw-source view', () => {
    // A raw toggle swaps the rendered tree for the source and back while the
    // content stays the same, so only `rawMode` moves; the headings that mount
    // again carry React's bare slug until the pass runs.
    const { container, rerender } = render(<MarkdownRenderer content={TWO_SETUPS} />)
    expect(ids(container)).toEqual(['setup', 'setup-1'])
    rerender(<MarkdownRenderer content={TWO_SETUPS} rawMode />)
    expect(ids(container)).toEqual([])
    rerender(<MarkdownRenderer content={TWO_SETUPS} />)
    expect(ids(container)).toEqual(['setup', 'setup-1'])
  })

  it('runs the pass once for a mount with headings', () => {
    render(<MarkdownRenderer content={TWO_SETUPS} />)
    expect(passes).toBe(1)
  })
})
