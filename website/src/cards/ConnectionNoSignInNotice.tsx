/**
 * A Connect card's failure when the provider's server never asked for a sign-in
 * (`mint_no_sign_in_request`, recorded only by the kiro-cli mint for a pre-registered
 * provider). {@link noSignInOutcome} turns the provider's status row into the line,
 * the setting link and whether Try again is offered.
 */
import { useQuery } from '@tanstack/react-query'

import { api, type ConnectionStatus } from '../api/client'
import { refetchWhileFailed } from '../api/queryClient'
import { CrewSignInSettingLink } from '../components/CrewSignInSettingLink'
import ErrorNotice from '../components/ErrorNotice'
import { i18nT } from '../i18n/t'
import { reportForError } from '../utils/errorReport'
import { useHeldReadError } from '../utils/queryReadFailed'

/** The status feed read for one provider: the row, or `null` when the feed lacks it. */
export type CrewSignInRead =
  | { state: 'loading' }
  | { state: 'failed'; error: unknown }
  | { state: 'ok'; row: ConnectionStatus | null }

/** `line`: `kas` (turning MCP sign-in by Kiro Crew on serves it), `other` (connecting
 *  again changes nothing), `recorded` (the card's own text: neither is known), `none`. */
export interface NoSignInOutcome { line: 'none' | 'kas' | 'other' | 'recorded'; link: boolean; retry: boolean }

/**
 * What the card offers for *read*. Try again goes only where the read is ok and a
 * press is known to fail: refused by the card's own state check (the provider left
 * the feed or got connected), refused by the mint (409), or sent down the same
 * kiro-cli mint again.
 */
export function noSignInOutcome(read: CrewSignInRead): NoSignInOutcome {
  if (read.state === 'loading') return { line: 'none', link: false, retry: true }
  if (read.state === 'failed') return { line: 'recorded', link: false, retry: true }
  const row = read.row
  // The card's snapshot said known and not granted; either change refuses the press.
  if (row === null || row.grantPresent) return { line: 'recorded', link: false, retry: false }
  // The mint answers 409 (`crew_sign_in_required`, `client_not_configured`).
  if (row.crewMintRefused || row.needsClientConfig) return { line: 'other', link: false, retry: false }
  // Crew's own sign-in serves it now: not the path that failed.
  if (row.crewHeld) return { line: 'recorded', link: false, retry: true }
  // The kiro-cli mint again; the switch is the way forward where it is offered.
  if (row.crewSignInOffered) return { line: 'kas', link: true, retry: false }
  return { line: 'other', link: false, retry: false }
}

/** The query key prefix of the card's status read, which every refresh frame re-reads. */
export const CREW_SIGN_IN_ROW_KEY = ['connections-status', 'crew-sign-in-row'] as const

/** The status feed's read of *slug*; reads nothing for `null`. */
export function useCrewSignInRead(slug: string | null): CrewSignInRead {
  const query = useQuery({
    // Its own key (the Connections page caches the feed under ['connections-status']
    // in another shape), under that prefix so the page's invalidations reach it.
    queryKey: [...CREW_SIGN_IN_ROW_KEY, slug],
    queryFn: async () => {
      const { connections } = await api.connectionsStatus()
      return connections.find(entry => entry.slug === slug) ?? null
    },
    enabled: slug !== null,
    // The row follows the agent backend, a preview switch and other tabs, all
    // changed elsewhere: read it again each time a card shows it, and on every
    // refresh frame (`serverState` ALL_TARGETS) while it stays shown.
    staleTime: 0,
    refetchInterval: refetchWhileFailed,
  })
  // A re-read with no row cached clears `error` while it runs, so `isError` would
  // turn `failed` into `loading` and the notice would blink out for each re-read.
  // A card shown mid-re-read holds no error, so it waits for the read instead.
  const held = useHeldReadError(query)
  if (held.failed && held.error !== null) return { state: 'failed', error: held.error }
  if (!query.isSuccess) return { state: 'loading' }
  return { state: 'ok', row: query.data }
}

export default function ConnectionNoSignInNotice({ slug, read, recorded, onDismiss, onStage }: {
  slug: string
  read: CrewSignInRead
  /** The card's own failure text, for the `recorded` line. */
  recorded: string
  onDismiss: () => void
  /** Stages the hand-off in this chat's own composer. */
  onStage: (text: string) => void
}) {
  const outcome = noSignInOutcome(read)
  // The registry is its own chunk, so a chat page does not load it up front.
  const name = useQuery({
    queryKey: ['connection-provider-name', slug],
    queryFn: async () => (await import('../pages/connections/registry')).CONNECTION_PROVIDERS.find(p => p.slug === slug)?.name ?? slug,
    staleTime: Infinity,
  })
  if (outcome.line === 'none' || name.isPending) return null
  const provider = name.data ?? slug
  const message = outcome.line === 'kas'
    ? i18nT('pages.connectionsPage.mint_failure_no_sign_in_request_kas', { provider })
    : outcome.line === 'other'
      ? i18nT('pages.connectionsPage.mint_failure_no_sign_in_request', { provider })
      : recorded
  return (
    <div className="mt-3">
      {/* Hand-off is safe: a Connect card has no field a person types, and
          onStage drafts in this chat's own composer without leaving the page. */}
      <ErrorNotice
        variant="inline"
        testId="change-card-error"
        message={message}
        report={read.state === 'failed' ? reportForError(read.error) : undefined}
        onDismiss={onDismiss}
        askAgent
        onStage={onStage}
        actionPlacement="below-on-phone"
      />
      {outcome.link && (
        <div className="mt-1 flex min-h-11 items-center text-[13px] font-medium" data-testid="change-card-crew-sign-in-link">
          <CrewSignInSettingLink />
        </div>
      )}
    </div>
  )
}
