import { Check, EyeOff, Globe, KeyRound, Monitor, MessagesSquare, MousePointerClick, Plug, ShieldAlert, Webhook, Wrench } from 'lucide-react'
import { connectionCallLabel, connectionCallSelectable, connectionName, connectionSlugOf, type ConnectionCallsGrant } from '../components/appstore/connectionCallLabel'
import { connectionCardHref, MCP_SERVERS_HREF } from './connections/connectionsLinks'
import { acpBackendName } from '../api/acpBackend'
import { CrewSignInSettingLink } from '../components/CrewSignInSettingLink'
import { fmtList } from '../i18n/format'
import { Link } from 'react-router-dom'
import { Trans } from 'react-i18next'
import { useState } from 'react'
import { i18nT } from '../i18n/t'
import { api } from '../api/client'
import { Badge, Toggle } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { desktopCapabilityLine, knownDesktopCapabilities, type DesktopCapability } from '../components/appstore/desktopCapabilities'
import { browserVerbLine, knownBrowserVerbs, type BrowserVerb } from '../components/appstore/browserVerbs'
import { hostDataLine, isExportEntry, knownHostData, type HostDataEntry } from '../components/appstore/hostData'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { PREVIEW_APP_BROWSER_SDK } from '../utils/previewFlags'
import { appHostCost } from '../utils/appHostCost'
import { chatLaunchLine, chatLaunchScopeLine, knownChatLaunch } from '../components/appstore/chatLaunch'
import { recipeLine } from '../components/appstore/browserRecipes'
import { BrowserRecipeList, type BrowserRecipeItem } from '../components/appstore/BrowserRecipeList'
import type { AgentToolGrant } from '../components/appstore/agentTools'
import type { StagedGrantRows } from '../components/appstore/types'
import { ownBotsAskAgainHow } from './AppDetailOwnBotNames'
// The App page's Crew API rows use the trust prompt's plain scope lines.
export { crewApiScopeLine, makesOwnBots, runsToolsUnasked } from '../components/appstore/crewApiScopes'

export { browserVerbLine, knownBrowserVerbs, knownDesktopCapabilities }
export { default as AppDetailAgentTools } from './AppDetailAgentTools'

// The declared-grant boxes of the detail page's permissions card, and the
// reach lines of its "approve new permissions" notice. They live here because
// `AppDetailPage.tsx` is at the file line cap.

