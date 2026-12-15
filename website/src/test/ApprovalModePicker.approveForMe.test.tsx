import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock('../api/client', () => ({
  api: {
    chatMode: vi.fn().mockResolvedValue({}),
    chatSlotApproveForMe: vi.fn().mockResolvedValue({ ok: true, approve_for_me: true }),
  },
}))

import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { ApiError } from '../api/apiError'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import ApprovalModePicker from '../components/ApprovalModePicker'
import { createTestStore } from './helpers'
import { api } from '../api/client'
import { slotApprovalMode } from '../utils/slotApprovalMode'
import en from '../i18n/locales/en.json'
import enManual from '../i18n/locales/en.manual.json'

function renderPicker(mode: string, approveForMe?: boolean) {
  render(
    <Provider store={createTestStore()}>
      <MemoryRouter>
        <ApprovalModePicker mode={mode} slotKey="dashboard:1" approveForMe={approveForMe} />
      </MemoryRouter>
    </Provider>,
  )
}

describe('ApprovalModePicker: Approve for me', () => {
  beforeEach(() => {
    vi.mocked(api.chatMode).mockClear()
    vi.mocked(api.chatSlotApproveForMe).mockClear()
  })

  it('offers no Approve for me row while the session offers no such option', () => {
    renderPicker('normal')
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const texts = screen.getAllByRole('menuitem').map(i => i.textContent || '')
    expect(texts.length).toBeGreaterThan(0)
    expect(texts.some(t => t.includes('Approve for me'))).toBe(false)
  })

  it('describes the row as approving routine commands and file edits in this chat, and still asking', () => {
    renderPicker('normal', false)
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const rows = screen.getAllByRole('menuitem')
    const row = rows.find(i => i.textContent === 'Approve for me')
    expect(row).toBeDefined()
    // Placed past Reads and before Trust, by how much it lets through.
    const reads = screen.getByRole('menuitem', { name: 'Reads' })
    const trust = screen.getByRole('menuitem', { name: 'Trust' })
    const index = rows.indexOf(row as HTMLElement)
    expect(index).toBeGreaterThan(rows.indexOf(reads))
    expect(index).toBeLessThan(rows.indexOf(trust))
    // The description is off the row, in the element the row is described by.
    const desc = document.getElementById((row as HTMLElement).getAttribute('aria-describedby') ?? '')?.textContent ?? ''
    expect(desc).toContain('In this chat')
    expect(desc).toContain('routine commands and file edits')
    expect(desc).toContain('It asks when')
  })

  it('names no engine in any of the picker\'s strings', () => {
    const strings = { ...en.components.approvalModePicker, ...enManual.components.approvalModePicker }
    expect(Object.keys(strings).length).toBeGreaterThan(30)
    for (const [key, value] of Object.entries(strings)) expect(`${key}: ${value}`).not.toMatch(/\bKAS\b/)
    expect(strings.approve_for_me_desc).not.toContain('Kiro Agent')
  })

  it('lists every caveat in the row\'s bubble, which keyboard focus on the row opens', () => {
    renderPicker('normal', false)
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const rows = screen.getAllByRole('menuitem')
    // Every row is a mode with its own info mark: the caveats have no row of their own.
    for (const each of rows) expect(within(each).getByTestId('approval-mode-info')).toBeInTheDocument()
    const row = rows.find(i => i.textContent === 'Approve for me') as HTMLElement
    const next = rows[rows.indexOf(row) + 1]
    expect(screen.queryByRole('tooltip')).toBeNull()
    // The stub's rows are plain elements; Radix's take focus.
    row.tabIndex = -1
    act(() => { row.focus() })
    const bubble = screen.getByRole('tooltip')
    const bubbleItems = within(bubble).getAllByRole('listitem')
    expect(bubbleItems.length).toBeGreaterThan(0)
    // A screen reader gets the same lines with the row, bubble or no bubble.
    const described = document.getElementById(row.getAttribute('aria-describedby') ?? '') as HTMLElement
    const describedItems = within(described).getAllByRole('listitem', { hidden: true })
    expect(describedItems.length).toBeGreaterThan(0)
    expect(describedItems).toHaveLength(bubbleItems.length)
    expect(described.textContent).toBe(bubble.textContent)
    const text = bubble.textContent || ''
    expect(text).toContain('Kiro Crew first checks each action Kiro Agent wants to approve for you: risky commands, sensitive files, your approval rules and hooks')
    expect(text).toContain('always-allow rules or a preset allow still run without Kiro Crew asking')
    expect(text).toContain('If a check says no, the action is blocked or you are asked')
    expect(text).not.toContain('usual approval card')
    expect(text).toContain('Blocked by Kiro Agent')
    expect(text).toContain('a channel, a schedule or anyone but you')
    expect(text).toContain('recorded in the security log')
    expect(text).not.toMatch(/every action|KAS/)
    expect(text).not.toMatch(/PreToolUse|governance/)
    // Only this row carries the list.
    act(() => { row.blur() })
    next.tabIndex = -1
    act(() => { next.focus() })
    expect(within(screen.getByRole('tooltip')).queryByRole('listitem')).toBeNull()
  })

  it('picking it writes the session option, not the approval mode', () => {
    renderPicker('normal', false)
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const row = screen.getAllByRole('menuitem').find(i => (i.textContent || '').includes('Approve for me'))!
    fireEvent.click(row)
    expect(api.chatSlotApproveForMe).toHaveBeenCalledWith('dashboard:1', true)
    expect(api.chatMode).not.toHaveBeenCalled()
  })

  it('says why turning it on failed, in words with a next step', async () => {
    vi.mocked(api.chatSlotApproveForMe).mockRejectedValueOnce(
      new ApiError(409, 'a turn is in flight', JSON.stringify({ code: 'turn_in_flight' })),
    )
    renderPicker('normal', false)
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    fireEvent.click(screen.getAllByRole('menuitem').find(i => (i.textContent || '').includes('Approve for me'))!)
    await waitFor(() => expect(screen.getAllByText('Wait for the current reply to finish, then pick Approve for me again.').length).toBeGreaterThan(0))
    expect(screen.queryByText('a turn is in flight')).toBeNull()
  })

  it('names the chat kind it is not offered on, and falls back for anything else', async () => {
    vi.mocked(api.chatSlotApproveForMe).mockRejectedValueOnce(
      new ApiError(409, 'x', JSON.stringify({ code: 'approve_for_me_not_owners' })),
    )
    renderPicker('normal', false)
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    fireEvent.click(screen.getAllByRole('menuitem').find(i => (i.textContent || '').includes('Approve for me'))!)
    await waitFor(() => expect(screen.getAllByText(/only in a chat you drive from here/).length).toBeGreaterThan(0))
  })

  it('reads as the mode only when no Trust, Reads or YOLO holds the slot', () => {
    expect(slotApprovalMode(undefined, undefined, true)).toBe('approve_for_me')
    expect(slotApprovalMode(undefined, { trust: true, trust_scope: '', trust_reads: false }, true)).toBe('trust')
    expect(slotApprovalMode('yolo', undefined, true)).toBe('yolo')
    expect(slotApprovalMode(undefined, undefined, false)).toBe('normal')
  })
})
