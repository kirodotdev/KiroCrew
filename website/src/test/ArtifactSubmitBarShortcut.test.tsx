import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { SubmitBar } from '../components/ArtifactSubmitBar'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { elementOnScreen } from '../hooks/paneVisibility'
import { IS_MAC, SHORTCUTS_ENABLED_EVENT, SHORTCUTS_ENABLED_KEY } from '../hooks/useKeyboardShortcuts'
import '../i18n'

// happy-dom has no layout, so the submit chord's hit test of its list is
// stubbed: on screen, unless a test draws something over the list.
vi.mock('../hooks/paneVisibility', async importOriginal => ({ ...(await importOriginal<typeof import('../hooks/paneVisibility')>()), elementOnScreen: vi.fn(() => true) }))

// The artifact submit bar answers the same chord as the file viewer's Submit
// All (`useSubmitCommentsChord`), so one key sends pending comments wherever
// they are collected. Which keydowns the chord leaves alone is the shared
// predicate's, pinned in CommentListSubmitShortcut.test.tsx.

const mod = IS_MAC ? { metaKey: true } : { ctrlKey: true }
const CAPS = IS_MAC ? '\u2318\u23ce' : 'Ctrl+Enter'

function renderBar(props: Partial<React.ComponentProps<typeof SubmitBar>> = {}) {
  const onSubmit = vi.fn()
  const view = render(<SubmitBar count={2} submitting={false} onSubmit={onSubmit} shortcut {...props} />)
  return { onSubmit, ...view }
}

/** True when a listener claimed the keystroke. */
function press(target: EventTarget = document.body, init: KeyboardEventInit = {}): boolean {
  let claimed = false
  act(() => {
    claimed = !target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', cancelable: true, bubbles: true, composed: true, ...mod, ...init }))
  })
  return claimed
}

// By its text: offline, the button's accessible name carries the offline reason.
const submitButton = () => screen.getByText('Submit').closest('button')!

beforeEach(() => {
  vi.mocked(elementOnScreen).mockReturnValue(true)
  vi.useFakeTimers()
  localStorage.clear()
})
afterEach(() => { vi.useRealTimers() })

