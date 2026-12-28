import type { ReactNode } from 'react'
import { AlertTriangle, Braces, RefreshCw, Trash2 } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { Btn, Toggle } from '../../components/ui'
import { fmtDateTime } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { McpGlobalScope, McpScopePresence, McpServer } from '../../types'
import { SECRETS_GUIDE_ROUTING_URL } from '../../utils/docsLink'
import { timeAgo } from '../../utils/timeAgo'
import McpAppOrigins from './McpAppOrigins'
import McpDisabledWhere from './McpDisabledWhere'
import McpLastFailure from './McpLastFailure'
import McpPolicyNote from './McpPolicyNote'
import McpRowClientSecret from './McpRowClientSecret'
import McpServerSignIn, { type McpSignInPlan } from './McpServerSignIn'
import { McpFixButton, type McpServerOps } from './McpServerRow'
import McpToolsPanel from './McpToolsPanel'
import { asksForSignIn, canCheck, disabledInSharedConfig, isEditable, failedLast, isRemovable, keyOnOAuthServer, lastCheckedAt, mcpFix, mcpReasonLine, mcpSourceLabel, tempRefusalNote, type McpFix, type McpStatusKind, type PendingChange, type ScopeKey } from './mcpServerModel'

function Fact({ label, tip, children }: { label: string; tip?: string; children: ReactNode }) {
  return (
    <div className="flex gap-3 py-1.5 text-[13px]">
      <dt className="w-20 shrink-0 text-muted">{label}{tip && <span className="ml-1 inline-flex align-middle"><InfoTip text={tip} placement="top" /></span>}</dt>
      <dd className="m-0 min-w-0 flex-1 break-words text-text">{children}</dd>
    </div>
  )
}

function Warning({ testId, children }: { testId?: string; children: ReactNode }) {
  return (
    <div className="flex gap-2 text-[13px] text-warn-text" data-testid={testId}>
      <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
      <div className="min-w-0 break-words">{children}</div>
    </div>
  )
}

/** Where the server is on: chats here, and the Kiro CLI and IDE that share its
 *  config. A switch that was moved and waits for Apply says so in its tip. */
function OnIn({ server, on, pending, locked, builtinLocked, extraScopes, onToggle }: {
  server: McpServer
  on: McpScopePresence
  pending: PendingChange | undefined
  locked: boolean
  builtinLocked: boolean
  extraScopes: McpGlobalScope[]
  onToggle: (scope: ScopeKey) => void
}) {
  const scopes: McpGlobalScope[] = [
    { id: 'kirocrew', label: i18nT('pages.overview.mcpTab.kirocrew') },
    { id: 'kiroGlobal', label: i18nT('pages.mcpServers.scope_kiro') },
    ...extraScopes,
  ]
  return (
    <span className="flex flex-wrap gap-x-5 gap-y-2">
      {scopes.map(({ id, label }) => {
        const pinned = id === 'kirocrew' && builtinLocked
        const staged = pending?.scopes?.[id] !== undefined
        const title = pinned
          ? i18nT('pages.overview.mcpTab.scope_builtin', { label })
          : locked && disabledInSharedConfig(server)
            ? i18nT('pages.overview.mcpTab.scope_disabled_in_config', { label })
            : staged
              ? i18nT(on[id] ? 'pages.mcpServers.staged_on' : 'pages.mcpServers.staged_off')
              : undefined
        return (
          <span key={id} title={title} data-scope={id} data-staged={staged ? 'true' : undefined} className={`inline-flex items-center gap-2 ${staged ? 'rounded ring-1 ring-warn ring-offset-2 ring-offset-card' : ''}`}>
            <Toggle checked={!!on[id] && (!locked || pinned)} disabled={locked || pinned} onChange={() => onToggle(id)} label={label} />
            {label}
          </span>
        )
      })}
    </span>
  )
}

/** Check again and edit. The fix comes first when it is one of the two; a sign-in
 *  has its own control and a config path is a chip in its sentence. */