/** `permissions.workerAutoApprove`, marked while an update holds it back. */
export function WorkerAutoApproveBox({ staged }: { staged: boolean }) {
  return (
    <div className="rounded-md border border-warn/30 bg-warn-subtle px-2.5 py-2">
      <div className="flex items-start gap-2 text-text">
        <ShieldAlert size={13} className="mt-[2px] shrink-0 text-warn" />
        <span>{i18nT('pages.appDetailPage.worker_auto_approve_desc')}</span>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>workerAutoApprove</code>
        {staged && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
      </div>
    </div>
  )
}

/** The whole-permission grants with no box of their own: the manifest key, the app row's grant, and what it allows. */
const FLAG_GRANTS = [
  ['members', 'membersGrant', () => i18nT('pages.appDetailPage.grants_reconsent_members')],
  ['unattended', 'unattendedGrant', () => i18nT('pages.appDetailPage.grants_reconsent_unattended')],
  ['slack', 'slackGrant', () => i18nT('pages.appDetailPage.grants_reconsent_slack')],
  ['pods', 'podsGrant', podsLine],
  ['pullRequests', 'pullRequestsGrant', () => i18nT('pages.appDetailPage.grants_reconsent_pull_requests')],
  ['hosts', 'hostsGrant', () => i18nT('pages.appDetailPage.grants_reconsent_hosts', appHostCost())],
] as const

function podsLine() {
  return `${i18nT('pages.appDetailPage.grants_reconsent_pods')} ${i18nT('pages.appDetailPage.grants_reconsent_pods_lifecycle')} ${i18nT('components.appstore.trustAppModal.pods_lifecycle_files')}`
}

/** One box for each of `FLAG_GRANTS` the manifest declares, tagged while it waits for the owner. */
export function FlagGrantBoxes({ app }: {
  app: StagedGrantRows & { manifest?: { permissions?: { [K in (typeof FLAG_GRANTS)[number][0]]?: boolean } } }
}) {
  return (
    <>
      {FLAG_GRANTS.filter(([key]) => app.manifest?.permissions?.[key] === true).map(([key, grant, line]) => (
        <div key={key} className="rounded-md border border-border px-2.5 py-2" data-testid={`flag-grant-${key}`}>
          <div className="flex items-start gap-2 text-text">
            <KeyRound size={13} className="mt-[2px] shrink-0 text-muted" />
            <span>{line()}</span>
          </div>
          <div className="mt-1.5 text-[11px] text-muted">
            {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>{key}</code>
            {app[grant]?.staged && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
          </div>
        </div>
      ))}
    </>
  )
}

/** `permissions.chatSlots`: the app opens and drives chat sessions of its own. */
export function ChatSlotsBox() {
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="chat-slots">
      <div className="flex items-start gap-2 text-text">
        <MessagesSquare size={13} className="mt-[2px] shrink-0 text-muted" />
        <span>{i18nT('pages.appDetailPage.chat_slots_desc')}</span>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>chatSlots</code>
      </div>
    </div>
  )
}

/** `permissions.chatLaunch`: the person's chats the app's page may open; nothing when undeclared. */
export function ChatLaunchBox({ declared }: { declared: unknown }) {
  const launch = knownChatLaunch(declared)
  if (!launch) return null
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="chat-launch">
      <div className="flex items-start gap-2 text-text">
        <MessagesSquare size={13} className="mt-[2px] shrink-0 text-muted" />
        <span>{chatLaunchLine(launch, 'detail')}</span>
      </div>
      <div className="mt-1 text-muted">{chatLaunchScopeLine(launch)}</div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>chatLaunch</code>
      </div>
    </div>
  )
}

/**
 * `permissions.webhookSource`: the app takes inbound webhooks on its own route, and the
 * security policy permits them under the app's own name.
 */
export function WebhookSourceBox({ source }: { source: string }) {
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="webhook-source">
      <div className="flex items-start gap-2 text-text">
        <Webhook size={13} className="mt-[2px] shrink-0 text-muted" />
        <span>{i18nT('pages.appDetailPage.webhook_source_desc')}</span>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.webhook_source_id')}: <code data-testid="webhook-source-id">{source}</code>
      </div>
    </div>
  )
}

/** `permissions.webhookConnections`: the app makes webhook tokens for its own Bots and chats. */
export function WebhookConnectionsBox() {
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="webhook-connections">
      <div className="flex items-start gap-2 text-text">
        <Webhook size={13} className="mt-[2px] shrink-0 text-muted" />
        <span>{i18nT('pages.appDetailPage.webhook_connections_desc')}</span>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>webhookConnections</code>
      </div>
    </div>
  )
}

/** `permissions.hiddenSessions`: the app's own chats are left out of the session lists. */
export function HiddenSessionsBox() {
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="hidden-sessions">
      <div className="flex items-start gap-2 text-text">
        <EyeOff size={13} className="mt-[2px] shrink-0 text-muted" />
        <span>{i18nT('pages.appDetailPage.hidden_sessions_desc')}</span>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>hiddenSessions</code>
      </div>
    </div>
  )
}

const REACH_VERBS = ['read', 'send'] as const

/** The known verbs in a `permissions.reachableByUserSessions` value. Anything else grants nothing. */
export function reachVerbs(value: unknown): string[] {
  return Array.isArray(value) ? REACH_VERBS.filter(verb => value.includes(verb)) : []
}

function reachLine(verb: string): string {
  return verb === 'send'
    ? i18nT('pages.appDetailPage.user_session_reach_send')
    : i18nT('pages.appDetailPage.user_session_reach_read')
}

/**
 * What `permissions.reachableByUserSessions` lets the owner's chats do. Each verb an
 * update holds back carries its own "not approved" tag, so an approved verb never
 * reads as waiting.
 */
