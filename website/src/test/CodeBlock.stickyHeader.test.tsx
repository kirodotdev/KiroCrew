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

import { CodeBlock } from '../components/CodeBlock'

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
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const h = this.classList.contains('pierre-surface') ? 900 : 0
      return { height: h, width: 0, top: 0, left: 0, right: 0, bottom: h, x: 0, y: 0, toJSON() {} } as DOMRect
    }
  })
  afterEach(() => {
    HTMLElement.prototype.getBoundingClientRect = originalGetBoundingClientRect
  })

  it('draws each action once on a tall block, in the sticky header above the code', () => {
    const { container } = render(
      <CodeBlock code="const x = 1" lang="ts" complete headerActions={<button aria-label="Edit code">edit</button>} />,
    )
    expect(screen.getAllByLabelText('Copy')).toHaveLength(1)
    expect(screen.getAllByLabelText('Edit code')).toHaveLength(1)
    const block = container.querySelector('.code-block')!
    const header = block.firstElementChild as HTMLElement
    expect(header).toContainElement(screen.getByLabelText('Copy'))
    expect(header).toContainElement(screen.getByLabelText('Edit code'))
    expect(header.className).toContain('sticky')
    // `overflow-hidden` would make the block its own scroll container, and the
    // header would stick to the block instead of to the page's scroller.
    expect(block.className).toContain('overflow-clip')
    expect(block.className).not.toContain('overflow-hidden')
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
