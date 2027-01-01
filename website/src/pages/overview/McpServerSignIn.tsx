import type { ReactNode } from 'react'
import { Trans } from 'react-i18next'
import { Link } from 'react-router-dom'
import { CrewSignInSettingLink } from '../../components/CrewSignInSettingLink'
import { connectionsOAuthClientEntryId } from '../../components/commandPalette/settingsManual'
import { settingsPath } from '../../components/settingsPath'
import { i18nT } from '../../i18n/t'
import type { McpServer } from '../../types'
import { connectionProviderForServer, providerOwningRow, vendorPendingProviderForServer, type ConnectionProvider } from '../connections/registry'
import McpRowSignIn, { type McpSignInTarget } from './McpRowSignIn'
import { kasCannotSignIn } from './mcpKasSignIn'
import { asksForSignIn, mcpAuthState, signInMayFix } from './mcpServerModel'

/** What this row can do about its sign-in, worked out once for the row and its details. */
export interface McpSignInPlan {
  /** The sign-in cannot finish on the harness chats run on. */
  unsupported: boolean
  /** The vendor that refuses it, when it is the vendor and not the entry's own settings. */
  vendorPending?: string
  /** The in-place sign-in this row can start, or undefined when it can start none. */
  target?: McpSignInTarget
  managedProvider?: ConnectionProvider
}

/**
 * A curated provider signs in by its registry slug. Any other remote server
 * signs in by its exact name only when the gateway reports `ownerSignIn`: the
 * owner added it from the dashboard at this url. A server an agent, a session
 * or a hand edit added keeps the chat guidance, and the gateway refuses its
 * mint regardless. The gateway never sets `ownerSignIn` on a name it would
 * refuse to mint for, so this check is the whole rule here.
 *
 * With `connections_ui` off chat asks for sign-ins. No chat can renew one Crew
 * holds, so once its provider refused it the row still can.
 */
function signInTargetFor(s: McpServer, managedProvider: ConnectionProvider | undefined, connectionsUi: boolean): McpSignInTarget | undefined {
  const refused = !!s.authCrewHeld && !!s.authGrantRefused
  if ((!connectionsUi && !refused) || s.connectionNeedsCrewSignIn === true) return undefined
  // Slack's vault-only client needs the card to normalize the URL before minting.
  // A row with headers of its own signs in by itself, and the mint refuses it with
  // 409 `crew_sign_in_required`.
  // shortcut: any header counts, not only a credential one; a harmless header
  // gets the card link instead of Sign in, unless Crew holds its sign-in.
  if (managedProvider?.slug === 'slack'
    && (s.url !== managedProvider.mcp_url || (!refused && Object.keys(s.headers ?? {}).length > 0))) return undefined
  if (managedProvider) return { slug: managedProvider.slug }
  return s.ownerSignIn === true ? { server: s.name } : undefined
}

export function mcpSignInPlan(s: McpServer, { onKas, connectionsUi }: { onKas: boolean; connectionsUi: boolean }): McpSignInPlan {
  const managedProvider = connectionProviderForServer(s)
  const vendorPending = s.clientId ? undefined : vendorPendingProviderForServer(s)?.name
  const unsupported = kasCannotSignIn(s, managedProvider, onKas, vendorPending)
  return { unsupported, vendorPending, managedProvider, target: unsupported ? undefined : signInTargetFor(s, managedProvider, connectionsUi) }
}

/** The sentence for a sign-in KAS cannot do, naming the vendor when it is the
 *  vendor that refuses. It offers no harness switch: a Kiro CLI pick runs on KAS
 *  wherever kiro-cli offers its v3 engine (`kiro_cli_pick_backend`), so the
 *  switch would not reach the sign-in either. */
function KasSignInUnsupported({ vendor }: { vendor?: string }) {
  return (
    <span className="text-warn-text text-[13px]" data-testid="mcp-sign-in-unsupported">
      {vendor
        ? i18nT('pages.overview.mcpTab.sign_in_unsupported_vendor_pending', { provider: vendor })
        : i18nT('pages.overview.mcpTab.sign_in_unsupported_on_kas')}
    </span>
  )
}

/** The card setup a sign-in waits for, or undefined when it waits for none. */
function setupNotice(s: McpServer, plan: McpSignInPlan, connectionsUi: boolean): ReactNode {
  const crewProvider = s.connectionNeedsCrewSignIn === true ? providerOwningRow(s) : undefined
  if (crewProvider) return (
    <span className="text-warn-text text-[13px]">
      <Trans
        i18nKey="pages.connectionsPage.needs_crew_sign_in_help"
        values={{ provider: crewProvider.name, tab: i18nT('settings.tabs.agent.label') }}
        components={{ settingsLink: <Link to={settingsPath({ tab: 'agent' })} className="underline hover:text-accent transition-colors" /> }}
      />{' '}
      <CrewSignInSettingLink />
    </span>
  )
  if (connectionsUi && plan.managedProvider && !plan.target) return (
    <Link
      to={settingsPath({ tab: 'connections', sub: 'connections', highlight: connectionsOAuthClientEntryId(plan.managedProvider.slug) })}
      className="text-[13px] underline hover:text-accent transition-colors"
    >
      {i18nT('pages.connectionsPage.open_managed_connection', { provider: plan.managedProvider.name })}
    </Link>
  )
  return undefined
}

