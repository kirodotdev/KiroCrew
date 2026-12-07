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
      // A sign-in here would move new chats to the built-in engine.
      kasBundleStatus: vi.fn(async () => ({ sign_in_moves_to_engine: true })),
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

import { api, type KasLoginSources, type KasLoginStatus, type KiroCreditUsage } from '../api/client'
import { AccountAvatar } from '../components/AccountAvatar'
import { AccountIdentity } from '../components/KiroAccountModal'
import { KiroSignInStrip } from '../components/KiroSignInDialog'
import { KiroSignInCard } from '../pages/developer/KiroSignInCard'
import { i18nT } from '../i18n/t'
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
const OWNER_ONLY = "Only the Crew's owner can sign this Crew in to Kiro or out of it."
const CREW_SIGNED_OUT = "This Crew isn't signed in to Kiro"
const SIGNED_OUT: KasLoginStatus = { ...SIGNED_IN, authenticated: false, provider: '', identity: '', expires_at: null, has_refresh_token: false, usable: false }
const LAPSED: KasLoginStatus = { ...SIGNED_IN, expires_at: '2000-01-01T00:00:00Z', expired: true, has_refresh_token: false, usable: false }
/** Every control on the card that signs the Crew in or out, or switches its account. */
const SIGN_IN_CONTROLS = [/^Sign in again$/, /^Switch account$/, /^Sign out$/, /Use the Kiro CLI account/, /^Continue with /]
const noSignInControl = () => {
  for (const name of SIGN_IN_CONTROLS) expect(screen.queryByRole('button', { name })).toBeNull()
}
/** Stored sign-ins as the sources read reports them with neither one stored. */
const NOTHING_STORED: KasLoginSources = {
  active: 'none',
  kiro_crew: { stored: false },
  kiro_cli: { stored: false, usable: false },
  name_pending: false,
  name_unreadable: false,
  same_account: null,
  can_use_kiro_cli: false,
}
/** The words that offer a sign-in on this card, which a teammate cannot make. */
const SIGN_IN_OFFERS = ["You don't need to sign in here", 'If you sign in below']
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
  // Back to the mock's nothing-stored answer, so a test's own sources stay in that test.
  vi.mocked(api.kasLoginSources).mockReset()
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

  it("a teammate's signed-in card names the account and offers no switch or sign-out", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => { queryClient.setQueryData(['kiro-usage'], HOST_READING) })
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    await waitFor(() => expect(within(summary).getByTestId('kiro-sign-in-account')).toHaveTextContent('priya.host@example.com'))
    expect(await within(summary).findByTestId('kas-login-owner-only')).toHaveTextContent(OWNER_ONLY)
    expect(within(summary).getByTestId('kiro-account-crew-account')).toHaveTextContent(NOTE)
    noSignInControl()
  })

  it("a teammate's lapsed card offers no Sign in again", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(LAPSED)
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(summary).toHaveAttribute('data-lapsed', 'true')
    expect(await within(summary).findByTestId('kas-login-owner-only')).toHaveTextContent(OWNER_ONLY)
    // The body waits on the config read, which answers separately from the owner read.
    expect(await within(summary).findByText("Ask the Crew's owner to sign this Crew in again.")).toBeInTheDocument()
    expect(within(summary).queryByText('Sign in again to resume sessions and agent work.')).toBeNull()
    noSignInControl()
  })

  it("a teammate's signed-out card shows the notice in place of the sign-in choices", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(SIGNED_OUT)
    renderWithProviders(<KiroSignInCard />)
    expect(await screen.findByTestId('kas-login-owner-only')).toHaveTextContent(OWNER_ONLY)
    expect(await screen.findByRole('heading', { name: CREW_SIGNED_OUT })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Sign in to Kiro' })).toBeNull()
    noSignInControl()
  })

  it("a teammate's card on the Kiro CLI sign-in names the account and offers no sign-in here", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(SIGNED_OUT)
    // A teammate's read carries no e-mail, so the account's kind names it.
    vi.mocked(api.kasLoginSources).mockResolvedValue({
      ...NOTHING_STORED,
      active: 'kiro_cli',
      kiro_cli: { stored: true, usable: true, account_type: 'BuilderId' },
    })
    renderWithProviders(<KiroSignInCard />)
    expect(await screen.findByTestId('kas-login-owner-only')).toHaveTextContent(OWNER_ONLY)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    expect(notice).toHaveAttribute('data-notice', 'using_kiro_cli')
    // The engine read has said a sign-in would move chats, and the line still leaves it out.
    await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalled())
    await act(async () => { await vi.mocked(api.kasBundleStatus).mock.results.at(-1)?.value })
    expect(within(notice).getByText('Kiro Agent runs as the account Kiro CLI is signed in to: Builder ID.')).toBeInTheDocument()
    for (const words of SIGN_IN_OFFERS) expect(notice).not.toHaveTextContent(words)
  })

  it("a teammate's card on KIRO_API_KEY says the key signs in and offers no sign-in here", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], { agent: { acp_backend: 'kas' } })
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: true, api_key_ignored: false })
    })
    expect(await screen.findByTestId('kas-login-owner-only')).toHaveTextContent(OWNER_ONLY)
    await waitFor(() => expect(screen.getByTestId('kiro-sign-in-hero')).toHaveAttribute('data-hero', 'api-key'))
    const hero = screen.getByTestId('kiro-sign-in-hero')
    expect(within(hero).getByText('Kiro Agent signs in with the KIRO_API_KEY set on this machine.')).toBeInTheDocument()
    for (const words of SIGN_IN_OFFERS) expect(hero).not.toHaveTextContent(words)
  })

  it("a teammate's card on the Kiro CLI harness, kiro-cli signed out, says the agents can't start and no more", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.kasLoginSources).mockResolvedValue({
      ...NOTHING_STORED,
      kiro_crew: { stored: true, account_type: 'BuilderId' },
      kiro_cli_harness: true,
    })
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(await within(summary).findByTestId('kas-login-owner-only')).toHaveTextContent(OWNER_ONLY)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    expect(notice).toHaveAttribute('data-notice', 'kiro_cli_harness_signed_out')
    expect(within(notice).getByText("Your harness is Kiro CLI, which runs only on the Kiro CLI sign-in, so your agents can't start.")).toBeInTheDocument()
    expect(notice).not.toHaveTextContent('kiro-cli login')
    expect(notice).not.toHaveTextContent('Choose Kiro Agent to run on a sign-in made here')
  })

  it("a teammate's unreadable Crew sign-in store asks them to ask the owner, not to sign in again", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.kasLoginSources).mockResolvedValue({ ...NOTHING_STORED, active: 'unknown', kiro_crew: { stored: null } })
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(await within(summary).findByTestId('kas-login-owner-only')).toHaveTextContent(OWNER_ONLY)
    const error = await screen.findByTestId('kiro-sign-in-kiro-crew-unreadable')
    expect(error).toHaveTextContent("Ask the Crew's owner to sign this Crew in again.")
    expect(error).not.toHaveTextContent('Sign in again to replace it.')
  })

  it("the owner's card keeps Switch account and Sign out, and the choices when signed out", async () => {
    const { unmount } = renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    await ownerReadSettled()
    expect(within(summary).getByRole('button', { name: /^Switch account$/ })).toBeInTheDocument()
    expect(within(summary).getByRole('button', { name: /^Sign out$/ })).toBeInTheDocument()
    expect(screen.queryByTestId('kas-login-owner-only')).toBeNull()
    unmount()

    vi.mocked(api.kasLoginStatus).mockResolvedValue(SIGNED_OUT)
    renderWithProviders(<KiroSignInCard />)
    expect(await screen.findByRole('button', { name: /^Continue with Google/ })).toBeInTheDocument()
    await ownerReadSettled()
    expect(await screen.findByRole('heading', { name: 'Sign in to Kiro' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: CREW_SIGNED_OUT })).toBeNull()
    expect(screen.queryByTestId('kas-login-owner-only')).toBeNull()
  })

  it("a failed chat turn's sign-in strip shows a teammate the notice and no Sign in", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    renderWithProviders(
      <KiroSignInStrip
        title="Sign in to keep chatting"
        teammateTitle={i18nT('components.kasLogin.crew_signed_out')}
        reauth
        testId="error-card-sign-in"
      />,
    )
    const strip = screen.getByTestId('error-card-sign-in')
    expect(await within(strip).findByTestId('kas-login-owner-only')).toHaveTextContent(OWNER_ONLY)
    expect(within(strip).getByText(CREW_SIGNED_OUT)).toBeInTheDocument()
    expect(within(strip).queryByText('Sign in to keep chatting')).toBeNull()
    expect(within(strip).queryByTestId('kiro-sign-in-open')).toBeNull()
  })

  it('the sign-in strip keeps its Sign in for the owner', async () => {
    renderWithProviders(
      <KiroSignInStrip
        title="Sign in to keep chatting"
        teammateTitle={i18nT('components.kasLogin.crew_signed_out')}
        reauth
        testId="error-card-sign-in"
      />,
    )
    // Whatever owner read the strip started has landed before the check.
    await act(async () => { await vi.mocked(api.viewerOwnerOk).mock.results.at(-1)?.value })
    const strip = screen.getByTestId('error-card-sign-in')
    expect(within(strip).getByText('Sign in to keep chatting')).toBeInTheDocument()
    expect(within(strip).queryByText(CREW_SIGNED_OUT)).toBeNull()
    expect(within(strip).getByTestId('kiro-sign-in-open')).toBeInTheDocument()
    expect(within(strip).queryByTestId('kas-login-owner-only')).toBeNull()
  })
})