describe('SubmitBar submit chord', () => {
  it('sends the batch once from a keystroke that starts outside any field', () => {
    const { onSubmit } = renderBar()
    expect(press()).toBe(true)
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onSubmit).toHaveBeenCalledWith(undefined)
  })

  it('sends the open overall instruction, from inside its own box', () => {
    const { onSubmit } = renderBar()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const box = screen.getByLabelText('Overall instruction')
    fireEvent.change(box, { target: { value: 'make it shorter' } })
    expect(press(box)).toBe(true)
    expect(onSubmit).toHaveBeenCalledWith('make it shorter')
  })

  it('keeps Submit focused while busy and retries an undelivered send with Enter', async () => {
    vi.useRealTimers()
    const user = userEvent.setup()
    let deliver!: (value: boolean) => void
    const delivery = new Promise<boolean>(resolve => { deliver = resolve })
    const onSubmit = vi.fn().mockReturnValueOnce(delivery).mockReturnValue(false)
    const props = { count: 2, submitting: false, onSubmit, shortcut: true }
    const { rerender } = renderBar(props)
    const button = submitButton()
    button.focus()
    await user.keyboard('{Enter}')
    expect(onSubmit).toHaveBeenCalledTimes(1)

    rerender(<SubmitBar {...props} submitting />)
    expect(button).toHaveFocus()
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'true')
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).not.toHaveAttribute('aria-keyshortcuts')
    expect(screen.queryByText(`${CAPS} to send`)).toBeNull()
    await user.keyboard('{Enter} ')
    await user.click(button)
    expect(press(button)).toBe(true)
    expect(press()).toBe(true)
    expect(onSubmit).toHaveBeenCalledTimes(1)

    await act(async () => { deliver(false); await delivery })
    rerender(<SubmitBar {...props} submitting={false} />)
    expect(submitButton()).toBe(button)
    expect(button).toHaveFocus()
    expect(button).not.toHaveAttribute('aria-busy')
    expect(button).toHaveAttribute('aria-disabled', 'false')
    await user.keyboard('{Enter}')
    expect(onSubmit).toHaveBeenCalledTimes(2)

    rerender(<SubmitBar {...props} submitting connected={false} />)
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', 'Gateway offline — reconnect to submit comments')
    expect(press()).toBe(true)
    fireEvent.click(button)
    expect(onSubmit).toHaveBeenCalledTimes(2)
  })

  it('answers on its own Submit button', () => {
    const { onSubmit } = renderBar()
    expect(press(submitButton())).toBe(true)
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })

  it('names the chord in a line under the pending count, stacked or not', () => {
    const label = () => screen.getByText('2 comments to send to this chat')
    const inline = renderBar()
    expect(screen.getByText(`${CAPS} to send`).parentElement).toBe(label().parentElement)
    inline.unmount()
    renderBar({ stacked: true })
    expect(label().nextElementSibling).toHaveTextContent(`${CAPS} to send`)
  })

  it('sends the open overall instruction when the key starts on the page', () => {
    const { onSubmit } = renderBar()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'keep the tone friendly' } })
    expect(press()).toBe(true)
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onSubmit).toHaveBeenCalledWith('keep the tone friendly')
  })

  it('names the chord to assistive technology, and shows no tooltip that repeats the line', () => {
    renderBar()
    expect(submitButton()).toHaveAttribute('aria-keyshortcuts', IS_MAC ? 'Meta+Enter' : 'Control+Enter')
    expect(submitButton()).not.toHaveAttribute('title')
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    fireEvent.mouseEnter(submitButton())
    fireEvent.mouseEnter(submitButton().parentElement as HTMLElement)
    act(() => { vi.advanceTimersByTime(2000) })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('stays silent for a bar that is not the one on screen', () => {
    const { onSubmit } = renderBar({ shortcut: false })
    expect(press()).toBe(false)
    expect(onSubmit).not.toHaveBeenCalled()
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(submitButton()).not.toHaveAttribute('aria-keyshortcuts')
    expect(screen.queryByText(/^\S+ to send$/)).toBeNull()
  })

  it('a Submit something is drawn over is not pressed, from the page or from itself, and is once uncovered', () => {
    const { onSubmit } = renderBar()
    vi.mocked(elementOnScreen).mockReturnValue(false)
    try {
      expect(press()).toBe(false)
      expect(press(submitButton())).toBe(true)
      expect(onSubmit).not.toHaveBeenCalled()
    } finally {
      vi.mocked(elementOnScreen).mockReturnValue(true)
    }
    expect(press()).toBe(true)
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })

  it('hands a refused instruction back without taking the focus from Submit', async () => {
    const onSubmit = vi.fn(() => false)
    renderBar({ onSubmit })
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const instruction = screen.getByLabelText('Overall instruction')
    fireEvent.change(instruction, { target: { value: 'make it shorter' } })
    instruction.focus()
    await act(async () => { press(instruction) })
    expect(onSubmit).toHaveBeenCalledExactlyOnceWith('make it shorter')
    expect(screen.getByLabelText('Overall instruction')).toHaveValue('make it shorter')
    expect(submitButton()).toHaveFocus()
  })

  it('stays silent behind another Crew', () => {
    const onSubmit = vi.fn()
    render(<LocalOverlayRoot hidden><SubmitBar count={2} submitting={false} onSubmit={onSubmit} shortcut /></LocalOverlayRoot>)
    expect(press()).toBe(false)
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it.each(['overall instruction', 'page'])('leaves an unlatched IME processing key alone on the %s', target => {
    const { onSubmit } = renderBar()
    fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
    const box = screen.getByLabelText('Overall instruction')
    fireEvent.change(box, { target: { value: 'keep this instruction' } })
    if (target === 'page') act(() => { box.blur() })
    expect(press(target === 'page' ? document.body : box, { keyCode: 229, isComposing: false })).toBe(false)
    expect(onSubmit).not.toHaveBeenCalled()
    expect(box).toHaveValue('keep this instruction')
    expect(press(target === 'page' ? document.body : box)).toBe(true)
    expect(onSubmit).toHaveBeenCalledWith('keep this instruction')
  })

  it.each(['offline', 'mid-send'])('hides and restores every shortcut advertisement while %s without remounting', state => {
    const { onSubmit, rerender } = renderBar()
    const button = submitButton()
    const expectAdvertised = () => {
      expect(submitButton()).toHaveAttribute('aria-keyshortcuts', IS_MAC ? 'Meta+Enter' : 'Control+Enter')
      expect(screen.getByText(`${CAPS} to send`)).toBeInTheDocument()
    }
    expectAdvertised()
    rerender(<SubmitBar count={2} submitting={state === 'mid-send'} connected={state !== 'offline'} onSubmit={onSubmit} shortcut />)
    expect(submitButton().disabled).toBe(state === 'offline')
    if (state === 'mid-send') expect(submitButton()).toHaveAttribute('aria-disabled', 'true')
    expect(submitButton()).not.toHaveAttribute('aria-keyshortcuts')
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText(`${CAPS} to send`)).toBeNull()
    expect(press()).toBe(true)
    expect(onSubmit).not.toHaveBeenCalled()
    rerender(<SubmitBar count={2} submitting={false} onSubmit={onSubmit} shortcut />)
    expect(submitButton()).toBe(button)
    expectAdvertised()
    expect(press()).toBe(true)
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })

  it('claims the key and sends nothing while offline or while a send is in flight', () => {
    const offline = renderBar({ connected: false })
    expect(press()).toBe(true)
    expect(offline.onSubmit).not.toHaveBeenCalled()
    expect(submitButton()).toHaveAttribute('title', 'Gateway offline — reconnect to submit comments')
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText(/^\S+ to send$/)).toBeNull()
    offline.unmount()
    const busy = renderBar({ submitting: true })
    expect(press()).toBe(true)
    expect(busy.onSubmit).not.toHaveBeenCalled()
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText(/^\S+ to send$/)).toBeNull()
  })

  it('goes quiet, and stops naming the chord, when shortcuts are turned off', () => {
    const { onSubmit } = renderBar()
    act(() => {
      localStorage.setItem(SHORTCUTS_ENABLED_KEY, '0')
      window.dispatchEvent(new Event(SHORTCUTS_ENABLED_EVENT))
    })
    expect(press()).toBe(false)
    expect(onSubmit).not.toHaveBeenCalled()
    expect(submitButton()).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText(/^\S+ to send$/)).toBeNull()
  })

  it('has nothing to answer with no comment to send', () => {
    const { onSubmit } = renderBar({ count: 0 })
    expect(press()).toBe(false)
    expect(onSubmit).not.toHaveBeenCalled()
  })
})