export function UserSessionReachBox({ declared, staged }: { declared: string[]; staged: string[] }) {
  if (declared.length === 0) return null
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="user-session-reach">
      <div className="flex items-start gap-2 text-text">
        <MessagesSquare size={13} className="mt-[2px] shrink-0 text-muted" />
        <div className="flex flex-col gap-0.5">
          {declared.map(verb => (
            <span key={verb} data-testid={`user-session-reach-${verb}`}>
              {reachLine(verb)}
              {staged.includes(verb) && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
            </span>
          ))}
        </div>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>reachableByUserSessions</code>
      </div>
    </div>
  )
}

/** The reach verbs an update holds back, one line each, for the approval notice. */
export function UserSessionReachStaged({ staged }: { staged: string[] }) {
  return (
    <>
      {staged.map(verb => (
        <div key={verb} className="text-[13px]" data-testid="staged-user-session-reach">{reachLine(verb)}</div>
      ))}
    </>
  )
}

/** The reconsent line for a held-back `permissions.workerAutoApprove`. */
export function WorkerAutoApproveStaged() {
  return <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_worker_auto_approve')}</div>
}

/** The reconsent line for a held-back `permissions.members`. */
export function MembersStaged() {
  return <div className="text-[13px]" data-testid="members-staged">{i18nT('pages.appDetailPage.grants_reconsent_members')}</div>
}

/** The reconsent line for a held-back `permissions.unattended`. */
export function UnattendedStaged() {
  return <div className="text-[13px]" data-testid="unattended-staged">{i18nT('pages.appDetailPage.grants_reconsent_unattended')}</div>
}

/** The reconsent line for a held-back `permissions.slack`. */
export function SlackStaged() {
  return <div className="text-[13px]" data-testid="slack-staged">{i18nT('pages.appDetailPage.grants_reconsent_slack')}</div>
}

/** The reconsent line for a held-back `permissions.pods`. */
export function PodsStaged() {
  return (
    <div className="text-[13px]" data-testid="pods-staged">
      {podsLine()}
    </div>
  )
}

/** The reconsent line for a held-back `permissions.hosts`. */
export function HostsStaged() {
  return <div className="text-[13px]" data-testid="hosts-staged">{i18nT('pages.appDetailPage.grants_reconsent_hosts', appHostCost())}</div>
}

/** The reconsent line for a held-back `permissions.webhookConnections`. */
export function WebhookConnectionsStaged() {
  return <div className="text-[13px]" data-testid="webhook-connections-staged">{i18nT('pages.appDetailPage.grants_reconsent_webhook_connections')}</div>
}

/** The reconsent line for a held-back `permissions.pullRequests`. */
export function PullRequestsStaged() {
  return <div className="text-[13px]" data-testid="pull-requests-staged">{i18nT('pages.appDetailPage.grants_reconsent_pull_requests')}</div>
}

/**
 * What `permissions.desktopCapabilities` lets the app's desktop windows do. Each
 * capability an update holds back carries its own "not approved" tag.
 */
export function DesktopCapabilitiesBox({ declared, staged }: { declared: DesktopCapability[]; staged: DesktopCapability[] }) {
  if (declared.length === 0) return null
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="desktop-capabilities">
      <div className="flex items-start gap-2 text-text">
        <Monitor size={13} className="mt-[2px] shrink-0 text-muted" />
        <div className="flex flex-col gap-0.5">
          {declared.map(cap => (
            <span key={cap} data-testid={`desktop-capability-${cap}`}>
              {desktopCapabilityLine(cap)}
              {staged.includes(cap) && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
            </span>
          ))}
        </div>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>desktopCapabilities</code>
      </div>
    </div>
  )
}

/** The desktop capabilities an update holds back, one line each, for the approval notice. */
export function DesktopCapabilitiesStaged({ staged }: { staged: DesktopCapability[] }) {
  return (
    <>
      {staged.map(cap => (
        <div key={cap} className="text-[13px]" data-testid="staged-desktop-capability">{desktopCapabilityLine(cap)}</div>
      ))}
    </>
  )
}

function HostDataGroup({ label, entries, testId }: { label: string; entries: HostDataEntry[]; testId: string }) {
  if (entries.length === 0) return null
  return (
    <div>
      <div className="text-[13px]">{label}</div>
      <ul className="list-disc pl-5 mt-1 text-[13px]" data-testid={testId}>
        {entries.map(entry => <li key={entry}>{hostDataLine(entry)}</li>)}
      </ul>
    </div>
  )
}

