import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock('../api/client', () => ({
  api: {
    chatMode: vi.fn().mockResolvedValue({}),
    chatSlotApproveForMe: vi.fn().mockResolvedValue({ ok: true, approve_for_me: true }),
  },
}))

import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { ApiError } from '../api/apiError'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import ApprovalModePicker from '../components/ApprovalModePicker'
import { createTestStore } from './helpers'
import { api } from '../api/client'
import { slotApprovalMode } from '../utils/slotApprovalMode'
import en from '../i18n/locales/en.json'
import enManual from '../i18n/locales/en.manual.json'

/** The mode rows: the menu's other items are its links and notices. */
const modeRows = () => screen.getAllByRole('menuitem').filter(i => i.dataset.testid?.startsWith('approval-mode-row-'))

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
    const texts = modeRows().map(i => i.textContent || '')
    expect(texts.length).toBeGreaterThan(0)
    expect(texts.some(t => t.includes('Approve for me'))).toBe(false)
  })

  it('places the row past Reads and before Trust, with its short line', () => {
    renderPicker('normal', false)
    fireEvent.click(screen.getByLabelText('Approval mode: Normal'))
    const rows = modeRows()
    const at = (name: string) => rows.findIndex(r => r.querySelector('.font-medium')?.textContent === name)
    const row = rows[at('Approve for me')]
    expect(row).toHaveTextContent('Approve for meApproves routine actions. When unsure, asks or refuses.')
    expect(at('Approve for me')).toBeGreaterThan(at('Reads'))
    expect(at('Approve for me')).toBeLessThan(at('Trust'))
    // Its icon is plain in the list, like the others, centred against both lines.
    const content = row.firstElementChild as HTMLElement
    expect((content.firstElementChild as HTMLElement).className).not.toContain('text-warn')
    expect(content.className).toContain('items-center')
  })

  it('keeps Approve for me in its own color on the footer trigger', () => {
    renderPicker('approve_for_me', true)
    const trigger = screen.getByLabelText('Approval mode: Approve for me')
    expect((trigger.firstElementChild as HTMLElement).className).toContain('text-warn')
  })

  it('names no engine in any of the picker\'s strings', () => {
    const strings = { ...en.components.approvalModePicker, ...enManual.components.approvalModePicker }
    expect(Object.keys(strings).length).toBeGreaterThan(20)
    for (const [key, value] of Object.entries(strings)) expect(`${key}: ${value}`).not.toMatch(/\bKAS\b/)
    expect(strings.approve_for_me_line).not.toContain('Kiro Agent')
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
