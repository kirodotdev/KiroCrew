import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { defaultScheduler, notifyManager } from '@tanstack/react-query'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      viewerOwnerOk: vi.fn(async () => true),
      kasLoginStatus: vi.fn(),
      kirocrewConfig: vi.fn(async () => ({ agent: { acp_backend: 'kas' } })),
      kasLoginSources: vi.fn(async () => ({
        active: 'none',
        kiro_crew: { stored: false },
        kiro_cli: { stored: false, usable: false },
        name_pending: false,
        same_account: null,
        can_use_kiro_cli: false,
      })),
    },
  }
})

import { api, type KasLoginStatus, type KiroCreditUsage } from '../api/client'
import { AccountIdentity } from '../components/KiroAccountModal'
import { KiroSignInCard } from '../pages/developer/KiroSignInCard'
import { renderWithProviders } from './helpers'

const HOST_READING: KiroCreditUsage = {
  used: 10,
  limit: 100,
  overage: 0,
  bonusCredits: [],
  stale: false,
  email: 'priya.host@example.com',
  accountType: 'SocialGoogle',
}

const SIGNED_IN: KasLoginStatus = {
  authenticated: true,
  provider: 'Google',
  identity: 'social',
  transport: 'device',
  expires_at: '2099-01-01T00:00:00Z',
  expired: false,
  has_refresh_token: true,
  refresh_rejected: false,
  usable: true,
}

const NOTE = 'This Crew runs on this Kiro account for everyone who uses it.'

/** Let the owner read land and render: React Query hands results over on a
 *  scheduler, run here as microtasks so one awaited act settles it. */
async function ownerReadSettled() {
  await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
  await act(async () => { await vi.mocked(api.viewerOwnerOk).mock.results.at(-1)?.value })
}

beforeEach(() => {
  vi.clearAllMocks()
  notifyManager.setScheduler(queueMicrotask)
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  vi.mocked(api.kasLoginStatus).mockResolvedValue(SIGNED_IN)
})
afterEach(() => { notifyManager.setScheduler(defaultScheduler) })

describe("A Shared Crew teammate's Kiro account view", () => {
  it('the account block says the Crew runs on this account for a teammate', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    renderWithProviders(<AccountIdentity usage={HOST_READING} />)
    expect(await screen.findByTestId('kiro-account-crew-account')).toHaveTextContent(NOTE)
  })

  it('the account block reports a failed owner check, and Try again brings the line back', async () => {
    vi.mocked(api.viewerOwnerOk).mockRejectedValueOnce(new Error('HTTP 502'))
    renderWithProviders(<AccountIdentity usage={HOST_READING} />)
    const notice = await screen.findByTestId('kiro-account-owner-check-error')
    expect(screen.queryByTestId('kiro-account-crew-account')).toBeNull()
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    expect(await screen.findByTestId('kiro-account-crew-account')).toHaveTextContent(NOTE)
    expect(screen.queryByTestId('kiro-account-owner-check-error')).toBeNull()
  })

  it('the account block adds no line for the owner', async () => {
    renderWithProviders(<AccountIdentity usage={HOST_READING} />)
    await ownerReadSettled()
    expect(screen.getByText('priya.host@example.com')).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-account-crew-account')).toBeNull()
  })

  it('the signed-in header that names the account carries the same line for a teammate', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => { queryClient.setQueryData(['kiro-usage'], HOST_READING) })
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    await waitFor(() => expect(within(summary).getByTestId('kiro-sign-in-account')).toHaveTextContent('priya.host@example.com'))
    expect(await within(summary).findByTestId('kiro-account-crew-account')).toHaveTextContent(NOTE)
  })

  it('the signed-in header adds no line for the owner', async () => {
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => { queryClient.setQueryData(['kiro-usage'], HOST_READING) })
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    await waitFor(() => expect(within(summary).getByTestId('kiro-sign-in-account')).toHaveTextContent('priya.host@example.com'))
    await ownerReadSettled()
    expect(screen.queryByTestId('kiro-account-crew-account')).toBeNull()
  })
})
