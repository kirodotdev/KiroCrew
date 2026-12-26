import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, RefreshCw, X } from 'lucide-react'
import { motion } from 'framer-motion'
import { Trans } from 'react-i18next'
import { Link, useInRouterContext, useSearchParams } from 'react-router-dom'
import { ACP_BACKEND_KAS, ACP_BACKEND_KIRO, configuredAcpBackend, mcpServerDeny, type AcpBackendConfig } from '../../api/acpBackend'
import { api } from '../../api/client'
import type { AcpBackendProbe } from '../../api/client'
import AgentSpecNotRewrittenNotice from '../../components/AgentSpecNotRewrittenNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import ErrorNotice from '../../components/ErrorNotice'
import { useGuardedLeave } from '../../components/NavigationLeaveGuard'
import { Btn, ContentSkeleton, IconButton, SearchInput } from '../../components/ui'
import { useConnectionsUiEnabled } from '../../hooks/useConnectionsUi'
import { useDetailsInPlace } from '../../hooks/useDetailsInPlace'
import { useMcpProbeRound } from '../../hooks/useMcpProbeRound'
import { clearStagedChanges, dropSubmittedScopes, dropSubmittedTools, stagedChangesSnapshot, submittedDraft, useStagedChangesMemory, withSubmittedDraft } from '../../hooks/useMcpStagedChangesMemory'
import { compareText, fmtList, fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { McpApplyChange, McpGlobalScope, McpScopePresence, McpServer } from '../../types'
import { uiLocation } from '../../uiLocations/uiLocation'
import type { ErrorReport } from '../../utils/errorReport'
import { safeGetSessionItem, safeSetSessionItem } from '../../utils/safeStorage'
import { CONNECTIONS_HREF } from '../connections/connectionsLinks'
import { useSetMcpStagedEdits } from '../connections/mcpStagedEditsContext'
import { copyConfigPath } from './McpDisabledWhere'
import McpOwnServerDialog from './McpOwnServerDialog'
import { CLIENT_SECRET_SERVER_PARAM, useSecretDrafts } from './McpRowClientSecret'
import McpServerDetail from './McpServerDetail'
import McpServerRow, { McpServerIcon, type McpServerOps } from './McpServerRow'
import { mcpSignInPlan, type McpSignInPlan } from './McpServerSignIn'
import { McpServerStatus, McpStatusLegend } from './McpServerStatus'
import McpShareRefusedNotice from './McpShareRefusedNotice'
import McpSwitchAllMenu from './McpSwitchAllMenu'
import { McpOtherToolGrants } from './McpToolAlwaysAllow'
import McpUnreadableFilesNotice from './McpUnreadableFilesNotice'
import {
  DEFAULT_PRESENCE, MCP_GROUPS, canCheck, disabledInSharedConfig, effectivePresence, hasPendingScopeChange, mcpAuthState,
  mcpFix, mcpGroup, mcpReasonLine, mcpStatusKind, onlyInAgentConfig, pruneStagedScopes, pruneStagedTools, readingIsAged,
  type McpGroup, type McpStatusKind, type PendingChange, type ScopeKey,
} from './mcpServerModel'
import { useMcpRowHighlight } from './useMcpRowHighlight'

async function fetchServers(): Promise<McpServer[]> {
  return await api.mcpServers()
}

// The server filter and the server whose details are open, kept for the browser
// session. Not the URL: the sidebar's Customize entry reopens `/capabilities`
// with no query string, so URL state would not survive the trip to a chat and
// back that it exists for. `open` was a list while tool lists opened in place.
const MCP_LIST_VIEW_KEY = 'kirocrew:mcp-servers-list-view'
function loadListView(): { q: string; open: string | null } {
  try {
    const saved = JSON.parse(safeGetSessionItem(MCP_LIST_VIEW_KEY) || '{}')
    return { q: typeof saved.q === 'string' ? saved.q : '', open: typeof saved.open === 'string' ? saved.open : null }
  } catch { return { q: '', open: null } }
}

function groupLabel(g: McpGroup): string {
  if (g === 'attention') return i18nT('pages.mcpServers.group_attention')
  return g === 'ready' ? i18nT('pages.mcpServers.group_ready') : i18nT('pages.mcpServers.group_off')
}

/** What turning one tool off costs on this server, or nothing where none holds. */
function McpDenyReach({ reach }: { reach: { rule: string; exception: string } }) {
  if (!reach.rule && !reach.exception) return null
  return (
    <div className="mb-1 max-w-prose text-[12px] leading-relaxed" data-testid="mcp-deny-reach">
      {reach.rule && <p className="m-0 text-text-strong">{reach.rule}</p>}
      {reach.exception && <p className="m-0 text-muted">{reach.exception}</p>}
    </div>
  )
}

interface McpTabProps {
  /** Called after a change reached the saved config, so the page can say that
   *  chats already open still have the old one. */
  onSaved?: () => void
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

/**
 * The Installed view: every MCP server in three groups (needs attention, ready,
 * off), and the details of the one that is open beside the list, or in its place
 * on a phone or in a narrow column. Switches are staged and land together with Apply; Reconnect, Edit
 * and Remove act at once.
 */
function McpTabBody({ onSaved, linkedServer }: McpTabProps & { linkedServer: string | null }) {
  const queryClient = useQueryClient()
  const [columnRef, phone] = useDetailsInPlace<HTMLDivElement>()
  // The in-place sign-in reuses the Connections mint engine, so it follows the
  // `connections_ui` escape hatch: with the flag false there are no Connections
  // cards, and chat is again the only authorize prompt (see useConnectionsUi).
  const connectionsUi = useConnectionsUiEnabled()
  const [savedView] = useState(loadListView)
  const [mcpFilter, setMcpFilter] = useState(savedView.q)
  const [openName, setOpenName] = useState<string | null>(linkedServer ?? savedView.open)
  // The server whose sign-in the row's own button asked for: its control starts
  // as soon as the details show it.
  const [signInFor, setSignInFor] = useState<string | null>(null)
  const [editTarget, setEditTarget] = useState<string | null>(null)
  const [copyFailed, setCopyFailed] = useState<ErrorReport | null>(null)
  useEffect(() => {
    safeSetSessionItem(MCP_LIST_VIEW_KEY, JSON.stringify({ q: mcpFilter, open: openName }))
  }, [mcpFilter, openName])
  const [pending, setPending] = useState<Record<string, PendingChange>>({})
  // Staged tool switches: server name -> tool name -> wanted state. They land
  // with the same Apply as the scope switches, so rapid clicks don't race.
  const [pendingTools, setPendingTools] = useState<Record<string, Record<string, boolean>>>({})
  // The last apply saved but its agent-spec rebuild did not write.
  const [specNotRewritten, setSpecNotRewritten] = useState(false)
  // Staged changes outlive a trip to a chat and back in this tab (#25962).
  useStagedChangesMemory({ pending, pendingTools }, saved => {
    setPending(saved.pending as Record<string, PendingChange>)
    setPendingTools(saved.pendingTools)
  })

  const { data: servers = [], isLoading, error: listError, isSuccess: serversLoaded, isFetching: serversFetching, dataUpdatedAt: serversReadAt, refetch: rereadServers } = useQuery<McpServer[]>({
    queryKey: ['mcp-servers'],
    queryFn: fetchServers,
  })
  // Only on a loaded list: while loading or after a failed read `servers` is
  // the empty default, and pruning against it would drop every staged change.
  useEffect(() => {
    if (!serversLoaded) return
    setPending(prev => pruneStagedScopes(servers, prev))
    setPendingTools(prev => pruneStagedTools(servers, prev))
  }, [servers, serversLoaded])

  // Provider-specific global scopes contributed via the extra_mcp_scopes() seam:
  // none in the public build; an edition returns e.g. [{id:'ccGlobal',label:'Claude'}].
  const { data: extraScopes = [] } = useQuery<McpGlobalScope[]>({
    queryKey: ['mcp-global-scopes'],
    queryFn: async () => (await api.mcpGlobalScopes()).scopes || [],
    staleTime: Infinity,
  })

  // What turning one tool off costs on the harness in use (#11969). Both queries
  // share their keys with the pages that own them. `retry: false` on the probe
  // because its two expected failures, 403 for a non-owner and 404 on an older
  // gateway, are permanent answers; either leaves `data` undefined and nothing
  // renders.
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
  const planFor = useCallback((s: McpServer): McpSignInPlan => mcpSignInPlan(s, { onKas, connectionsUi }), [onKas, connectionsUi])
  // The one test for whether a server's details list its tools; the Always allow
  // list under the servers reads it too. A failed probe keeps the last tool list
  // it saw, so the details say both why it failed and what it offered.
  const listsTools = (s: McpServer) => {
    // Blocked, its rules cannot be changed here; the list under the servers still
    // takes back an Always allow it was given.
    if (s.policyBlocked) return false
    const auth = mcpAuthState(s)
    return auth !== 'sign_in_required' && !(auth === 'signed_in' && planFor(s).unsupported) && !!s.tools?.length
  }

  // A connection has its own page with its own words, so its server is not listed
  // twice. A link that names one still opens it here, and with the Connections
  // cards off this list is the only place it has. One that only the agent's config
  // still holds is listed too: its card can neither connect nor remove it.
  const inConnections = useCallback(
    (s: McpServer) => connectionsUi && !!planFor(s).managedProvider && !onlyInAgentConfig(s) && s.name !== linkedServer && s.name !== openName,
    [connectionsUi, planFor, linkedServer, openName],
  )
  const own = useMemo(() => servers.filter(s => !inConnections(s)), [servers, inConnections])
  const connected = useMemo(() => servers.filter(inConnections).map(s => planFor(s).managedProvider!.name), [servers, inConnections, planFor])

  const pendingCount = useMemo(() => servers.filter(s => {
    const tools = pendingTools[s.name]
    return hasPendingScopeChange(s, pending[s.name]) || (!!tools && Object.keys(tools).length > 0)
  }).length, [servers, pending, pendingTools])

  // Publish whether edits are staged, so the Sharing view withholds its "Ask the
  // agent" hand-off while a /chat navigation would unmount this list and drop them.
  const setMcpStagedEdits = useSetMcpStagedEdits()
  useEffect(() => { setMcpStagedEdits(pendingCount > 0) }, [pendingCount, setMcpStagedEdits])
  // Gone with the list: its staged edits are gone too.
  useEffect(() => () => setMcpStagedEdits(false), [setMcpStagedEdits])

  // Staging the value already on disk drops the override instead, unless a running
  // Apply writes the other value.
  const toggleToolPending = (server: McpServer, tool: string, enabled: boolean) => {
    const currentlyEnabled = !(server.disabledTools || []).includes(tool)
    setPendingTools(prev => {
      const overrides = { ...(prev[server.name] || {}) }
      if (enabled === currentlyEnabled && submittedDraft(apply.isPending ? apply.context : undefined)?.pendingTools[server.name]?.[tool] === undefined) {
        delete overrides[tool]
      } else {
        overrides[tool] = enabled
      }
      if (Object.keys(overrides).length === 0) {
        const { [server.name]: _removed, ...rest } = prev
        return rest
      }
      return { ...prev, [server.name]: overrides }
    })
  }

  const toggleScope = (name: string, scope: ScopeKey, newValue: boolean, serverPresence: McpScopePresence) => {
    setPending(prev => {
      const scopes = { ...(prev[name]?.scopes || {}) }
      if (newValue === serverPresence[scope] && submittedDraft(apply.isPending ? apply.context : undefined)?.pending[name]?.scopes?.[scope] === undefined) {
        delete scopes[scope]
      } else {
        scopes[scope] = newValue
      }
      if (Object.keys(scopes).length === 0) {
        const { [name]: _removed, ...rest } = prev
        return rest
      }
      return { ...prev, [name]: { scopes } }
    })
  }

  // What every write here leaves stale: this list, and the Sharing view, which
  // reads its own list under staleTime: Infinity.
  const refreshLists = () => {
    void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
    void queryClient.invalidateQueries({ queryKey: ['mcpGatewayServers'] })
  }

  const apply = useMutation({
    // The draft as submitted, so a late success clears only that draft (#25962).
    onMutate: () => stagedChangesSnapshot({ pending, pendingTools }),
    mutationFn: async () => {
      const changes: McpApplyChange[] = []
      for (const s of servers) {
        const p = pending[s.name]
        const tools = pendingTools[s.name]
        if (!p && !tools) continue
        // Always the effective presence, so every scope gets the value the page
        // shows, also when only tools were edited. Seam scopes too: omitting one
        // means "preserve" backend side, but a staged switch has to be sent.
        const eff = effectivePresence(s, p)
        const change: McpApplyChange = { name: s.name, kirocrew: eff.kirocrew, kiroGlobal: eff.kiroGlobal }
        for (const sc of extraScopes) change[sc.id as `${string}Global`] = !!eff[sc.id]
        if (tools && Object.keys(tools).length > 0) change.toolOverrides = { ...tools }
        changes.push(change)
      }
      if (changes.length === 0) return { ok: true, applied: 0 }
      const r = await api.mcpApply(changes)
      if (r.error) throw new Error(r.error)
      return r
    },
    onSuccess: (r, _vars, submitted) => {
      setSpecNotRewritten(r.rebuild?.ok === false)
      // Keep what was staged while this Apply ran, and build the next Apply on what it wrote.
      setPending(prev => dropSubmittedScopes(prev, submitted))
      setPendingTools(prev => dropSubmittedTools(prev, submitted))
      queryClient.setQueryData<McpServer[]>(['mcp-servers'], list => list && withSubmittedDraft(list, submitted))
      clearStagedChanges(submitted)
      refreshLists()
      void checkSwitchedOn(Object.entries(submittedDraft(submitted)!.pending).filter(([, p]) => p.scopes?.kirocrew).map(([name]) => name))
      if (r.applied !== 0) onSaved?.()
    },
  })

  const discard = () => {
    setPending({})
    setPendingTools({})
    clearStagedChanges()
    apply.reset()
  }

  const probeRound = useMcpProbeRound(queryClient)
  // Rows a check is running for right now: they read "Checking…" and offer no
  // second one.
  const [checking, setChecking] = useState<ReadonlySet<string>>(() => new Set())
  const mark = (names: string[], on: boolean) => setChecking(prev => {
    const next = new Set(prev)
    for (const n of names) if (on) next.add(n); else next.delete(n)
    return next
  })

  // Servers whose last Reconnect could not run, so their status is the one from
  // before it. Each says so itself: two can fail at once.
  const [failedChecks, setFailedChecks] = useState<ReadonlySet<string>>(() => new Set())
  const noteFailed = (name: string, failed: boolean) => setFailedChecks(prev => {
    if (prev.has(name) === failed) return prev
    const next = new Set(prev)
    if (failed) next.add(name); else next.delete(name)
    return next
  })

  // Reconnect: start or contact this one server now and show its fresh answer. A
  // server the page stopped checking after repeated failures is released first,
  // so one press does what used to take two. The row shown after it is the
  // backend's own fresh reading, never an optimistic edit; a failed release throws
  // before the check, so the row keeps saying that checks stopped.
  const reconnect = useMutation({
    mutationFn: async ({ name, stopped }: { name: string; stopped: boolean }) => {
      if (stopped) await api.mcpResetProbeFailures(name)
      const round = probeRound.current()
      return { row: await api.mcpProbeOne(name), round }
    },
    onMutate: ({ name }) => { mark([name], true); noteFailed(name, false) },
    onSuccess: ({ row, round }) => probeRound.writeOne(row, round),
    onError: (_err, { name }) => noteFailed(name, true),
    onSettled: (_data, _err, { name, stopped }) => {
      mark([name], false)
      if (stopped) void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
    },
  })
  const checkAll = useMutation({
    mutationFn: () => api.mcpProbe(),
    onMutate: () => { probeRound.start() },
    onSuccess: data => {
      probeRound.writeRound(data)
      // The round read the list when it started: a server added or removed since
      // then is wrong in it.
      void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
      // These rows are a fresh check, so a Reconnect failure that said "the status
      // shown is from the last check" is no longer true.
      setFailedChecks(new Set())
    },
    onError: () => { void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] }) },
  })

  // A server switched on has no reading until the running round ends, and a round
  // answers only when its slowest server has. So one server is checked by itself,
  // and several in one round, once the list read after the Apply has landed: that
  // read can be older than the check.
  const checkSwitchedOn = async (names: string[]) => {
    if (names.length === 0) return
    await queryClient.refetchQueries({ queryKey: ['mcp-servers'] }, { cancelRefetch: false })
    const unread = (queryClient.getQueryData<McpServer[]>(['mcp-servers']) ?? [])
      .filter(s => names.includes(s.name) && !s.probedAt && canCheck(mcpStatusKind(s)))
    if (unread.length === 1) reconnect.mutate({ name: unread[0].name, stopped: false })
    else if (unread.length > 1) checkAll.mutate()
  }

  // The gateway keeps a reading for 30 minutes. Opening the page on older ones runs
  // one check, so the words on the rows are about now and not about this morning. A
  // server with no reading at all is checked by the list read itself.
  const aged = own.some(s => s.status === 'outdated' && readingIsAged(s))
  const { mutate: runCheckAll } = checkAll
  const checkedOnOpen = useRef(false)
  useEffect(() => {
    if (checkedOnOpen.current || !serversLoaded || serversFetching || !aged) return
    checkedOnOpen.current = true
    runCheckAll()
  }, [serversLoaded, serversFetching, aged, runCheckAll])

  const { confirm, confirmDialog } = useConfirm()
  const remove = useMutation({
    mutationFn: async (name: string) => {
      const r = await api.mcpApply([{ name, uninstall: true }])
      if (r.error) throw new Error(r.error)
      return r
    },
    onSuccess: (r, name) => {
      setSpecNotRewritten(r.rebuild?.ok === false)
      setPending(({ [name]: _gone, ...rest }) => rest)
      setPendingTools(({ [name]: _gone, ...rest }) => rest)
      setOpenName(prev => (prev === name ? null : prev))
      queryClient.setQueryData<McpServer[]>(['mcp-servers'], list => list?.filter(s => s.name !== name))
      refreshLists()
      onSaved?.()
    },
  })

  const ops: McpServerOps = {
    signIn: s => show(s.name, () => setSignInFor(s.name)),
    reconnect: s => reconnect.mutate({ name: s.name, stopped: s.probeFailing === true }),
    edit: s => setEditTarget(s.name),
    remove: s => {
      void confirm({
        title: i18nT('pages.mcpServers.remove_title', { name: s.name }),
        body: disabledInSharedConfig(s) ? i18nT('pages.overview.mcpTab.uninstall_disabled_in_config_help') : i18nT('pages.mcpServers.remove_body'),
        confirmLabel: i18nT('pages.mcpServers.remove'),
      }).then(ok => { if (ok) remove.mutate(s.name) })
    },
    copyPath: s => { void copyConfigPath(s.disabledInFile ?? '').then(setCopyFailed) },
  }

  // A row holding a typed, unsaved client secret stays listed whatever the filter says.
  const [secretDrafts, onSecretDraft] = useSecretDrafts()
  // Showing another server, or none, unmounts the field a secret was typed in, so
  // that asks first, with the question leaving the page asks.
  const guardedLeave = useGuardedLeave()
  const show = (name: string | null, then?: () => void) => {
    const go = () => { setOpenName(name); then?.() }
    if (openName !== null && name !== openName && secretDrafts.has(openName)) guardedLeave(go)
    else go()
  }
  const filtered = useMemo(() => {
    const q = mcpFilter.toLowerCase()
    return own
      .filter(s => !q || s.name === linkedServer || secretDrafts.has(s.name) || (s.name + (s.command || '') + (s.url || '') + (s.tools || []).join(' ')).toLowerCase().includes(q))
      .sort((a, b) => compareText(a.name, b.name))
  }, [own, mcpFilter, secretDrafts, linkedServer])
  const { highlighted, rowRef: highlightedRow } = useMcpRowHighlight(servers, serversLoaded && !serversFetching, filtered, setMcpFilter, s => {
    show(s.name)
    // One just added has no reading yet: check it now, so its row says what came of it.
    if (!s.probedAt && canCheck(mcpStatusKind(s))) reconnect.mutate({ name: s.name, stopped: false })
  }, serversReadAt, () => { void rereadServers({ cancelRefetch: false }) })

  const settledKind = (s: McpServer) => mcpStatusKind(s, false, planFor(s).unsupported)
  const kindOf = (s: McpServer) => mcpStatusKind(s, checking.has(s.name) || (checkAll.isPending && s.enabled !== false), planFor(s).unsupported)
  // All off / All on stage every listed row's switch, exactly as a click on each
  // would, for one Apply. Inert switches are skipped. All on takes only a row that
  // needs no confirming: on before this draft, switched off while it ran, a
  // built-in or an app's server.
  const inert = (s: McpServer) => disabledInSharedConfig(s) || !!s.policyBlocked
  const allOffTargets = filtered.filter(s => !inert(s) && !(s.builtin === true && (s.presence || DEFAULT_PRESENCE).kirocrew) && effectivePresence(s, pending[s.name]).kirocrew)
  const allOnTargets = filtered.filter(s => !inert(s) && !effectivePresence(s, pending[s.name]).kirocrew
    && ((s.presence || DEFAULT_PRESENCE).kirocrew || s.switchedOffWhileOn === true || s.builtin === true || !!s.app))
  const stageAll = (targets: McpServer[], on: boolean) => {
    for (const s of targets) toggleScope(s.name, 'kirocrew', on, s.presence || DEFAULT_PRESENCE)
  }

  const current = servers.find(s => s.name === openName) ?? null
  // Kiro Crew's own server is locked on, by its SAVED state: one that is off keeps
  // a live switch, so it can be turned back on.
  const builtinLocked = (s: McpServer) => s.builtin === true && (s.presence || DEFAULT_PRESENCE).kirocrew && !disabledInSharedConfig(s)
  const rowOf = (s: McpServer, kind: McpStatusKind) => {
    const on = effectivePresence(s, pending[s.name]).kirocrew
    const staged = pending[s.name]?.scopes?.kirocrew !== undefined
    const locked = builtinLocked(s)
    const plan = planFor(s)
    const checkFailed = !staged && kind !== 'checking' && failedChecks.has(s.name)
    return (
      <McpServerRow
        key={s.name}
        server={s}
        kind={kind}
        reason={staged ? i18nT(on ? 'pages.mcpServers.staged_on' : 'pages.mcpServers.staged_off')
          : checkFailed ? i18nT('pages.mcpServers.reconnect_failed')
            : mcpReasonLine(s, kind, { signInUnsupported: plan.unsupported, canSignIn: !!plan.target })}
        checkFailed={checkFailed}
        on={on && !inert(s)}
        staged={staged}
        switchDisabled={inert(s) || locked}
        switchTitle={locked ? i18nT('pages.mcpServers.builtin_note') : undefined}
        fix={mcpFix(s, kind, !!plan.target)}
        busy={apply.isPending || remove.isPending}
        open={s.name === openName}
        compact={!!current && !phone}
        phone={phone}
        marked={s.name === highlighted}
        rowRef={s.name === highlighted ? highlightedRow : undefined}
        ops={ops}
        onOpen={() => show(s.name === openName && !phone ? null : s.name)}
        onToggle={() => toggleScope(s.name, 'kirocrew', !on, s.presence || DEFAULT_PRESENCE)}
      />
    )
  }
  // On a phone the details replace the list, so they start at their top. Closing
  // them returns to the row they came from, on a wide window as well.
  const detailTop = useRef<HTMLElement>(null)
  const listTop = useRef<HTMLDivElement>(null)
  const cameFrom = useRef<string | null>(null)
  const onPhonePage = phone && !!current
  const closed = !current
  useLayoutEffect(() => {
    if (onPhonePage) {
      cameFrom.current = openName
      detailTop.current?.scrollIntoView?.({ block: 'start' })
      detailTop.current?.querySelector('button')?.focus({ preventScroll: true })
    } else if (closed && cameFrom.current) {
      const row = [...(listTop.current?.querySelectorAll<HTMLElement>('[data-server]') ?? [])].find(el => el.dataset.server === cameFrom.current)
      cameFrom.current = null
      row?.scrollIntoView?.({ block: phone ? 'center' : 'nearest' })
      row?.querySelector<HTMLElement>('[aria-expanded]')?.focus({ preventScroll: true })
    }
  }, [onPhonePage, openName, closed, phone])
  // Servers whose sign-in is under way or just failed. Their details stay mounted
  // behind the ones on screen: the control waits for the approval and then reads the
  // server again, and it stops when it goes.
  const [signingIn, setSigningIn] = useState<ReadonlySet<string>>(() => new Set())
  const onSignInLive = useCallback((name: string, live: boolean) => setSigningIn(prev => {
    if (prev.has(name) === live) return prev
    const next = new Set(prev)
    if (live) next.add(name); else next.delete(name)
    return next
  }), [])
  const detailOf = (s: McpServer) => (
    <McpServerDetail
      server={s}
      kind={kindOf(s)}
      plan={planFor(s)}
      connectionsUi={connectionsUi}
      on={effectivePresence(s, pending[s.name])}
      pending={pending[s.name]}
      pendingTools={pendingTools[s.name]}
      listsTools={listsTools(s)}
      denyNotice={<McpDenyReach reach={mcpServerDeny(denyProbe, s.name)} />}
      extraScopes={extraScopes}
      builtinLocked={builtinLocked(s)}
      busy={apply.isPending || remove.isPending}
      canHandOff={pendingCount === 0}
      checkFailed={failedChecks.has(s.name)}
      linked={linkedServer === s.name}
      signInStart={signInFor === s.name}
      ops={ops}
      onSignInStarted={() => setSignInFor(null)}
      onSignInLive={onSignInLive}
      onSecretDraft={onSecretDraft}
      onToggleScope={scope => toggleScope(s.name, scope, !effectivePresence(s, pending[s.name])[scope], s.presence || DEFAULT_PRESENCE)}
      onToggleTool={(tool, enabled) => toggleToolPending(s, tool, enabled)}
    />
  )
  const checkable = own.some(s => canCheck(kindOf(s)))
  const title = current && (
    <>
      <McpServerIcon server={current} />
      <div className="min-w-0 flex-1">
        <h3 className="m-0 truncate text-[15px] font-semibold text-text-strong">{current.name}</h3>
        <McpServerStatus kind={kindOf(current)} />
      </div>
    </>
  )
  const notices = (
    <>
      {apply.error && <ErrorNotice className="mb-3" message={(apply.error as Error).message} testId="mcp-apply-error" />}
      {remove.error && <ErrorNotice className="mb-3" message={(remove.error as Error).message} askAgent={pendingCount === 0} onDismiss={() => remove.reset()} testId="mcp-remove-error" />}
      {copyFailed && <ErrorNotice className="mb-3" message={copyFailed.message} report={copyFailed} askAgent={pendingCount === 0} onDismiss={() => setCopyFailed(null)} testId="mcp-copy-path-failed" />}
      {/* No hand-off while changes are staged: they are not applied yet, so an agent
          in the chat would work from the saved config, not from them. */}
      {specNotRewritten && <AgentSpecNotRewrittenNotice className="mb-3" askAgent={pendingCount === 0} />}
      <McpShareRefusedNotice className="mb-3" stagedChanges={pendingCount > 0} />
      <McpUnreadableFilesNotice className="mb-3" stagedChanges={pendingCount > 0} listReadAt={serversReadAt} />
    </>
  )

  const list = isLoading ? <ContentSkeleton rows={6} /> : listError ? (
    <ErrorNotice message={i18nT('pages.mcpServers.list_failed')} askAgent={pendingCount === 0} testId="mcp-list-error" />
  ) : (
    <>
      {own.length === 0 && <p className="rounded-xl border border-dashed border-border px-4 py-8 text-center text-[13px] text-muted">{i18nT('pages.mcpServers.none_yet')}</p>}
      {own.length > 0 && filtered.length === 0 && <p className="px-1 py-4 text-[13px] text-muted">{i18nT('pages.overview.mcpTab.no_matching_servers')}</p>}
      {MCP_GROUPS.map(g => {
        const rows = filtered.map(s => ({ s, kind: kindOf(s) })).filter(({ s, kind }) => mcpGroup(kind === 'checking' ? settledKind(s) : kind) === g)
        return rows.length > 0 && (
          <section key={g} className="mb-5" aria-label={groupLabel(g)} data-group={g}>
            <h3 className="mb-2 mt-0 px-1 text-[13px] font-semibold text-text-strong">{groupLabel(g)} <span className="ml-1 font-normal text-muted">{fmtNumber(rows.length)}</span></h3>
            <div className="overflow-hidden rounded-xl border border-border bg-card">{rows.map(({ s, kind }) => rowOf(s, kind))}</div>
          </section>
        )
      })}
      {connected.length > 0 && (
        <p className="m-0 px-1 text-[13px] text-muted" data-testid="mcp-in-connections">
          <Trans
            i18nKey="pages.mcpServers.in_connections"
            count={connected.length}
            values={{ names: fmtList(connected) }}
            components={{ connectionsLink: <Link to={CONNECTIONS_HREF} className="text-accent hover:underline" /> }}
          />
        </p>
      )}
      <McpOtherToolGrants servers={serversLoaded ? servers : undefined} listsTools={listsTools} />
    </>
  )

  return (
    <>
      {confirmDialog}
      {notices}
      <div ref={columnRef}>
      <div ref={listTop} className={onPhonePage ? undefined : 'flex items-start gap-5'}>
        {!onPhonePage && (
          <div className="min-w-0 flex-1">
            <div className="mb-4 flex flex-wrap items-center gap-2">
              <div className={`flex items-center gap-1 ${current ? 'min-w-0 flex-1' : 'w-full min-w-0 sm:w-[360px]'}`}>
                <SearchInput className="min-w-0 flex-1" placeholder={i18nT('pages.overview.mcpTab.filter_servers_or_tools')} aria-label={i18nT('pages.overview.mcpTab.filter_servers_or_tools')} value={mcpFilter} onChange={e => setMcpFilter(e.target.value)} />
                <McpStatusLegend />
              </div>
              {!current && (
                <div className="flex items-center gap-2 sm:ml-auto">
                  <Btn onClick={() => checkAll.mutate()} disabled={checkAll.isPending || !checkable} {...uiLocation('mcp.probe')}>
                    <RefreshCw size={13} className={checkAll.isPending ? 'animate-spin motion-reduce:animate-none' : ''} /> {i18nT('pages.mcpServers.check_all')}
                  </Btn>
                  <McpSwitchAllMenu disabled={apply.isPending} onAllOn={allOnTargets.length > 0 ? () => stageAll(allOnTargets, true) : undefined} onAllOff={allOffTargets.length > 0 ? () => stageAll(allOffTargets, false) : undefined} />
                </div>
              )}
            </div>
            {list}
          </div>
        )}
        {/* One element for every width and for no open server, so a window that
            crosses the phone width keeps what is typed in the details. */}
        <motion.aside
          ref={detailTop}
          hidden={!current}
          aria-label={current ? i18nT('pages.mcpServers.details_of', { name: current.name }) : undefined}
          data-testid={onPhonePage ? 'mcp-detail-page' : undefined}
          initial={false}
          animate={{ opacity: current ? 1 : 0, x: current ? 0 : 12 }}
          transition={{ duration: current && !phone ? 0.15 : 0 }}
          className={phone ? 'scroll-mt-16' : 'sticky top-2 max-h-[calc(100dvh-8rem)] w-[min(400px,48%)] shrink-0 overflow-y-auto rounded-xl border border-border bg-card'}
        >
          {onPhonePage ? (
            <>
              <Btn className="mb-3 border-transparent px-1" onClick={() => show(null)}><ChevronLeft size={15} /> {i18nT('pages.mcpServers.back_to_list')}</Btn>
              <div className="mb-4 flex items-center gap-3">{title}</div>
            </>
          ) : current && (
            <div className="flex items-center gap-3 border-b border-border px-4 py-3">
              {title}
              <IconButton aria-label={i18nT('app.close')} onClick={() => show(null, () => { cameFrom.current = current.name })}><X size={16} /></IconButton>
            </div>
          )}
          <div className={phone ? undefined : 'px-4 py-4'}>
            {servers.filter(s => s === current || signingIn.has(s.name)).map(s => <div key={s.name} hidden={s !== current}>{detailOf(s)}</div>)}
          </div>
        </motion.aside>
      </div>
      </div>
      {pendingCount > 0 && (
        <div role="status" data-testid="mcp-staged-bar" className="sticky bottom-3 z-10 mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-warn bg-bg-elevated px-4 py-3 shadow-lg">
          <span className="text-[13px] text-text">{i18nT('pages.mcpServers.staged', { count: pendingCount })}</span>
          <span className="flex gap-2">
            <Btn onClick={discard} disabled={apply.isPending}>{i18nT('pages.overview.mcpTab.discard')}</Btn>
            <Btn primary onClick={() => apply.mutate()} disabled={apply.isPending}>{i18nT(apply.isPending ? 'pages.overview.mcpTab.applying' : 'pages.overview.mcpTab.apply')}</Btn>
          </span>
        </div>
      )}
      <McpOwnServerDialog
        open={editTarget !== null}
        editName={editTarget}
        askAgent={pendingCount === 0}
        onClose={() => setEditTarget(null)}
        onSaved={names => {
          onSaved?.()
          for (const name of names) reconnect.mutate({ name, stopped: servers.find(s => s.name === name)?.probeFailing === true })
        }}
      />
    </>
  )
}