function Actions({ server: s, kind, fix, ops }: { server: McpServer; kind: McpStatusKind; fix: McpFix | null; ops: McpServerOps }) {
  const first = fix === 'sign_in' || fix === 'copy_path' ? null : fix
  return (
    <div className="flex flex-wrap gap-2 empty:hidden">
      {first && <McpFixButton server={s} fix={first} ops={ops} primary />}
      {first !== 'reconnect' && canCheck(kind) && <Btn onClick={() => ops.reconnect(s)}><RefreshCw size={13} /> {i18nT('pages.mcpServers.reconnect')}</Btn>}
      {first !== 'edit' && first !== 'fix_key' && isEditable(s) && <Btn onClick={() => ops.edit(s)}><Braces size={13} /> {i18nT('pages.mcpServers.edit_setup')}</Btn>}
    </div>
  )
}

/**
 * Everything about one server: what went wrong and its full text, the one fix,
 * its sign-in, where it runs and where it is on, and its tools. The list beside
 * it stays short because all of this is here.
 */
export default function McpServerDetail({ server: s, kind, plan, connectionsUi, on, pending, pendingTools, listsTools, denyNotice, extraScopes, builtinLocked, busy, canHandOff, checkFailed, linked, signInStart, ops, onSignInStarted, onSignInLive, onSecretDraft, onToggleScope, onToggleTool }: {
  server: McpServer
  kind: McpStatusKind
  plan: McpSignInPlan
  connectionsUi: boolean
  on: McpScopePresence
  pending: PendingChange | undefined
  pendingTools: Record<string, boolean> | undefined
  listsTools: boolean
  denyNotice: ReactNode
  extraScopes: McpGlobalScope[]
  builtinLocked: boolean
  busy: boolean
  /** False while edits are staged: a chat hand-off would drop them. */
  canHandOff: boolean
  /** The last Reconnect could not run, so the status is the one from before it. */
  checkFailed: boolean
  linked: boolean
  signInStart: boolean
  ops: McpServerOps
  onSignInStarted: () => void
  onSignInLive: (name: string, live: boolean) => void
  onSecretDraft: (name: string, drafting: boolean) => void
  onToggleScope: (scope: ScopeKey) => void
  onToggleTool: (tool: string, enabled: boolean) => void
}) {
  const configOff = disabledInSharedConfig(s)
  const checkedAt = lastCheckedAt(s)
  const probeError = s.status === 'error' ? s.error : undefined
  // The probe never started this server and says why; nothing failed.
  const notProbed = s.status === 'outdated' && !s.probeFailing ? s.error : undefined
  const locked = configOff || kind === 'blocked'
  const signInHere = kind === 'sign_in_needed' || kind === 'signed_in' || asksForSignIn(s) || failedLast(s)
  return (
    <div className="flex flex-col gap-4" data-testid="mcp-server-detail">
      {kind === 'blocked' && <McpPolicyNote reason={s.policyBlocked} />}
      {checkFailed && <ErrorNotice variant="inline" actionPlacement="below-on-phone" message={i18nT('pages.mcpServers.reconnect_failed')} askAgent={canHandOff} testId="mcp-reconnect-failed" />}
      {probeError && (
        <ErrorNotice
          title={mcpReasonLine(s, kind) || undefined}
          message={probeError}
          messagePlacement="below"
          messageClassName="whitespace-pre-wrap break-words font-mono text-[12px]"
          askAgent={canHandOff}
          testId="mcp-probe-error"
        />
      )}
      {/* A configured Authorization header that the server rejected reads as an opaque
          HTTP code. When the same response advertised OAuth, the fact to act on is
          that no static token can satisfy this server. */}
      {keyOnOAuthServer(s) && <Warning>{i18nT('pages.mcpServers.oauth_not_a_token')}</Warning>}
      <McpLastFailure row={s} askAgent={canHandOff} />
      {s.probeFailing && <p className="m-0 text-[13px] text-text" data-testid="mcp-checks-stopped">{i18nT('pages.mcpServers.checks_stopped', { count: s.probeFailures ?? 0 })}</p>}
      {configOff && <McpDisabledWhere server={s} />}
      {s.agentDropped && (
        /* The agent never got this server, whatever the probe said: the rebuild could
           not find its program. */
        <Warning testId="mcp-agent-dropped">
          {i18nT('pages.overview.mcpTab.agent_dropped_not_found', { command: s.agentDropped.command })}
          <span className="mt-0.5 block">{i18nT('pages.mcpServers.agent_dropped_fix')}</span>
        </Warning>
      )}
      {s.ownEntryUnused && (
        /* The row is the shipped server; the user's own same-named entry never runs,
           and nothing else on screen says so. */
        <Warning testId="mcp-own-entry-unused">
          {i18nT('pages.overview.mcpTab.own_entry_unused', { file: s.ownEntryUnused.file, command: s.ownEntryUnused.command })}
          <span className="mt-0.5 block">{i18nT('pages.overview.mcpTab.own_entry_unused_fix')}</span>
        </Warning>
      )}
      {notProbed && (
        <Warning testId="mcp-not-probed-reason">
          {notProbed}
          <a href={SECRETS_GUIDE_ROUTING_URL} target="_blank" rel="noopener noreferrer" className="mt-0.5 block text-accent hover:underline">
            {i18nT('pages.overview.mcpTab.not_probed_routing_guide')}
          </a>
        </Warning>
      )}
      {s.tempRefusals?.map(r => r.cause === 'check-failed'
        ? <ErrorNotice key={r.key} message={tempRefusalNote(r)} askAgent={canHandOff} testId="mcp-temp-refusal-check-failed" />
        : <Warning key={r.key}>{tempRefusalNote(r)}</Warning>)}
      {signInHere && !configOff && (
        <McpServerSignIn server={s} plan={plan} connectionsUi={connectionsUi} autoStart={signInStart} onStarted={onSignInStarted} onLive={onSignInLive} />
      )}
      <Actions server={s} kind={kind} fix={mcpFix(s, kind, !!plan.target)} ops={ops} />
      <dl className="m-0">
        {(s.command || s.url) && (
          <Fact label={i18nT(s.url ? 'pages.mcpServers.fact_address' : 'pages.mcpServers.fact_runs')}>
            <code className="[overflow-wrap:anywhere] font-mono text-[12px]">{s.url || [s.command, ...(s.args ?? [])].join(' ')}</code>
          </Fact>
        )}
        <Fact label={i18nT('pages.mcpServers.fact_source')}>{mcpSourceLabel(s)}</Fact>
        {checkedAt > 0 && (
          <Fact label={i18nT('pages.mcpServers.fact_checked')}>
            <span title={fmtDateTime(checkedAt * 1000)}>{timeAgo(checkedAt)}</span>
          </Fact>
        )}
        <Fact label={i18nT('pages.mcpServers.fact_on_in')} tip={i18nT('pages.mcpServers.on_in_hint')}>
          <OnIn server={s} on={on} pending={pending} locked={locked} builtinLocked={builtinLocked} extraScopes={extraScopes} onToggle={onToggleScope} />
        </Fact>
        {/* A Bot's worker gets a server only from that Bot's own abilities
            (docs/architecture/agent-mcp-and-skill-reach.md,
            docs/decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md). */}
        {!builtinLocked && <Fact label={i18nT('pages.mcpServers.fact_bots')}>{i18nT('pages.mcpServers.bots_note')}</Fact>}
        {s.appOrigins && (
          <Fact label={i18nT('pages.mcpServers.fact_app_origins')} tip={i18nT('pages.mcpServers.app_origins_hint')}>
            <McpAppOrigins origins={s.appOrigins} />
          </Fact>
        )}
      </dl>
      <McpRowClientSecret server={s} linked={linked} onDraftChange={onSecretDraft} />
      {listsTools && s.tools && (
        <McpToolsPanel
          server={s.name}
          tools={s.tools}
          disabledTools={s.disabledTools || []}
          offInFile={s.disabledToolsShared || []}
          pendingTools={pendingTools}
          locked={s.enabled === false || kind === 'blocked'}
          notice={denyNotice}
          onToggleTool={onToggleTool}
        />
      )}
      {isRemovable(s) ? (
        <div>
          {/* Its own line: it is not a peer of the two actions above. */}
          <Btn danger disabled={busy} onClick={() => ops.remove(s)}><Trash2 size={13} /> {i18nT('pages.mcpServers.remove')}</Btn>
        </div>
      ) : (
        <p className="m-0 text-[12px] text-muted" data-testid="mcp-not-removable">
          {s.app ? i18nT('pages.mcpServers.app_owned_note', { app: s.app }) : i18nT('pages.mcpServers.builtin_note')}
        </p>
      )}
    </div>
  )
}
