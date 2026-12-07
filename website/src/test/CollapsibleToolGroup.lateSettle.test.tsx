/**
 * A decision sent for one approval settles after a different approval has taken
 * its place in the group. The late refusal belongs to the first approval; it
 * must not hide the second one's buttons or put a notice under it.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { screen, fireEvent, act } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import CollapsibleToolGroup from '../pages/chat/CollapsibleToolGroup'
import { ApiError } from '../api/client'
import { i18nT } from '../i18n/t'

const T = (k: string) => i18nT(`pages.chat.collapsibleToolGroup.${k}`)

afterEach(() => vi.restoreAllMocks())

function setup() {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  let settle: (err: unknown) => void = () => {}
  const onApprove = vi.fn(() => new Promise<unknown>((_res, rej) => { settle = rej }))
  const group = (id: string) => (
    <CollapsibleToolGroup count={1} hasPermission pendingPermCount={1} permissionMeta={{ approval_id: id, tool_input: `run ${id}` }} onApprove={onApprove}>
      <div>zzq-child</div>
    </CollapsibleToolGroup>
  )
  const view = renderWithProviders(group('apr-a'))
  return { ...view, group, settle: async (err: unknown) => { await act(async () => {}); await act(async () => { settle(err) }) } }
}

describe('CollapsibleToolGroup, a decision that settles after the approval changed', () => {
  it('keeps the new approval pending when the first one is refused as gone', async () => {
    const { rerender, group, settle } = setup()
    fireEvent.click(screen.getByText(T('approve')))
    rerender(group('apr-b'))
    expect(screen.getByText(T('approve'))).toBeInTheDocument()
    await settle(new ApiError(404, 'not found'))
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.getByText(T('approve'))).toBeInTheDocument()
    expect(screen.getAllByLabelText(T('approval_needed')).length).toBeGreaterThan(0)
  })

  it('puts no failure notice under the new approval when the first one fails to record', async () => {
    const { rerender, group, settle } = setup()
    fireEvent.click(screen.getByText(T('reject')))
    rerender(group('apr-b'))
    await settle(new ApiError(500, 'gateway busy'))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('still shows the failure for the approval that is on screen', async () => {
    const { settle } = setup()
    fireEvent.click(screen.getByText(T('reject')))
    await settle(new ApiError(500, 'gateway busy'))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.getByText(T('reject'))).toBeInTheDocument()
  })
})
