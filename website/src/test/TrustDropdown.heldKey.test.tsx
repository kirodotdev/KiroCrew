// A held Enter is one press. The browser clicks a focused button again on each
// key repeat, and Radix clicks a focused menu row again on each repeat too, so
// a key held past CONFIRM_DEAD_TIME_MS would arm All tools and then confirm it
// from one press. Each all-tools control drops a repeat and waits for a fresh
// press.
//
// The real Radix menu, not the test mock: the mock has no Enter-to-select.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import TrustDropdown from '../components/TrustDropdown'
import { passConfirmDeadTime, rowLabel } from './approvalCardFixtures'

const btnClass = 'px-2 py-1 rounded text-sm'
const CONFIRM = 'Click again to confirm — every tool runs without asking'

/** Open the real Radix menu as a mouse press does. */
async function openMenu(): Promise<void> {
  fireEvent.pointerDown(screen.getByRole('button', { name: 'Trust' }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
}

const allToolsRow = () => screen.getAllByRole('menuitem').find(b => /^(All tools|Trust all tools|Click again to confirm)/.test(rowLabel(b)))!

describe('All tools under a held Enter', () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks() })

  it('the lone all-tools control arms on a held Enter and grants nothing until a fresh press', async () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} timedGrants className={btnClass} onAction={onAction} />)
    const lone = screen.getByRole('button', { name: 'Trust all tools until this chat ends' })
    lone.focus()
    // A pinned clock: every read below goes through the spy.
    let now = Date.UTC(2026, 0, 1)
    vi.spyOn(Date, 'now').mockImplementation(() => now)
    // Each repeat lands 400ms after the last: the third is past the dead time.
    const user = userEvent.setup({ delay: 400, advanceTimers: ms => { now += ms } })
    await user.keyboard('{Enter>3}')
    expect(onAction).not.toHaveBeenCalled()
    expect(lone).toHaveTextContent(CONFIRM)
    await user.keyboard('{Enter}')
    expect(onAction).toHaveBeenCalledWith('trust')
  })

  it('the timed menu\'s All tools row grants nothing on a held Enter until a fresh press', async () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell timedGrants className={btnClass} onAction={onAction} />)
    await openMenu()
    fireEvent.keyDown(allToolsRow(), { key: 'Enter' })
    passConfirmDeadTime()
    fireEvent.keyDown(allToolsRow(), { key: 'Enter', repeat: true })
    expect(onAction).not.toHaveBeenCalled()
    expect(rowLabel(allToolsRow())).toBe(CONFIRM)
    fireEvent.keyDown(allToolsRow(), { key: 'Enter' })
    expect(onAction).toHaveBeenCalledWith('trust')
  })

  it('the plain menu\'s confirming All tools row grants nothing on a held Enter until a fresh press', async () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="ls /tmp" baseCommand="ls" isShell confirmTrustAll className={btnClass} onAction={onAction} />)
    await openMenu()
    fireEvent.keyDown(allToolsRow(), { key: 'Enter' })
    passConfirmDeadTime()
    fireEvent.keyDown(allToolsRow(), { key: 'Enter', repeat: true })
    expect(onAction).not.toHaveBeenCalled()
    fireEvent.keyDown(allToolsRow(), { key: 'Enter' })
    expect(onAction).toHaveBeenCalledWith('trust')
  })
})
