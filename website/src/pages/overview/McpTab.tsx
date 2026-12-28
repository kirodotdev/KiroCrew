import { useState, useMemo, useRef, useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, Plug, AlertTriangle, Check, ChevronRight, Zap, X, Download, Braces, Lock, ToggleLeft, ToggleRight } from 'lucide-react'
import { AnimatePresence } from 'framer-motion'
import { Trans } from 'react-i18next'
import { Link, useInRouterContext, useSearchParams } from 'react-router-dom'
import { ACP_BACKEND_KAS, ACP_BACKEND_KIRO, configuredAcpBackend, mcpServerDeny, type AcpBackendConfig } from '../../api/acpBackend'
import { api } from '../../api/client'
import type { AcpBackendProbe } from '../../api/client'
import { frontUntilRead } from '../../api/readGate'
import { Card, Btn, Badge, SearchInput, ContentSkeleton } from '../../components/ui'
import InfoTip from '../../components/InfoTip'
import TruncatedText from '../../components/TruncatedText'
import ErrorNotice from '../../components/ErrorNotice'
import AgentSpecNotRewrittenNotice from '../../components/AgentSpecNotRewrittenNotice'
import McpShareRefusedNotice from './McpShareRefusedNotice'
import McpUnreadableFilesNotice from './McpUnreadableFilesNotice'
import McpSwitchAllMenu from './McpSwitchAllMenu'
import { useMcpProbeRound } from '../../hooks/useMcpProbeRound'
import { clearStagedChanges, dropSubmittedScopes, dropSubmittedTools, stagedChangesSnapshot, submittedDraft, useStagedChangesMemory, withSubmittedDraft } from '../../hooks/useMcpStagedChangesMemory'
import { useProvider } from '../../providers'
import McpBrowserModal from '../../components/McpBrowserModal'
import { useSetMcpStagedEdits } from '../connections/mcpStagedEditsContext'
import McpCustomServerModal from '../../components/McpCustomServerModal'
import type { McpServer, McpApplyChange, McpScopePresence, McpGlobalScope, McpTempRefusal } from '../../types'
import { useSortableTable } from '../../hooks/useSortableTable'
import { useScrollEdges } from '../../hooks/useScrollEdges'
import { useMcpRowHighlight } from './useMcpRowHighlight'
import { compareText, fmtDateTime, fmtNumber, fmtTime } from '../../i18n/format'

/** Same calendar day as now — the boundary where a bare time stops being honest. */
function isToday(epochSecs: number): boolean {
  return new Date(epochSecs * 1000).toDateString() === new Date().toDateString()
}
import SortableHeader from '../../components/SortableHeader'
import { connectionProviderForServer, providerOwningRow, vendorPendingProviderForServer } from '../connections/registry'
import { settingsPath } from '../../components/settingsPath'
import { connectionsOAuthClientEntryId } from '../../components/commandPalette/settingsManual'
import McpRowSignIn, { type McpSignInTarget } from './McpRowSignIn'
import { CrewSignInSettingLink } from '../../components/CrewSignInSettingLink'
import McpRowClientSecret, { CLIENT_SECRET_SERVER_PARAM, useSecretDrafts } from './McpRowClientSecret'
import { kasCannotSignIn } from './mcpKasSignIn'
import McpToolsPanel, { McpToolsOffCount } from './McpToolsPanel'
import { McpOtherToolGrants } from './McpToolAlwaysAllow'
import McpLastFailure from './McpLastFailure'
import { useConnectionsUiEnabled } from '../../hooks/useConnectionsUi'

import { i18nT } from '../../i18n/t'
import { uiLocation } from '../../uiLocations/uiLocation'
import { copyWithOutcome } from '../../utils/clipboard'
import { SECRETS_GUIDE_ROUTING_URL } from '../../utils/docsLink'
import { recordError, type ErrorReport } from '../../utils/errorReport'
import { safeGetSessionItem, safeSetSessionItem } from '../../utils/safeStorage'
import { guideAnchor } from '../../uiLocations/targetRegistry'
async function fetchServers(): Promise<McpServer[]> {
  return await api.mcpServers()
}

// The server filter and the servers whose tool lists are open, kept for the
// browser session. Not the URL: the sidebar's Customize entry reopens
// `/capabilities` with no query string, so URL state would not survive the trip
// to a chat and back that it exists for.
const MCP_LIST_VIEW_KEY = 'kirocrew:mcp-servers-list-view'
function loadListView(): { q: string; open: string[] } {
  try {
    const saved = JSON.parse(safeGetSessionItem(MCP_LIST_VIEW_KEY) || '{}')
    return { q: typeof saved.q === 'string' ? saved.q : '', open: Array.isArray(saved.open) ? saved.open : [] }
  } catch { return { q: '', open: [] } }
}

// A scope key: the core scopes 'kirocrew' / 'kiroGlobal', or a provider scope
// id like 'ccGlobal' contributed at runtime via the extra_mcp_scopes() seam.
type ScopeKey = string

// Per-server pending overrides keyed by server name.
type PendingChange = {
  scopes?: Partial<McpScopePresence>
  uninstall?: boolean
}

const DEFAULT_PRESENCE: McpScopePresence = { kirocrew: true, kiroGlobal: false }

function effectivePresence(s: McpServer, pending: PendingChange | undefined): McpScopePresence {
  // Spread so provider scopes (e.g. ccGlobal) carried on the server's presence
  // survive; DEFAULT_PRESENCE guarantees the core scopes are always defined.
  const base = s.presence || DEFAULT_PRESENCE
  return { ...DEFAULT_PRESENCE, ...base, ...(pending?.scopes || {}) } as McpScopePresence
}

function hasPendingScopeChange(s: McpServer, pending: PendingChange | undefined): boolean {
  if (!pending?.scopes) return false
  const base = s.presence || DEFAULT_PRESENCE
  return Object.entries(pending.scopes).some(
    ([k, v]) => base[k as ScopeKey] !== v
  )
}

// Staged entries that stage nothing: the server is gone, or its saved config
// already matches. Dropped whenever the list loads, so a draft restored from the
// browser tab (#25962) cannot resubmit what a later Apply already wrote or
// uninstall a server removed meanwhile. Each returns `prev` itself when nothing
// is dropped, so an unchanged draft causes no re-render and no save.
function pruneStagedScopes(servers: McpServer[], prev: Record<string, PendingChange>): Record<string, PendingChange> {
  const byName = new Map(servers.map(s => [s.name, s]))
  const next: Record<string, PendingChange> = {}
  let dropped = false
  for (const [name, entry] of Object.entries(prev)) {
    const s = byName.get(name)
    let p = entry
    // One of Kiro Crew's own servers cannot be turned off or uninstalled, so a
    // restored draft that stages either for one is dropped, not resubmitted.
    if (s?.builtin === true && (p.uninstall || p.scopes?.kirocrew === false)) {
      const { kirocrew: _off, ...scopes } = p.scopes ?? {}
      p = { scopes }
      dropped = true
    }
    // An app's server cannot be uninstalled from here either: the rebuild writes
    // it back from the app's manifest, so a restored draft's uninstall is dropped.
    if (s?.app && p.uninstall) {
      p = { scopes: p.scopes ?? {} }
      dropped = true
    }
    if (s && (p.uninstall || hasPendingScopeChange(s, p))) next[name] = p
    else dropped = true
  }
  return dropped ? next : prev
}

function pruneStagedTools(
  servers: McpServer[],
  prev: Record<string, Record<string, boolean>>,
): Record<string, Record<string, boolean>> {
  const byName = new Map(servers.map(s => [s.name, s]))
  const next: Record<string, Record<string, boolean>> = {}
  let dropped = false
  for (const [name, tools] of Object.entries(prev)) {
    const s = byName.get(name)
    const kept = Object.fromEntries(
      Object.entries(tools).filter(([t, on]) => s && (s.disabledTools || []).includes(t) === on),
    )
    if (Object.keys(kept).length !== Object.keys(tools).length) dropped = true
    if (Object.keys(kept).length > 0) next[name] = kept
  }
  return dropped ? next : prev
}

/**
 * Disabled in a config this panel does not write: the shared Kiro MCP config
 * (`~/.kiro/settings/mcp.json`, the file the Kiro IDE edits) or a provider
 * global. The IDE lists such a server as a greyed "Disabled" row, and so does
 * this table — present through every sync and probe, never started, and with
 * no scope toggle to click, because re-enabling it means writing that shared
 * file, which is a separate decision (#13075). A row that is there on one load
 * and gone after a sync reads as data loss rather than as a filter, which is
 * why the backend keeps the row and this table shows it inert instead of hiding
 * it. The row says so in words, with the file to edit when the backend names it.
 *
 * A consent-disabled row in Kiro Crew's OWN store is a different state and
 * keeps its controls: the Kiro Crew scope badge + Apply IS the consent step the
 * install flow points at. The two are told apart by `disabledIn`, which the
 * backend stamps on `GET /api/mcp` and the probe response alike — never by
 * `enabled` + `kirocrewManaged`: a store-managed server that the SHARED config
 * disables is `kirocrewManaged` too, and reading it as a consent row would offer
 * a re-enable that cannot land (lifting the store's flag leaves the shared one).
 */
function disabledInSharedConfig(s: McpServer): boolean {
  return s.disabledIn === 'shared'
}

/**
 * A row the backend refused to launch because its `disabled` value is neither
 * `true` nor `false` (read fail-closed). That is a config ERROR to repair, not a
 * switch someone turned off, so it takes the panel's error tone and is not
 * dimmed: the muted, greyed treatment reads as "deliberately off", and this row
 * needs the operator's attention. Its controls stay inert either way -- the
 * fix is in the shared file, which this panel does not write.
 */
function disabledByInvalidValue(s: McpServer): boolean {
  return disabledInSharedConfig(s) && s.disabledReason === 'invalid'
}

/** Status tone for a row the shared config switches off; `null` when it is on. */
function disabledInConfigVariant(s: McpServer): 'muted' | 'err' | null {
  if (!disabledInSharedConfig(s)) return null
  return disabledByInvalidValue(s) ? 'err' : 'muted'
}

/**
 * The file a disabled row points the user at, as a chip that copies its path.
 * This table has no control that writes the shared config (that switch is a
 * separate decision, and the line says it is planned), so the honest
 * affordance for "edit this file" is the path itself, one click away from a
 * terminal or editor. Rendered through `Trans` as the catalog's `<file/>`
 * slot; it shows `path` itself, never children, so `Trans` never parses the
 * path. A slot child would also remount the chip on every render (react-i18next
 * wraps a self-closing slot's children in a fresh component). The chip owns only its
 * "Copied" flash; a refusal is handed to `onFailed`, because the notice for it
 * belongs UNDER the sentence (see `DisabledWhereLine`), not mid-sentence where
 * the chip sits.
 */