/**
 * `permissions.hostData` entries an update holds back, each in the trust prompt's words.
 * The chat pictures' image bytes go as they are, so with that entry held the copies'
 * label says only text is cleaned, as the trust prompt's lead does.
 */
export function HostDataStaged({ staged }: { staged: string[] }) {
  const entries = knownHostData(staged)
  const copies = entries.filter(isExportEntry)
  return (
    <>
      <HostDataGroup label={i18nT('pages.appDetailPage.grants_reconsent_host_data')} entries={entries.filter(e => !isExportEntry(e))} testId="staged-host-data" />
      <HostDataGroup
        label={copies.includes('export.sessions.attachments')
          ? i18nT('pages.appDetailPage.grants_reconsent_host_exports_with_pictures')
          : i18nT('pages.appDetailPage.grants_reconsent_host_exports')}
        entries={copies}
        testId="staged-host-exports"
      />
    </>
  )
}

/** The held `permissions.hostData` entries' words, for the approval sentence. */
export function hostDataLabels(staged: string[]): string[] {
  return knownHostData(staged).map(hostDataLine)
}

/**
 * What `permissions.browser` lets the app do on its own slots' browser tabs
 * (rfc-app-sdk-browser.md). Each verb not approved yet carries its own tag; with the
 * `app_browser_sdk` preview off, a line says approved verbs do nothing.
 */
export function BrowserVerbsBox({ declared, staged, preview }: { declared: BrowserVerb[]; staged: BrowserVerb[]; preview?: boolean }) {
  // An installed app's row says whether the gateway has the preview on; a store row
  // that is not installed has no grant row, so read the switch itself.
  const switchOn = usePreviewFlag(PREVIEW_APP_BROWSER_SDK)
  if (declared.length === 0) return null
  const previewOn = preview ?? switchOn
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="browser-verbs">
      <div className="flex items-start gap-2 text-text">
        <Globe size={13} className="mt-[2px] shrink-0 text-muted" />
        <div className="flex flex-col gap-0.5">
          {declared.map(verb => (
            <span key={verb} data-testid={`browser-verb-${verb}`}>
              {browserVerbLine(verb)}
              {staged.includes(verb) && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
            </span>
          ))}
          {!previewOn && <span className="text-muted" data-testid="browser-preview-off">{i18nT('components.appstore.trustAppModal.browser_preview_off')}</span>}
        </div>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>browser</code>
      </div>
    </div>
  )
}

/** The browser verbs waiting for the owner, one line each, for the approval notice; *first* names the first-approval button. */
export function BrowserVerbsStaged({ staged, first = false }: { staged: BrowserVerb[]; first?: boolean }) {
  if (staged.length === 0) return null
  return (
    <>
      <div className="text-[13px]" data-testid="staged-browser-note">{i18nT(first ? 'pages.appDetailPage.grants_first_browser' : 'pages.appDetailPage.grants_reconsent_browser')}</div>
      {staged.map(verb => (
        <div key={verb} className="text-[13px]" data-testid="staged-browser-verb">{browserVerbLine(verb)}</div>
      ))}
    </>
  )
}

/** Held-back entries shown as code chips under a catalog line (browser sites, Kiro operations). */
export function StagedCodeList({ label, entries, testId }: { label: string; entries: string[]; testId: string }) {
  if (entries.length === 0) return null
  return (
    <div>
      <div className="text-[13px]">{label}</div>
      <div className="flex flex-wrap gap-1 mt-1" data-testid={testId}>
        {entries.map(o => (
          <code key={o} className="max-w-full break-words bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{o}</code>
        ))}
      </div>
    </div>
  )
}

