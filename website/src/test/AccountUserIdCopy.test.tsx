import { fireEvent, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import KiroAccountModal from '../components/KiroAccountModal'
import type { KiroCreditUsage } from '../api/client'
import { parseKiroUsagePayload } from '../api/kiroUsage'
import { copyToClipboard } from '../utils/clipboard'
import { renderWithProviders } from './helpers'

vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn() }))

const USER_ID = 'd-9067925563.04b8f448-3001-708a-1831-96bcd0844c50'

const USAGE: KiroCreditUsage = {
  used: 10,
  limit: 100,
  overage: 0,
  bonusCredits: [],
  stale: false,
  email: 'owner@example.com',
  accountType: 'IamIdentityCenter',
  userId: USER_ID,
}

describe('account user id copy', () => {
  beforeEach(() => {
    vi.mocked(copyToClipboard).mockReset()
  })

  it('reads user_id from the usage payload', () => {
    const parsed = parseKiroUsagePayload({ usage: { credits_plan: 100, credits_used: 10, user_id: USER_ID } })
    expect(parsed).toMatchObject({ userId: USER_ID })
  })

  it('shows the id on hover and copies it on click', async () => {
    vi.mocked(copyToClipboard).mockResolvedValue(true)
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={USAGE} />)

    const control = await screen.findByRole('button', { name: 'Copy user ID' })
    expect(control).toHaveAccessibleDescription(USER_ID)
    expect(control).toHaveTextContent('User ID')
    fireEvent.click(control)
    expect(copyToClipboard).toHaveBeenCalledWith(USER_ID)
    expect(await screen.findByText('Copied')).toBeInTheDocument()
  })

  it('says so when the copy fails', async () => {
    vi.mocked(copyToClipboard).mockResolvedValue(false)
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={USAGE} />)

    const control = await screen.findByRole('button', { name: 'Copy user ID' })
    fireEvent.click(control)
    const notice = await screen.findByTestId('kiro-account-user-id-copy-error')
    expect(notice).toHaveTextContent('Copy failed')
    expect(control).toHaveTextContent('User ID')

    vi.mocked(copyToClipboard).mockResolvedValue(true)
    fireEvent.click(control)
    expect(await screen.findByText('Copied')).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-account-user-id-copy-error')).not.toBeInTheDocument()
  })

  it('shows no control when the reading carries no user id', async () => {
    renderWithProviders(<KiroAccountModal open onClose={vi.fn()} usage={{ ...USAGE, userId: undefined }} />)

    await screen.findByText('owner@example.com')
    expect(screen.queryByTestId('kiro-account-user-id')).not.toBeInTheDocument()
  })
})