function CopyPathChip({ path, onFailed }: { path: string; onFailed: (report: ErrorReport | null) => void }) {
  const [copied, setCopied] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])
  // The "Copied" state is gated on the clipboard ACTUALLY taking the text (see
  // `copyWithOutcome`); a refusal -- no clipboard API on a plain-HTTP gateway,
  // or permission denied -- is journaled as a report whose `code` names which
  // way it failed and whose detail is the raw rejection, so the agent gets the
  // reason and not only the sentence, and handed to the parent to render.
  const copy = () => {
    void copyWithOutcome(path).then(outcome => {
      if (!outcome.ok) {
        // The `code` names the cause -- no async clipboard API at all (a plain-HTTP
        // gateway), a refused permission, or an ordinary write failure -- and the
        // detail is the browser's own rejection text when it produced one. No prose
        // of ours rides along: this is diagnostic data for the hand-off, not copy.
        const denied = outcome.asyncError instanceof Error && outcome.asyncError.name === 'NotAllowedError'
        onFailed(
          recordError({
            source: 'system',
            message: i18nT('pages.overview.mcpTab.copy_path_failed'),
            code: !outcome.hadAsyncApi ? 'clipboard_unavailable' : denied ? 'clipboard_denied' : 'clipboard_write_failed',
            detail: outcome.asyncError === undefined ? undefined : String(outcome.asyncError),
          }),
        )
        return
      }
      onFailed(null)
      setCopied(true)
      clearTimeout(timer.current)
      timer.current = setTimeout(() => setCopied(false), 1500)
    })
  }
  return (
    <button
      type="button"
      onClick={copy}
      className="inline font-mono text-[12px] text-text bg-[var(--bg-hover)] rounded px-1 border-none cursor-pointer hover:underline"
      title={copied ? i18nT('pages.overview.mcpTab.path_copied') : i18nT('pages.overview.mcpTab.copy_path')}
      aria-label={i18nT('pages.overview.mcpTab.copy_path_named', { file: path })}
      data-testid="mcp-disabled-in-config-path"
      data-copied={copied ? 'true' : undefined}
    >
      {path}
    </button>
  )
}

/**
 * The disabled row's explanation line: the catalog sentence with the file as a
 * `CopyPathChip`, and -- when a copy was refused -- the failure STACKED under
 * the whole sentence through `ErrorNotice` (its `block` shape) with the two
 * actions the error rule requires, Ask the agent + Dismiss. The chip's row keeps
 * one control and the notice its two, so no row carries three actions, and the
 * sentence is never split around the notice.
 */
function DisabledWhereLine({ whereKey, file, reason, text }: { whereKey: string; file: string | null; reason: string | null | undefined; text: string }) {
  const [copyFailed, setCopyFailed] = useState<ErrorReport | null>(null)
  return (
    <div className="text-muted text-[12px]" data-testid="mcp-disabled-in-config-where" data-disabled-reason={reason ?? undefined}>
      {file
        // The path is the chip's child, never a value: <Trans> parses its
        // string as markup, so a value would be parsed with it.
        ? <Trans i18nKey={whereKey} components={{ file: <CopyPathChip path={file} onFailed={setCopyFailed} /> }} />
        : text}
      {copyFailed && (
        <ErrorNotice
          variant="block"
          className="mt-1"
          message={copyFailed.message}
          report={copyFailed}
          askAgent
          onDismiss={() => setCopyFailed(null)}
          testId="mcp-disabled-in-config-path-copy-failed"
        />
      )}
    </div>
  )
}

function ScopeBadge({
  label,
  scope,
  active,
  pendingChange,
  disabled,
  disabledInConfig,
  builtinLocked,
  onClick,
}: {
  label: string
  scope: ScopeKey
  active: boolean
  pendingChange: boolean
  disabled: boolean
  /** The badge is inert because the shared config disables the row (not a pending uninstall). */
  disabledInConfig?: boolean
  /** The badge is locked ON: the row is one of Kiro Crew's own servers. */
  builtinLocked?: boolean
  onClick: () => void
}) {
  // Every state of the title starts with the scope's own label: three inert
  // badges on one row that all read the same label-free sentence are, to a
  // screen reader, three identical unnamed buttons.
  const title = builtinLocked
    ? i18nT('pages.overview.mcpTab.scope_builtin', { label })
    : disabled
    ? (disabledInConfig
      ? i18nT('pages.overview.mcpTab.scope_disabled_in_config', { label })
      : i18nT('pages.overview.mcpTab.pending_uninstall', { label }))
    : pendingChange
      ? i18nT(active ? 'pages.overview.mcpTab.scope_switch_pending_on' : 'pages.overview.mcpTab.scope_switch_pending_off', { label })
      : i18nT(active ? 'pages.overview.mcpTab.scope_switch_on' : 'pages.overview.mcpTab.scope_switch_off', { label })
  const bg = disabled && !builtinLocked
    ? 'bg-bg-elevated text-muted'
    : active
      ? 'bg-ok/20 text-ok-text border border-ok/40'
      : 'bg-bg-elevated text-muted border border-border'
  const pendingRing = pendingChange
    ? 'ring-1 ring-[var(--warn)] ring-offset-1 ring-offset-bg border-dashed'
    : ''
  // Each badge is an on/off switch for one scope (#13076): the Kiro Crew
  // badge is the per-server enable/disable for Kiro Crew sessions. A bare
  // coloured word did not read as a control, so it carries switch semantics
  // and a toggle glyph that shows the state without relying on colour.
  // An inert switch (shared-config disable or a staged uninstall) is off
  // whatever its presence says: the server will not load either way, so the
  // switch state, glyph and accessible name must all read off together.
  // A locked built-in switch is the one inert switch that reads on: the server
  // loads, and only the off direction is refused.
  const checked = active && (!disabled || !!builtinLocked)
  const Glyph = checked ? ToggleRight : ToggleLeft
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={onClick}
      title={title}
      aria-label={title}
      className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[11px] font-mono cursor-pointer ${builtinLocked ? 'disabled:cursor-default' : ''} transition-colors ${bg} ${pendingRing}`}
      data-scope={scope}
    >
      <Glyph className="lucide-inline" aria-hidden="true" data-testid="mcp-scope-switch-glyph" data-on={checked ? 'true' : 'false'} />
      {/* The glyph keeps showing on; the lock beside it says it cannot be turned off. */}
      {builtinLocked && <Lock className="lucide-inline" aria-hidden="true" data-testid="mcp-scope-switch-lock" />}
      {label}
    </button>
  )
}

/**
 * Badge label for a probe status.
 *
 * `needs_auth` is not a failure. The status probe runs WITHOUT the OAuth token
 * kiro-cli holds (Kiro Crew keeps no credentials), so a remote OAuth server
 * answers it with 401 while the agent runtime calls the same server fine —
 * reported as "Error / HTTP 401" in #1853.
 *
 * Which of the three `needs_auth` labels applies turns on evidence the probe now
 * collects: the server's own challenge says it wants OAuth, and the runtime's
 * grant artifacts say whether anyone has completed it. See `mcpAuthState`.
 *
 * An unrecognised status stays "Unknown" — a newer gateway may report a state
 * this build predates, and inventing a label for it would be a guess.
 */
function mcpStatusLabel(status: string, auth: McpAuthState): string {
  switch (status) {
    case 'ok':
      if (auth === 'sign_in_required') return i18nT('pages.overview.mcpTab.sign_in_required')
      return i18nT('pages.overview.mcpTab.online')
    case 'error':
      return i18nT('pages.overview.mcpTab.error')
    case 'outdated':
      return i18nT('pages.overview.mcpTab.outdated')
    case 'disabled':
      return i18nT('pages.overview.mcpTab.disabled')
    case 'needs_auth':
      if (auth === 'sign_in_required') return i18nT('pages.overview.mcpTab.sign_in_required')
      if (auth === 'signed_in') return i18nT('pages.overview.mcpTab.signed_in')
      return i18nT('pages.overview.mcpTab.not_verified')
    // A registry pointer: kiro-cli resolves it from the admin's catalog, which
    // the gateway cannot read, so there is nothing local to verify.
    case 'registry':
      return i18nT('pages.overview.mcpTab.not_verified')
    // A `secret://` server the running gateway starts: it runs there, where the
    // reference resolves, and the dashboard does not probe it, so the label
    // says where it runs and makes no health claim.
    case 'routed':
      return i18nT('pages.overview.mcpTab.routed')
    default:
      return i18nT('pages.overview.mcpTab.unknown')
  }
}

/** Which wording the probe's authorization evidence actually supports. */
type McpAuthState = 'sign_in_required' | 'signed_in' | 'unknown'

/**
 * The `needs_auth` row's authorization state, from evidence rather than inference.
 *
 * One tri-state rather than a pair of booleans, because the two observations and
 * the absence of an observation are three outcomes of one question, and pairing
 * booleans is how a caller ends up rendering "signed in" for a row that reported
 * nothing.
 *
 * Both branches test an EXPLICIT boolean. `authGrantPresent` is absent whenever
 * the probe could not answer — an older gateway, or a cache home that would not
 * read — and a falsy check would turn that silence into "no grant", telling the
 * owner of a working server to sign in again. `undefined` therefore falls through
 * to `unknown`, whose wording claims nothing either way.
 */
/** The row's sentence for a declared-temp refusal the probe reported, one per cause. */
function tempRefusalNote(r: McpTempRefusal): string {
  const vars = { key: r.key, path: r.path }
  if (r.cause === 'sealed') return i18nT('pages.overview.mcpTab.temp_refusal_sealed', vars)
  if (r.cause === 'unclassifiable') return i18nT('pages.overview.mcpTab.temp_refusal_unclassifiable', vars)
  return i18nT('pages.overview.mcpTab.temp_refusal_check_failed', vars)
}

function mcpAuthState(s: McpServer): McpAuthState {
  // A server that answers an anonymous handshake can still ask for OAuth on tool
  // calls, and refuse the grant Crew holds there.
  if (s.status === 'ok' && s.authCrewHeld && s.authGrantRefused) return 'sign_in_required'
  if (s.status !== 'needs_auth' || !s.authChallenge) return 'unknown'
  // A grant Crew holds that the provider refused is stored but signs nothing in.
  if (s.authGrantPresent === true) return s.authCrewHeld && s.authGrantRefused ? 'sign_in_required' : 'signed_in'
  if (s.authGrantPresent === false) return 'sign_in_required'
  return 'unknown'
}

/**
 * The in-place sign-in this row can start, or undefined when it can start none.
 *
 * A curated provider signs in by its registry slug. Any other remote server
 * signs in by its exact name only when the gateway reports `ownerSignIn`: the
 * owner added it from the dashboard at this url. A server an agent, a session
 * or a hand edit added keeps the chat guidance, and the gateway refuses its
 * mint regardless. The gateway never sets `ownerSignIn` on a name it would
 * refuse to mint for, so this check is the whole rule here.
 */
function signInTargetFor(
  s: McpServer,
  managedProvider: { slug: string; mcp_url: string } | undefined,
  connectionsUi: boolean,
): McpSignInTarget | undefined {
  if (!connectionsUi || s.connectionNeedsCrewSignIn === true) return undefined
  // Slack's vault-only client needs the card to normalize the URL before minting.
  // A row with headers of its own signs in by itself (as the retry below reads
  // `s.headers`), and the mint refuses it with 409 `crew_sign_in_required`.
  // shortcut: any header counts, not only a credential one; a harmless header
  // gets the card link instead of Sign in. Upgrade if such rows turn up.
  if (managedProvider?.slug === 'slack'
    && (s.url !== managedProvider.mcp_url || Object.keys(s.headers ?? {}).length > 0)) return undefined
  if (managedProvider) return { slug: managedProvider.slug }
  if (s.ownerSignIn !== true) return undefined
  return { server: s.name }
}

