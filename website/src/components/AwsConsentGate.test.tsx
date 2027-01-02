import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import { i18nT } from '../i18n/t'
import { fmtDate } from '../i18n/format'
import type { AwsConsentStatus } from '../api/client'

/* ── api client mock ───────────────────────────────────────────────────────
 * The gate reads and writes only through these three methods, so mocking them
 * keeps every case network-free. */
vi.mock('../api/client', () => ({
  api: {
    awsConsent: vi.fn(),
    grantAwsConsent: vi.fn(),
    revokeAwsConsent: vi.fn(),
  },
}))

import { api } from '../api/client'
import AwsConsentGate from './AwsConsentGate'

function status(overrides: Partial<AwsConsentStatus> = {}): AwsConsentStatus {
  return {
    service: 'polly',
    serviceLabel: 'Amazon Polly',
    profile: '',
    credentialSource: 'AWS CLI default credential provider chain',
    region: 'us-east-1',
    account: '111122223333',
    arn: 'arn:aws:iam::111122223333:user/x',
    identityResolved: true,
    identityDetail: '',
    granted: false,
    reason: 'Amazon Polly use has not been confirmed.',
    revokedOnAccountChange: false,
    grant: null,
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.grantAwsConsent).mockResolvedValue({ ok: true })
  vi.mocked(api.revokeAwsConsent).mockResolvedValue({ ok: true, removed: true })
})

