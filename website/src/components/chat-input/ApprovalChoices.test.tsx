/**
 * The row of answers to a tool approval, drawn away from the chat's card: the
 * same choices in the same order, and the same request answered. What each
 * choice sends and grants is pinned on the card (`ChatInput.approval*.test.tsx`).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { NATIVE, barControls, openTrust, passConfirmDeadTime, rowLabel, stateWithApproval } from '../../test/approvalCardFixtures'
import { useAppDispatch } from '../../store'
import { useToolApproval } from './approval'
import { ApprovalChoices, type ApprovalButtonLook } from './ApprovalChoices'

const decideApproval = vi.hoisted(() => vi.fn())
const approveChatSlot = vi.hoisted(() => vi.fn())
vi.mock('../../api/client', () => ({
  api: { decideApproval, approveChatSlot },
  ApiError: class ApiError extends Error {},
}))
vi.mock('@radix-ui/react-dropdown-menu', async () => await import('../../test/__mocks__/@radix-ui/react-dropdown-menu'))

function Row({ held, look, trustInMenu }: { held?: boolean; look?: ApprovalButtonLook; trustInMenu?: boolean }) {
  const approval = useToolApproval({ slotId: 'slot-1', slotApprovalChrome: true, dispatch: useAppDispatch() })
  return <div data-approval-actions><ApprovalChoices approval={approval} activeSlot="slot-1" held={held} heldId="why" look={look} trustInMenu={trustInMenu} /></div>
}
const draw = (meta: Record<string, unknown> = {}, held?: boolean, look?: ApprovalButtonLook, trustInMenu?: boolean) => {
  const state = stateWithApproval()
  Object.assign(state.chat!.messages[1].meta!, meta)
  return renderWithProviders(<Row held={held} look={look} trustInMenu={trustInMenu} />, { store: createTestStore(state) })
}

describe('ApprovalChoices', () => {
  beforeEach(() => { for (const f of [decideApproval, approveChatSlot]) f.mockReset().mockResolvedValue({}) })

  it('offers Reject, Trust and Allow once, in that order', () => {
    draw()
    expect(barControls()).toEqual(['Reject', 'Trust', 'Allow once'])
  })

  it('answers the request the page holds, by its own row', async () => {
    draw()
    fireEvent.click(screen.getByRole('button', { name: 'Allow once' }))
    await waitFor(() => expect(decideApproval).toHaveBeenCalledWith(NATIVE, 'approve', expect.stringMatching(/^r_/)))
    expect(decideApproval).toHaveBeenCalledTimes(1)
  })

  it('holds what approves while the request cannot be read whole, and never Reject', () => {
    draw({}, true)
    expect(screen.getByRole('button', { name: 'Reject' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Trust' })).toBeDisabled()
    const allow = screen.getByRole('button', { name: 'Allow once' })
    expect(allow).toBeDisabled()
    expect(allow).toHaveAttribute('aria-describedby', 'why')
  })

  it('keeps Trust in its place, disabled, when nothing can be granted', () => {
    draw({ trust_grantable: '', trust_command_grantable: '', trust_base_grantable: '', is_read_only: '' })
    expect(barControls()).toEqual(['Reject', 'Trust', 'Allow once'])
    expect(screen.getByRole('button', { name: 'Trust' })).toBeDisabled()
  })

  it('a refused command and one that cannot be undone keep their own choices, without Trust', () => {
    const { unmount } = draw({ deny_override_rule: 'rm -rf', deny_override_command: 'rm -rf x', full_command: undefined })
    expect(screen.queryByRole('button', { name: 'Trust' })).toBeNull()
    expect(document.querySelector('[data-approval-primary]')).toBeNull()
    unmount()
    draw({ soft_confirm: 'aws:x', soft_confirm_why: 'Deletes it.', full_command: undefined })
    expect(screen.queryByRole('button', { name: 'Trust' })).toBeNull()
    expect(document.querySelector('[data-approval-primary]')).toBeNull()
    expect(barControls()[0]).toBe('Reject')
  })

  it.each([
    ['an ordinary call', {}, { Reject: 'r', Trust: 'q', 'Allow once': 'p' }],
    ['one that nothing can be granted for', { trust_grantable: '', trust_command_grantable: '', trust_base_grantable: '', is_read_only: '' }, { Reject: 'r', Trust: 'q', 'Allow once': 'p' }],
    ['one that cannot be undone', { soft_confirm: 'aws:x', soft_confirm_why: 'Deletes it.', soft_confirm_always: '1', full_command: undefined }, { Reject: 'r', 'Allow once': 'q', 'Always allow': 'q' }],
    ['one a rule refused', { deny_override_rule: 'rm -rf', deny_override_command: 'rm -rf x', full_command: undefined }, { Reject: 'r' }],
  ])('another view paints the buttons and changes none of them: %s', (_name, meta, worn) => {
    const { unmount } = draw(meta)
    const chat = barControls()
    unmount()
    draw(meta, false, { quiet: 'q', reject: 'r', primary: 'p' })
    expect(barControls()).toEqual(chat)
    for (const [name, cls] of Object.entries(worn)) expect(screen.getByRole('button', { name }).className.split(' ')).toContain(cls)
    expect(document.querySelector('[data-approval-actions]')!.innerHTML).not.toContain('var(--warn)')
  })

  // A command the gateway takes no exact grant for leaves one tier: All tools.
  const ONE_TIER = { trust_command_grantable: '', trust_base_grantable: '', is_read_only: '' }

  it('one grant left stands in the row itself, as on the chat card', () => {
    draw(ONE_TIER)
    expect(barControls()).toHaveLength(3)
    expect(screen.queryByRole('button', { name: 'Trust' })).toBeNull()
  })

  it('with trustInMenu it stays behind Trust, the same grant with the same two clicks', async () => {
    draw(ONE_TIER, false, undefined, true)
    expect(barControls()).toEqual(['Reject', 'Trust', 'Allow once'])
    const rows = openTrust()
    expect(rows.map(rowLabel)).toContain('All tools')
    const all = rows.find(r => rowLabel(r) === 'All tools')!
    fireEvent.click(all)
    expect(approveChatSlot).not.toHaveBeenCalled()
    passConfirmDeadTime()
    fireEvent.click(screen.getAllByRole('menuitem').find(r => rowLabel(r).startsWith('Click again to confirm'))!)
    await waitFor(() => expect(approveChatSlot).toHaveBeenCalledWith('slot-1', 'trust', expect.objectContaining({ request_mid: 'mid-123' })))
  })
})
