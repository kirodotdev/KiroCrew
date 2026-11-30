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
      sharedCrewViewer: vi.fn(async () => null),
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
import { AccountAvatar } from '../components/AccountAvatar'
import { AccountIdentity } from '../components/KiroAccountModal'
import { KiroSignInCard } from '../pages/developer/KiroSignInCard'
import type { PublicPrincipal } from '../types'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'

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
const NAME_FAILED = "Couldn't load your name on this Crew, so your account icon shows no initials."

const SAM: PublicPrincipal = {
  id: 'tailnet:uid:7',
  kind: 'human',
  display: { name: 'Sam Rivera', login: 'sam@example.com', captured_at: null },
}

/** Let the owner read land and render: React Query hands results over on a
 *  scheduler, run here as microtasks so one awaited act settles it. */
async function ownerReadSettled() {
  await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
  await act(async () => { await vi.mocked(api.viewerOwnerOk).mock.results.at(-1)?.value })
}

/** The owner check answers, which enables the principal query, whose failure then draws. */
const PRINCIPAL_FAILED_DRAWS = () => namedCeiling('PRINCIPAL_FAILED_DRAWS', 5000)
/** Try again refetches the principal query, and the circle draws its answer. */
const PRINCIPAL_REFETCH_DRAWS = () => namedCeiling('PRINCIPAL_REFETCH_DRAWS', 5000)

/** The nav's account circle beside the account block, on one cache, as in the app. */
function renderAvatarAndAccount() {
  renderWithProviders(
    <>
      <AccountAvatar usage={HOST_READING} size={26} />
      <AccountIdentity usage={HOST_READING} />
    </>,
  )
  return screen.getByTestId('account-avatar')
}

beforeEach(() => {
  vi.clearAllMocks()
  notifyManager.setScheduler(queueMicrotask)
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  vi.mocked(api.sharedCrewViewer).mockResolvedValue(SAM)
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

  it("reports a teammate's failed name read, and Try again puts their initials up", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.sharedCrewViewer).mockRejectedValueOnce(new Error('HTTP 502'))
    const avatar = renderAvatarAndAccount()
    // Waits through the owner check (false), then the principal query it enables.
    const notice = await screen.findByTestId(
      'kiro-account-teammate-name-error', undefined, PRINCIPAL_FAILED_DRAWS(),
    )
    expect(notice).toHaveTextContent(NAME_FAILED)
    expect(screen.getByTestId('kiro-account-crew-account')).toHaveTextContent(NOTE)
    expect(screen.queryByTestId('kiro-account-owner-check-error')).toBeNull()
    expect(within(avatar).getByTestId('account-avatar-empty')).toBeInTheDocument()
    expect(within(avatar).queryByTestId('account-avatar-initials')).toBeNull()

    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    // Waits through the principal refetch Try again starts; the owner check has answered.
    const initials = await within(avatar).findByTestId(
      'account-avatar-initials', undefined, PRINCIPAL_REFETCH_DRAWS(),
    )
    expect(initials).toHaveTextContent('SR')
    expect(screen.queryByTestId('kiro-account-teammate-name-error')).toBeNull()
    expect(api.sharedCrewViewer).toHaveBeenCalledTimes(2)
  })

  it("never reads the owner's principal, so its failure adds nothing for the owner", async () => {
    vi.mocked(api.sharedCrewViewer).mockRejectedValue(new Error('HTTP 502'))
    const avatar = renderAvatarAndAccount()
    await ownerReadSettled()
    expect(within(avatar).getByTestId('account-avatar-initials')).toHaveTextContent('PH')
    expect(screen.queryByTestId('kiro-account-teammate-name-error')).toBeNull()
    expect(screen.queryByTestId('kiro-account-crew-account')).toBeNull()
    expect(api.sharedCrewViewer).not.toHaveBeenCalled()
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