describe('AwsConsentGate', () => {
  it('lets the caller invalidate the surfaces a grant gates', async () => {
    // A grant decides content this component cannot name. A surface may
    // decide whether to show the ask from its own CACHED answer, so without this callback a withdraw would unmount
    // the receipt and leave no ask behind it - nothing on screen offering the
    // confirm back.
    vi.mocked(api.awsConsent).mockResolvedValue(
      status({
        granted: true,
        grant: { account: '111122223333', region: 'us-east-1', profile: '', granted_at: '2026-08-21T00:00:00+00:00' },
      }),
    )
    const onConsentChange = vi.fn()
    renderWithProviders(<AwsConsentGate service="polly" onConsentChange={onConsentChange} />)

    fireEvent.click(await screen.findByRole('button', { name: /withdraw confirmation/i }))
    await waitFor(() => expect(api.revokeAwsConsent).toHaveBeenCalledWith('polly'))
    await waitFor(() => expect(onConsentChange).toHaveBeenCalled())
  })

  it('does not invalidate the Polly catalogue for another AWS service', async () => {
    vi.mocked(api.awsConsent).mockResolvedValue(
      status({ service: 's3', serviceLabel: 'Amazon S3' }),
    )
    const { queryClient } = renderWithProviders(<AwsConsentGate service="s3" />)
    queryClient.setQueryData(['voiceVoices'], { voices: [{ id: 'Ruth' }] })

    fireEvent.click(await screen.findByRole('button', { name: /confirm and enable/i }))
    await waitFor(() => expect(api.grantAwsConsent).toHaveBeenCalledWith('s3', expect.any(Object)))

    expect(queryClient.getQueryState(['voiceVoices'])?.isInvalidated).toBe(false)
  })

  it('shows the service, region, credential source and account before confirming', async () => {
    vi.mocked(api.awsConsent).mockResolvedValue(status())
    renderWithProviders(<AwsConsentGate service="polly" />)

    // The four facts the operator needs in order to consent knowingly.
    expect(await screen.findByText('Amazon Polly')).toBeTruthy()
    expect(screen.getByText('us-east-1')).toBeTruthy()
    expect(screen.getByText('AWS CLI default credential provider chain')).toBeTruthy()
    expect(screen.getByText('111122223333')).toBeTruthy()
  })

  it('records the confirmation with the values it displayed', async () => {
    vi.mocked(api.awsConsent).mockResolvedValue(status({ profile: 'voice' }))
    renderWithProviders(<AwsConsentGate service="polly" />)

    fireEvent.click(await screen.findByRole('button', { name: /confirm and enable/i }))
    // The echoed values are what makes "confirm what you were shown" true: the
    // backend 409s on a mismatch, so a stale card cannot confirm a new account.
    await waitFor(() =>
      expect(api.grantAwsConsent).toHaveBeenCalledWith('polly', {
        profile: 'voice',
        region: 'us-east-1',
        account: '111122223333',
      }),
    )
  })

  it('cannot confirm while the account is unresolved', async () => {
    // The button is the only way to consent from the UI, so an unresolvable
    // account must leave it inert: consent that cannot name an account is not
    // informed consent, and the backend refuses it too.
    vi.mocked(api.awsConsent).mockResolvedValue(
      status({ identityResolved: false, account: '', identityDetail: 'creds did not resolve' }),
    )
    renderWithProviders(<AwsConsentGate service="polly" />)

    const button = await screen.findByRole('button', { name: /confirm and enable/i })
    expect(button.hasAttribute('disabled')).toBe(true)
    fireEvent.click(button)
    expect(api.grantAwsConsent).not.toHaveBeenCalled()
    expect(screen.getByText('creds did not resolve')).toBeTruthy()
  })

  it('offers withdrawal once confirmed, and no confirm button', async () => {
    vi.mocked(api.awsConsent).mockResolvedValue(
      status({
        granted: true,
        reason: '',
        grant: {
          account: '111122223333',
          region: 'us-east-1',
          profile: '',
          granted_at: '2026-08-21T00:00:00+00:00',
        },
      }),
    )
    renderWithProviders(<AwsConsentGate service="polly" />)

    fireEvent.click(await screen.findByRole('button', { name: /withdraw confirmation/i }))
    await waitFor(() => expect(api.revokeAwsConsent).toHaveBeenCalledWith('polly'))
    expect(screen.queryByRole('button', { name: /confirm and enable/i })).toBeNull()
  })

  it('the compact receipt is one row: badge, account, credential source and date', async () => {
    // The row is the only receipt on the usage pane; without the source the
    // sole way to learn which profile bills a service was to withdraw the grant
    // and re-read the full ask — a destructive act to answer an audit question.
    vi.mocked(api.awsConsent).mockResolvedValue(
      status({
        granted: true,
        reason: '',
        credentialSource: 'profile prod-readonly',
        grant: {
          account: '111122223333',
          region: 'us-east-1',
          profile: 'prod-readonly',
          granted_at: '2026-08-21T00:00:00+00:00',
        },
      }),
    )
    renderWithProviders(<AwsConsentGate service="polly" compact />)

    const source = await screen.findByTestId('aws-consent-source')
    expect(source).toHaveTextContent('profile prod-readonly')
    const row = screen.getByTestId('aws-consent-polly')
    expect(row).toHaveTextContent('111122223333')
    expect(row).toHaveTextContent(i18nT('components.awsConsentGate.badge_confirmed'))
    // The date goes through the i18n seam (fmtDate), never a raw
    // toLocaleDateString and never the raw ISO string.
    const grantedAt = screen.getByTestId('aws-consent-granted-at')
    expect(grantedAt).toHaveTextContent(
      i18nT('components.awsConsentGate.confirmed_on', { date: fmtDate('2026-08-21T00:00:00+00:00') }),
    )
    expect(grantedAt.textContent).not.toContain('2026-08-21T00:00:00')
    // Compact draws NO container: the host's card is the only card, or two
    // borders would stack inside one list.
    expect(row.className).not.toContain('bg-card')
    // Still a row, not the full card: no confirm button, withdraw present, and
    // the withdraw keeps its object even at this size.
    expect(screen.queryByRole('button', { name: /confirm and enable/i })).toBeNull()
    const withdraw = screen.getByRole('button', { name: /withdraw confirmation/i })
    expect(withdraw).toHaveTextContent(i18nT('components.awsConsentGate.withdraw'))
    // And what the withdraw does, said before it is clicked.
    expect(screen.getByTestId('aws-consent-withdraw-effect')).toHaveTextContent(
      i18nT('components.awsConsentGate.withdraw_effect'),
    )
  })

  it('the compact ASK is one row that still names region, credentials and the billing note', async () => {
    // Compact is smaller, not less informed: a confirmation that starts billing
    // must say what it would bill through even when it renders as a row inside
    // someone else's list.
    vi.mocked(api.awsConsent).mockResolvedValue(status({ profile: 'voice', credentialSource: 'profile voice' }))
    renderWithProviders(<AwsConsentGate service="polly" compact />)

    const row = await screen.findByTestId('aws-consent-polly')
    expect(row).toHaveTextContent(i18nT('components.awsConsentGate.billing_notice_short'))
    // The ACCOUNT it would bill, first: the gate resolves it from the
    // credentials, not from the app's selected account, so the row is the one
    // place a mismatch can show before the confirm.
    expect(screen.getByTestId('aws-consent-account')).toHaveTextContent('111122223333')
    expect(row).toHaveTextContent('us-east-1')
    expect(screen.getByTestId('aws-consent-source')).toHaveTextContent('profile voice')
    expect(row).toHaveTextContent(i18nT('components.awsConsentGate.badge_not_enabled'))
    expect(row.className).not.toContain('bg-card')

    // The grant still records the values the ROW displayed.
    fireEvent.click(screen.getByRole('button', { name: /confirm and enable/i }))
    await waitFor(() =>
      expect(api.grantAwsConsent).toHaveBeenCalledWith('polly', {
        profile: 'voice',
        region: 'us-east-1',
        account: '111122223333',
      }),
    )
  })

  it('the compact ask says why its confirm is inert when the account is unresolved', async () => {
    vi.mocked(api.awsConsent).mockResolvedValue(
      status({ identityResolved: false, account: '', identityDetail: 'creds did not resolve' }),
    )
    renderWithProviders(<AwsConsentGate service="polly" compact />)

    const button = await screen.findByRole('button', { name: /confirm and enable/i })
    expect(button.hasAttribute('disabled')).toBe(true)
    // The reason is on the row, not only in the disabled state.
    expect(screen.getByTestId('aws-consent-identity-error')).toHaveTextContent('creds did not resolve')
  })

  it.each([true, false])('asks AWS again on Retry while the account is unresolved, compact: %s', async compact => {
    vi.mocked(api.awsConsent)
      .mockResolvedValueOnce(status({ identityResolved: false, account: '', identityDetail: 'the sign-in ran out' }))
      .mockResolvedValue(status())
    renderWithProviders(<AwsConsentGate service="polly" compact={compact} />)

    fireEvent.click(await screen.findByTestId('aws-consent-polly-recheck'))
    await waitFor(() => expect(screen.getByRole('button', { name: /confirm and enable/i })).toBeEnabled())
    // Not the gateway's answer of a moment ago.
    expect(api.awsConsent).toHaveBeenCalledWith('polly', undefined, true)
    expect(screen.queryByTestId('aws-consent-polly-recheck')).toBeNull()
  })

  it('keeps the warning that the account changed, which only the first answer has', async () => {
    vi.mocked(api.awsConsent)
      .mockResolvedValueOnce(status({ identityResolved: false, account: '', identityDetail: 'the sign-in ran out' }))
      .mockResolvedValueOnce(status({ revokedOnAccountChange: true }))
      .mockResolvedValue(status())
    renderWithProviders(<AwsConsentGate service="polly" compact />)
    fireEvent.click(await screen.findByTestId('aws-consent-polly-recheck'))
    expect(await screen.findByTestId('aws-consent-account-changed')).toBeVisible()
    expect(api.awsConsent).toHaveBeenCalledTimes(2)
  })

  it('shows no error of the target before', async () => {
    vi.mocked(api.awsConsent).mockImplementation(async (_service, target, fresh) => {
      if (fresh) throw new Error('gateway busy')
      return status({ identityResolved: false, account: '', profile: target?.profile, identityDetail: `no keys for ${target?.profile}` })
    })
    const gate = (profile: string) => <AwsConsentGate service="bedrock-voice" compact target={{ profile, region: 'us-east-1' }} />
    const { rerender } = renderWithProviders(gate('one'))
    fireEvent.click(await screen.findByTestId('aws-consent-bedrock-voice-recheck'))
    expect(await screen.findByText(/gateway busy/)).toBeVisible()
    rerender(gate('two'))
    expect(await screen.findByText(/no keys for two/)).toBeVisible()
    expect(screen.queryByText(/gateway busy/)).toBeNull()
  })

  it('keeps a late answer with the target it was asked for', async () => {
    let answer = (_: AwsConsentStatus) => {}
    vi.mocked(api.awsConsent).mockImplementation((_service, target, fresh) => fresh
      ? new Promise(done => { answer = done })
      : Promise.resolve(target?.profile === 'two' ? status({ account: '222222222222' }) : status({ identityResolved: false, account: '', identityDetail: 'the sign-in ran out' })))
    const gate = (profile: string) => <AwsConsentGate service="bedrock-voice" compact target={{ profile, region: 'us-east-1' }} />
    const { rerender } = renderWithProviders(gate('one'))
    fireEvent.click(await screen.findByTestId('aws-consent-bedrock-voice-recheck'))
    rerender(gate('two'))
    expect(await screen.findByText('222222222222')).toBeVisible()
    answer(status({ account: '111111111111' }))
    rerender(gate('one'))
    expect(await screen.findByText('111111111111')).toBeVisible()
    rerender(gate('two'))
    expect(await screen.findByText('222222222222')).toBeVisible()
  })

  it('drops a late answer about the profile the settings named before', async () => {
    let answer = (_: AwsConsentStatus) => {}
    let now = status({ profile: 'one', identityResolved: false, account: '', identityDetail: 'the sign-in ran out' })
    vi.mocked(api.awsConsent).mockImplementation((_service, _target, fresh) => fresh ? new Promise(done => { answer = done }) : Promise.resolve(now))
    const { queryClient } = renderWithProviders(<AwsConsentGate service="polly" />)
    fireEvent.click(await screen.findByTestId('aws-consent-polly-recheck'))
    now = status({ profile: 'two', account: '222222222222' })
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['awsConsent', 'polly'] }) })
    expect(await screen.findByText('222222222222')).toBeVisible()
    await act(async () => answer(status({ profile: 'one', account: '111111111111' })))
    expect(screen.getByText('222222222222')).toBeVisible()
  })

  it('says that asking again failed', async () => {
    vi.mocked(api.awsConsent)
      .mockResolvedValueOnce(status({ identityResolved: false, account: '', identityDetail: 'the sign-in ran out' }))
      .mockRejectedValue(new Error('gateway busy'))
    renderWithProviders(<AwsConsentGate service="polly" compact />)
    fireEvent.click(await screen.findByTestId('aws-consent-polly-recheck'))
    expect(await screen.findByText(/gateway busy/)).toBeVisible()
    expect(screen.getByTestId('aws-consent-polly-recheck')).toBeEnabled()
  })

  it('a failed status read is still one row in compact mode, with its retry', async () => {
    vi.mocked(api.awsConsent)
      .mockRejectedValueOnce(new Error('consent store unreadable'))
      .mockResolvedValue(status())
    renderWithProviders(<AwsConsentGate service="polly" compact />)

    const card = await screen.findByTestId('aws-consent-polly-error-card')
    expect(within(card).getByTestId('aws-consent-polly-error')).toHaveTextContent('consent store unreadable')
    expect(card.className).not.toContain('bg-card')

    fireEvent.click(within(card).getByTestId('aws-consent-polly-error-retry'))
    await waitFor(() => expect(api.awsConsent).toHaveBeenCalledTimes(2))
    // The second read succeeded: the ask row replaces the notice.
    expect(await screen.findByRole('button', { name: /confirm and enable/i })).toBeTruthy()
  })

  it('explains an automatic withdrawal after the account changed', async () => {
    vi.mocked(api.awsConsent).mockResolvedValue(status({ revokedOnAccountChange: true }))
    renderWithProviders(<AwsConsentGate service="polly" />)

    expect(await screen.findByText(/confirmed for a different AWS account/i)).toBeTruthy()
  })

  it('falls back to the confirmed account when the live probe fails', async () => {
    // A probe can fail for reasons that say nothing about the grant (no
    // network, expired SSO). The account still being enforced against is more
    // useful there than "could not be resolved".
    vi.mocked(api.awsConsent).mockResolvedValue(
      status({
        granted: true,
        identityResolved: false,
        account: '',
        identityDetail: 'creds did not resolve',
        grant: {
          account: '444455556666',
          region: 'us-east-1',
          profile: '',
          granted_at: '2026-08-21T00:00:00+00:00',
        },
      }),
    )
    renderWithProviders(<AwsConsentGate service="polly" />)

    expect(await screen.findByText('444455556666')).toBeTruthy()
    expect(screen.queryByText('could not be resolved')).toBeNull()
    // The probe error is noise once confirmed: the account being enforced
    // against is already shown, and a stale probe does not change it.
    expect(screen.queryByText('creds did not resolve')).toBeNull()
  })

  it('labels an empty region as the provider default', async () => {
    vi.mocked(api.awsConsent).mockResolvedValue(status({ region: '' }))
    renderWithProviders(<AwsConsentGate service="polly" />)

    expect(await screen.findByText('(provider default)')).toBeTruthy()
  })

  it('a failed status read renders a notice instead of nothing', async () => {
    // Rendering null here made a broken gate look like a gate with nothing to
    // ask, on the surface that decides whether a paid service may bill.
    vi.mocked(api.awsConsent).mockRejectedValue(new Error('consent store unreadable'))
    renderWithProviders(<AwsConsentGate service="polly" />)

    const notice = await screen.findByTestId('aws-consent-polly-error')
    expect(notice).toHaveTextContent('consent store unreadable')
    // Off by default: the gate cannot know whether its host holds a draft.
    expect(screen.queryByRole('button', { name: /ask the agent/i })).toBeNull()
  })

  it('a failed status read offers a retry that re-reads the status', async () => {
    // With the grant/withdraw controls gone this notice is the card's only
    // surface, so the retry lives on the card itself rather than on the host.
    vi.mocked(api.awsConsent)
      .mockRejectedValueOnce(new Error('consent store unreadable'))
      .mockResolvedValue(status())
    renderWithProviders(<AwsConsentGate service="polly" />)

    await screen.findByTestId('aws-consent-polly-error')
    fireEvent.click(screen.getByTestId('aws-consent-polly-error-retry'))

    await waitFor(() => expect(api.awsConsent).toHaveBeenCalledTimes(2))
    // The second read succeeded: the ask replaces the notice.
    expect(await screen.findByRole('button', { name: /confirm and enable/i })).toBeTruthy()
    expect(screen.queryByTestId('aws-consent-polly-error')).toBeNull()
  })

  it('a refused confirmation is said under the card, with the hand-off when the host opts in', async () => {
    vi.mocked(api.awsConsent).mockResolvedValue(status())
    vi.mocked(api.grantAwsConsent).mockRejectedValue(new Error('account mismatch'))
    renderWithProviders(<AwsConsentGate service="polly" askAgent />)

    fireEvent.click(await screen.findByRole('button', { name: /confirm and enable/i }))
    const notice = await screen.findByTestId('aws-consent-polly-write-error')
    expect(notice).toHaveTextContent('account mismatch')
    expect(screen.getByRole('button', { name: /ask the agent/i })).toBeTruthy()
    // The ask is still there: nothing was recorded.
    expect(screen.getByRole('button', { name: /confirm and enable/i })).toBeTruthy()
  })
})
