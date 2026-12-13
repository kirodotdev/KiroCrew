/**
 * The soft-confirm card's buttons: Allow once approves this call; Always allow
 * turns the row off in Settings first and approves only once that write lands;
 * a failed write approves nothing. Always allow is offered only when the server
 * says this is the owner's own chat.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, cleanup } from '@testing-library/react'

import { renderWithProviders } from '../../test/helpers'

vi.mock('../../api/client', () => ({ api: { setSoftConfirmRow: vi.fn() } }))

import { api } from '../../api/client'
import { SoftConfirmActions, SoftConfirmWarning, SOFT_CONFIRM_SETTINGS_URL } from './SoftConfirmCard'
import { ApprovalActions } from './ApprovalActions'

const setRow = api.setSoftConfirmRow as unknown as ReturnType<typeof vi.fn>

function renderActions(always: boolean) {
  const onAllowOnce = vi.fn()
  const onError = vi.fn()
  renderWithProviders(<SoftConfirmActions rule="aws-s3-rm-rb" always={always} disabled={false} className="" onAllowOnce={onAllowOnce} onError={onError} />)
  return { onAllowOnce, onError }
}

beforeEach(() => { cleanup(); vi.resetAllMocks() })

describe('SoftConfirmActions', () => {

  it('Allow once approves without touching Settings', () => {
    const { onAllowOnce } = renderActions(true)
    fireEvent.click(screen.getByTestId('soft-confirm-allow-once'))
    expect(onAllowOnce).toHaveBeenCalledOnce()
    expect(setRow).not.toHaveBeenCalled()
  })

  it('Always allow turns the row off, then approves once', async () => {
    setRow.mockResolvedValue({ rows: [], all_off: false })
    const { onAllowOnce, onError } = renderActions(true)
    fireEvent.click(screen.getByTestId('soft-confirm-always'))
    await waitFor(() => expect(onAllowOnce).toHaveBeenCalledOnce())
    expect(setRow).toHaveBeenCalledWith('aws-s3-rm-rb', false)
    expect(onError).not.toHaveBeenCalled()
  })

  it('a failed write approves nothing', async () => {
    setRow.mockRejectedValue(new Error('403'))
    const { onAllowOnce, onError } = renderActions(true)
    fireEvent.click(screen.getByTestId('soft-confirm-always'))
    await waitFor(() => expect(onError).toHaveBeenCalledOnce())
    expect(onAllowOnce).not.toHaveBeenCalled()
  })

  it('offers no Always allow outside the owner chat', () => {
    renderActions(false)
    expect(screen.queryByTestId('soft-confirm-always')).not.toBeInTheDocument()
  })
})

describe('SoftConfirmWarning', () => {
  it('says the command cannot be undone and links to Settings', () => {
    cleanup()
    renderWithProviders(<SoftConfirmWarning why="Deletes the bucket." />)
    expect(screen.getByRole('alert')).toHaveTextContent(/cannot be undone/)
    expect(screen.getByTestId('soft-confirm-why')).toHaveTextContent('Deletes the bucket.')
    expect(screen.getByRole('link')).toHaveAttribute('href', SOFT_CONFIRM_SETTINGS_URL)
  })
})

describe('ApprovalActions on a soft-confirm card', () => {
  const base = {
    approvalId: 'r1', approvalMid: 'm1', approvalSubmitting: false, approvalDenyFamily: '',
    approvalTrustGrantable: false, approvalTrustCommandGrantable: false, approvalTrustAllGrantable: false,
    approvalIsReadOnly: false, approvalAlwaysAllowRef: '', approvalAlwaysAllowRefusal: '',
    approvalFullCommand: 'aws s3 rb s3://b', approvalBaseCommand: 'aws', approvalIsShell: true,
    approvalTrustBaseGrantable: false, approvalTakesReason: false, handleApprovalAction: vi.fn(),
    approvalActionsRef: { current: null }, approvalBrowserTrustClass: undefined,
    approvalSoftConfirm: 'aws-s3-rm-rb', approvalSoftConfirmAlways: true, showApprovalError: vi.fn(),
  }
  type Approval = Parameters<typeof ApprovalActions>[0]['approval']

  it('draws the soft-confirm buttons', () => {
    cleanup()
    renderWithProviders(<ApprovalActions approval={{ ...base, approvalDenyRule: '' } as unknown as Approval} slotId="s" />)
    expect(screen.getByTestId('soft-confirm-always')).toBeInTheDocument()
  })

  it('keeps a deny-rule override card on its own actions', () => {
    cleanup()
    renderWithProviders(<ApprovalActions approval={{ ...base, approvalDenyRule: 'aws-destructive-s3-rb' } as unknown as Approval} slotId="s" />)
    expect(screen.queryByTestId('soft-confirm-always')).not.toBeInTheDocument()
    expect(screen.queryByTestId('soft-confirm-allow-once')).not.toBeInTheDocument()
  })
})