/** The row's sentence for a sign-in KAS cannot do, naming the vendor when it is
 *  the vendor that refuses. It offers no harness switch: a Kiro CLI pick runs on
 *  KAS wherever kiro-cli offers its v3 engine (`kiro_cli_pick_backend`), so the
 *  switch would not reach the sign-in either. */
function KasSignInUnsupported({ vendor }: { vendor?: string }) {
  return (
    <span className="text-warn text-[12px]" data-testid="mcp-sign-in-unsupported">
      {vendor
        ? i18nT('pages.overview.mcpTab.sign_in_unsupported_vendor_pending', { provider: vendor })
        : i18nT('pages.overview.mcpTab.sign_in_unsupported_on_kas')}
    </span>
  )
}

/**
 * Only a hard failure is toned as an error; `needs_auth` rides the warn default.
 *
 * A held grant is the exception, and it is toned `muted` rather than `warn`: amber
 * is the panel's "you need to act" colour, and a scan by colour alone could not
 * tell a resolved row from the one still asking to be signed in. It is not `ok`
 * either — green would claim the server answers, which the probe cannot check
 * without the runtime's token. Muted is the honest third reading: nothing here
 * needs you.
 */
function mcpStatusVariant(status: string, auth: McpAuthState): 'ok' | 'err' | 'warn' | 'muted' {
  if (status === 'ok') return auth === 'sign_in_required' ? 'warn' : 'ok'
  if (status === 'error') return 'err'
  // Muted, not amber: no local action changes a registry row, and on a governed
  // host every governed server would otherwise sit in the "act now" colour.
  if (status === 'registry') return 'muted'
  // Muted for the same reason: routing is already on, so there is nothing to
  // act on, and green would claim a health check that did not run.
  if (status === 'routed') return 'muted'
  return auth === 'signed_in' ? 'muted' : 'warn'
}

/**
 * The status the badge, the chip and the Status sort show for a row.
 *
 * Every pass skips a quarantined server and returns it `outdated` (`unknown`
 * right after a gateway start) with no error, so its latest verdict is the
 * failure on record, not that status. A server that answered since
 * (`answeredSinceFailure`), as with a sign-in request, keeps its status.
 */
function shownStatus(s: McpServer): string {
  const skipped = s.status === 'outdated' || s.status === 'unknown'
  const failed = s.probeFailing && !!s.lastError && !s.error && !s.answeredSinceFailure
  return skipped && failed ? 'error' : s.status
}

/**
 * Hover text explaining an unverifiable status, or `undefined` for every status
 * whose label already says everything.
 *
 * A three-word badge cannot explain why the dashboard is unsure, and the badge is
 * exactly where someone meets that surprise — so the explanation belongs here,
 * one hover away. The `unknown` case reuses the Connections card's string rather
 * than paraphrasing it: this table renders inside the Connections page, and two
 * wordings of one limitation would drift and would cost every locale a second
 * translation.
 *
 * The sign-in case splits its guidance across the two surfaces by what the reader
 * needs BEFORE acting versus after. The row states the step, because a step nobody
 * hovers to find is the bug this panel exists to fix; the outcome — refresh, and
 * what the row becomes — waits here, because it is only useful once the sign-in is
 * done, and an always-visible cell in a dense table pays for every sentence.
 */
function mcpStatusHint(
  status: string,
  serverName: string,
  auth: McpAuthState,
  probeFailing = false,
  reasonOnRow = false,
): string | undefined {
  // "Online" is the gateway's OWN probe result: it started the server in the
  // gateway process, under the gateway's client identity. It says nothing about
  // whether any particular agent session mounted it, and reading it as if it did
  // is a documented divergence (a server can probe fine and still fail in a
  // session, and the reverse). The badge cannot carry that caveat in two words,
  // so it carries it here rather than leaving the reader to assume the stronger
  // claim.
  if (status === 'ok') {
    // A row that answers anonymously reads Online, not Signed in, once the grant works.
    return auth === 'sign_in_required'
      ? i18nT('pages.overview.mcpTab.sign_in_again_next_online')
      : i18nT('pages.overview.mcpTab.online_help')
  }
  // "Outdated" usually means the last result aged past the probe TTL
  // (`_PROBE_TTL_SECS` in mcp_discovery.py -- the "30 minutes" in this copy is
  // a second copy of that constant), and the refresh button re-probes it. A
  // row past the consecutive-failure threshold is ALSO "outdated", because
  // every probe pass skips it (docs/system-specs/modules/mcp-probe-quarantine.md
  // §3), and refresh alone does nothing for it. That row always carries the
  // Quarantined badge and its Retry server button in the same cell, whose tip
  // says probing stopped, so this badge stays silent there rather than repeat it or
  // send the reader to a refresh that will not work (#15516).
  //
  // An `outdated` row that carries an `error` is a probe refused before any
  // spawn: the server's env holds a `secret://` reference, which resolves only
  // when the MCP gateway starts the server. The row's text cell states that
  // reason, and a refresh repeats the same refusal, so the badge stays silent
  // there too rather than promise that re-probing helps.
  if (status === 'outdated') {
    return probeFailing || reasonOnRow ? undefined : i18nT('pages.overview.mcpTab.outdated_help')
  }
  if (status === 'registry') return i18nT('pages.overview.mcpTab.registry_help', { provider: serverName })
  if (status === 'routed') return i18nT('pages.overview.mcpTab.routed_help')
  if (status !== 'needs_auth') return undefined
  if (auth === 'sign_in_required') return i18nT('pages.overview.mcpTab.sign_in_required_next')
  if (auth === 'signed_in') return i18nT('pages.overview.mcpTab.signed_in_help', { provider: serverName })
  return i18nT('pages.connectionsPage.not_verified_help', { provider: serverName })
}

interface McpTabProps {
  onManagedProviderClick?: (slug: string) => void
}

/** The cost of one tool-off on this server, or nothing where none holds. */
function McpDenyReach({ reach }: { reach: { rule: string; exception: string } }) {
  if (!reach.rule && !reach.exception) return null
  return (
    <div className="mb-1 max-w-prose text-[12px] leading-relaxed" data-testid="mcp-deny-reach">
      {reach.rule && <p className="m-0 text-text-strong">{reach.rule}</p>}
      {reach.exception && <p className="m-0 text-muted">{reach.exception}</p>}
    </div>
  )
}

/** The server a link to one row names (`?server=`, the chat's client secret notice). */
function McpTabRouted(props: McpTabProps) {
  const [params] = useSearchParams()
  return <McpTabBody {...props} linkedServer={params.get(CLIENT_SECRET_SERVER_PARAM)} />
}

/** A host with no router (an embedded surface) has no link to follow. */
export default function McpTab(props: McpTabProps = {}) {
  return useInRouterContext() ? <McpTabRouted {...props} /> : <McpTabBody {...props} linkedServer={null} />
}

