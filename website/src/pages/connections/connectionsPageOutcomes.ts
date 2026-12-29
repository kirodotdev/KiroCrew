/**
 * What the page says when a sign-in or a Disconnect ends, from the gateway's own
 * answer. Pure: the page decides when to say it and on which card.
 */
import { api } from '../../api/client'
import { fmtList, joinSentences } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { OAUTH_ENDPOINT_ALLOWLIST_GUIDE_URL } from '../../utils/docsLink'
import { disconnectFeedback, isDeclinedReason, type Feedback } from './connectionsPageCardState'
import type { ConnectionStatusRow } from './connectionsPageApi'
import { adminGuideOf, tokenListPagesOf } from './connectionsPageView'
import { mintFailureText } from './mintFailureText'
import type { ConnectionProvider } from './registry'

export interface MintFailure {
  provider: ConnectionProvider
  reason?: string
  endpoint?: string
  port?: number
}

/** The line for a sign-in that ended with no connection. */
export function mintFailureFeedback({ provider, reason, endpoint, port }: MintFailure): Feedback {
  const name = provider.name
  if (isDeclinedReason(reason)) return declinedFeedback(provider, reason, false)
  const actionFailed = (error: string) => i18nT('pages.connectionsPage.action_failed', { error })
  const failed: Feedback = {
    kind: 'error',
    text: actionFailed(mintFailureText(name, { reason, endpoint, port }) ?? i18nT('pages.connectionsPage.mint_failure_unknown')),
  }
  switch (reason) {
    case 'crew_oauth_callback_invalid_scope':
    case 'crew_oauth_callback_unauthorized_client': {
      // A refusal an organization's policy can cause links the provider's admin
      // checklist, when the registry names one.
      const guide = adminGuideOf(provider)
      return guide ? { ...failed, help: { href: guide } } : failed
    }
    case 'mint_kiro_cli_missing':
      // The switch that would serve this card when it can, else the plain sentence.
      return { ...failed, crewSignIn: { text: actionFailed(i18nT('pages.connectionsPage.mint_failure_turn_on_crew_sign_in')) } }
    case 'mint_no_sign_in_request':
      // The server reported ready without asking for a sign-in, so a retry ends
      // the same way. A card that MCP sign-in by Kiro Crew would serve once
      // turned on shows the line naming that switch instead.
      return {
        ...failed,
        crewSignIn: { text: actionFailed(i18nT('pages.connectionsPage.mint_failure_no_sign_in_request_kas', { provider: name })) },
      }
    case 'mint_url_rejected':
      return endpoint
        ? {
            ...failed,
            detail: i18nT('pages.connectionsPage.mint_failure_url_rejected_endpoint_detail', { endpoint }),
            help: { href: OAUTH_ENDPOINT_ALLOWLIST_GUIDE_URL },
          }
        : failed
    default:
      return failed
  }
}

/** The provider turned the sign-in away. `nothingAdded` only once the entry this
 *  attempt added is confirmed gone: the line must not claim it before that. */
export function declinedFeedback(provider: ConnectionProvider, reason: string | undefined, nothingAdded: boolean): Feedback {
  const guide = adminGuideOf(provider)
  const declined = reason !== 'mint_sign_in_rejected'
  return {
    kind: 'warning',
    declined: true,
    text: joinSentences([
      declined ? i18nT('pages.connectionsPage.declined') : i18nT('pages.connectionsPage.not_accepted', { provider: provider.name }),
      nothingAdded ? i18nT('pages.connectionsPage.nothing_added') : '',
    ]),
    ...(declined && guide ? { help: { href: guide } } : {}),
  }
}

/** The change is stored, but new chats do not follow it yet. */
export function notAppliedFeedback(): Feedback {
  return { kind: 'error', text: i18nT('components.agentSpecNotRewrittenNotice.saved_but_not_applied') }
}

/** A new token is saved, but a copy of the old one is left until the gateway restarts. */
export function oldTokenCopyLeftFeedback(): Feedback {
  return { kind: 'warning', text: i18nT('pages.connectionsPage.old_token_copy_left') }
}

type DisconnectResult = Awaited<ReturnType<typeof api.connectionsDisconnect>>

/**
 * What a Disconnect did, each fact on its own: the GRANT clause says only what
 * happened to the stored sign-in, the ENTRY clause is added whenever the gateway
 * left the entry alone, and the SPEC clause when new chats may still load it. A
 * single message once asserted a second fact it had never tested.
 *
 * A surviving grant is an `error` (this endpoint exists to prevent it); a census
 * gap and an entry that is not ours are a `warning` (nothing failed, but the
 * click did not do what it says); a grant kept for a NAMED sharer needs nothing
 * from the user, so it stays a success.
 *
 * `serverName`: the entry the gateway left alone. MCP Servers is where it is
 * managed, and its list leaves out what Connections covers, so the line links there.
 */
export function disconnectOutcome(
  provider: ConnectionProvider,
  result: DisconnectResult,
  serverName?: string,
  authKind?: ConnectionStatusRow['authKind'],
): Feedback {
  const survived = result.grantSurviving.length > 0
  const shared = result.grantSharedWith.length > 0
  const censusGap = !shared && result.grantCensusIncomplete
  const entryKept = !result.entryRemoved
  // Nothing here was this provider's to remove, so the click changed nothing.
  // The message states only that: `entryRemoved=false` cannot say WHY.
  const entryNotOurs = entryKept && !survived && !shared && !censusGap && !result.grantRemoved
  // Empty is the honest case, not a missing field: `censusIncomplete` is also set
  // by an entry whose URL could not be compared, which names no file.
  const unreadable = result.grantCensusUnreadable ?? []
  const grantClause = survived
    ? i18nT('pages.connectionsPage.disconnect_grant_survived')
    : shared
      ? i18nT('pages.connectionsPage.disconnect_grant_shared', { names: fmtList(result.grantSharedWith) })
      : censusGap
        ? unreadable.length > 0
          ? i18nT('pages.connectionsPage.disconnect_census_incomplete_source', { source: unreadable[0] })
          : i18nT('pages.connectionsPage.disconnect_census_incomplete')
        : result.grantRemoved && entryKept
          ? i18nT('pages.connectionsPage.disconnect_entry_not_ours')
          : entryKept
            ? '' // no sign-in existed and the entry stayed: the entry clause is the whole story
            : i18nT('pages.connectionsPage.disconnected_here')
  const entryClause = entryKept && (survived || shared || !result.grantRemoved)
    ? i18nT('pages.connectionsPage.disconnect_entry_left_alone')
    : ''
  // Only when the entry actually left the config: a click that removed nothing
  // changed nothing the agent spec should follow.
  const specNotRewritten = result.agentSpecRewritten === false && result.entryRemoved
  // The gateway's copies of the agent files may still hold the removed token.
  const copyLeft = result.gatewayRestartRequired === true
  const line = disconnectFeedback(
    provider,
    joinSentences([
      grantClause,
      entryClause,
      specNotRewritten ? i18nT('pages.connectionsPage.disconnect_spec_not_rewritten') : '',
      copyLeft ? i18nT('pages.connectionsPage.old_token_copy_left') : '',
    ]),
    survived || specNotRewritten ? 'error' : censusGap || entryNotOurs || copyLeft ? 'warning' : 'info',
  )
  const pages = tokenListPagesOf(provider, authKind)
  return {
    ...line,
    ...(pages && { revoke: undefined, tokenPages: { pages, provider: provider.name } }),
    ...(entryKept && serverName && { server: serverName }),
  }
}
