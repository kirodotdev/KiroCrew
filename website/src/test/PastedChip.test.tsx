import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, act } from '@testing-library/react'
import PastedChip from '../components/PastedChip'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { PASTE_MARKDOWN_MAX_CHARS } from '../components/pastePreviewConstants'
import { i18next } from '../i18n/all'
import type { PasteBlock } from '../utils/pasteTokens'
import { fenceCodePaste } from '../components/composerCodePaste'
import { PYTHON_PASTE } from './codePasteSamples'

// Mock isTouchDevice — mirror ChatInput.test.tsx pattern.
const touchEnv = vi.hoisted(() => ({ touch: false }))
vi.mock('../utils/isTouchDevice', () => ({ isTouchDevice: () => touchEnv.touch }))

const block: PasteBlock = {
  id: 'abc',
  seq: 1,
  lines: 42,
  content: 'line one\nline two\nUNIQUE_CONTENT_MARKER',
}

afterEach(() => { cleanup(); touchEnv.touch = false })

/** A lower Escape layer, as the sidebar flyout registers one (issue #25202). */
function FlyoutBelow({ log }: { log: string[] }) {
  useEscapeLayer(true, () => { log.push('flyout'); return 'take' }, ESCAPE_PRIORITY.flyout)
  return null
}

describe('PastedChip', () => {
  it('renders the collapsed label with line count', () => {
    render(<PastedChip block={block} />)
    expect(screen.getByText(/Paste #1 · 42 lines/)).toBeInTheDocument()
  })

  it('starts collapsed: aria-expanded is false and content is hidden', () => {
    render(<PastedChip block={block} />)
    const btn = screen.getByRole('button')
    expect(btn).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText(/UNIQUE_CONTENT_MARKER/)).not.toBeInTheDocument()
  })

  it('expands on click: flips aria-expanded and reveals content', () => {
    render(<PastedChip block={block} />)
    const btn = screen.getByRole('button')
    fireEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText(/UNIQUE_CONTENT_MARKER/)).toBeInTheDocument()
  })

  it('renders an expanded paste as markdown, as the rest of a sent message', () => {
    const md = '| Step | Result |\n| --- | --- |\n| paste | chip |\n\n- first item\n- second item\n\n```\nconst x = 1\n```'
    const { container } = render(<PastedChip block={{ ...block, content: md }} />)
    fireEvent.click(screen.getByRole('button'))
    expect(container.querySelector('table')).not.toBeNull()
    expect(screen.getByRole('columnheader', { name: 'Step' })).toBeInTheDocument()
    expect(container.querySelectorAll('li')).toHaveLength(2)
    expect(screen.getByText('const x = 1')).toBeInTheDocument()
    expect(screen.queryByText(/\| Step \|/)).not.toBeInTheDocument()
  })

  it('renders an expanded code paste as a code block labelled with its language', async () => {
    render(<PastedChip block={{ ...block, lines: 14, content: fenceCodePaste(PYTHON_PASTE) ?? '' }} />)
    fireEvent.click(screen.getByRole('button'))
    expect(await screen.findByRole('region', { name: 'python code' })).toBeInTheDocument()
  })

  it('keeps a paste past the markdown cap as plain text', () => {
    const huge = '| a |\n| - |\n' + 'x'.repeat(PASTE_MARKDOWN_MAX_CHARS)
    const { container } = render(<PastedChip block={{ ...block, content: huge }} />)
    fireEvent.click(screen.getByRole('button'))
    expect(screen.getByTestId('pasted-chip-raw')).toBeInTheDocument()
    expect(container.querySelector('table')).toBeNull()
  })

  it('collapses again on a second click', async () => {
    render(<PastedChip block={block} />)
    const btn = screen.getByRole('button')
    fireEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'false')
    await waitFor(() =>
      expect(screen.queryByText(/UNIQUE_CONTENT_MARKER/)).not.toBeInTheDocument(),
    )
  })

  it('uses singular "line" for a single-line paste', () => {
    cleanup()
    render(<PastedChip block={{ ...block, lines: 1 }} />)
    expect(screen.getByText(/Paste #1 · 1 line\b/)).toBeInTheDocument()
    expect(screen.getByRole('button')).toHaveAttribute('aria-label', 'Expand pasted 1 line')
  })

  it('exposes an accessible expand/collapse label', () => {
    render(<PastedChip block={block} />)
    const btn = screen.getByRole('button')
    expect(btn).toHaveAttribute('aria-label', 'Expand pasted 42 lines')
    fireEvent.click(btn)
    expect(btn).toHaveAttribute('aria-label', 'Collapse pasted 42 lines')
  })
})

describe('PastedChip hover preview', () => {
  const longBlock: PasteBlock = {
    id: 'long',
    seq: 2,
    lines: 20,
    content: Array.from({ length: 20 }, (_, i) => `preview line ${i + 1}`).join('\n'),
  }

  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  const hover = (btn: HTMLElement) => {
    fireEvent.mouseEnter(btn)
    act(() => { vi.advanceTimersByTime(350) })
  }

  it('shows a preview after hovering the collapsed chip past the dwell delay', () => {
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    fireEvent.mouseEnter(btn)
    // Before the dwell delay elapses, nothing shows (no flicker on pass-through).
    expect(screen.queryByTestId('paste-preview-2')).not.toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(350) })
    expect(screen.getByTestId('paste-preview-2')).toBeInTheDocument()
    expect(screen.getByText('preview line 1')).toBeInTheDocument()
  })

  it('caps the preview and shows a "+N more lines" footer for long pastes', () => {
    render(<PastedChip block={longBlock} />)
    hover(screen.getByRole('button'))
    const panel = screen.getByTestId('paste-preview-2')
    expect(panel.textContent).toContain('preview line 12')
    expect(panel.textContent).not.toContain('preview line 13')
    expect(panel.textContent).toContain('8 more lines')
  })

  it('shows the full content without a footer when under the cap', () => {
    render(<PastedChip block={{ ...longBlock, content: 'a\nb\nc', lines: 3 }} />)
    hover(screen.getByRole('button'))
    const panel = screen.getByTestId('paste-preview-2')
    expect(panel.textContent).toContain('c')
    expect(panel.textContent).not.toContain('more line')
  })

  it('names no composer gestures in a sent-bubble preview', () => {
    render(<PastedChip block={longBlock} />)
    hover(screen.getByRole('button'))
    expect(screen.queryByTestId('paste-preview-2-hint')).toBeNull()
    expect(screen.getByTestId('paste-preview-2').textContent).not.toContain('Backspace')
  })

  it('dismisses the preview on mouse leave', async () => {
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    hover(btn)
    expect(screen.getByTestId('paste-preview-2')).toBeInTheDocument()
    fireEvent.mouseLeave(btn)
    vi.useRealTimers()
    await waitFor(() => expect(screen.queryByTestId('paste-preview-2')).not.toBeInTheDocument())
  })

  it('opens on keyboard focus for accessibility', () => {
    render(<PastedChip block={longBlock} />)
    fireEvent.focus(screen.getByRole('button'))
    act(() => { vi.advanceTimersByTime(350) })
    expect(screen.getByTestId('paste-preview-2')).toBeInTheDocument()
  })

  it('never shows the preview while the block is expanded', () => {
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    fireEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'true')
    fireEvent.mouseEnter(btn)
    act(() => { vi.advanceTimersByTime(350) })
    expect(screen.queryByTestId('paste-preview-2')).not.toBeInTheDocument()
  })

  it('clicking to expand cancels a pending preview', () => {
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    fireEvent.mouseEnter(btn)
    fireEvent.click(btn) // expand before the dwell timer fires
    act(() => { vi.advanceTimersByTime(350) })
    expect(screen.queryByTestId('paste-preview-2')).not.toBeInTheDocument()
  })

  it('does NOT open the preview on touch devices', () => {
    touchEnv.touch = true
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    fireEvent.mouseEnter(btn)
    act(() => { vi.advanceTimersByTime(350) })
    expect(screen.queryByTestId('paste-preview-2')).not.toBeInTheDocument()
    // Focus should also not open it
    fireEvent.focus(btn)
    act(() => { vi.advanceTimersByTime(350) })
    expect(screen.queryByTestId('paste-preview-2')).not.toBeInTheDocument()
  })

  it('dismisses the preview on Escape key', () => {
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    hover(btn)
    expect(btn).toHaveAttribute('aria-describedby')
    act(() => { document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })) })
    expect(btn).not.toHaveAttribute('aria-describedby')
  })

  it('one Escape closes only the preview over a lower layer; the next reaches it', () => {
    const log: string[] = []
    render(<FlyoutBelow log={log} />)
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    hover(btn)
    expect(btn).toHaveAttribute('aria-describedby')
    act(() => { fireEvent.keyDown(document.body, { key: 'Escape' }) })
    expect(btn).not.toHaveAttribute('aria-describedby')
    expect(log).toEqual([])
    act(() => { fireEvent.keyDown(document.body, { key: 'Escape' }) })
    expect(log).toEqual(['flyout'])
  })

  it('dismisses the preview on pointerdown outside', () => {
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    hover(btn)
    expect(btn).toHaveAttribute('aria-describedby')
    act(() => { document.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })) })
    expect(btn).not.toHaveAttribute('aria-describedby')
  })

  it('sets aria-describedby on trigger when preview is open', () => {
    render(<PastedChip block={longBlock} />)
    const btn = screen.getByRole('button')
    expect(btn).not.toHaveAttribute('aria-describedby')
    hover(btn)
    const panel = screen.getByTestId('paste-preview-2')
    expect(btn).toHaveAttribute('aria-describedby', panel.id)
  })
})

describe('PastedChip: localized name', () => {
  it('names the chip in the active language with a plural line count', async () => {
    const previous = i18next.language
    await i18next.changeLanguage('de')
    try {
      render(<PastedChip block={block} />)
      expect(screen.getByRole('button')).toHaveAttribute('aria-label', '42 eingefügte Zeilen ausklappen')
      cleanup()
      render(<PastedChip block={{ ...block, lines: 1 }} />)
      expect(screen.getByRole('button')).toHaveAttribute('aria-label', '1 eingefügte Zeile ausklappen')
    } finally {
      await i18next.changeLanguage(previous)
    }
  })
})