function McpTabBody({ onManagedProviderClick, linkedServer }: McpTabProps & { linkedServer: string | null }) {
  const provider = useProvider()
  const queryClient = useQueryClient()
  // The in-place sign-in reuses the Connections mint engine, so it follows the
  // `connections_ui` escape hatch: on by default, and on an instance that set the
  // flag false there are no Connections cards, so a managed row falls through to
  // the SAME chat guidance a non-registry row shows — chat is again the only
  // authorize prompt (see useConnectionsUi docstring).
  const connectionsUi = useConnectionsUiEnabled()
  const [savedView] = useState(loadListView)
  // A link to one server's row (the chat's client secret notice) must find it,
  // so it starts with no saved filter.
  const [mcpFilter, setMcpFilter] = useState(savedView.q)
  // Multi-provider server browser (Add Server button) — discovery lives in
  // the modal so the installed config stays the page's primary content.
  const [browserOpen, setBrowserOpen] = useState(false)
  // Manual JSON management: add-custom modal + per-server spec editor.
  const [customOpen, setCustomOpen] = useState(false)
  const [editTarget, setEditTarget] = useState<string | null>(null)
  const [expandedTools, setExpandedTools] = useState<Set<string>>(() => new Set(savedView.open))
  useEffect(() => {
    safeSetSessionItem(MCP_LIST_VIEW_KEY, JSON.stringify({ q: mcpFilter, open: [...expandedTools] }))
  }, [mcpFilter, expandedTools])
  const [pending, setPending] = useState<Record<string, PendingChange>>({})
  // Per-server per-tool pending overrides.  Key = server name, value = map
  // from tool name to desired enabled state.  Staged via the same Apply
  // button as scope toggles so rapid clicks don't race.
  const [pendingTools, setPendingTools] = useState<Record<string, Record<string, boolean>>>({})
  const [applyMsg, setApplyMsg] = useState('')
  // The last apply saved but its agent-spec rebuild did not write.
  const [specNotRewritten, setSpecNotRewritten] = useState(false)
  // Staged changes outlive a trip to a chat and back in this tab (#25962).
  useStagedChangesMemory({ pending, pendingTools }, saved => {
    setPending(saved.pending as Record<string, PendingChange>)
    setPendingTools(saved.pendingTools)
  })

  // Auto-dismiss timers for the success banners. Held in refs and cleared on
  // unmount so a pending setTimeout never fires a state update after the
  // component is gone — that throws "window is not defined" once the test
  // environment (jsdom) is torn down and fails the build.
  const applyMsgTimer = useRef<ReturnType<typeof setTimeout>>()
  useEffect(
    () => () => {
      clearTimeout(applyMsgTimer.current)
    },
    []
  )

  const { data: servers = [], isLoading, isSuccess: serversLoaded, isFetching: serversFetching, refetch, dataUpdatedAt: serversReadAt } = useQuery<McpServer[]>({
    queryKey: ['mcp-servers'],
    queryFn: ctx => frontUntilRead(ctx, fetchServers),
  })
  // Only on a loaded list: while loading or after a failed read `servers` is
  // the empty default, and pruning against it would drop every staged change.
  useEffect(() => {
    if (!serversLoaded) return
    setPending(prev => pruneStagedScopes(servers, prev))
    setPendingTools(prev => pruneStagedTools(servers, prev))
  }, [servers, serversLoaded])

  // Provider-specific global scopes contributed via the extra_mcp_scopes()
  // seam (CPP). Public build returns [] → the Globals column shows only the
  // core "Kiro" badge; a companion returns e.g. [{id:'ccGlobal',label:'Claude'}]
  // and the column re-surfaces that scope's toggle without any core edit.
  const { data: extraScopes = [] } = useQuery<McpGlobalScope[]>({
    queryKey: ['mcp-global-scopes'],
    queryFn: async () => (await api.mcpGlobalScopes()).scopes || [],
    staleTime: Infinity,
  })

  // What turning one tool off costs on the harness in use (#11969): the same
  // sentences Settings → Agent Harness shows on that harness's card, read
  // through the same helper so the two cannot disagree. It only DECLARES: the
  // toggles below stay exactly as they are.
  //
  // Both queries share their keys with the pages that own them, so this adds no
  // request when either is cached. `retry: false` on the probe because its two
  // expected failures, 403 for a non-owner and 404 on an older gateway, are
  // permanent answers; either leaves `data` undefined and nothing renders, as
  // it does while a query is still in flight.
  const { data: harnessCfg } = useQuery<AcpBackendConfig>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const { data: harnessProbe } = useQuery<{ backends: AcpBackendProbe[]; kiro_selection_runs_on_kas?: boolean }>({
    queryKey: ['acpBackends'],
    queryFn: () => api.acpBackends(),
    retry: false,
  })
  const denyProbe = useMemo(() => {
    if (!harnessCfg || !harnessProbe) return undefined
    const active = configuredAcpBackend(harnessCfg)
    return harnessProbe.backends?.find(b => b.id === active)
  }, [harnessCfg, harnessProbe])

  // Chats run on KAS; off while the config has not loaded. A stored Kiro CLI pick
  // that loads as KAS counts too: the saved value still reads "kiro" there. The
  // probe is read only while the loaded config still says "kiro", because its
  // cached answer outlives a harness switch made in another tab.
  const configuredBackend = harnessCfg === undefined ? undefined : configuredAcpBackend(harnessCfg)
  const onKas =
    configuredBackend === ACP_BACKEND_KAS
    || (configuredBackend === ACP_BACKEND_KIRO && harnessProbe?.kiro_selection_runs_on_kas === true)
  // The one test for a row's `N tools` button and the open list it controls, so the
  // list only ever hangs under that button; the Always allow list under the table
  // reads it too. The Tools cell's later branches all need an empty tool list. A
  // failed probe keeps the last tool list it saw, and its row shows it under the
  // error text, so the row says both why it failed and what it offered.
  const listsTools = (s: McpServer) => mcpAuthState(s) !== 'sign_in_required'
    && !(mcpAuthState(s) === 'signed_in' && kasCannotSignIn(s, connectionProviderForServer(s), onKas, s.clientId ? undefined : vendorPendingProviderForServer(s)?.name))
    && !!s.tools?.length

  const pendingCount = useMemo(() => {
    return servers.reduce((count, s) => {
      const p = pending[s.name]
      const toolOverrides = pendingTools[s.name]
      const hasTools = toolOverrides && Object.keys(toolOverrides).length > 0
      if (!p && !hasTools) return count
      if (p?.uninstall) return count + 1
      if ((p && hasPendingScopeChange(s, p)) || hasTools) return count + 1
      return count
    }, 0)
  }, [servers, pending, pendingTools])

  // Publish whether edits are staged, so the sibling MCP Management section
  // (#24920) withholds its "Ask the agent" hand-off while a /chat navigation
  // would unmount this panel and drop `pending`/`pendingTools`. No-op outside
  // the Customize → Connections panel's provider.
  const setMcpStagedEdits = useSetMcpStagedEdits()
  useEffect(() => { setMcpStagedEdits(pendingCount > 0) }, [pendingCount, setMcpStagedEdits])
  // Gone with the list: its staged edits are gone too.
  useEffect(() => () => setMcpStagedEdits(false), [setMcpStagedEdits])

  // Toggle a tool override.  If the new value matches the server's current
  // on-disk state (i.e. this is a revert), drop the override.  If all
  // overrides on a server are reverts, drop the server key.
  const toggleToolPending = (serverName: string, tool: string, enabled: boolean) => {
    const server = servers.find(s => s.name === serverName)
    if (!server) return
    const currentlyDisabled = (server.disabledTools || []).includes(tool)
    const currentlyEnabled = !currentlyDisabled
    setPendingTools(prev => {
      const overrides = { ...(prev[serverName] || {}) }
      if (enabled === currentlyEnabled && submittedDraft(apply.isPending ? apply.context : undefined)?.pendingTools[serverName]?.[tool] === undefined) {
        // Matches on-disk and no running Apply writes the other value: remove override
        delete overrides[tool]
      } else {
        overrides[tool] = enabled
      }
      if (Object.keys(overrides).length === 0) {
        const { [serverName]: _removed, ...rest } = prev
        return rest
      }
      return { ...prev, [serverName]: overrides }
    })
  }

  const toggleScope = (name: string, scope: ScopeKey, newValue: boolean, serverPresence: McpScopePresence) => {
    setPending(prev => {
      const current = prev[name] || {}
      // If the uninstall flag is set, scope toggles are disabled — ignore.
      if (current.uninstall) return prev
      const scopes = { ...(current.scopes || {}) }
      // Back to the server's ORIGINAL presence is a revert, unless a running Apply writes the other value.
      if (newValue === serverPresence[scope] && submittedDraft(apply.isPending ? apply.context : undefined)?.pending[name]?.scopes?.[scope] === undefined) {
        delete scopes[scope]
      } else {
        scopes[scope] = newValue
      }
      // Clean up: if no scope overrides remain AND not uninstalling, drop the entry.
      if (Object.keys(scopes).length === 0) {
        const { [name]: _removed, ...rest } = prev
        return rest
      }
      return { ...prev, [name]: { ...current, scopes } }
    })
  }

  const stageUninstall = (name: string) => {
    setPending(prev => ({ ...prev, [name]: { uninstall: true } }))
  }

  const revertRow = (name: string) => {
    setPending(prev => {
      const { [name]: _removed, ...rest } = prev
      return rest
    })
  }

  const apply = useMutation({
    // The draft as submitted, so a late success clears only that draft (#25962).
    onMutate: () => stagedChangesSnapshot({ pending, pendingTools }),
    mutationFn: async () => {
      const changes: McpApplyChange[] = []
      // Union of server names that have either a scope change or a tool override.
      const affected = new Set<string>()
      for (const n of Object.keys(pending)) affected.add(n)
      for (const n of Object.keys(pendingTools)) affected.add(n)

      for (const s of servers) {
        if (!affected.has(s.name)) continue
        const p = pending[s.name]
        if (p?.uninstall) {
          changes.push({ name: s.name, uninstall: true })
          continue
        }
        const change: McpApplyChange = { name: s.name }
        // Always include effective presence, so every scope gets the value
        // the page shows, also when the user only edited tools.
        // effectivePresence(s, undefined) correctly returns the server's
        // current on-disk presence.
        const eff = effectivePresence(s, p)
        change.kirocrew = eff.kirocrew
        change.kiroGlobal = eff.kiroGlobal
        // Seam scopes: send each provider scope's effective presence so the
        // backend preserves/updates it. Omitting one means "preserve" backend
        // side, but we send it explicitly to reflect any pending toggle.
        for (const sc of extraScopes) {
          change[sc.id as `${string}Global`] = !!eff[sc.id]
        }
        const tools = pendingTools[s.name]
        if (tools && Object.keys(tools).length > 0) {
          change.toolOverrides = { ...tools }
        }
        changes.push(change)
      }
      if (changes.length === 0) return { ok: true, applied: 0 }
      const r = await api.mcpApply(changes)
      if (r.error) throw new Error(r.error)
      return r
    },
    onSuccess: (r, _vars, submitted) => {
      const notRewritten = r.rebuild?.ok === false
      // The notice already says the change was saved; a green "Applied" above it
      // would read as the opposite verdict.
      setApplyMsg(notRewritten ? '' : i18nT('pages.overview.mcpTab.applied_change', { count: r.applied ?? 0 }))
      setSpecNotRewritten(notRewritten)
      // Keep what was staged while this Apply ran, and build the next Apply on what it wrote.
      setPending(prev => dropSubmittedScopes(prev, submitted))
      setPendingTools(prev => dropSubmittedTools(prev, submitted))
      queryClient.setQueryData<McpServer[]>(['mcp-servers'], list => list && withSubmittedDraft(list, submitted))
      clearStagedChanges(submitted)
      queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
      // MCP Management shares this panel (#24920) and reads ['mcpGatewayServers']
      // under staleTime: Infinity. An applied uninstall or scope change alters
      // which servers it lists and their stub eligibility, so refresh it too.
      queryClient.invalidateQueries({ queryKey: ['mcpGatewayServers'] })
      clearTimeout(applyMsgTimer.current)
      applyMsgTimer.current = setTimeout(() => setApplyMsg(''), 5000)
    },
  })

  const discard = () => {
    setPending({})
    setPendingTools({})
    clearStagedChanges()
    setApplyMsg('')
  }

  const probeRound = useMcpProbeRound(queryClient)
  const probe = useMutation({
    mutationFn: () => api.mcpProbe(),
    onMutate: probeRound.start,
    onSuccess: (data) => {
      probeRound.writeRound(data)
      // These rows are a fresh check, so a Retry server failure notice that
      // said "the status shown is from the last check" is no longer true.
      // Only a FAILED Retry is reset: resetting one still running would detach
      // it from the row, and its failure would then never be shown.
      if (resetFailures.isError) resetFailures.reset()
    },
    onError: () => {
      refetch()
    },
  })

  // Retry server: clear the quarantine, then probe that one server, so one click
  // does what used to take Reset count plus the page's refresh button. The row
  // shown after it is the backend's fresh probe, not an optimistic edit: the
  // badge disappears only because the server answered. A failed clear throws
  // before the probe, so the badge stays.
  const resetFailures = useMutation({
    mutationFn: async (name: string) => {
      await api.mcpResetProbeFailures(name)
      const round = probeRound.current()
      return { row: await api.mcpProbeOne(name), round }
    },
    onSuccess: ({ row, round }) => probeRound.writeOne(row, round),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
    },
  })

  // Test one server: the answer is that row's fresh probe, which replaces only that
  // row, so the other rows keep the state the user is looking at.
  const testOne = useMutation({
    mutationFn: (name: string) => api.mcpProbeOne(name),
    onMutate: probeRound.current,
    onSuccess: (row, _name, round) => {
      probeRound.writeOne(row, round)
      // A fresh check of the row a Retry server failure was about makes that
      // notice untrue; one about another row stays.
      if (resetFailures.isError && resetFailures.variables === row.name) resetFailures.reset()
    },
  })

  // A row holding a typed, unsaved client secret stays listed whatever the filter says.
  const [secretDrafts, onSecretDraft] = useSecretDrafts()
  const filtered = useMemo(
    () => servers.filter(s => !mcpFilter || s.name === linkedServer || secretDrafts.has(s.name) || (s.name + (s.command || '') + (s.tools || []).join(' ')).toLowerCase().includes(mcpFilter.toLowerCase())),
    [servers, mcpFilter, secretDrafts, linkedServer]
  )
  const { highlighted, rowRef: highlightedRow } = useMcpRowHighlight(servers, serversLoaded && !serversFetching, filtered, setMcpFilter)
  const mcpComparators = useMemo(() => ({
    name: (a: McpServer, b: McpServer) => compareText(a.name, b.name),
    status: (a: McpServer, b: McpServer) => compareText(shownStatus(a) || '', shownStatus(b) || ''),
    tools: (a: McpServer, b: McpServer) => (a.tools?.length || 0) - (b.tools?.length || 0),
  }), [])
  const { sorted: sortedServers, sort: mcpSort, toggle: toggleMcpSort } = useSortableTable(filtered, 'mcp-overview', mcpComparators, { key: 'name', dir: 'asc' })
  // All off / All on stage every listed row's Kiro Crew switch, exactly as a click
  // on each would, for one Apply. Inert switches are skipped (staged uninstall,
  // disabled in the shared config, a built-in that is on). All on takes only a row
  // that needs no confirming: on before this draft, switched off while it ran, a
  // built-in or an app's server; switching a fresh install on here confirms it.
  const allOffTargets = sortedServers.filter(s => {
    const p = pending[s.name]
    if (p?.uninstall || disabledInSharedConfig(s)) return false
    if (s.builtin === true && (s.presence || DEFAULT_PRESENCE).kirocrew) return false
    return effectivePresence(s, p).kirocrew
  })
  const allOnTargets = sortedServers.filter(s => {
    const p = pending[s.name]
    if (p?.uninstall || disabledInSharedConfig(s) || effectivePresence(s, p).kirocrew) return false
    return (s.presence || DEFAULT_PRESENCE).kirocrew || s.switchedOffWhileOn === true || s.builtin === true || !!s.app
  })
  const stageAll = (targets: McpServer[], on: boolean) => {
    for (const s of targets) toggleScope(s.name, 'kirocrew', on, s.presence || DEFAULT_PRESENCE)
  }
  // Counted from the UNFILTERED list, like the header total it sits beside: the
  // count exists to say "these are here, not dropped", and a search that hides
  // them must not make the header agree that they are gone. Every disabled row
  // counts — store (consent) and shared-config alike — because it is the number
  // of rows whose Status column reads Disabled.
  const disabledCount = useMemo(() => servers.filter(s => s.enabled === false).length, [servers])
  // Measured overflow state for the servers table's scroller — gates the pinned
  // Actions column's seam (border + fade). Measured, not breakpoint-inferred:
  // the table overflows whenever its container is narrower than its content,
  // which a resizable nav rail can cause at any viewport size.
  const [attachMcpScroller, mcpTableEdges, , attachMcpTable] = useScrollEdges<HTMLDivElement>()

  return (<>
    <h4 className="text-sm font-semibold text-text-strong mt-4 mb-2 flex items-center gap-2">
      {i18nT('pages.overview.mcpTab.mcp_servers_count', { count: servers.length })}
      {/* Rendered only when non-zero: "0 disabled" would annotate every install
          with a state it does not have. Muted and unbolded so it reads as a
          qualifier of the total, not a second heading. */}
      {disabledCount > 0 && (
        <span className="text-[12px] font-normal text-muted" data-testid="mcp-disabled-count">
          {i18nT('pages.overview.mcpTab.disabled_count', { count: disabledCount })}
        </span>
      )}
      <InfoTip text={i18nT('pages.overview.mcpTab.servers_scope_tip', { provider: provider.displayName })} />
      <span className="ml-auto flex items-center gap-2">
        <Btn onClick={() => setCustomOpen(true)} {...uiLocation('mcp.add-custom', guideAnchor('mcp.add-custom').ref)} data-guide-anchor="mcp.add-custom"><Braces size={14} /> {i18nT('pages.overview.mcpTab.add_custom')}</Btn>
        <Btn primary onClick={() => setBrowserOpen(true)} {...uiLocation('mcp.add-server')}><Download size={14} /> {i18nT('pages.overview.mcpTab.add_server')}</Btn>
      </span>
    </h4>
    <Card>
      {apply.error && <div className="mb-3 text-[13px] text-danger">{(apply.error as Error).message}</div>}
      {applyMsg && <div className="mb-3 text-[13px] text-ok animate-rise"><Check className="lucide-inline" /> {applyMsg}</div>}
      {/* No hand-off while changes are staged: they are not applied yet, so an
          agent in the chat would work from the saved config, not from them. */}
      {specNotRewritten && <AgentSpecNotRewrittenNotice className="mb-3" askAgent={pendingCount === 0} />}
      {/* Staged changes live only in this tab: with any pending, the notice keeps
          its chat hand-off off and opens MCP Management in a new tab. */}
      <McpShareRefusedNotice className="mb-3" stagedChanges={pendingCount > 0} />
      <McpUnreadableFilesNotice className="mb-3" stagedChanges={pendingCount > 0} listReadAt={serversReadAt} />

      {/* Pending-changes banner */}
      {pendingCount > 0 && (
        <div className="mb-3 p-3 rounded border border-[var(--warn)] bg-warn/20 flex items-center justify-between">
          <div className="text-[13px] text-[var(--warn)]">
            <AlertTriangle className="lucide-inline" /> {i18nT('pages.overview.mcpTab.pending_change', { count: pendingCount })}
            <span className="ml-2 text-muted">{i18nT('pages.overview.mcpTab.apply_commits_to_kirocrew_mcp_json_provider_glob')}</span>
          </div>
          {/* The stock Btn is transparent, so on the warn tint it has no edge until hovered. */}
          <div className="flex gap-2">
            <Btn onClick={() => apply.mutate()} disabled={apply.isPending} className="border-border-strong bg-bg-elevated">
              {apply.isPending ? <><Zap className="lucide-inline animate-pulse" /> {i18nT('pages.overview.mcpTab.applying')}</> : <><Zap className="lucide-inline" /> {i18nT('pages.overview.mcpTab.apply')}</>}
            </Btn>
            <Btn onClick={discard} disabled={apply.isPending} className="border-border-strong bg-bg-elevated"><X className="lucide-inline" /> {i18nT('pages.overview.mcpTab.discard')}</Btn>
          </div>
        </div>
      )}

      <div className="flex items-center gap-2 mb-3">
        <div className="relative max-w-[480px] flex-1">
          <SearchInput placeholder={i18nT('pages.overview.mcpTab.filter_servers_or_tools')} value={mcpFilter} onChange={e => setMcpFilter(e.target.value)} />
          {mcpFilter && <button className="absolute right-2 top-1/2 -translate-y-1/2 text-muted hover:text-text transition-colors cursor-pointer" onClick={() => setMcpFilter('')} aria-label={i18nT('pages.overview.mcpTab.clear_search')}>{"\u00d7"}</button>}
        </div>
        <div className="ml-auto flex items-center gap-2">
          <McpSwitchAllMenu disabled={apply.isPending} onAllOn={allOnTargets.length > 0 ? () => stageAll(allOnTargets, true) : undefined} onAllOff={allOffTargets.length > 0 ? () => stageAll(allOffTargets, false) : undefined} />
          {/* `title` as well as `aria-label`: the sign-in guidance names this control
              by that string, and an icon-only button renders none of it — without a
              hover the reader cannot match the instruction to the button it means. */}
          <Btn onClick={() => probe.mutate()} disabled={probe.isPending} aria-label={i18nT('pages.overview.mcpTab.probe_mcp_servers')} title={i18nT('pages.overview.mcpTab.probe_mcp_servers')} {...uiLocation('mcp.probe')}><RefreshCw size={14} className={probe.isPending ? 'animate-spin' : ''} /></Btn>
        </div>
      </div>
      <div className="flex gap-2 flex-wrap mb-3">
        {/* Same tone rule as the row badge, from the same evidence: these chips carry
            status by colour alone, so a signed-in server wearing the amber "act now"
            tone here would undo the distinction the row badge just made. A server
            disabled in the shared config is muted for the same reason — amber would
            ask for an action this panel does not offer. One disabled by an INVALID
            value is the exception: that is a config error to repair, so it wears the
            error tone rather than the off-switch grey (see disabledByInvalidValue). */}
        {filtered.map(s => <Badge key={s.name} variant={disabledInConfigVariant(s) ?? mcpStatusVariant(shownStatus(s), mcpAuthState(s))}><Plug className="lucide-inline" /> {s.name}</Badge>)}
      </div>
      {isLoading ? <ContentSkeleton rows={6} /> : (
        /* The scroller's width, for an open tool list to size itself to
           (`100cqw` in McpToolsPanel), so it never scrolls sideways. */
        <div className="@container">
        <div ref={attachMcpScroller} className="overflow-x-auto">
        {/* This table is AUTO layout (`w-full border-collapse`, no table-fixed),
            so column edges depend on content and a wrapper-anchored cue cannot
            know where the pinned column starts. The seam therefore lives INSIDE
            the pinned cells — but NOT as a cell border: under
            `border-collapse: collapse` a cell border belongs to the collapsed
            table grid and paints at the cell's LAYOUT slot, so it stays behind
            while the sticky cell travels. It is a 1px child div instead
            (`left-0 w-px bg-border`), which the sticky cell carries, painted
            alongside a `right-full` gradient child hanging just left of it —
            both gated on the measured overflow flag, so a table that fits
            renders neither. Same treatment as the Hooks and Schedule tables.
            The table itself is the observed content node: auto layout means the
            ROWS set scrollWidth, which the scroller's own box never reports. */}
        <table ref={attachMcpTable} className="w-full border-collapse"><thead><tr>
          <SortableHeader label={i18nT('pages.overview.mcpTab.name')} sortKey="name" sort={mcpSort} onToggle={toggleMcpSort} />
          <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">{i18nT('pages.overview.mcpTab.kirocrew')}</th>
          <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">{i18nT('pages.overview.mcpTab.globals')}</th>
          <SortableHeader label={i18nT('pages.overview.mcpTab.status')} sortKey="status" sort={mcpSort} onToggle={toggleMcpSort} />
          <SortableHeader label={i18nT('pages.overview.mcpTab.tools')} sortKey="tools" sort={mcpSort} onToggle={toggleMcpSort} />
          {/* Actions is the LAST column, so in a container narrower than the
              table's content it starts past the scroll edge and every
              Edit/Uninstall costs a horizontal scroll. `sticky right-0` pins it
              to the scrollport's right edge while the other columns scroll
              under it — which is why the cell needs an OPAQUE `bg-card` (the
              Card's own surface): the default cell background is transparent
              and the scrolling columns would show through. */}
          <th className="sticky right-0 bg-card text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">
            {mcpTableEdges.right && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
            {mcpTableEdges.right && <div aria-hidden="true" className="pointer-events-none absolute right-full top-0 bottom-0 w-6 bg-gradient-to-l from-card to-transparent" />}
            {i18nT('pages.overview.mcpTab.actions')}
          </th>
        </tr></thead>
          {servers.length === 0 ? <tbody><tr><td colSpan={6} className="text-muted italic px-2.5 py-3.5 text-sm">{i18nT('pages.overview.mcpTab.no_mcp_servers_configured')}</td></tr></tbody> : sortedServers.length === 0 ? <tbody><tr><td colSpan={6} className="text-muted italic px-2.5 py-3.5 text-sm">{i18nT('pages.overview.mcpTab.no_matching_servers')}</td></tr></tbody> : sortedServers.map((s, i) => {
            const p = pending[s.name]
            const pendingUninstall = p?.uninstall === true
            const eff = effectivePresence(s, p)
            const base = s.presence || DEFAULT_PRESENCE
            const hasToolOverrides = pendingTools[s.name] && Object.keys(pendingTools[s.name]).length > 0
            const managedProvider = connectionProviderForServer(s)
            const vendorPending = s.clientId ? undefined : vendorPendingProviderForServer(s)?.name
            const signInUnsupported = kasCannotSignIn(s, managedProvider, onKas, vendorPending)
            const signInTarget = signInUnsupported ? undefined : signInTargetFor(s, managedProvider, connectionsUi)
            const errorSignIn = (!!s.authCrewHeld && !!s.authGrantRefused) || (!!s.authChallenge && !s.headers)
            // A configured card whose Crew sign-in is off: its setup line stands in
            // for the sign-in controls only, never for the probe error or the tools.
            const crewSignInProvider = s.connectionNeedsCrewSignIn === true ? providerOwningRow(s) : undefined
            const signInNotice = crewSignInProvider ? (
              <span className="text-warn text-[12px]">
                <Trans
                  i18nKey="pages.connectionsPage.needs_crew_sign_in_help"
                  values={{ provider: crewSignInProvider.name, tab: i18nT('settings.tabs.agent.label') }}
                  components={{ settingsLink: <Link to={settingsPath({ tab: 'agent' })} className="underline hover:text-accent transition-colors" /> }}
                />{' '}
                <CrewSignInSettingLink />
              </span>
            ) : connectionsUi && managedProvider && !signInTarget ? (
              <Link
                to={settingsPath({ tab: 'connections', highlight: connectionsOAuthClientEntryId(managedProvider.slug) })}
                className="text-[12px] underline hover:text-accent transition-colors"
              >
                {i18nT('pages.connectionsPage.open_managed_connection', { provider: managedProvider.name })}
              </Link>
            ) : null
            // Greyed like a pending uninstall, but not AS a pending uninstall: the
            // row is inert because its config lives elsewhere. The reason is SAID
            // on the row -- one line in the Tools cell naming the file to edit --
            // because a hint that rides only `title` reaches nobody on keyboard
            // or touch (see disabledInSharedConfig); the badge and the scope
            // toggles keep the same text as hover help.
            const disabledInConfig = disabledInSharedConfig(s)
            const disabledInConfigHelp = i18nT('pages.overview.mcpTab.disabled_in_config_help')
            // The reason rides on the row: a `disabled` that is not a boolean is
            // read fail-closed by the backend (an invalid value never launches a
            // server), and the line says so, because "set it to false" is the
            // wrong instruction for a value that already reads "false".
            const invalidValue = disabledByInvalidValue(s)
            // An `outdated` row with an `error` was not probed at all, and the
            // error says why. It is the row's one explanation, so it is shown in
            // words in the text cell; `outdated` rows without an error (an aged
            // result, or a quarantined server) carry none and show none.
            const notProbedReason = s.status === 'outdated' && !!s.error
            // The line names the file as a chip that copies its path: the
            // re-enable switch is not in this table (a separate decision), so
            // the line says so and hands over the one thing it can -- the path.
            const whereKey = invalidValue
              ? (s.disabledInFile ? 'pages.overview.mcpTab.disabled_in_config_invalid_where' : 'pages.overview.mcpTab.disabled_in_config_invalid_where_unknown')
              : (s.disabledInFile ? 'pages.overview.mcpTab.disabled_in_config_where' : 'pages.overview.mcpTab.disabled_in_config_where_unknown')
            // Plain-text twin for `title` attributes: the catalog marks the path
            // with a `<file/>` slot for `Trans`, which this fills with the path.
            const disabledInConfigWhereText = i18nT(whereKey).replace(/<file\s*\/>/g, () => s.disabledInFile ?? '')
            // The staged-change edge, an inset shadow on the row's first cell and
            // on its open list: a collapsed `<tr>` border would widen the table's
            // own border, and the open list (as wide as the card) would then
            // stick out past the card's edge.
            const rowEdge = pendingUninstall
              ? 'shadow-[inset_2px_0_0_0_var(--danger)]'
              : (hasPendingScopeChange(s, p) || hasToolOverrides)
                ? 'shadow-[inset_2px_0_0_0_var(--warn)]'
                : ''
            // A config-disabled row greys its non-actionable cells, not the
            // whole <tr>: Uninstall stays live on such a row (it removes the
            // entry from every config), and a dimmed live button reads as
            // disabled. The actions cell keeps full opacity; a staged uninstall
            // still dims the whole row, since Undo is the only live control.
            // A row off because of an INVALID value is not dimmed at all: grey
            // reads as "deliberately off", and this one is an error to repair.
            const dimmedCell = disabledInConfig && !invalidValue && !pendingUninstall ? { opacity: 0.6 } : undefined
            // One of Kiro Crew's own servers: its Kiro Crew switch is
            // locked on and it has no Uninstall, and the backend refuses both.
            // The lock reads the SAVED state: a built-in that is off keeps a
            // live switch, so it can be turned back on and a staged turn-on
            // can be clicked back.
            const builtinLocked = s.builtin === true && base.kirocrew && !pendingUninstall && !disabledInConfig
            // The rows carry the `.table-striped` zebra themselves, because an open
            // tool list adds a row of its own that must not shift the stripes:
            // even rows the `--card-hl` tint (with no hover, as before), odd rows
            // the hover tint. Each server is its own <tbody> hover group, so the
            // server row and its open list wear one stripe and tint together.
            // The server a link named wears the accent tint in place of its stripe.
            const marked = s.name === highlighted
            const zebra = marked ? 'bg-accent/10' : i % 2 === 1 ? 'bg-[var(--card-hl)]' : 'group-hover/mcprow:bg-bg-hover'
            // Each kind of id has its own prefix. With a suffix instead, `docs` plus
            // "-name" would be the id of a server named `docs-name`.
            const toolsPanelId = `mcp-tools-${encodeURIComponent(s.name)}`
            const nameId = `mcp-name-${encodeURIComponent(s.name)}`
            const toggleId = `mcp-toggle-${encodeURIComponent(s.name)}`
            const commandOrUrl = s.command || s.url
            const toolsListed = listsTools(s)
            const probeError = s.status === 'error' ? s.error : undefined
            const testFailed = testOne.isError && testOne.variables === s.name
            const retryFailed = resetFailures.isError && resetFailures.variables === s.name
            const hasErrorRow = !!probeError || testFailed || retryFailed || !!s.lastError || !!s.tempRefusals?.length
            // Where a sign-in control in the Tools cell puts its errors. Under a probe
            // error the control is on the full-width line already.
            const signInErrorSlotId = signInTarget && !probeError ? `mcp-sign-in-error-${encodeURIComponent(s.name)}` : undefined
            return (<tbody key={s.name} className="group/mcprow">
              <tr className={`${zebra} transition-colors align-top ${hasErrorRow ? '[&>td]:border-b-0' : ''}`} ref={marked ? highlightedRow : undefined} style={{ opacity: pendingUninstall ? 0.5 : 1 }} data-disabled-in-config={disabledInConfig ? 'true' : undefined} data-highlighted={marked ? 'true' : undefined}>
                <td className={`px-2.5 py-2 border-b border-border text-sm min-w-[180px] ${rowEdge}`} style={dimmedCell}>
                  <div className="flex items-center gap-1.5">
                    <code id={nameId} className={`font-semibold ${pendingUninstall ? 'line-through' : ''}`}>{s.name}</code>
                    {disabledInConfig && (
                      /* Same slot and size as the Managed-by-Connections badge, so a
                         name cell carries at most one row of chips. `title` carries
                         the explanation: a two-word badge cannot say which file, or
                         that nothing here can change it. The text token is one step
                         above the muted variant's: inside a dimmed cell, muted-on-hover
                         fell under contrast in the light themes. An INVALID value is
                         not "disabled" -- it is neither true nor false -- so that row's
                         chip says "Config error" in the error tone, and its help is the
                         repair line the Tools cell shows. */
                      <Badge
                        variant={invalidValue ? 'err' : 'muted'}
                        className="text-[10px] px-1.5 py-0.5 font-body"
                        style={invalidValue ? undefined : { color: 'var(--text)' }}
                        title={invalidValue ? disabledInConfigWhereText : disabledInConfigHelp}
                        data-testid={invalidValue ? 'mcp-config-error-chip' : 'mcp-disabled-in-config-chip'}
                      >
                        {i18nT(invalidValue ? 'pages.overview.mcpTab.disabled_in_config_invalid' : 'pages.overview.mcpTab.disabled_in_config')}
                      </Badge>
                    )}
                    {s.builtin === true && (
                      <span className="inline-flex items-center gap-1">
                        <Badge variant="muted" className="text-[10px] px-1.5 py-0.5 font-body" style={{ color: 'var(--text)' }} data-testid="mcp-builtin-chip">
                          {i18nT('pages.overview.mcpTab.builtin')}
                        </Badge>
                        <InfoTip text={i18nT('pages.overview.mcpTab.builtin_help')} placement="top" />
                      </span>
                    )}
                    {s.app && (
                      <span className="inline-flex items-center gap-1">
                        <Badge variant="muted" className="text-[10px] px-1.5 py-0.5 font-body" style={{ color: 'var(--text)' }} data-testid="mcp-app-owned-chip">
                          {i18nT('pages.overview.mcpTab.app_owned', { app: s.app })}
                        </Badge>
                        <InfoTip text={i18nT('pages.overview.mcpTab.app_owned_help', { app: s.app })} placement="top" />
                      </span>
                    )}
                    {managedProvider && (onManagedProviderClick ? (
                      <button
                        type="button"
                        className="border-none bg-transparent p-0 cursor-pointer"
                        onClick={() => onManagedProviderClick(managedProvider.slug)}
                        aria-label={i18nT('pages.connectionsPage.open_managed_connection', { provider: managedProvider.name })}
                      >
                        <Badge variant="aim" className="text-[10px] px-1.5 py-0.5 font-body">
                          {i18nT('pages.connectionsPage.managed_by_connections')}
                        </Badge>
                      </button>
                    ) : (
                      <Badge variant="aim" className="text-[10px] px-1.5 py-0.5 font-body">
                        {i18nT('pages.connectionsPage.managed_by_connections')}
                      </Badge>
                    ))}
                  </div>
                  {commandOrUrl
                    ? <TruncatedText full={commandOrUrl} className="text-muted text-[12px] block max-w-[240px]" />
                    : <span className="text-muted text-[12px] block">—</span>}
                  <McpRowClientSecret server={s} linked={linkedServer === s.name} onDraftChange={onSecretDraft} />
                </td>
                <td className="px-2.5 py-2 border-b border-border text-sm whitespace-nowrap" style={dimmedCell}>
                  <ScopeBadge
                    label={i18nT('pages.overview.mcpTab.kirocrew')}
                    scope="kirocrew"
                    active={eff.kirocrew}
                    pendingChange={!pendingUninstall && !!p?.scopes && 'kirocrew' in p.scopes}
                    disabled={pendingUninstall || disabledInConfig || builtinLocked}
                    disabledInConfig={disabledInConfig && !pendingUninstall}
                    builtinLocked={builtinLocked}
                    onClick={() => toggleScope(s.name, 'kirocrew', !eff.kirocrew, base)}
                  />
                </td>
                <td className="px-2.5 py-2 border-b border-border text-sm whitespace-nowrap" style={dimmedCell}>
                  <div className="flex gap-1">
                    <ScopeBadge
                      label={i18nT('pages.overview.mcpTab.kiro')}
                      scope="kiroGlobal"
                      active={eff.kiroGlobal}
                      pendingChange={!pendingUninstall && !!p?.scopes && 'kiroGlobal' in p.scopes}
                      disabled={pendingUninstall || disabledInConfig}
                      disabledInConfig={disabledInConfig && !pendingUninstall}
                      onClick={() => toggleScope(s.name, 'kiroGlobal', !eff.kiroGlobal, base)}
                    />
                    {extraScopes.map(sc => (
                      <ScopeBadge
                        key={sc.id}
                        label={sc.label}
                        scope={sc.id}
                        active={!!eff[sc.id]}
                        pendingChange={!pendingUninstall && !!p?.scopes && sc.id in p.scopes}
                        disabled={pendingUninstall || disabledInConfig}
                        disabledInConfig={disabledInConfig && !pendingUninstall}
                        onClick={() => toggleScope(s.name, sc.id, !eff[sc.id], base)}
                      />
                    ))}
                  </div>
                </td>
                <td className="px-2.5 py-2 border-b border-border text-sm" style={dimmedCell}>
                  {/* A "declared" row's tool list is the package's own static
                      declaration — nothing spawned the server. The COLOR carries
                      that, not a tiny word next to a green badge: green asserts
                      "it is up", and a peripheral scan of a 12-row table reads
                      colour long before it reads 11px text. */}
                  {s.probeMode === 'declared' && s.status === 'ok' ? (
                    /* The hint rides a focusable InfoTip, not a hover-only
                       `title`: a native tooltip is unreachable by keyboard,
                       touch, and AT (#3626, #8359). */
                    <span className="inline-flex items-center gap-1.5">
                      <Badge variant="warn">
                        {i18nT('pages.overview.mcpTab.declared')}
                      </Badge>
                      <InfoTip text={i18nT('pages.overview.mcpTab.tool_list_read_from_the_package_s_declaration_th')} placement="top" />
                    </span>
                  ) : (
                    /* The hint rides a focusable InfoTip, not a hover-only
                       `title`: a native tooltip is unreachable by keyboard,
                       touch, and AT (#3626, #8359). `mcpStatusHint` returns a
                       string only for `ok` (the host-check caveat),
                       `outdated` when neither quarantined nor carrying a
                       reason line (why, and how to re-probe) and
                       `needs_auth`; every other status returns undefined and
                       so gets no InfoTip — this stays a named exception rather
                       than a blanket hint on every badge. */
                    <span className="inline-flex items-center gap-1.5">
                      <Badge
                        /* Muted, not the amber the status would otherwise take: amber is
                           the panel's "act now" colour, and a row disabled in the shared
                           config offers no action here. A row off because of an INVALID
                           value is the exception -- a config error to repair, so it wears
                           the error tone rather than the off-switch grey. */
                        variant={disabledInConfigVariant(s) ?? mcpStatusVariant(shownStatus(s), mcpAuthState(s))}
                      >
                        {/* The label tells the two off states apart in words: a
                            deliberate disable reads "Disabled", a non-boolean value
                            reads "Invalid value" -- colour and the chip are not the
                            only distinction. A row that was not probed reads "Not
                            probed", not the "Outdated" its status carries: beside a
                            reason line saying no probe ran, "Outdated" names an aged
                            result a refresh would fix, and a refresh repeats the
                            refusal (#20376). The tone stays the status's own warn. */}
                        {invalidValue
                          ? i18nT('pages.overview.mcpTab.status_invalid_value')
                          : notProbedReason
                            ? i18nT('pages.overview.mcpTab.not_probed')
                            : signInUnsupported && mcpAuthState(s) !== 'unknown'
                              ? i18nT('pages.overview.mcpTab.sign_in_unavailable')
                              : mcpStatusLabel(shownStatus(s), mcpAuthState(s))}
                      </Badge>
                      {(() => {
                        // The signed-in tip names Kiro CLI's sign-in, which a Crew-held row does not use.
                        // The sign-in tips name a step that cannot finish where sign-in is unavailable;
                        // only the replaced badge loses its tip, so Outdated and Online keep theirs.
                        const hint = (s.authCrewHeld && mcpAuthState(s) === 'signed_in') || (signInUnsupported && mcpAuthState(s) !== 'unknown') ? undefined
                          : mcpStatusHint(s.status, s.name, mcpAuthState(s), s.probeFailing === true, notProbedReason)
                        return hint ? <InfoTip text={hint} placement="top" /> : null
                      })()}
                    </span>
                  )}
                  {s.probeFailing && (
                    /* A SECOND badge rather than a replacement status: the probe
                       status is still the true reading ("error"), and the error
                       detail below it is keyed on that. This says what was DONE
                       about it, which is a different fact.

                       The release control sits HERE, next to the badge, not in
                       the row's action cell. Two reasons, and the design one is
                       the stronger: a badge that explains a state and the button
                       that undoes that state belong adjacent. The other is the
                       `max-two-buttons-per-row` cap -- Edit JSON and Uninstall
                       already fill the action cell, and a third control there
                       would need an overflow menu this table does not have. */
                    <div className="mt-0.5 flex items-center gap-1.5">
                      <Badge variant="err">
                        {i18nT('pages.overview.mcpTab.probe_failing')}
                      </Badge>
                      {/* Focusable InfoTip, not a hover-only `title` (#3626, #8359). */}
                      <InfoTip text={i18nT('pages.overview.mcpTab.probe_failing_help', { failures: s.probeFailures ?? 0 })} placement="top" />
                      <button
                        className="whitespace-nowrap text-[11px] text-accent hover:text-accent-hover cursor-pointer transition-colors disabled:cursor-not-allowed disabled:text-muted"
                        onClick={() => resetFailures.mutate(s.name)}
                        disabled={resetFailures.isPending}
                      >
                        {resetFailures.isPending && resetFailures.variables === s.name
                          ? i18nT('pages.overview.mcpTab.testing_server')
                          : i18nT('pages.overview.mcpTab.reset_failures')}
                      </button>
                    </div>
                  )}
                  {!!s.probedAt && (                    /* nowrap: the column is narrow enough that "Last probed: 7:47 PM"
                       wraps to three lines and triples every row's height.
                       The title carries the FULL date+time, so the hover earns
                       its place instead of restating the visible label. */
                    <div
                      className="text-[11px] text-muted mt-0.5 whitespace-nowrap"
                      title={`${i18nT('pages.overview.mcpTab.last_probed')}: ${fmtDateTime(s.probedAt * 1000)}`}
                    >
                      {i18nT('pages.overview.mcpTab.last_probed')}: {isToday(s.probedAt) ? fmtTime(s.probedAt * 1000) : fmtDateTime(s.probedAt * 1000)}
                    </div>
                  )}
                  {!disabledInConfig && (
                    <div className="mt-0.5 flex flex-col items-start gap-1">
                      <Btn
                        onClick={() => testOne.mutate(s.name)}
                        disabled={testOne.isPending}
                        title={i18nT('pages.overview.mcpTab.test_server_help')}
                      >
                        {testOne.isPending && testOne.variables === s.name
                          ? i18nT('pages.overview.mcpTab.testing_server')
                          : i18nT('pages.overview.mcpTab.test_server')}
                      </Btn>
                    </div>
                  )}
                </td>
                <td className="px-2.5 py-2 border-b border-border text-[13px] w-full" style={dimmedCell}>
                  {disabledInConfig && (
                    /* The row's explanation, in words on the row: which config
                       switched it off and where to turn it back on. Here, in the
                       one cell that is free text and full width, rather than in a
                       `title` a keyboard or touch user never reaches (#13075). */
                    <DisabledWhereLine whereKey={whereKey} file={s.disabledInFile ?? null} reason={s.disabledReason} text={disabledInConfigWhereText} />
                  )}
                  {s.agentDropped && (
                    /* The agent never got this server, whatever the probe said:
                       the rebuild could not find its program. Plain words and the
                       next step, since the only other record is the gateway log. */
                    <div className="text-warn text-[12px] break-words" data-testid="mcp-agent-dropped">
                      <AlertTriangle className="lucide-inline" />{' '}
                      {i18nT('pages.overview.mcpTab.agent_dropped_not_found', { command: s.agentDropped.command })}
                      <span className="block mt-0.5">
                        {i18nT('pages.overview.mcpTab.agent_dropped_fix', {
                          page: i18nT('nav.mcp_servers'),
                        })}
                      </span>
                    </div>
                  )}
                  {s.ownEntryUnused && (
                    /* The row is the shipped server; the user's own same-named
                       entry never runs, and nothing else on screen says so. */
                    <div className="text-warn text-[12px] break-words" data-testid="mcp-own-entry-unused">
                      <AlertTriangle className="lucide-inline" />{' '}
                      {i18nT('pages.overview.mcpTab.own_entry_unused', {
                        file: s.ownEntryUnused.file,
                        command: s.ownEntryUnused.command,
                      })}
                      <span className="block mt-0.5">
                        {i18nT('pages.overview.mcpTab.own_entry_unused_fix')}
                      </span>
                    </div>
                  )}
                  {notProbedReason && (
                    /* Warn tone, not the error red: no probe ran, so nothing
                       failed, but the server stays off until the reason is
                       dealt with. The text is the backend's own, which names
                       only env keys, never a value. The link is the next step:
                       the guide section on routing a server through the MCP
                       gateway, the one place a `secret://` value resolves.
                       `break-words`, not `break-all`: the line is prose, so it
                       wraps between words and breaks inside one only when a
                       single token is wider than the cell. */
                    <div className="text-warn text-[12px] break-words" data-testid="mcp-not-probed-reason">
                      <AlertTriangle className="lucide-inline" />{' '}
                      {s.error}
                      <a
                        href={SECRETS_GUIDE_ROUTING_URL}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="block mt-0.5 text-accent hover:underline"
                      >
                        {i18nT('pages.overview.mcpTab.not_probed_routing_guide')}
                      </a>
                    </div>
                  )}
                  {probeError ? (
                    /* The full-width line below has the error and its one sign-in control. */
                    toolsListed || disabledInConfig ? null : '—'
                  ) : mcpAuthState(s) === 'sign_in_required' ? (
                    /* Two paths, split on whether the row has a sign-in target
                       (`signInTarget`, computed at row top): a curated Connections
                       provider, or a remote server in the owner's own config, AND the
                       Connections UI is unlocked.

                       WITH A TARGET: the panel starts the sign-in in place on the SAME
                       headless mint engine the Connections cards drive (mint → poll for
                       the approval URL → authorize → paste-back relay).

                       WITHOUT ONE (a server the gateway cannot sign in to from here, OR
                       the gallery held behind `connections_ui`): the cell stays a
                       sentence that routes the user to chat (a link, because navigating
                       IS something the panel can do) and names the probe step that
                       repaints the row. */
                    signInUnsupported ? (
                      <KasSignInUnsupported vendor={vendorPending} />
                    ) : signInTarget ? (
                      <McpRowSignIn target={signInTarget} serverName={s.name} errorSlotId={signInErrorSlotId} again={s.authGrantRefused === true} kasChatNote={s.kasChatSignIn} harnessNote={s.harnessSignInUnused} />
                    ) : signInNotice ? (
                      signInNotice
                    ) : s.connectionNeedsApp === true && providerOwningRow(s) ? (
                      /* No chat can start this sign-in: the entry names no client of
                         its own, or Crew signs in for it and has no OAuth app yet. The
                         row says what is missing and links to the provider's card under
                         Settings → Connections, where the OAuth app is entered. */
                      <span className="text-warn text-[12px]" data-testid="mcp-sign-in-needs-app">
                        {i18nT('pages.overview.mcpTab.sign_in_needs_oauth_app', { provider: providerOwningRow(s)!.name })}{' '}
                        <Link
                          to={settingsPath({ tab: 'connections', highlight: connectionsOAuthClientEntryId(providerOwningRow(s)!.slug) })}
                          className="underline hover:text-accent transition-colors"
                        >
                          {i18nT('pages.connectionsPage.set_up_provider', { provider: providerOwningRow(s)!.name })}
                        </Link>
                      </span>
                    ) : (
                      <span className="text-warn text-[12px]">
                        <Trans
                          i18nKey="pages.overview.mcpTab.sign_in_required_help"
                          components={{ chatLink: <Link to="/chat" className="underline hover:text-accent transition-colors" /> }}
                        />
                      </span>
                    )
                  ) : mcpAuthState(s) === 'signed_in' && signInUnsupported ? (
                    /* A held grant is Kiro CLI's, which a KAS chat does not use, so
                       the row says the same as one nobody signed in to. */
                    <KasSignInUnsupported vendor={vendorPending} />
                  ) : mcpAuthState(s) === 'signed_in' && signInNotice && !s.tools?.length && !s.authCrewHeld ? (
                    /* Where Sign in again would be: setup or URL normalization
                       must go through Settings before this row can sign in. */
                    signInNotice
                  ) : mcpAuthState(s) === 'signed_in' && signInTarget && !s.tools?.length && !s.authCrewHeld ? (
                    /* A held grant the probe cannot verify. The probe never uses the
                       session's grant, so it cannot list this server's tools; the
                       line says so, plus that a tool call in chat is the real check,
                       so an empty tools cell does not read as a broken install. The
                       control checks the grant first and asks for consent only when
                       it no longer works, and the line says that too: a bare button
                       on a row that reads Signed in looks like it would undo the
                       sign-in. */
                    <div className="flex flex-col items-start gap-1">
                      <McpRowSignIn target={signInTarget} serverName={s.name} errorSlotId={signInErrorSlotId} again kasChatNote={s.kasChatSignIn} harnessNote={s.harnessSignInUnused} />
                      <span className="text-muted text-[12px]">{i18nT('pages.overview.mcpTab.sign_in_again_no_tools_hint')}</span>
                    </div>
                  ) : mcpAuthState(s) === 'signed_in' && connectionsUi && !signInTarget && !s.tools?.length && !s.authCrewHeld ? (
                    /* A held grant on a server this page cannot sign in to: the
                       gateway signs in only for a server the owner added here.
                       The probe carries no token, so a working server lands here
                       too: the line opens with Signed in, and names the chat
                       sign-in only as the step after a tool fails. */
                    <span className="text-muted text-[12px] break-words" data-testid="mcp-signed-in-no-row-sign-in">
                      {i18nT('pages.overview.mcpTab.signed_in_no_row_sign_in', { name: s.name })}
                    </span>
                  ) : toolsListed || disabledInConfig || notProbedReason ? null : '—'}
                  {/* One place for every status, a failed row's too: a probe that
                      changes the status keeps this button and its focus. */}
                  {toolsListed && s.tools && (<div>
                    <button type="button" id={toggleId} aria-expanded={expandedTools.has(s.name)} aria-controls={expandedTools.has(s.name) ? toolsPanelId : undefined} className="flex items-center gap-1 text-[12px] text-accent hover:text-accent-hover cursor-pointer transition-colors mb-1" onClick={() => setExpandedTools(prev => { const next = new Set(prev); if (next.has(s.name)) next.delete(s.name); else next.add(s.name); return next })}>{i18nT('pages.overview.mcpTab.tools_count', { count: s.tools.length, n: fmtNumber(s.tools.length) })}{!expandedTools.has(s.name) && <McpToolsOffCount tools={s.tools} disabledTools={s.disabledTools} />}<ChevronRight size={14} className={`transition-transform duration-200 ${expandedTools.has(s.name) ? 'rotate-90' : ''}`} /></button>
                  </div>)}
                </td>
                {/* Pinned like the header cell, on an OPAQUE `bg-card`. The row
                    states live on the <tr>, which the opaque base would hide, so
                    the overlay re-applies them with the same parity as the
                    row's `zebra`: even rows the translucent `--card-hl` tint
                    (with no hover, as the row has none there), odd rows the
                    hover tint via the named row group. */}
                <td className="sticky right-0 bg-card px-2.5 py-2 border-b border-border text-sm text-right whitespace-nowrap">
                  <div aria-hidden className={`absolute inset-0 -z-10 transition-colors ${zebra}`} />
                  {mcpTableEdges.right && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
                  {/* The fade must ramp toward the surface it abuts: on a hovered
                      odd row that is the hover tint, not the card (even rows
                      and a marked row keep from-card: their `zebra` has no
                      hover tint, so their surface never changes). */}
                  {mcpTableEdges.right && <div aria-hidden="true" className={`pointer-events-none absolute right-full top-0 bottom-0 w-6 bg-gradient-to-l from-card to-transparent ${marked || i % 2 === 1 ? '' : 'group-hover/mcprow:from-bg-hover'}`} />}
                  {pendingUninstall ? (
                    <Btn onClick={() => revertRow(s.name)}>{i18nT('pages.overview.mcpTab.undo')}</Btn>
                  ) : (
                    <div className="flex gap-1 justify-end">
                      {s.kirocrewManaged && (
                        <Btn onClick={() => setEditTarget(s.name)} aria-label={i18nT('pages.overview.mcpTab.edit_json_for', { name: s.name })} title={i18nT('pages.overview.mcpTab.edit_the_server_s_json_spec')}><Braces size={13} /></Btn>
                      )}
                      {/* Live on a config-disabled row too: Uninstall is the one
                          action that does the same thing for every row -- the
                          backend purges the NAME from every scope, the shared file
                          included -- so a greyed-out button would lie about it. The
                          hover text says exactly that; a re-enable stays out (a
                          separate decision), but a removal the user asks for is not
                          a re-enable. Not on an app's server: the rebuild writes it
                          back from the app's manifest, so the chip says which app
                          to remove instead. */}
                      {s.builtin !== true && !s.app && (
                        <Btn danger onClick={() => stageUninstall(s.name)} title={disabledInConfig ? i18nT('pages.overview.mcpTab.uninstall_disabled_in_config_help') : undefined}>{i18nT('pages.overview.mcpTab.uninstall')}</Btn>
                      )}
                    </div>
                  )}
                </td>
              </tr>
              {/* What went wrong with the server, on a line of its own as wide as the
                  card and pinned to it like the open tool list: in a cell, a narrow
                  table squeezes the text or hides it under the pinned Actions. */}
              {(hasErrorRow || signInErrorSlotId) && (
                <tr className={`${zebra} transition-colors ${hasErrorRow ? '' : 'hidden has-[[data-error-slot]:not(:empty)]:table-row'}`} style={{ opacity: pendingUninstall ? 0.5 : 1 }}>
                  <td colSpan={6} className="p-0 border-b border-border" style={dimmedCell}>
                    <div role="group" aria-labelledby={nameId} data-testid="mcp-row-errors" className={`sticky left-0 w-[100cqw] px-2.5 pb-2 flex flex-col items-start gap-1 text-[12px] ${rowEdge}`}>
                      {testFailed && (
                        /* The pressed Test failed, so no probe ran: the wording says the
                           row's status is the last check's. */
                        <ErrorNotice variant="inline" actionPlacement="below-on-phone" message={i18nT('pages.overview.mcpTab.test_server_failed')} testId="mcp-test-server-failed" askAgent />
                      )}
                      {retryFailed && (
                        /* Retry server failed at the clear or at the probe after it, so the
                           row shows the last check's status: say so, like Test does. */
                        <ErrorNotice variant="inline" actionPlacement="below-on-phone" message={i18nT('pages.overview.mcpTab.retry_server_failed')} testId="mcp-retry-server-failed" askAgent />
                      )}
                      {s.tempRefusals?.map(r => (
                        /* The probe still answered with the managed temp, so the status
                           stays as it is; this line says what was ignored and why. A
                           failed location check is an error, so it gets the agent hand-off. */
                        r.cause === 'check-failed' ? (
                          <ErrorNotice key={r.key} message={tempRefusalNote(r)} askAgent testId="mcp-temp-refusal-check-failed" />
                        ) : (
                          <div key={r.key} className="text-warn [overflow-wrap:anywhere]">
                            <AlertTriangle className="lucide-inline" />{' '}
                            {tempRefusalNote(r)}
                          </div>
                        )
                      ))}
                      {probeError && (<>
                        <ErrorNotice variant="inline" actionPlacement="below-on-phone" message={probeError} askAgent testId="mcp-probe-error" />
                        {/* A configured Authorization header that the server rejected reads as
                            an opaque HTTP code. When the same response advertised OAuth, the
                            actionable fact is that no static token can satisfy this server. */}
                        {!!s.authChallenge && !!s.headers && (
                          /* Not `text-muted`: this line is the only actionable thing in the
                             row, and muting it under a prominent red status code emphasised
                             the raw failure over the remedy. */
                          <span className="text-warn">{i18nT('pages.overview.mcpTab.oauth_not_a_static_token')}</span>
                        )}
                        {/* A server that advertised OAuth and failed may be holding a grant
                            that stopped working (expired, revoked, or minted for other
                            scopes). Signing in again is the remedy the row can offer. So is
                            a Crew-held grant the provider refused, on a server whose
                            anonymous initialize passed and whose tools/list did not. */}
                        {errorSignIn && signInUnsupported && <KasSignInUnsupported vendor={vendorPending} />}
                        {errorSignIn && !signInUnsupported && signInNotice}
                        {errorSignIn && signInTarget && (<>
                          <McpRowSignIn target={signInTarget} serverName={s.name} again kasChatNote={s.kasChatSignIn} harnessNote={s.harnessSignInUnused} />
                          {/* A Crew-held sign-in is never checked first: it always asks for consent. */}
                          {!s.authCrewHeld && <span className="text-muted">{i18nT('pages.overview.mcpTab.sign_in_again_hint')}</span>}
                        </>)}
                      </>)}
                      {signInErrorSlotId && <div id={signInErrorSlotId} data-error-slot className="flex flex-col items-start gap-1 empty:hidden" />}
                      <McpLastFailure row={s} />
                    </div>
                  </td>
                </tr>
              )}
              {/* The open tool list: a full-width row of its own under the server's
                  row, so a long list fills the card instead of one tall column. */}
              <AnimatePresence>{toolsListed && expandedTools.has(s.name) && (
                <tr key="tools" className={`${zebra} transition-colors`} style={{ opacity: pendingUninstall ? 0.5 : 1 }}>
                  <td colSpan={6} className="p-0 border-b border-border" style={dimmedCell}>
                    <McpToolsPanel
                      id={toolsPanelId}
                      labelledBy={`${nameId} ${toggleId}`}
                      edgeClassName={rowEdge}
                      server={s.name}
                      tools={s.tools!}
                      disabledTools={s.disabledTools || []}
                      pendingTools={pendingTools[s.name]}
                      serverOff={s.enabled === false}
                      locked={pendingUninstall || s.enabled === false}
                      /* The cost of a tool-off, above the tools and before any click,
                         at the card's weight: the rule strong, its exception muted
                         right under it. Shown whenever the list is open on a harness
                         whose reach can cost a whole server; nothing otherwise.
                         Worded for THIS server: a server the reach spares shows
                         only that fact. */
                      notice={<McpDenyReach reach={mcpServerDeny(denyProbe, s.name)} />}
                      onToggleTool={(t, enabled) => toggleToolPending(s.name, t, enabled)}
                    />
                  </td>
                </tr>
              )}</AnimatePresence>
            </tbody>)
          })}</table>
        </div>
        <McpOtherToolGrants servers={serversLoaded ? servers : undefined} listsTools={listsTools} />
        </div>
      )}
    </Card>

    {/* The modals' hand-off would unmount this tab and drop its staged changes. */}
    <McpBrowserModal open={browserOpen} onClose={() => setBrowserOpen(false)} askAgent={pendingCount === 0} />
    <McpCustomServerModal open={customOpen} onClose={() => setCustomOpen(false)} askAgent={pendingCount === 0} />
    <McpCustomServerModal
      open={editTarget !== null}
      onClose={() => setEditTarget(null)}
      editName={editTarget}
      askAgent={pendingCount === 0}
    />
  </>)
}
