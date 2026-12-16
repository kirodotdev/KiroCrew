// Feature: a code block has ONE action row, its header, and that header is
// sticky, so Copy (plus any caller-supplied headerActions) stays in reach while
// any part of a long block is on screen (issue #44644). In a chat transcript
// it stops under the title row and the pinned prompt, read from
// `--mc-transcript-top-inset`; outside one the property is unset and it
// sticks at the top of its scroller.
//
// happy-dom does not lay out or stick, and drops a `var()` inline `top`, so
// these tests pin the rule's observable parts: one row of actions however tall
// the block is, the header's sticky class, and a clip that is no scroll
// container. The block height is stubbed on `.pierre-surface`
// (the code body) at 900px, past any height a second row was ever tied to.

import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { CodeBlock } from '../components/CodeBlock'
import { installInitialResizeObserver } from './initialResizeObserver'

vi.mock('../pierre', () => ({
  PierreCode: ({ file }: { file: { contents: string } }) => (
    <div data-testid="pierre-mounted">{file.contents}</div>
  ),
}))

vi.mock('../utils/clipboard', () => ({ copyCode: vi.fn() }))
import { copyCode } from '../utils/clipboard'

const originalGetBoundingClientRect = HTMLElement.prototype.getBoundingClientRect

describe('CodeBlock: one sticky header carries every action', () => {
  beforeEach(() => {
    // The block measures on its observer's first delivery, as a browser makes
    // it after layout, not in the commit that mounts it.
    installInitialResizeObserver()
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const h = this.classList.contains('pierre-surface') || this.classList.contains('code-block') ? 900 : 0
      return { height: h, width: 0, top: 0, left: 0, right: 0, bottom: h, x: 0, y: 0, toJSON() {} } as DOMRect
    }
  })
  afterEach(() => {
    HTMLElement.prototype.getBoundingClientRect = originalGetBoundingClientRect
    vi.unstubAllGlobals()
  })

  it('draws each action once on a tall block, in the sticky header above the code', () => {
    const { container } = render(
      <CodeBlock code="const x = 1" lang="ts" complete headerActions={<button aria-label="Action">act</button>} />,
    )
    expect(screen.getAllByLabelText('Copy')).toHaveLength(1)
    expect(screen.getAllByLabelText('Action')).toHaveLength(1)
    const block = container.querySelector('.code-block')!
    const header = block.firstElementChild as HTMLElement
    expect(header).toContainElement(screen.getByLabelText('Copy'))
    expect(header).toContainElement(screen.getByLabelText('Action'))
    expect(header.className).toContain('sticky')
    // `overflow-hidden` would make the block its own scroll container, and the
    // header would stick to the block instead of to the page's scroller.
    expect(block.className).toContain('overflow-clip')
    expect(block.className).not.toContain('overflow-hidden')
  })

  describe('sticks only on a block taller than its view', () => {
    // happy-dom has no layout: each scroller states its height in `data-h`,
    // read through `clientHeight` before the block mounts and measures.
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight')!
    beforeEach(() => {
      Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
        configurable: true,
        get(this: HTMLElement) { return Number(this.dataset.h ?? 0) },
      })
    })
    afterEach(() => { Object.defineProperty(HTMLElement.prototype, 'clientHeight', original) })

    const headerIn = (inset: string | undefined, h: number) => {
      const { container } = render(
        <div data-h={h} style={{ overflowY: 'auto', ...(inset ? { ['--mc-transcript-top-inset' as string]: inset } : {}) }}>
          <CodeBlock code={'line one\nline two'} complete />
        </div>,
      )
      return container.querySelector('.code-block')!.firstElementChild as HTMLElement
    }

    it('keeps the header of a block shorter than its scroller in the flow, so it never slides over the code', () => {
      // The owner's phone recording: a two-line block in a transcript. A
      // sticky header slid down over line 1 while the block scrolled past the
      // stop line. A block that fits its view has no need to stick.
      HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
        const h = this.classList.contains('code-block') ? 92 : 0
        return { height: h, width: 0, top: 0, left: 0, right: 0, bottom: h, x: 0, y: 0, toJSON() {} } as DOMRect
      }
      const header = headerIn('56px', 600)
      expect(header.className).not.toContain('sticky')
      expect(header.style.top).toBe('')
    })

    it('subtracts the transcript top inset from the view', () => {
      // A 900px block in a 1000px scroller fits; with a 150px inset only 850px
      // is left under the stop line, so it sticks.
      expect(headerIn(undefined, 1000).className).not.toContain('sticky')
      expect(headerIn('150px', 1000).className).toContain('sticky')
    })

    it('subtracts the scroller bottom padding the composer covers', () => {
      // A 900px block in a 1000px scroller with 50px on top fits; the chat's
      // composer clearance (paddingBottom) of 200px leaves 750px, so it sticks.
      const { container } = render(
        <div data-h={1000} style={{ overflowY: 'auto', paddingBottom: '200px', ['--mc-transcript-top-inset' as string]: '50px' }}>
          <CodeBlock code={'line one\nline two'} complete />
        </div>,
      )
      expect((container.querySelector('.code-block')!.firstElementChild as HTMLElement).className).toContain('sticky')
    })

    it('re-measures when the inset changes on the scroller without a resize', async () => {
      // The pinned prompt card expanding writes a larger inset on the scroller;
      // neither the block nor the scroller resizes.
      const { container } = render(
        <div data-testid="scroller" data-h={1000} style={{ overflowY: 'auto', ['--mc-transcript-top-inset' as string]: '50px' }}>
          <CodeBlock code={'line one\nline two'} complete />
        </div>,
      )
      const header = () => container.querySelector('.code-block')!.firstElementChild as HTMLElement
      expect(header().className).not.toContain('sticky')
      screen.getByTestId('scroller').style.setProperty('--mc-transcript-top-inset', '150px')
      await waitFor(() => expect(header().className).toContain('sticky'))
    })
  })

  it('stops the header one code line short of the block bottom, so a tall block keeps its last line in view', () => {
    const { container } = render(<CodeBlock code="echo hi" complete />)
    const block = container.querySelector('.code-block') as HTMLElement
    const body = block.querySelector('.pierre-surface') as HTMLElement
    // The block's bottom padding is what shortens the header's travel; the
    // body's matching negative margin keeps the block's height unchanged.
    expect(block.classList.contains('pb-7')).toBe(true)
    expect(body.classList.contains('-mb-7')).toBe(true)
    expect(block.lastElementChild).toBe(body)
  })

  it('gives the chat-sized reserve only to a block whose surface takes it back', () => {
    // message-font-size.css re-derives `pb-7` in chat. A `.code-block` with no
    // `.pierre-surface` (RedactedCodeBlock, EditResendCodeView) has no negative
    // margin to cancel that padding, so the rule must not match it.
    const css = readFileSync(resolve(process.cwd(), 'src/styles/message-font-size.css'), 'utf-8')
      .replace(/\/\*[\s\S]*?\*\//g, '')
    const rule = css.split('}').find(r => r.includes('padding-bottom'))!
    const selector = rule.slice(0, rule.indexOf('{')).trim()
    const { container } = render(
      <div className="mc-message-font-scope msg-content">
        <CodeBlock code="echo hi" complete />
        <div className="code-block" data-testid="bare"><pre>x</pre></div>
      </div>,
    )
    expect(container.querySelector('.pierre-surface')!.parentElement!.matches(selector)).toBe(true)
    expect(screen.getByTestId('bare').matches(selector)).toBe(false)
  })
})

describe('CodeBlock: the copy button never confirms a copy that failed', () => {
  beforeEach(() => {
    vi.mocked(copyCode).mockReset()
  })
  afterEach(() => {
    HTMLElement.prototype.getBoundingClientRect = originalGetBoundingClientRect
  })

  it('flips to the Copied tick on a successful copy', async () => {
    vi.mocked(copyCode).mockResolvedValue(true)
    render(<CodeBlock code="const x = 1" lang="ts" complete />)
    fireEvent.click(screen.getByLabelText('Copy'))
    await waitFor(() => expect(screen.getByLabelText('Copied!')).toBeInTheDocument())
  })

  it('stays on the idle icon when copyCode resolves false', async () => {
    vi.mocked(copyCode).mockResolvedValue(false)
    render(<CodeBlock code="const x = 1" lang="ts" complete />)
    fireEvent.click(screen.getByLabelText('Copy'))
    await waitFor(() => expect(copyCode).toHaveBeenCalled())
    expect(screen.queryByLabelText('Copied!')).toBeNull()
    expect(screen.getByLabelText('Copy')).toBeInTheDocument()
  })
})
