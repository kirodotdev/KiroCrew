/**
 * Copy control on the expanded reasoning block.
 *
 * The block shows its text through a smoothing buffer (`shown`) that trails the
 * raw `content`, so the cases below pin that a press copies the raw whole, in
 * both stream modes and while chunks are still arriving, and that the button
 * reports the outcome the way the chat's other copy buttons do.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'

const copyToClipboard = vi.hoisted(() => vi.fn<(text: string) => Promise<boolean>>())
vi.mock('../utils/clipboard', async (orig) => ({
  ...(await orig<typeof import('../utils/clipboard')>()),
  copyToClipboard,
}))

import ThinkingBlock from '../pages/chat/ThinkingBlock'
import en from '../i18n/locales/en.json'

const toggle = () => screen.getByRole('button', { name: /model reasoning$/i })
const copyButton = () => screen.queryByRole('button', { name: /^Copy/ })
const flush = async () => { await act(async () => { await Promise.resolve() }) }

describe('ThinkingBlock copy button', () => {
  beforeEach(() => {
    localStorage.clear()
    copyToClipboard.mockReset()
    copyToClipboard.mockResolvedValue(true)
  })
  afterEach(() => { vi.useRealTimers() })

  it('is absent while the block is collapsed and present once it is expanded', () => {
    render(<ThinkingBlock content="some reasoning" />)
    expect(copyButton()).toBeNull()

    fireEvent.click(toggle())

    expect(screen.getByRole('button', { name: 'Copy reasoning' })).toBeTruthy()
  })

  it('sits after the toggle as its sibling, never inside it', () => {
    render(<ThinkingBlock content="some reasoning" />)
    fireEvent.click(toggle())

    const copy = screen.getByRole('button', { name: 'Copy reasoning' })
    expect(toggle().contains(copy)).toBe(false)
    expect(toggle().parentElement).toBe(copy.parentElement)
    expect(toggle().compareDocumentPosition(copy) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('names the idle button for the reasoning, not as the message rows\' plain Copy', () => {
    render(<ThinkingBlock content="some reasoning" />)
    fireEvent.click(toggle())

    // The control is the toggle's next sibling, so it is picked by position
    // and not by the label under test.
    const copy = toggle().nextElementSibling as HTMLElement
    const rowsLabel = en.pages.chat.userMessage.copy
    expect(rowsLabel).toBe('Copy')
    expect(copy.getAttribute('aria-label')).toBe('Copy reasoning')
    expect(copy.getAttribute('title')).toBe('Copy reasoning')
    expect(copy.getAttribute('aria-label')).not.toBe(rowsLabel)
    expect(copy.getAttribute('title')).not.toBe(rowsLabel)
  })

  it('copies the whole raw content while the smoothed text still trails it', async () => {
    vi.useFakeTimers()
    const { rerender } = render(<ThinkingBlock content="start" />)
    fireEvent.click(toggle())
    const burst = 'start of a fairly long reasoning chunk that lands in one go\n  with indentation  '
    rerender(<ThinkingBlock content={burst} />)
    const body = screen.getByTestId('thinking-body')
    // Smoothing is still revealing the burst: the screen has not caught up.
    expect(body.textContent!.length).toBeLessThan(burst.length)

    fireEvent.click(screen.getByRole('button', { name: 'Copy reasoning' }))
    await flush()

    expect(copyToClipboard).toHaveBeenCalledTimes(1)
    expect(copyToClipboard).toHaveBeenCalledWith(burst)
  })

  it('copies the whole raw content in immediate mode', async () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ streamMode: 'immediate' }))
    const text = '  first thought\n\nsecond thought  '
    render(<ThinkingBlock content={text} />)
    fireEvent.click(toggle())

    fireEvent.click(screen.getByRole('button', { name: 'Copy reasoning' }))
    await flush()

    expect(copyToClipboard).toHaveBeenCalledWith(text)
  })

  it('shows the copied state and reverts to Copy reasoning afterwards', async () => {
    vi.useFakeTimers()
    render(<ThinkingBlock content="some reasoning" />)
    fireEvent.click(toggle())

    fireEvent.click(screen.getByRole('button', { name: 'Copy reasoning' }))
    await flush()

    expect(screen.getByRole('button', { name: 'Copied' })).toBeTruthy()
    expect(copyButton()).toBeNull()

    act(() => { vi.runOnlyPendingTimers() })

    expect(screen.getByRole('button', { name: 'Copy reasoning' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Copied' })).toBeNull()
  })

  it('shows the failure state when the copy is refused', async () => {
    vi.useFakeTimers()
    copyToClipboard.mockResolvedValue(false)
    render(<ThinkingBlock content="some reasoning" />)
    fireEvent.click(toggle())

    fireEvent.click(screen.getByRole('button', { name: 'Copy reasoning' }))
    await flush()

    expect(screen.getByRole('button', { name: 'Copy failed' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Copied' })).toBeNull()

    act(() => { vi.runOnlyPendingTimers() })

    expect(screen.getByRole('button', { name: 'Copy reasoning' })).toBeTruthy()
  })

  it('shows the failure state when the write rejects', async () => {
    copyToClipboard.mockRejectedValue(new Error('denied'))
    render(<ThinkingBlock content="some reasoning" />)
    fireEvent.click(toggle())

    fireEvent.click(screen.getByRole('button', { name: 'Copy reasoning' }))
    await flush()

    expect(screen.getByRole('button', { name: 'Copy failed' })).toBeTruthy()
  })

  describe('a refused copy is reported through ErrorNotice', () => {
    const NOTICE = 'Copy failed. Select the text and copy it manually.'
    const press = async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Copy reasoning' }))
      await flush()
    }

    it('shows the notice beside the X icon when the write is refused', async () => {
      copyToClipboard.mockResolvedValue(false)
      render(<ThinkingBlock content="some reasoning" />)
      fireEvent.click(toggle())

      await press()

      expect(screen.getByRole('alert').textContent).toContain(NOTICE)
      expect(screen.getByRole('button', { name: 'Copy failed' })).toBeTruthy()
    })

    it('shows the notice when the write rejects', async () => {
      copyToClipboard.mockRejectedValue(new Error('denied'))
      render(<ThinkingBlock content="some reasoning" />)
      fireEvent.click(toggle())

      await press()

      expect(screen.getByRole('alert').textContent).toContain(NOTICE)
      expect(screen.getByRole('button', { name: 'Copy failed' })).toBeTruthy()
    })

    it('keeps the notice after the icon has reverted, until it is dismissed', async () => {
      vi.useFakeTimers()
      copyToClipboard.mockResolvedValue(false)
      render(<ThinkingBlock content="some reasoning" />)
      fireEvent.click(toggle())
      await press()

      act(() => { vi.runOnlyPendingTimers() })

      expect(screen.getByRole('button', { name: 'Copy reasoning' })).toBeTruthy()
      expect(screen.getByRole('alert')).toBeTruthy()

      fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))

      expect(screen.queryByRole('alert')).toBeNull()
    })

    it('is removed by a later successful press', async () => {
      vi.useFakeTimers()
      copyToClipboard.mockResolvedValueOnce(false)
      render(<ThinkingBlock content="some reasoning" />)
      fireEvent.click(toggle())
      await press()
      expect(screen.getByRole('alert')).toBeTruthy()
      act(() => { vi.runOnlyPendingTimers() })

      await press()

      expect(screen.queryByRole('alert')).toBeNull()
      expect(screen.getByRole('button', { name: 'Copied' })).toBeTruthy()
    })

    it('never shows the notice for a successful press', async () => {
      render(<ThinkingBlock content="some reasoning" />)
      fireEvent.click(toggle())

      await press()

      expect(screen.queryByRole('alert')).toBeNull()
    })
  })

  it('does not collapse the block and leaves the toggle attributes alone', async () => {
    render(<ThinkingBlock content="some reasoning" />)
    fireEvent.click(toggle())
    const before = toggle().getAttribute('aria-label')

    fireEvent.click(screen.getByRole('button', { name: 'Copy reasoning' }))
    await flush()

    expect(toggle().getAttribute('aria-expanded')).toBe('true')
    expect(toggle().getAttribute('aria-label')).toBe(before)
    expect(screen.getByTestId('thinking-body')).toBeTruthy()
  })

  it('is reached by Tab after the toggle and copies on Enter', async () => {
    const { default: userEvent } = await import('@testing-library/user-event')
    const user = userEvent.setup()
    render(<ThinkingBlock content="keyboard text" />)
    fireEvent.click(toggle())

    toggle().focus()
    await user.tab()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Copy reasoning' }))

    await user.keyboard('{Enter}')
    await flush()

    expect(copyToClipboard).toHaveBeenCalledWith('keyboard text')
  })

  it('copies on Space as well', async () => {
    const { default: userEvent } = await import('@testing-library/user-event')
    const user = userEvent.setup()
    render(<ThinkingBlock content="space text" />)
    fireEvent.click(toggle())

    screen.getByRole('button', { name: 'Copy reasoning' }).focus()
    await user.keyboard(' ')
    await flush()

    expect(copyToClipboard).toHaveBeenCalledWith('space text')
  })
})
