/**
 * A transcript row mounts while the reader scrolls, and a layout read inside
 * the commit that mounts it (an effect calling `scrollWidth`, `offsetTop`,
 * `getComputedStyle`) forced style and layout of the whole new row in the
 * middle of that commit: measured as 60-100 ms long tasks on code and table
 * sessions. These tests pin that the mount commit reads nothing, and that the
 * measurement still arrives through the observer, which a browser delivers
 * after its own layout.
 *
 * Also pins `useOffscreenSkip`: a block is skipped off screen only once its
 * real size is known, never on a guess, and never inside the measure farm.
 */
import { createElement, useEffect } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { CodeBlock } from '../components/CodeBlock'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { PierreFarmHoldContext, __resetStagingForTests } from '../components/pierreStaging'
import { hastLayoutText, offscreenKeyOf, offscreenSeenFor, useOffscreenSkip } from '../components/offscreenSkip'
import PinnedPrompt from '../pages/chat/PinnedPrompt'
import { runModuleStateResets } from '../lib/moduleStateReset'

vi.mock('../pierre', () => ({
  PierreCode: ({ file }: { file: { contents: string } }) => createElement('pre', { 'data-code': '' }, file.contents),
}))

/** An observer the test delivers by hand, with the entry a browser would give. */
class ManualRO {
  static all: ManualRO[] = []
  targets: Element[] = []
  constructor(readonly cb: ResizeObserverCallback) { ManualRO.all.push(this) }
  observe(t: Element) { this.targets.push(t) }
  unobserve() {}
  disconnect() { this.targets = [] }
  deliver(inline: number, block: number) {
    const entries = this.targets.map(target => ({
      target,
      contentRect: { width: inline, height: block } as DOMRectReadOnly,
      contentBoxSize: [{ inlineSize: inline, blockSize: block }],
      borderBoxSize: [{ inlineSize: inline + 2, blockSize: block + 30 }],
    })) as unknown as ResizeObserverEntry[]
    if (entries.length) this.cb(entries, this as unknown as ResizeObserver)
  }
}
const deliverAll = (inline: number, block: number) => act(() => { for (const ro of [...ManualRO.all]) ro.deliver(inline, block) })