/** `permissions.kiroOperations`: every declared name, the held-back ones marked. */
export function KiroOperationsBox({ grant }: { grant?: { approved: string[]; staged: string[] } }) {
  const names = [...(grant?.approved || []), ...(grant?.staged || [])]
  if (names.length === 0) return null
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="kiro-operations">
      <div className="flex items-start gap-2 text-text">
        <KeyRound size={13} className="mt-[2px] shrink-0 text-muted" />
        <div className="flex min-w-0 flex-col gap-1">
          <span>{i18nT('pages.appDetailPage.kiro_operations_card_heading')}</span>
          <div className="flex flex-wrap gap-1">
            {names.map(op => (
              <code key={op} data-testid={`kiro-operation-${op}`} className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">
                {op}{grant?.staged.includes(op) && <span className="ml-1 text-warn">· {i18nT('pages.appDetailPage.grant_not_approved')}</span>}
              </code>
            ))}
          </div>
        </div>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>kiroOperations</code>
      </div>
    </div>
  )
}

/** `permissions.connectionCalls`: every declared `<connection>/<tool>` entry, the held-back ones marked.
 *  A Connection whose sign-in Crew does not hold has nothing to approve yet: the card links to Connect it
 *  only where Connect gives Crew the sign-in, and otherwise names the one step: the preview switch,
 *  MCP Servers for a server of the owner's that keeps its own sign-in, or that the harness chats run on
 *  cannot use it yet. */
