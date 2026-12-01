import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { defaultScheduler, notifyManager } from '@tanstack/react-query'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      viewerOwnerOk: vi.fn(async () => true),
      sharedCrewViewer: vi.fn(async () => null),
    },
  }
})

import { api } from '../api/client'
import { AccountAvatar } from '../components/AccountAvatar'
import { emailInitials } from '../lib/emailInitials'
import { CrewAccountNote, type KiroAccountUsage } from '../components/KiroAccountModal'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'

const reading = (email: string) => ({ used: 250, limit: 1000, email }) as unknown as KiroAccountUsage

/** The owner check answers, which enables the principal query, whose failure then draws. */
const PRINCIPAL_FAILED_DRAWS = () => namedCeiling('PRINCIPAL_FAILED_DRAWS', 5000)

beforeEach(() => {
  // React Query hands results over on a scheduler; as microtasks, one awaited act settles a read.
  vi.clearAllMocks()
  notifyManager.setScheduler(queueMicrotask)
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  vi.mocked(api.sharedCrewViewer).mockResolvedValue(null)
})
afterEach(() => { notifyManager.setScheduler(defaultScheduler) })

describe('emailInitials', () => {
  it('takes the first letters of the first two words of the local part', () => {
    expect(emailInitials('zezhen.xu@example.com')).toBe('ZX')
    expect(emailInitials('ann_lee-smith@example.com')).toBe('AL')
  })

  it('takes the first two letters of a one-word local part, and ? for none', () => {
    expect(emailInitials('kiro@example.com')).toBe('KI')
    expect(emailInitials('@example.com')).toBe('?')
  })
})

describe('AccountAvatar', () => {
  it("draws the reading's initials", () => {
    renderWithProviders(<AccountAvatar usage={reading('zezhen.xu@example.com')} size={26} />)
    expect(screen.getByTestId('account-avatar-initials')).toHaveTextContent('ZX')
    expect(screen.queryByTestId('account-avatar-empty')).toBeNull()
  })

  it.each<KiroAccountUsage>([null, 'none', 'failed', 'signin-required'])('draws an empty person circle for %s', usage => {
    renderWithProviders(<AccountAvatar usage={usage} size={26} />)
    expect(screen.getByTestId('account-avatar-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('account-avatar-initials')).toBeNull()
  })

  it("draws a Shared Crew teammate's own initials, never the host account's", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.sharedCrewViewer).mockResolvedValue({
      id: 'tailnet:uid:7',
      kind: 'human',
      display: { name: 'Sam Rivera', login: 'sam@example.com', captured_at: null },
    })
    renderWithProviders(<AccountAvatar usage={reading('priya.host@example.com')} size={26} />)
    expect(await screen.findByText('SR')).toHaveAttribute('data-testid', 'account-avatar-initials')
    expect(screen.queryByText('PH')).toBeNull()
  })

  it("draws an empty person circle, not the host account's initials, when the owner check fails", async () => {
    vi.mocked(api.viewerOwnerOk).mockRejectedValue(new Error('HTTP 502'))
    renderWithProviders(<AccountAvatar usage={reading('priya.host@example.com')} size={26} />)
    expect(await screen.findByTestId('account-avatar-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('account-avatar-initials')).toBeNull()
  })

  it("keeps an empty person circle while a teammate's principal read has failed", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.sharedCrewViewer).mockRejectedValue(new Error('HTTP 502'))
    // The circle draws the same before and after the failure, so the account note
    // on the same cache is the witness: only the failed read draws its notice.
    renderWithProviders(
      <>
        <AccountAvatar usage={reading('priya.host@example.com')} size={26} />
        <CrewAccountNote />
      </>,
    )
    // Waits through the owner check (false), then the principal query it enables.
    await screen.findByTestId(
      'kiro-account-teammate-name-error', undefined, PRINCIPAL_FAILED_DRAWS(),
    )
    expect(screen.getByTestId('account-avatar-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('account-avatar-initials')).toBeNull()
  })

  it("draws the owner's account initials without reading a principal", async () => {
    vi.mocked(api.sharedCrewViewer).mockRejectedValue(new Error('HTTP 502'))
    renderWithProviders(<AccountAvatar usage={reading('zezhen.xu@example.com')} size={26} />)
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    await act(async () => { await vi.mocked(api.viewerOwnerOk).mock.results.at(-1)?.value })
    expect(screen.getByTestId('account-avatar-initials')).toHaveTextContent('ZX')
    expect(api.sharedCrewViewer).not.toHaveBeenCalled()
  })

  it('draws an empty person circle for a teammate the gateway names no one for', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    renderWithProviders(<AccountAvatar usage={reading('priya.host@example.com')} size={26} />)
    await waitFor(() => expect(api.sharedCrewViewer).toHaveBeenCalled())
    await act(async () => { await vi.mocked(api.sharedCrewViewer).mock.results.at(-1)?.value })
    expect(screen.getByTestId('account-avatar-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('account-avatar-initials')).toBeNull()
  })
})