/**
 * The sign-in half of a server's details: the control that signs in here, or the
 * one sentence that says where the sign-in happens instead. It renders nothing
 * for a server that asked for no sign-in.
 *
 * A failing server is included when its failure may be the sign-in: it advertised
 * OAuth, or the provider refused the grant Crew holds.
 */
export default function McpServerSignIn({ server: s, plan, connectionsUi, autoStart, onStarted, onLive }: {
  server: McpServer
  plan: McpSignInPlan
  connectionsUi: boolean
  /** The row's own Sign in was pressed: start at once instead of asking twice. */
  autoStart?: boolean
  onStarted?: () => void
  onLive?: (name: string, live: boolean) => void
}) {
  const auth = mcpAuthState(s)
  const failing = signInMayFix(s)
  const notice = setupNotice(s, plan, connectionsUi)
  const control = (again: boolean) => plan.target && (
    <McpRowSignIn target={plan.target} serverName={s.name} again={again} kasChatNote={s.kasChatSignIn} harnessNote={s.harnessSignInUnused} autoStart={autoStart} onStarted={onStarted} onLive={onLive} />
  )
  const wrap = (body: ReactNode, hint?: string) => (
    <div className="flex flex-col items-start gap-1" data-testid="mcp-server-sign-in">
      {body}
      {hint && <span className="text-muted text-[12px]">{hint}</span>}
    </div>
  )
  if (failing) {
    if (plan.unsupported) return wrap(<KasSignInUnsupported vendor={plan.vendorPending} />)
    if (notice) return wrap(notice)
    // A Crew-held sign-in is never checked first: it always asks for consent.
    return plan.target ? wrap(control(true), s.authCrewHeld ? undefined : i18nT('pages.overview.mcpTab.sign_in_again_hint')) : null
  }
  if (auth === 'sign_in_required') {
    if (plan.unsupported) return wrap(<KasSignInUnsupported vendor={plan.vendorPending} />)
    if (plan.target) return wrap(control(s.authGrantRefused === true))
    if (notice) return wrap(notice)
    const owner = providerOwningRow(s)
    // No chat can start this sign-in: the entry names no client of its own, or
    // Crew signs in for it and has no OAuth app yet.
    if (s.connectionNeedsApp === true && owner) return wrap(
      <span className="text-warn-text text-[13px]" data-testid="mcp-sign-in-needs-app">
        {i18nT('pages.overview.mcpTab.sign_in_needs_oauth_app', { provider: owner.name })}{' '}
        <Link
          to={settingsPath({ tab: 'connections', sub: 'connections', highlight: connectionsOAuthClientEntryId(owner.slug) })}
          className="underline hover:text-accent transition-colors"
        >
          {i18nT('pages.connectionsPage.set_up_provider', { provider: owner.name })}
        </Link>
      </span>,
    )
    return wrap(
      <span className="text-text text-[13px]">
        <Trans i18nKey="pages.mcpServers.sign_in_from_chat" components={{ chatLink: <Link to="/chat" className="underline hover:text-accent transition-colors" /> }} />
      </span>,
    )
  }
  if (auth === 'signed_in') {
    // A held grant is Kiro CLI's, which a KAS chat does not use, so the row says
    // the same as one nobody signed in to.
    if (plan.unsupported) return wrap(<KasSignInUnsupported vendor={plan.vendorPending} />)
    if (s.tools?.length || s.authCrewHeld) return null
    if (notice) return wrap(notice)
    // The probe never uses the session's grant, so it cannot list the tools, and an
    // empty list must not read as a broken install.
    if (plan.target) return wrap(control(true), i18nT('pages.mcpServers.signed_in_hint'))
    return wrap(<span className="text-muted text-[13px] break-words" data-testid="mcp-signed-in-no-row-sign-in">{i18nT('pages.overview.mcpTab.signed_in_no_row_sign_in', { name: s.name })}</span>)
  }
  // It refused an anonymous call and published nothing a sign-in could start from,
  // so only a chat, which may already hold a sign-in, can tell.
  if (asksForSignIn(s)) return wrap(
    <span className="text-text text-[13px]" data-testid="mcp-sign-in-unknown">
      <Trans i18nKey="pages.mcpServers.sign_in_unknown" components={{ chatLink: <Link to="/chat" className="underline hover:text-accent transition-colors" /> }} />
    </span>,
  )
  return null
}