export function ConnectionCallsBox({ grant }: { grant?: ConnectionCallsGrant }) {
  const entries = [...(grant?.approved || []), ...(grant?.staged || [])]
  if (entries.length === 0) return null
  const waiting = (grant?.staged || []).filter(e => !connectionCallSelectable(grant, e))
  const slugs = [...new Set(waiting.map(connectionSlugOf))]
  const unreadable = slugs.filter(slug => (grant?.unreadable || []).includes(slug))
  const refused = slugs.filter(slug => !unreadable.includes(slug) && (grant?.refused || []).includes(slug))
  const absent = slugs.filter(slug => !unreadable.includes(slug) && !refused.includes(slug))
  const blocked = grant?.connectBlocked || {}
  const signInOff = !!grant?.crewSignInOff && absent.length > 0
  const harnessSignIn = signInOff ? [] : absent.filter(slug => blocked[slug] === 'harness_sign_in')
  const notOwned = signInOff ? [] : absent.filter(slug => blocked[slug] === 'not_owned')
  const notConnected = signInOff ? [] : absent.filter(slug => !blocked[slug])
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="connection-calls">
      <div className="flex items-start gap-2 text-text">
        <Plug size={13} className="mt-[2px] shrink-0 text-muted" />
        <div className="flex min-w-0 flex-col gap-1">
          <span>{i18nT('pages.appDetailPage.connection_calls_card_heading')}</span>
          <div className="flex flex-wrap gap-1">
            {entries.map(e => (
              <code key={e} data-testid={`connection-call-${e}`} className="max-w-full break-words bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">
                {connectionCallLabel(e)}
                {grant?.approved.includes(e) && <span className="flex items-center gap-1 text-[color-mix(in_srgb,var(--ok-text)_60%,var(--text))]"><Check size={11} aria-hidden="true" className="shrink-0" />{i18nT('pages.appDetailPage.grant_approved')}</span>}
                {grant?.staged.includes(e) && <span className="block text-warn">{i18nT('pages.appDetailPage.grant_not_approved')}</span>}
              </code>
            ))}
          </div>
          {signInOff && (
            <span data-testid="connection-calls-sign-in-off" className="text-[11px] text-muted">
              <Trans i18nKey="pages.appDetailPage.connection_calls_sign_in_off" values={{ names: fmtList(absent.map(connectionName)) }} />
            </span>
          )}
          {signInOff && (
            <span data-testid="connection-calls-sign-in-off-link" className="text-[11px] font-medium">
              <CrewSignInSettingLink />
            </span>
          )}
          {harnessSignIn.length > 0 && (
            <span data-testid="connection-calls-harness-sign-in" className="text-[11px] text-muted">
              <Trans
                i18nKey="pages.appDetailPage.connection_calls_harness_sign_in"
                values={{ name: fmtList(harnessSignIn.map(connectionName)), harness: acpBackendName({ id: grant?.chatHarness || '' }) }}
              />
            </span>
          )}
          {notOwned.map(slug => (
            <span key={slug} data-testid={`connection-calls-not-owned-${slug}`} className="text-[11px] text-muted">
              <Trans
                i18nKey="pages.appDetailPage.connection_calls_not_owned"
                values={{ name: connectionName(slug) }}
                components={{ mcpLink: <Link to={MCP_SERVERS_HREF} className="text-accent underline" /> }}
              />
            </span>
          ))}
          {[...notConnected, ...refused].map(slug => (
            <span key={slug} data-testid={`connection-calls-${refused.includes(slug) ? 'refused' : 'not-connected'}-${slug}`} className="text-[11px] text-muted">
              <Trans
                i18nKey={refused.includes(slug) ? 'pages.appDetailPage.connection_calls_refused' : 'pages.appDetailPage.connection_calls_not_connected'}
                values={{ name: connectionName(slug) }}
                components={{ connect: <Link to={connectionCardHref(slug)} className="text-accent underline" /> }}
              />
            </span>
          ))}
          {unreadable.map(slug => (
            // A failed read with nothing unsaved on this card: the hand-off is on.
            <div key={slug} data-testid={`connection-calls-unreadable-${slug}`}>
              <ErrorNotice message={i18nT('pages.appDetailPage.connection_calls_unreadable', { name: connectionName(slug) })} variant="inline" askAgent />
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

/** `permissions.harnessRequirements`: every known declared guarantee, the held-back ones marked. */
export function HarnessRequirementsBox({ grant }: { grant?: { approved: string[]; staged: string[] } }) {
  const names = [...(grant?.approved || []), ...(grant?.staged || [])]
  if (names.length === 0) return null
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="harness-requirements">
      <div className="flex items-start gap-2 text-text">
        <Wrench size={13} className="mt-[2px] shrink-0 text-muted" />
        <div className="flex min-w-0 flex-col gap-1">
          <span>{i18nT('pages.appDetailPage.harness_requirements_card_heading')}</span>
          <div className="flex flex-wrap gap-1">
            {names.map(req => (
              <span key={req} data-testid={`harness-requirement-${req}`} className="inline-flex max-w-full flex-wrap items-center gap-1">
                {/* One unbroken chip: a known name is short, and a cut inside it misreads. */}
                <code className="whitespace-nowrap bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{req}</code>
                {grant?.staged.includes(req) && <Badge variant="warn">{i18nT('pages.appDetailPage.grant_not_approved')}</Badge>}
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}

/** Stored grant entries as list items; an entry that does not parse is left out. */
function recipeItems(entries: string[], staged?: string[], watchOn?: string[]): BrowserRecipeItem[] {
  return entries.flatMap(entry => {
    const line = recipeLine(entry)
    return line ? [{ key: entry, line, staged: staged?.includes(entry), watchOn: watchOn?.includes(entry) }] : []
  })
}

/** The approval notice's row for recipes an update added or changed, in the same words as the card. */
export function StagedBrowserRecipes({ label, entries }: { label: string; entries: string[] }) {
  if (entries.length === 0) return null
  // Approving sends every entry, so one that does not read as a recipe still shows, as stored.
  const unread = entries.filter(entry => !recipeLine(entry))
  return (
    <div>
      <div className="text-[13px]">{label}</div>
      <div className="mt-1 flex flex-col gap-1" data-testid="staged-browser-recipes">
        <BrowserRecipeList items={recipeItems(entries)} />
        {unread.map(entry => (
          <code key={entry} className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{entry}</code>
        ))}
      </div>
    </div>
  )
}

/** `agentTools` an install or update holds back (not the ones the owner turned off): each tool by name and description, never by its entry. */
export function AgentToolsStaged({ staged }: { staged: AgentToolGrant[] }) {
  if (staged.length === 0) return null
  return (
    <div>
      <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_agent_tools')}</div>
      <ul className="mt-1 flex flex-col gap-1 text-[13px]" data-testid="staged-agent-tools">
        {staged.map(tool => (
          <li key={tool.entry}>
            <code className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{tool.name}</code>
            {tool.description && <span className="text-muted"> {tool.description}</span>}
          </li>
        ))}
      </ul>
    </div>
  )
}

/**
 * `permissions.browserRecipes`: every declared recipe as it runs, the held-back ones
 * marked. An approved watch recipe runs only when the page asks until the owner gives
 * the separate run-by-itself yes here (`browserRecipeWatch`), one recipe at a time and
 * never in the notice's approve-all. Offered on a running app only: on a disabled one
 * the enable route would also switch the app on.
 */
export function BrowserRecipesBox({ grant, appName, enabled, onChanged }: {
  grant?: { approved: string[]; staged: string[]; watchOn?: string[]; watchOff?: string[]; preview?: boolean }
  appName?: string
  enabled?: boolean
  onChanged?: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const items = recipeItems([...(grant?.approved || []), ...(grant?.staged || [])], grant?.staged, grant?.watchOn)
  if (items.length === 0) return null
  // Each approved watch recipe's own switch: on is the owner's separate yes, off takes
  // back only that yes (the recipe still runs when the page asks, the app stays on).
  const watchOn = grant?.watchOn || []
  const switchable = [...watchOn, ...(grant?.watchOff || [])].filter(entry => grant?.approved.includes(entry) && recipeLine(entry))
  const setWatch = async (entry: string, on: boolean) => {
    if (!appName) return
    setBusy(true)
    setError('')
    try {
      const result = on
        ? await api.enableApp(appName, false, { api: [], events: [], browserRecipeWatch: [entry] })
        : await api.stopAppRecipeWatch(appName, entry)
      if (result && result.ok === false) setError(String(result.error || ''))
      onChanged?.()
      window.dispatchEvent(new Event('mc:apps-changed'))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="rounded-md border border-border px-2.5 py-2" data-testid="browser-recipes">
      <div className="flex items-start gap-2 text-text">
        <MousePointerClick size={13} className="mt-[2px] shrink-0 text-muted" />
        <div className="flex min-w-0 flex-col gap-1">
          <span>{i18nT('pages.appDetailPage.browser_recipes_card_heading')}</span>
          <BrowserRecipeList items={items} testIdPrefix="browser-recipe-" />
          <p className="text-[11px] text-muted leading-relaxed">{i18nT('pages.appDetailPage.browser_recipes_card_note')}</p>
          {grant?.preview === false && <span className="text-[11px] text-muted" data-testid="browser-recipes-preview-off">{i18nT('components.appstore.trustAppModal.browser_preview_off')}</span>}
          {appName && switchable.map(entry => {
            const name = recipeLine(entry)?.name || ''
            const on = watchOn.includes(entry)
            const label = i18nT('pages.appDetailPage.browser_recipe_watch_switch', { name })
            return (
              <div key={entry} className="flex items-center justify-between gap-2" data-testid={`browser-recipe-watch-${name}`}>
                <span className="text-[12px]">{label}</span>
                {/* Turning it on is an approval, offered on a running app only; off works either way. */}
                <Toggle checked={on} onChange={v => void setWatch(entry, v)} busy={busy} disabled={!on && !enabled} label={label} />
              </div>
            )
          })}
          {switchable.length > 0 && <p className="text-[11px] text-muted leading-relaxed">{i18nT('pages.appDetailPage.browser_recipe_watch_note')}</p>}
          {error && <ErrorNotice message={error} variant="inline" askAgent />}
        </div>
      </div>
      <div className="mt-1.5 text-[11px] text-muted">
        {i18nT('pages.appDetailPage.session_approval_manifest_key')}: <code>browserRecipes</code>
      </div>
    </div>
  )
}

/** The approval notice's last line. Approved agent tools get their own switches on the app page, so with tools held back it names those, not disabling the app. *ownBots*: part of it is for the app's own Bots, so it says how they ask again. */
export function GrantsReconsentUndo({ agentTools, ownBots, name, offInLibrary }: { agentTools: boolean; ownBots: boolean; name: string; offInLibrary?: boolean }) {
  return (
    <span className="text-[13px] text-muted" data-testid="grants-reconsent-undo">
      {agentTools
        ? i18nT('pages.appDetailPage.grants_reconsent_undo_agent_tools')
        : i18nT('pages.appDetailPage.grants_reconsent_undo', { name })}
      {ownBots && <span className="block">{ownBotsAskAgainHow(offInLibrary)}</span>}
    </span>
  )
}