beforeEach(() => {
  ManualRO.all = []
  vi.stubGlobal('ResizeObserver', ManualRO)
  __resetStagingForTests()
  runModuleStateResets()
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('mount commit reads no layout', () => {
  it('CodeBlock: the right-edge fade measures on the observer, and on a later code change', () => {
    const spy = vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(320)
    const { rerender } = render(<CodeBlock code={'const a = 1'} lang="ts" complete={true} />)
    expect(spy).not.toHaveBeenCalled()
    deliverAll(320, 40)
    expect(spy).toHaveBeenCalled()
    spy.mockClear()
    // A change the observer does not report still re-measures at once.
    rerender(<CodeBlock code={'const a = 2'} lang="ts" complete={true} />)
    expect(spy).toHaveBeenCalled()
  })

  it('markdown table: the column sizer reads header offsets on the observer delivery only', () => {
    const spy = vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockReturnValue(0)
    render(<MarkdownRenderer content={'| a | b |\n| --- | --- |\n| 1 | 2 |'} />)
    expect(spy).not.toHaveBeenCalled()
    deliverAll(200, 60)
    expect(spy).toHaveBeenCalled()
  })

  it('pinned prompt: line height is read on the first line-mode wheel, not at mount', () => {
    const cs = vi.spyOn(window, 'getComputedStyle')
    const scrollTranscriptBy = vi.fn()
    render(
      <PinnedPrompt text="one line" fullText="one line" images={[]} pushUp={0} bannerH={40} expanded={false}
        onToggleExpanded={() => {}} onJump={() => {}} scrollTranscriptBy={scrollTranscriptBy} />,
    )
    const box = screen.getByTestId('pinned-prompt').firstElementChild as HTMLElement
    const lineHeightReads = () => cs.mock.calls.filter(([el]) => box.contains(el as Node)).length
    expect(lineHeightReads()).toBe(0)
    fireEvent.wheel(box, { deltaY: 3, deltaMode: 1 })
    expect(lineHeightReads()).toBeGreaterThan(0)
    expect(scrollTranscriptBy).toHaveBeenCalled()
  })
})

function Block({ k, onStyle }: { k: string | undefined; onStyle: (s: React.CSSProperties | undefined) => void }) {
  const { ref, style } = useOffscreenSkip(k)
  useEffect(() => { onStyle(style) })
  return <div ref={ref} style={style} data-testid="block" />
}

describe('useOffscreenSkip', () => {
  const KEY = offscreenKeyOf('cb', 'print(1)')

  it('does not skip a block whose size was never seen, and records the content box once laid out', () => {
    const onStyle = vi.fn()
    render(<Block k={KEY} onStyle={onStyle} />)
    expect(onStyle).toHaveBeenLastCalledWith(undefined)
    expect(screen.getByTestId('block').style.contentVisibility).toBe('')
    deliverAll(600, 250)
    expect(offscreenSeenFor(KEY)).toMatchObject({ w: 600, h: 250 })
  })

  it('skips a remount of a seen block at exactly its recorded height', () => {
    render(<Block k={KEY} onStyle={() => {}} />)
    deliverAll(600, 250)
    cleanup()
    const onStyle = vi.fn()
    render(<Block k={KEY} onStyle={onStyle} />)
    expect(onStyle).toHaveBeenLastCalledWith({ contentVisibility: 'auto', containIntrinsicBlockSize: 'auto 250px' })
  })

  it('never skips inside the measure farm, but records there for the real mount', () => {
    const onStyle = vi.fn()
    render(<PierreFarmHoldContext.Provider value={true}><Block k={KEY} onStyle={onStyle} /></PierreFarmHoldContext.Provider>)
    deliverAll(600, 250)
    expect(offscreenSeenFor(KEY)).toMatchObject({ w: 600, h: 250 })
    cleanup()
    const farmAgain = vi.fn()
    render(<PierreFarmHoldContext.Provider value={true}><Block k={KEY} onStyle={farmAgain} /></PierreFarmHoldContext.Provider>)
    expect(farmAgain).toHaveBeenLastCalledWith(undefined)
  })

  it('drops the skip when the column width changed since the size was recorded', () => {
    render(<Block k={KEY} onStyle={() => {}} />)
    deliverAll(600, 250)
    cleanup()
    ManualRO.all = []
    const onStyle = vi.fn()
    render(<Block k={KEY} onStyle={onStyle} />)
    expect(onStyle).toHaveBeenLastCalledWith({ contentVisibility: 'auto', containIntrinsicBlockSize: 'auto 250px' })
    // Skipped, so the reported height is the placeholder; the width is real.
    deliverAll(480, 250)
    expect(onStyle).toHaveBeenLastCalledWith(undefined)
    // The placeholder height is never recorded as the size at the new width.
    expect(offscreenSeenFor(KEY)).toMatchObject({ w: 600, h: 250 })
  })

  it('CodeBlock and markdown table: a remount of a seen block is skipped off screen at its recorded height', () => {
    const code = 'line 1\nline 2'
    const table = '| a | b |\n| --- | --- |\n| 1 | 2 |'
    const view = () => render(<><CodeBlock code={code} lang="py" complete={true} /><MarkdownRenderer content={table} /></>)
    const first = view()
    expect((first.container.querySelector('.code-block') as HTMLElement).getAttribute('style') ?? '').not.toContain('content-visibility')
    deliverAll(640, 300)
    cleanup()
    ManualRO.all = []
    const again = view()
    for (const sel of ['.code-block', '.markdown-table']) {
      const style = (again.container.querySelector(sel) as HTMLElement).getAttribute('style') ?? ''
      expect(style, sel).toContain('content-visibility: auto')
      expect(style, sel).toContain('300px')
    }
    // A block still streaming is never skipped: its height is still moving.
    cleanup()
    const streaming = render(<CodeBlock code={code} lang="py" complete={false} />)
    expect((streaming.container.querySelector('.code-block') as HTMLElement).getAttribute('style') ?? '').not.toContain('content-visibility')
  })

  it('drops the skip when the text metrics changed since the size was recorded (message font size)', () => {
    render(<Block k={KEY} onStyle={() => {}} />)
    deliverAll(600, 250)
    const recorded = offscreenSeenFor(KEY)!.font
    cleanup()
    ManualRO.all = []
    // The reader raised the message font size: same width, other text metrics.
    const real = window.getComputedStyle.bind(window)
    vi.spyOn(window, 'getComputedStyle').mockImplementation((el: Element) => {
      const cs = real(el)
      return new Proxy(cs, {
        get(target, prop) {
          if (prop === 'fontSize') return '22px'
          const v = Reflect.get(target, prop, target)
          return typeof v === 'function' ? v.bind(target) : v
        },
      })
    })
    const onStyle = vi.fn()
    render(<Block k={KEY} onStyle={onStyle} />)
    expect(onStyle).toHaveBeenLastCalledWith({ contentVisibility: 'auto', containIntrinsicBlockSize: 'auto 250px' })
    deliverAll(600, 250)
    expect(onStyle).toHaveBeenLastCalledWith(undefined)
    // The placeholder is never recorded as the size under the new metrics.
    expect(offscreenSeenFor(KEY)!.font).toBe(recorded)
  })

  it('keys a table on its element tree, so a <br> in a cell is a different table, and ignores where it sits', () => {
    const cell = (children: unknown[]) => ({ type: 'element', tagName: 'td', properties: {}, children })
    const table = (children: unknown[], line: number) => ({
      type: 'element', tagName: 'table', properties: {}, position: { start: { line, column: 1 }, end: { line: line + 2, column: 1 } },
      children: [cell(children)],
    })
    const spaced = [{ type: 'text', value: 'one two' }]
    const broken = [{ type: 'text', value: 'one' }, { type: 'element', tagName: 'br', properties: {}, children: [] }, { type: 'text', value: 'two' }]
    expect(hastLayoutText(table(spaced, 1))).not.toBe(hastLayoutText(table(broken, 1)))
    expect(hastLayoutText(table(spaced, 1))).toBe(hastLayoutText(table(spaced, 40)))
  })

  it('opts out with no key', () => {
    const onStyle = vi.fn()
    render(<Block k={undefined} onStyle={onStyle} />)
    deliverAll(600, 250)
    expect(onStyle).toHaveBeenLastCalledWith(undefined)
  })
})
