import { useState, useRef, useEffect, useCallback, useMemo, type ReactNode } from 'react'
import Modal from '../components/Modal'
import { Hourglass, Ear, Check, Circle, X, Wrench, Radio, VolumeX, User, MessageSquare, Users, Zap, RotateCcw, Loader2 } from 'lucide-react'
import { useAppSelector, useAppDispatch } from '../store'
import { triggerRefresh } from '../store/dashboardSlice'
import type { RootState } from '../store'
import { api } from '../api/client'
import { readThroughRestart } from '../api/queryClient'
import { ApiError } from '../api/apiError'
import ApprovalCard from '../components/ApprovalCard'
import ErrorNotice from '../components/ErrorNotice'
import { CrewRoomPane, CrewRoomSections, useRoomCrews, type CrewRoomRef } from './channel/CrewRooms'
import { resolveMentions } from './channel/mentions'
import { RadioChipGroup, radioChip } from '../components/RadioChipGroup'
import { useConfirm } from '../components/ConfirmDialog'
import { Btn, Input, Badge, EmptyState, PageHeader } from '../components/ui'
import MarkdownRenderer from '../components/MarkdownRenderer'
import MessageErrorBoundary from '../components/MessageErrorBoundary'
import AgentSelector from '../components/AgentSelector'
import { useAgents } from '../hooks/useAgents'
import { useImeGuard } from '../hooks/useImeGuard'
import { useMenuKeyboard, menuItemsOf } from '../hooks/useMenuKeyboard'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { AnimatePresence } from 'framer-motion'
import DetailPanel from '../components/DetailPanel'

import { i18nT } from '../i18n/t'
import { useListDetailView } from '../hooks/useListDetailView'
import { useAutoGrowTextarea } from '../hooks/useAutoGrowTextarea'
import ListDetailBack from '../components/ListDetailBack'
import { fmtDateFields, fmtList } from '../i18n/format'
import { showInvisible } from '../utils/invisibleText'
import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
// ── Types ──

interface ChannelAgent {
  id: string
  role: string
  agentName: string
  state: 'pending' | 'working' | 'listening' | 'done' | 'failed' | 'tool_running'
  listenMode: 'all' | 'mention' | 'silent'
  approvalPolicy: 'all' | 'writes' | 'trusted'
  isOrchestrator: boolean
  /** Dismissed from the room: listed as done and named on messages addressed to
   *  it, but no longer a seat the server routes to or can change. */
  departed?: boolean
}

interface ChannelMessage {
  id: string
  fromId: string
  fromRole: string
  content: string
  mention?: string | string[]
  msgType: 'progress' | 'mention' | 'broadcast' | 'approval' | 'done' | 'system'
  timestamp: number
  threadId?: string
  replyTo?: string
  replyCount: number
  /** Structured facts the backend posts beside an approval's prose (its
   *  `ChannelMessage.meta`): the server's own verdict on which trust tiers it
   *  can record. Absent on every other message and on approvals persisted
   *  before the field existed, which keep the prose-parsing fallback. */
  meta?: ApprovalMeta
}

/** Flat string map, mirroring chat's `perm_meta`: "1" is true, "" is false. */
export interface ApprovalMeta {
  tool_title?: string
  tool_input?: string
  command_grantable?: string
  base_derivable?: string
  base_command?: string
  name_grants_refused?: string
  /** Names this card, so the server never takes a click on it for a later one. */
  approval_id?: string
  /** "1" when a reason typed with Reject reaches the model for this request. */
  rejection_reason_accepted?: string
}

export interface Channel {
  id: string
  topic: string
  agents: ChannelAgent[]
  messages: ChannelMessage[]
}

interface ChannelPageError {
  title: string
  message: string
}

/** Which clear a request addressed: the whole channel, or one agent. */
type ClearScope = 'all' | 'agent'

/* Map snake_case backend → camelCase frontend */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mapAgent = (a: any): ChannelAgent => ({
  id: a.id, role: a.role, agentName: a.agent_name || a.agentName || '', state: a.state || 'pending',
  listenMode: a.listen_mode || a.listenMode || 'mention',
  approvalPolicy: a.approval_policy || a.approvalPolicy || 'writes',
  isOrchestrator: !!(a.is_orchestrator ?? a.isOrchestrator),
})
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mapMsg = (m: any): ChannelMessage => ({
  id: m.id, fromId: m.from_id || m.fromId, fromRole: m.from_role || m.fromRole,
  content: m.content, mention: m.mention, msgType: m.msg_type || m.msgType || 'progress',
  timestamp: m.timestamp ? m.timestamp * 1000 : Date.now(),
  threadId: m.thread_id || m.threadId, replyTo: m.reply_to || m.replyTo,
  replyCount: m.reply_count || m.replyCount || 0,
  meta: m.meta && typeof m.meta === 'object' ? m.meta : undefined,
})
// The server's record of a dismissed seat carries only its id, role and agent name.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mapDeparted = (a: any): ChannelAgent => ({ ...mapAgent(a), state: 'done', isOrchestrator: false, departed: true })
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mapChannel = (c: any): Channel => ({
  id: c.id, topic: c.topic,
  agents: [...Object.values(c.members || {}).map(mapAgent), ...(Array.isArray(c.departed) ? c.departed : []).map(mapDeparted)],
  messages: (c.messages || []).map(mapMsg),
})

// ── Agent colors ──

const AGENT_COLORS = [
  { bg: 'bg-accent', fg: 'text-accent-fg' },
  { bg: 'bg-ok', fg: 'text-ok-fg' },
  { bg: 'bg-warn', fg: 'text-warn-fg' },
  { bg: 'bg-info', fg: 'text-info-fg' },
  { bg: 'bg-danger', fg: 'text-danger-fg' },
]

const agentColor = (idx: number) => AGENT_COLORS[idx % AGENT_COLORS.length]

/**
 * Agent state and listen-mode badges.
 *
 * The copy sits behind a `get label()` rather than a plain string because both
 * tables are evaluated at module load, where an `i18nT()` call would freeze
 * whatever language was active at boot and never re-resolve on a language
 * switch. A getter runs on every property access — i.e. during render, at each of
 * the four call sites below — so it follows the language without any of them
 * changing shape. Each key is a literal at the `i18nT()` call, which is what lets
 * `scripts/check-i18n-keys.mjs` resolve it statically.
 *
 * Every label in both tables is converted, not just the ones the lint reports:
 * `eslint.i18n.config.js` exempts single lowercase words by shape (its stated
 * false-negative class #1), so only `working` — which carries a `●` glyph — is
 * actually flagged. Leaving its five siblings as literals would ship a badge row
 * that is half-translated in every locale.
 */
const STATE_BADGE: Record<string, { variant: 'ok' | 'err' | 'warn'; label: ReactNode }> = {
  pending: { variant: 'warn', get label() { return <><Hourglass className="lucide-inline" /> {i18nT('pages.channelPage.state_pending')}</> } },
  working: { variant: 'ok', get label() { return <><Circle className="lucide-inline scale-75" fill="currentColor" strokeWidth={0} /> {i18nT('pages.channelPage.state_working')}</> } },
  listening: { variant: 'ok', get label() { return <><Ear className="lucide-inline" /> {i18nT('pages.channelPage.state_listening')}</> } },
  done: { variant: 'ok', get label() { return <><Check className="lucide-inline" /> {i18nT('pages.channelPage.state_done')}</> } },
  failed: { variant: 'err', get label() { return <><X className="lucide-inline" /> {i18nT('pages.channelPage.state_failed')}</> } },
  tool_running: { variant: 'ok', get label() { return <><Wrench className="lucide-inline" /> {i18nT('pages.channelPage.state_running')}</> } },
}
const LISTEN_BADGE: Record<string, { variant: 'ok' | 'warn'; label: ReactNode }> = {
  all: { variant: 'ok', get label() { return <><Radio className="lucide-inline" /> {i18nT('pages.channelPage.listen_all')}</> } },
  mention: { variant: 'warn', get label() { return <><Ear className="lucide-inline" /> {i18nT('pages.channelPage.listen_mention')}</> } },
  silent: { variant: 'warn', get label() { return <><VolumeX className="lucide-inline" /> {i18nT('pages.channelPage.listen_silent')}</> } },
}

// ── Components ──

function AgentBadge({ agent, index }: { agent: ChannelAgent; index: number }) {
  const c = agentColor(index)
  return (
    <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[13px] font-medium ${c.bg} ${c.fg}`}>
      {agent.role}
    </span>
  )
}

/** Tool title embedded in a channel approval message by the backend
 * (`Approval needed: **<name>**` + fenced input; older messages lead with a
 * U+26A0 warning sign, which saved channels keep, so it is optional). Greedy up to the LAST
 * `**` before the input fence so a command containing `**` stays whole.
 * Empty when the message carries no name (legacy messages). The approval
 * card's TrustDropdown derives its trust_command / trust_base patterns from
 * this title, so it must be the tool's identity, never the agent role. */
export function approvalToolTitle(content: string): string {
  return /^(?:\u26A0\uFE0F? )?Approval needed: \*\*([\s\S]*)\*\*\n```/u.exec(content)?.[1] || ''
}

/** What the approval card renders and which trust tiers it offers, from the
 *  message. With `meta` the answers are the SERVER's: it alone can refuse a
 *  per-command tier, and it posted its verdict beside the prose, so the card
 *  never offers a tier the endpoint would answer with `pattern_underivable`
 *  (a compound `cat f | wc -l` has no base to trust; a non-shell tool has no
 *  command). Without `meta` -- a message persisted before the field existed --
 *  the prose is parsed as before, unchanged, so those cards render as they
 *  did. Exported for the capture entries and the coverage tests. */
export function approvalCardProps(msg: Pick<ChannelMessage, 'content' | 'fromRole' | 'meta'>): {
  title: string; toolInput: string; hasCommand: boolean; baseCommand?: string; baseDerivable?: boolean; takesReason?: boolean
} {
  const meta = msg.meta
  if (meta) {
    return {
      title: meta.tool_title || msg.fromRole,
      toolInput: meta.tool_input ?? '',
      hasCommand: meta.command_grantable === '1',
      baseCommand: meta.base_command || undefined,
      baseDerivable: meta.base_derivable === '1',
      // The server's word that a reason typed with Reject reaches the model.
      ...(meta.rejection_reason_accepted === '1' ? { takesReason: true } : {}),
    }
  }
  const title = approvalToolTitle(msg.content)
  const toolInput = msg.content.replace(/^(?:\u26A0\uFE0F? )?Approval needed:.*\n```\n?/u, '').replace(/\n?```$/, '')
  const hasCommand = title.startsWith('Running: ') && !/\[REDACTED/.test(toolInput)
  return { title: title || msg.fromRole, toolInput, hasCommand }
}

/** Scope-accurate confirmations for the channel tiers: what a click just
 *  granted, in the words of the tier the reader chose. */
const CHANNEL_TRUSTED_LABEL_KEYS = {
  trust: 'components.approvalCard.trusted_channel_all',
  trust_command: 'components.approvalCard.trusted_channel_command',
  trust_base: 'components.approvalCard.trusted_channel_base',
} as const

/** The same tiers when the server says this host refuses every name grant
 *  (`meta.name_grants_refused`): the grant is recorded, but no later run is
 *  auto-approved, so the confirmation says the agent will ask again. */
const CHANNEL_REFUSED_LABEL_KEYS = {
  ...CHANNEL_TRUSTED_LABEL_KEYS,
  trust_command: 'components.approvalCard.trusted_channel_still_asks',
  trust_base: 'components.approvalCard.trusted_channel_still_asks',
} as const

/** Exported for the capture entries only, alongside `approvalToolTitle`: an
 *  approval's posted TEXT is rendered here, above the card, so a frame that
 *  mounts the card alone cannot show what a channel reader actually reads. */
export function MessageBubble({ msg, agents, onReply, onOpenThread, onApprove }: {
  msg: ChannelMessage; agents: ChannelAgent[]
  onReply?: () => void; onOpenThread?: () => void; onApprove?: (action: string, pattern?: string, reason?: string) => Promise<unknown>
}) {
  const isHuman = msg.fromId === 'human'
  const approvalMode = useAppSelector((s: RootState) => s.dashboard.approvalMode)
  const agentIdx = agents.findIndex(a => a.id === msg.fromId)
  const c = isHuman ? null : agentColor(agentIdx >= 0 ? agentIdx : 0)
  const time = fmtDateFields(msg.timestamp, { hour: '2-digit', minute: '2-digit', second: '2-digit' })

  return (
    <div className={`flex gap-3 py-2 px-3 rounded-lg animate-rise group ${isHuman ? 'bg-accent/10' : 'hover:bg-bg-hover'}`}>
      {/* Avatar */}
      <div className={`w-8 h-8 rounded-full flex items-center justify-center text-[13px] font-bold shrink-0 ${isHuman ? 'bg-accent text-accent-fg' : `${c?.bg} ${c?.fg}`}`}>
        {isHuman ? <User className="lucide-inline" /> : msg.fromRole[0]}
      </div>
      {/* Content */}
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 mb-0.5">
          <span className="text-sm font-semibold text-text-strong">{msg.fromRole}</span>
          {msg.mention && (
            <span className="text-[13px] text-muted">→ {fmtList((Array.isArray(msg.mention) ? msg.mention : [msg.mention]).map(id => '@' + (agents.find(a => a.id === id)?.role || id)))}</span>
          )}
          <span className="text-[13px] text-muted ml-auto">{time}</span>
        </div>
        {/* Per-message boundary, as the chat transcript has: a markdown render
            crash (an unmodeled nesting spelling past the depth bound, an
            unknown HTML element) degrades this one message instead of
            escalating to the app-level ErrorBoundary and replacing the view. */}
        <div className="text-sm text-text">{msg.msgType === 'approval' ? <span className="whitespace-pre-wrap">{showInvisible(msg.content)}</span> : <MessageErrorBoundary rawContent={msg.content}><MarkdownRenderer content={msg.content} softBreaks /></MessageErrorBoundary>}</div>
        {/* Approval card. The title is the tool name the backend embedded in
            the message — the TrustDropdown derives its trust_command /
            trust_base patterns from it, so the agent ROLE (fromRole) is only
            a fallback for legacy messages without a name. Per-command tiers
            are shell-only on channels (the endpoint refuses them for
            non-shell tools with pattern_underivable), so a non-shell card
            offers just Approve / blanket Trust / Reject. The channel tiers
            grant agent-scoped, until-restart trust (blanket trust is
            channel-wide and persisted), and their labels and confirmations
            say so: the chat keys would understate or overstate the grant. */}
        {msg.msgType === 'approval' && onApprove && (
          <div className="mt-2">
            <ApprovalCard {...approvalCardProps(msg)} showButtons={approvalMode === 'normal'}
              trustAllLabelKey="components.trustDropdown.trust_all_tools_channel"
              trustCommandLabelKey="components.trustDropdown.trust_this_command_channel"
              trustBaseLabelKey="components.trustDropdown.trust_all_base_channel"
              trustedLabelKeys={msg.meta?.name_grants_refused === '1' ? CHANNEL_REFUSED_LABEL_KEYS : CHANNEL_TRUSTED_LABEL_KEYS}
              labelValues={{ role: msg.fromRole }}
              onApprove={onApprove} />
          </div>
        )}
        {/* Thread badge + reply */}
        <div className="flex items-center gap-2 mt-1">
          {msg.replyCount > 0 && onOpenThread && (
            <Btn onClick={onOpenThread} className="!p-0 !border-none !rounded-none text-[13px] text-accent hover:underline">
              <MessageSquare className="lucide-inline" /> {i18nT('pages.channelPage.reply_2', { count: msg.replyCount })}
            </Btn>
          )}
          {onReply && (
            <Btn onClick={onReply} className="!p-0 !border-none !rounded-none text-[13px] text-muted hover:text-text transition-opacity md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100 [@media(hover:none)]:opacity-100">
              <MessageSquare className="lucide-inline" /> {i18nT('pages.channelPage.reply')}
            </Btn>
          )}
        </div>
      </div>
    </div>
  )
}

const LISTEN_MODES: Array<ChannelAgent['listenMode']> = ['all', 'mention', 'silent']

function AgentControlRow({ agent, onDismiss, onListenChange, onClearContext, justCleared = false }: {
  agent: ChannelAgent; onDismiss: () => void; onListenChange: (m: ChannelAgent['listenMode']) => void; onClearContext: (begin: () => void) => void | Promise<void>; justCleared?: boolean
}) {
  const [menu, setMenu] = useState(false)
  const [clearing, setClearing] = useState(false)
  const menuRef = useRef<HTMLDivElement>(null)
  // The trigger, so an explicit dismissal can hand focus back to it: the menu
  // keyboard contract moves focus INTO the menu on open, and the row holding
  // it is unmounted by the close — without a restore, focus would be orphaned
  // on <body>. Outside-click dismissal is left alone (the browser routes focus
  // per the click target), matching the MicSourceMenu posture.
  const triggerRef = useRef<HTMLButtonElement>(null)
  // The role="menu" element itself — narrower than `menuRef` (which wraps the
  // trigger too) so item discovery never picks up the trigger button.
  const menuListRef = useRef<HTMLDivElement>(null)
  const alive = agent.state !== 'done' && agent.state !== 'failed'

  // role="menu" promises the WAI-ARIA menu keyboard contract (arrow-key row
  // navigation with wrap, Home/End, Tab containment). The shared hook owns it
  // for all role="menu" surfaces rather than re-spelled here.
  // The rows are native <button>s (`Btn`), so the hook's item discovery finds
  // them with no extra markup. Escape stays owned by the Escape layer below:
  // what "close" means here — menu state, focus restore — is this host's
  // business. Focus ENTRY is host-owned too (`focusFirstOnOpen: false`): this
  // menu is not portalled and sits inside the agents rail's scroll container,
  // so the hook's plain `.focus()` entry would scroll the rail on every open,
  // shifting the row the user just clicked out from under the pointer —
  // `preventScroll` keeps the rail still (arrow navigation still scrolls a
  // focused row into view, which is wanted).
  useMenuKeyboard({ enabled: menu, containerRef: menuListRef, focusFirstOnOpen: false })
  useEffect(() => {
    if (menu) menuItemsOf(menuListRef.current)[0]?.focus({ preventScroll: true })
  }, [menu])

  // Escape closes the menu through the page-wide Escape stack (#25202), so one
  // press closes this menu and nothing under it.
  useEscapeLayer(menu, () => {
    setMenu(false)
    // Focus lives inside the menu at this point (focus entry on open, Tab
    // containment while open, and any outside mousedown already closed the
    // menu) — hand it back to the trigger before its row unmounts.
    triggerRef.current?.focus()
    return 'take'
  }, ESCAPE_PRIORITY.menu)

  useEffect(() => {
    if (!menu) return
    const close = (e: MouseEvent) => { if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenu(false) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [menu])

  return (
    <div className="flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-bg-hover group">
      <Badge variant={STATE_BADGE[agent.state]?.variant || 'warn'}>{STATE_BADGE[agent.state]?.label || agent.state}</Badge>
      <div className="flex-1 min-w-0">
        <div className="text-sm font-medium text-text truncate">{agent.role}</div>
        {agent.agentName && <div className="text-[11px] text-muted font-mono truncate">{agent.agentName}</div>}
        {!agent.departed && <div className="relative inline-block" ref={menuRef}>
          <Btn ref={triggerRef} onClick={() => setMenu(!menu)} aria-haspopup="menu" aria-expanded={menu} className="!p-0 !border-none !rounded-none text-[13px] text-muted hover:text-text">
            <Badge variant={LISTEN_BADGE[agent.listenMode]?.variant || 'warn'}>{LISTEN_BADGE[agent.listenMode]?.label || agent.listenMode}</Badge>
          </Btn>
          {menu && <div role="menu" ref={menuListRef} aria-label={i18nT('pages.channelPage.listen_mode')} className="absolute top-full left-0 mt-1 bg-bg-elevated border border-border rounded-md shadow-lg z-10">
            {LISTEN_MODES.map(m => (
              <Btn key={m} role="menuitemradio" aria-checked={m === agent.listenMode}
                onClick={() => {
                  onListenChange(m); setMenu(false)
                  // Activation is an explicit dismissal too: the row that has
                  // focus is being unmounted, so restore to the trigger rather
                  // than dropping focus on <body>.
                  triggerRef.current?.focus()
                }}
                className={`!rounded-none block w-full text-left px-3 py-1.5 text-[13px] !border-none ${m === agent.listenMode ? 'text-accent bg-accent/10' : 'text-text hover:bg-bg-hover'}`}>
                <Badge variant={LISTEN_BADGE[m]?.variant || 'warn'}>{LISTEN_BADGE[m]?.label || m}</Badge>
              </Btn>
            ))}
          </div>}
        </div>}
      </div>
      {/* One button across both states, never unmounted: it holds the focus of the user who
          pressed it, and reusing its slot keeps the role name from truncating to a glyph. */}
      {alive && (
        <Btn
          onClick={async () => {
            if (clearing || justCleared) return
            // Busy only once the request starts: a spinner behind the open confirm reads as running.
            try { await onClearContext(() => setClearing(true)) } finally { setClearing(false) }
          }}
          aria-disabled={clearing || justCleared}
          aria-busy={clearing}
          className={`aria-disabled:cursor-not-allowed aria-disabled:hover:border-border aria-disabled:hover:bg-transparent ${justCleared ? '' : 'aria-disabled:opacity-30'}`}
          aria-label={justCleared ? i18nT('pages.channelPage.clear_context_done') : i18nT('pages.channelPage.clear_context')}
          title={justCleared ? undefined : i18nT('pages.channelPage.clear_context')}
          data-testid={justCleared ? 'agent-clear-done' : undefined}
        >
          {justCleared
            ? <Check className="lucide-inline text-ok" aria-hidden="true" />
            : clearing
              ? <Loader2 className="lucide-inline animate-spin" aria-hidden="true" />
              : <RotateCcw className="lucide-inline" />}
        </Btn>
      )}
      {!agent.departed && <Btn onClick={onDismiss} aria-label={i18nT('pages.channelPage.dismiss')} danger title={i18nT('pages.channelPage.dismiss')}><X className="lucide-inline" /></Btn>}
    </div>
  )
}

// ── Team Presets ──

/**
 * Client-side mirror of the built-in team presets.
 *
 * Only a FALLBACK: the picker normally renders what `GET /api/channels/presets`
 * returns (`handlers_channel.py`), and this array is what is left on screen when
 * that request fails. So the display copy cannot live here — a translation of
 * this literal would be invisible on the healthy path and appear only on the
 * error path. `PRESET_LABEL_KEY` below is keyed on the preset `id`, which both
 * paths agree on, so one catalog key localises both.
 *
 * `role` and `task` stay verbatim on purpose, and are the same strings the
 * backend sends. `role` is an IDENTIFIER as much as a label — it is posted to
 * `POST /api/channels`, echoed back as `msg.fromRole`, and is what `@mention`
 * matches on, so translating it would make an agent's handle locale-dependent.
 * `task` is the seed PROMPT sent to that agent; `eslint.i18n.config.js` states
 * the same boundary for `src/prompts/**` — translating it changes agent
 * behaviour rather than localising a surface. Localising either properly is a
 * backend-side change (the API would have to emit keys), tracked separately.
 */
const FALLBACK_PRESETS = [
  { id: 'incident', agents: [
    { role: 'Orchestrator', is_orchestrator: true, task: 'Coordinate investigation of {topic}' },
    { role: 'Logs Agent', task: 'Search logs related to {topic}' },
    { role: 'Code Agent', task: 'Check recent code changes related to {topic}' },
  ]},
  { id: 'custom', agents: [] },
]

/** Catalog KEY for each built-in preset's display name, by stable preset id. */
const PRESET_LABEL_KEY: Record<string, string> = {
  incident: 'pages.channelPage.preset_incident_response',
  custom: 'pages.channelPage.preset_custom_empty',
}

type Preset = { id: string; label?: string; agents: { role: string; is_orchestrator?: boolean; task?: string }[] }

/**
 * Localised display name for a preset.
 *
 * `hasOwnProperty`, not `in`: the ids come from the API, so a backend that
 * reported `toString` or `constructor` would otherwise resolve to an inherited
 * Object.prototype member and hand a function to i18next. A preset this build
 * has no key for (a newer backend, a user-defined preset) falls back to the
 * server's own label, then to the id — never to fabricated copy.
 */
function presetLabel(p: Preset): string {
  return Object.prototype.hasOwnProperty.call(PRESET_LABEL_KEY, p.id)
    ? i18nT(PRESET_LABEL_KEY[p.id])
    : p.label || p.id
}

// ── New Channel Dialog (Step 2) ──

/**
 * A form's save that keeps the form open until the request succeeds. `save`
 * resolves to the error text when the request failed and to `null` once it
 * landed (then `onSaved` closes the form). A failure keeps every typed value
 * and shows beside the form, where pressing the same button again retries. A
 * failure that lands after the form was closed goes to `onClosedError`, so it
 * is still reported. While `saving`, the form locks its fields: a success
 * closes it, so an edit made mid-save would be lost unsaved.
 */
function useKeptFormSave(onSaved: () => void, onClosedError: (message: string) => void) {
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  // A ref, not `saving`: two clicks inside one render would both read `false`.
  const inFlight = useRef(false)
  const run = async (save: () => Promise<string | null>) => {
    if (inFlight.current) return
    inFlight.current = true
    setSaving(true)
    setError(null)
    const failed = await save()
    inFlight.current = false
    if (!mounted.current) {
      if (failed) onClosedError(failed)
      return
    }
    setSaving(false)
    setError(failed)
    // Only the form that started the save closes: a form closed and reopened
    // while this save was in flight is a new draft and is left alone.
    if (!failed) onSaved()
  }
  return { saving, error, clearError: () => setError(null), run }
}

/** The notice's bold lead, dropped when the backend sent no text and the message already is it. */
const keptErrorTitle = (titleKey: string, message: string | null) => {
  const title = i18nT(titleKey)
  return message && message !== title ? title : undefined
}

function NewChannelDialog({ onClose, onCreate, onClosedError, presets }: {
  onClose: () => void
  /** Resolves to the error text on failure, `null` on success. */
  onCreate: (topic: string, presetId: string) => Promise<string | null>
  onClosedError: (message: string) => void
  presets: Preset[]
}) {
  const [topic, setTopic] = useState('')
  const [preset, setPreset] = useState(presets[0]?.id || 'custom')
  const topicRef = useRef<HTMLInputElement>(null)
  const save = useKeptFormSave(onClose, onClosedError)

  // Initial focus belongs on the Topic field — the one input this dialog
  // exists to collect. Modal's shared focus trap focuses the dialog's FIRST
  // focusable on mount, which is the header's X button; this effect flushes
  // after the child Modal's (child effects run before the parent's), so it
  // wins. A plain `autoFocus` attribute cannot: React applies it during
  // commit, before the trap's mount effect runs.
  useEffect(() => { topicRef.current?.focus({ preventScroll: true }) }, [])

  const handleCreate = () => {
    if (!topic.trim()) return
    void save.run(() => onCreate(topic.trim(), preset))
  }

  return (
    // The shared Modal owns the backdrop, Escape dismissal, keyboard isolation
    // (global chords stopped at the dialog panel, header X included; Escape
    // excepted; an IME-owned Escape claimed — see Modal.tsx), scroll lock, and
    // the focus trap/restore the hand-rolled overlay lacked. `open` is constant
    // because the call site conditionally mounts this component — that is what
    // resets topic/preset on every open (an always-mounted dialog would compute
    // the default preset once, before the presets fetch resolves).
    // `ariaLabel` keeps the dialog's established accessible name ("New channel"),
    // which predates this conversion and differs from the rendered title only in
    // case. The eslint disable below covers the label/Input association
    // (label-has-for cannot see through the custom <Input>).
    <Modal
      open
      onClose={onClose}
      title={i18nT('pages.channelPage.new_channel_2')}
      ariaLabel={i18nT('pages.channelPage.new_channel')}
      maxWidth={384}
      footer={
        <>
          <Btn onClick={onClose}>{i18nT('pages.channelPage.cancel')}</Btn>
          {/* `aria-disabled` while saving, not `disabled`: the click that started the
              save holds focus here, and a disabled button would drop it to <body>. */}
          <Btn onClick={handleCreate} disabled={!topic.trim()} aria-disabled={save.saving} aria-busy={save.saving}
            className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed" primary>{i18nT('pages.channelPage.create')}</Btn>
        </>
      }
    >
      {/* No hand-off: the unsaved topic and preset in this dialog */}
      <ErrorNotice
        title={keptErrorTitle('pages.channelPage.failed_to_create_channel', save.error)}
        message={save.error}
        onDismiss={save.clearError}
        className="mb-3"
        testId="new-channel-error"
      />
      <label htmlFor="new-channel-topic" className="block text-[13px] font-medium text-muted mb-1">{i18nT('pages.channelPage.topic')}</label>
      {/* No composition tracking here: the IME-owned-Escape claim moved into
        * Modal with the keyboard boundary, and Modal's document-tracked latch
        * hears this input's composition events natively — a local latch would
        * have no reader. */}
      <Input ref={topicRef} id="new-channel-topic" aria-label={i18nT('pages.channelPage.topic')} value={topic} readOnly={save.saving} onChange={e => { if (!save.saving) setTopic(e.target.value) }}
        className="w-full mb-4"
        placeholder={i18nT('pages.channelPage.e_g_investigate_gamma_deployment_failure')} />
      <span id="new-channel-preset-label" className="block text-[13px] font-medium text-muted mb-1">{i18nT('pages.channelPage.team_preset')}</span>
      {/* The shared group, not a bare role="radiogroup": it gives each option its
          checked state and one Tab stop with arrow keys, so the picked preset is
          announced, not shown by colour alone. */}
      <RadioChipGroup ariaLabelledBy="new-channel-preset-label" className="space-y-1.5">
        {presets.map(p => (
          <Btn key={p.id} {...radioChip(preset === p.id)} onClick={() => { if (!save.saving) setPreset(p.id) }} aria-disabled={save.saving}
            className={`w-full text-left px-3 py-2 !rounded-lg text-sm ${preset === p.id ? '!border-accent bg-accent/10 text-text-strong' : '!border-border text-muted hover:bg-bg-hover'}`}>
            <span className="font-medium">{presetLabel(p)}</span>
            {p.agents.length > 0 && <span className="text-[13px] text-muted ml-2">({fmtList(p.agents.map(a => a.role))})</span>}
          </Btn>
        ))}
      </RadioChipGroup>
    </Modal>
  )
}

// ── @Mention Input (Step 4) ──

export function MentionInput({ agents, value, onChange, onSend }: {
  agents: ChannelAgent[]; value: string; onChange: (v: string) => void; onSend: () => void
}) {
  const [show, setShow] = useState(false)
  const [filter, setFilter] = useState('')
  const [sel, setSel] = useState(0)
  const ref = useRef<HTMLTextAreaElement>(null)
  const ime = useImeGuard()

  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const v = e.target.value
    onChange(v)
    const m = v.match(/@([A-Za-z][\w ]*)?$/)
    if (m) { setFilter((m[1] || '').trim().toLowerCase()); setShow(true); setSel(0) } else setShow(false)
  }

  // The shared hook, which now carries the hidden-mount guard and the
  // visibility re-measure, rather than a second spelling of both here.
  useAutoGrowTextarea(ref, value, Math.round(window.innerHeight * 0.3))

  const pick = (a: ChannelAgent) => {
    onChange(value.replace(/@[\w ]*$/, `@${a.role} `))
    setShow(false)
    ref.current?.focus()
  }

  const active = agents.filter(a => a.state !== 'done' && a.state !== 'failed' && a.role.toLowerCase().includes(filter))
  // A roster read can shrink the list under the highlight, so read it clamped.
  const current = Math.min(sel, active.length - 1)

  return (
    <div className="relative flex-1 min-w-0">
      {show && active.length > 0 && (
        <div role="listbox" aria-label={i18nT('pages.channelPage.mention_suggestions')} className="absolute bottom-full left-0 mb-1 w-60 bg-bg-elevated border border-border rounded-lg shadow-lg z-10 py-1">
          {active.map((a, i) => (
            <Btn key={a.id} onClick={() => pick(a)}
              className={`w-full text-left px-3 py-1.5 text-sm !border-none flex items-center gap-2 ${i === current ? '!bg-accent !text-accent-fg' : 'hover:bg-bg-hover'}`}>
              <AgentBadge agent={a} index={i} /> <Badge variant={STATE_BADGE[a.state]?.variant || 'warn'}>{STATE_BADGE[a.state]?.label || a.state}</Badge>
            </Btn>
          ))}
        </div>
      )}
      <textarea ref={ref} value={value} onChange={handleChange}
        rows={1}
        data-composer-editor=""
        aria-label={i18nT('pages.channelPage.message_the_channel')}
        className="w-full bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm font-body outline-hidden flex-1 transition-colors focus-ring resize-none"
        placeholder={i18nT('pages.channelPage.message_the_channel_type_to_mention')}
        {...ime.bindComposition()}
        onKeyDown={e => {
          if (show && active.length > 0) {
            if (e.key === 'ArrowDown') { e.preventDefault(); setSel((current + 1) % active.length) }
            else if (e.key === 'ArrowUp') { e.preventDefault(); setSel((current - 1 + active.length) % active.length) }
            else if (e.key === 'Enter') { if (ime.claimEnter(e)) pick(active[current]) }
            else if (e.key === 'Escape') { ime.reset(); setShow(false) }
          } else if (e.key === 'Enter' && !e.shiftKey) { if (ime.claimEnter(e)) onSend() }
        }} />
    </div>
  )
}

// ── Add Agent Form ──

function AddAgentForm({ onAdd, onCancel, onClosedError }: {
  /** Resolves to the error text on failure, `null` on success. */
  onAdd: (role: string, task: string, agent: string) => Promise<string | null>
  onCancel: () => void
  onClosedError: (message: string) => void
}) {
  const ime = useImeGuard()
  const save = useKeptFormSave(onCancel, onClosedError)
  const [role, setRole] = useState('')
  const [task, setTask] = useState('')
  const { agents, defaultAgent, error: rosterError, reload: reloadRoster, reloading: rosterReloading } = useAgents(0)
  const dispatch = useAppDispatch()
  // Recover every roster consumer, not just this form — see SchedulePage's note.
  const recoverRoster = useCallback(() => {
    reloadRoster()
    dispatch(triggerRefresh())
  }, [reloadRoster, dispatch])
  const rosterFailure = rosterError ? { reloading: rosterReloading, onReload: recoverRoster } : undefined
  const [agent, setAgent] = useState('')
  const submit = () => {
    if (role.trim()) void save.run(() => onAdd(role.trim(), task.trim(), agent || defaultAgent))
  }
  return (
    <div className="p-2 space-y-2 border-t border-border">
      {/* No hand-off: the unsaved role, task and agent in this form */}
      <ErrorNotice
        title={keptErrorTitle('pages.channelPage.failed_to_add_agent', save.error)}
        message={save.error}
        onDismiss={save.clearError}
        testId="add-agent-error"
      />
      <div>
        <AgentSelector agents={agents} defaultAgent={defaultAgent} value={agent || defaultAgent} onChange={v => { if (!save.saving) setAgent(v) }} rosterFailure={rosterFailure} />
      </div>
      <Input value={role} readOnly={save.saving} onChange={e => { if (!save.saving) setRole(e.target.value) }} placeholder={i18nT('pages.channelPage.role_e_g_logs_agent')} aria-label={i18nT('pages.channelPage.role')} autoFocus
        className="w-full text-[13px]" />
      <Input value={task} readOnly={save.saving} onChange={e => { if (!save.saving) setTask(e.target.value) }} placeholder={i18nT('pages.channelPage.task_e_g_search_cloudwatch_logs')} aria-label={i18nT('pages.channelPage.task')}
        className="w-full text-[13px]"
        {...ime.bindComposition()}
        onKeyDown={e => {
          if (e.key !== 'Enter') return
          // Rule 1: single-line input — the guard alone is enough; claiming would
          // suppress an implicit form submit where one is wanted.
          if (ime.isComposing(e)) return
          submit()
        }} />
      <div className="flex gap-1">
        {/* `aria-disabled` while saving, not `disabled`, so focus stays on the button. */}
        <Btn onClick={submit} disabled={!role.trim()} aria-disabled={save.saving} aria-busy={save.saving}
          primary className="flex-1 aria-disabled:opacity-30 aria-disabled:cursor-not-allowed">{i18nT('pages.channelPage.add')}</Btn>
        <Btn onClick={onCancel}>{i18nT('pages.channelPage.cancel')}</Btn>
      </div>
    </div>
  )
}

// ── Sidebar ──

export function ChannelListItem({ ch, active, onClick }: { ch: Channel; active: boolean; onClick: () => void }) {
  const working = ch.agents.filter(a => a.state === 'working' || a.state === 'tool_running').length
  return (
    <Btn onClick={onClick} className={`w-full text-left px-3 py-2.5 !rounded-lg !border-none ${active ? 'bg-accent/15 text-text-strong' : 'text-muted hover:bg-bg-hover hover:text-text'}`}>
      <div className="text-sm font-medium truncate">{ch.topic}</div>
      <div className="flex items-center gap-2 mt-1 text-[13px] text-muted">
        <span>{i18nT('pages.channelPage.agent_2', { count: ch.agents.filter(a => !a.departed).length })}</span>
        {working > 0 && <Badge variant="ok"><span className="inline-block w-2.5 h-2.5 rounded-full bg-[var(--ok)]" /> {working} {i18nT('pages.channelPage.active')}</Badge>}
      </div>
    </Btn>
  )
}

// A crew's rooms (`channel/CrewRooms.tsx`) are read through the same mapper.
export { mapChannel }

// ── Main Page ──

const apiError = (err: unknown, fallback: string) => {
  const message = err instanceof Error ? err.message : ''
  try { return JSON.parse(message)?.error || fallback } catch { return message || fallback }
}

export default function ChannelPage() {
  const closeHeld = useOwnerOnlyAction('session.delete')
  const [channels, setChannels] = useState<Channel[]>([])
  const [presets, setPresets] = useState<Preset[]>(FALLBACK_PRESETS)
  const [activeId, setActiveId] = useState<string | null>(null)
  // A room on a connected crew, open in place of the local one (`CrewRooms`).
  const [crewRoom, setCrewRoom] = useState<CrewRoomRef | null>(null)
  // With the crews' rooms off (the preview, or an embedded pane), none is open.
  const roomCrews = useRoomCrews()
  const crewsShown = roomCrews.length > 0
  // Open only while its crew still shows: the preview, or the switcher, can drop it.
  const openCrewRoom = crewRoom && roomCrews.some(c => c.id === crewRoom.crewId) ? crewRoom : null
  const crewRoomKey = openCrewRoom ? openCrewRoom.crewId + '/' + openCrewRoom.roomId : ''
  const crewRoomOpen = openCrewRoom !== null
  // The channel actually ON SCREEN, which is not always `activeId`: when `activeId` names a
  // channel that is gone, the render falls back to `channels[0]`. Compared against the
  // RENDERED id because that is what decides whether a notice would be visible. None while a
  // crew room holds the pane (`shownChannelId`).
  const renderedIdRef = useRef<string | null>(null)
  // `activeId` as of the last commit, for handlers that must tell a selection the user
  // made while they waited from the automatic fallback to `channels[0]`.
  const selectedIdRef = useRef<string | null>(null)
  useEffect(() => { selectedIdRef.current = activeId }, [activeId])
  // Whether a crew room is open as of the last commit, for the same handlers.
  const crewRoomOpenRef = useRef(false)
  useEffect(() => { crewRoomOpenRef.current = crewRoomOpen }, [crewRoomOpen])
  const channelsRef = useRef<Channel[]>([])
  useEffect(() => { channelsRef.current = channels }, [channels])
  const isOffscreenClearResult = useCallback(
    (channelId: string) => channelId !== renderedIdRef.current,
    [],
  )
  const [input, setInput] = useState('')
  const [showNew, setShowNew] = useState(false)
  const [showAgents, setShowAgents] = useState(false)
  // One pane at a time while narrow. Both rails here are a fixed w-64, so at
  // 390px the transcript column measured 86px and the message paragraph inside
  // it 2px -- a column that cannot hold one character per line.
  const { isMobile, showList, showDetail, openDetail, closeDetail } = useListDetailView()
  // A crew room that stopped showing is closed, and a narrow layout goes back
  // to the list: its pane held the only Back. Cleared, it cannot come back.
  useEffect(() => {
    if (crewRoom && !openCrewRoom) { setCrewRoom(null); closeDetail() }
  }, [crewRoom, openCrewRoom, closeDetail])
  const [showAddAgent, setShowAddAgent] = useState(false)
  const [loading, setLoading] = useState(true)
  /** The last channel-list read was refused, so an empty list is unknown, not empty. */
  const [listFailed, setListFailed] = useState(false)
  const [error, setError] = useState<ChannelPageError | null>(null)
  const errorNoticeRef = useRef<HTMLDivElement>(null)
  const clearDoneRef = useRef<HTMLParagraphElement>(null)
  const [clearDone, setClearDone] = useState<{ channelId: string; roles?: string; agentId?: string; messagesDeleted?: boolean } | null>(null)
  const [clearError, setClearError] = useState<
    (ChannelPageError & { channelId?: string; agentId?: string }) | null
  >(null)
  // A rejected channelPost, kept apart from `error`: its notice sits next to
  // the composer that still holds the unsent text (keyed by thread so it shows
  // beside the right one), so it must not offer the agent hand-off `error` does.
  const [postError, setPostError] = useState<{ message: string; threadId: string | null } | null>(null)
  // Every failed request on this page lands in the one in-page ErrorNotice;
  // `title` names the action, the body is the backend's message.
  const fail = useCallback((titleKey: string, err: unknown, opts?: { keepExisting?: boolean }) => {
    const title = i18nT(titleKey)
    const next = { title, message: apiError(err, title) }
    // `keepExisting`: a secondary read (the team presets) must not paper over
    // the primary one (the channel list) when both fail on the same load.
    setError(prev => (opts?.keepExisting && prev ? prev : next))
  }, [])
  // A form save that failed after its form was closed: the text is already parsed.
  const failWithMessage = useCallback((titleKey: string, message: string) => {
    setError({ title: i18nT(titleKey), message })
  }, [])
  const noteClearResult = useCallback((channelId: string, res: { cleared?: unknown } | null | undefined, scope: ClearScope = 'all', agentId?: string) => {
    // An agent-scope clear resolves only THAT agent's failed attempt; another agent's
    // failure, and a channel-wide one, are still unresolved and keep their notice.
    setClearError(prev => {
      if (!prev) return null
      if (prev.channelId && prev.channelId !== channelId) return prev
      if (scope === 'agent' && prev.agentId !== agentId) return prev
      return null
    })
    // Silence reads the same as a click that did nothing, so a clean clear must say so --
    // and an agent-scope clear must name what it cleared, or it reads as channel-wide.
    // Guarded like the `setClearError` writer above: without it, a clear still in flight on
    // channel A lands after the user has moved to B and cleared there, and A's late success
    // overwrites B's just-rendered acknowledgment with one addressed to a channel that is
    // not on screen -- so B's line and row mark silently vanish.
    const done = res?.cleared
    setClearDone(prev => isOffscreenClearResult(channelId) ? prev : (
      scope === 'agent' && Array.isArray(done) && done.length > 0
        // The agent's own id travels with the result so the row the user clicked can confirm
        // in place. The page-top line alone put the outcome where the eye was not.
        ? { channelId, roles: fmtList(done as string[]), agentId }
        // All-scope is the ONLY case that also wipes the shared log (`ch.messages.clear()` in
        // the server's scope=all branch), so it is the only one that may say so.
        : { channelId, messagesDeleted: scope !== 'agent' }
    ))
  }, [isOffscreenClearResult])
  const failClearContext = useCallback((channelId: string, err: unknown, agentId?: string) => {
    const failed = i18nT('pages.channelPage.failed_to_clear_context')
    // A request that FAILED stays true after the user navigates away, so it takes the page
    // notice rather than being dropped unreported.
    if (isOffscreenClearResult(channelId)) {
      fail('pages.channelPage.failed_to_clear_context', err)
      return
    }
    // The server's 404 body is a bare "not found", which tells the user neither what is gone
    // nor that retrying cannot help.
    const gone = err instanceof ApiError && err.status === 404
      ? i18nT(agentId ? 'pages.channelPage.clear_context_agent_gone' : 'pages.channelPage.clear_context_channel_gone')
      : undefined
    setClearError({
      title: failed,
      message: gone ?? apiError(err, failed),
      channelId,
      agentId,
    })
  }, [fail, isOffscreenClearResult])

  const [threadId, setThreadId] = useState<string | null>(null)
  // Which thread the unsent reply belongs to, so it is neither discarded on
  // navigation nor inherited by a different thread.
  // Keyed by thread id: a draft belongs to one thread, so switching threads or
  // channels neither discards it nor hands it to a different conversation.
  const [threadDrafts, setThreadDrafts] = useState<Record<string, string>>({})
  const messagesRef = useRef<HTMLDivElement>(null)

  const channel = channels.find(c => c.id === activeId) || channels[0] || null
  // The local room on screen: none while a crew room holds the pane, so a local clear's result
  // then lands as for a room the user moved off (the page notice on a failure, nothing on a
  // success), and a notice already showing goes.
  const shownChannelId = crewRoomOpen ? null : channel?.id ?? null
  // Mirrored into a ref because the clear-result callbacks are `[]`-dep and would otherwise
  // close over the channel rendered on first paint.
  useEffect(() => { renderedIdRef.current = shownChannelId }, [shownChannelId])
  const topLevelMessages = useMemo(() => channel?.messages.filter(m => !m.threadId) ?? [], [channel?.messages])

  // Load channels on mount
  const reload = useCallback(async () => {
    try {
      // A page opened while the gateway boots gets 503 until channels load:
      // ride that out on the shared restart ladder before reporting a failure.
      const res = await readThroughRestart(() => api.channelsList())
      const mapped = (res.channels || []).map(mapChannel)
      setChannels(mapped)
      setListFailed(false)
      if (!activeId && mapped.length > 0) setActiveId(mapped[0].id)
    } catch (e) { setListFailed(true); fail('pages.channelPage.failed_to_load_channels', e) }
    setLoading(false)
  }, [activeId, fail])

  useEffect(() => {
    reload()
    api.channelPresets()
      .then(r => setPresets(r.presets || FALLBACK_PRESETS))
      .catch(e => fail('pages.channelPage.failed_to_load_presets', e, { keepExisting: true }))
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // A thread id and the agents panel both belong to one channel: `threadId` names a
  // message in it, and the panel lists its members. Leaving either set across a change
  // of channel is not cosmetic -- the thread panel's composer sends against the ACTIVE
  // channel, so a stale id parents a reply to a message that channel does not contain.
  //
  // The shared `error` is deliberately NOT reset here. It carries no channel, so the reset
  // could not be scoped without adding a third scoping mechanism to this page beside
  // `postError` and `clearError`; and it fires on the FIRST selection too, where `reload`
  // assigns `activeId` from null, which erased the presets-load failure raised moments
  // earlier with `keepExisting: true` and left FALLBACK_PRESETS on screen unreported.
  useEffect(() => {
    setThreadId(null)
    setShowAgents(false)
  }, [activeId])

  useEffect(() => {
    if (!clearDone || clearDone.messagesDeleted) return
    const t = setTimeout(() => setClearDone(null), 4000)
    return () => clearTimeout(t)
  }, [clearDone])

  // Keyed on the RENDERED channel (`shownChannelId`, which is null while a crew room holds the
  // pane, so a notice already showing goes when one opens), not `activeId`: the two diverge
  // whenever `activeId` names a channel that is gone (a local close, or another client's
  // `channel_closed`), and `channel` falls back to `channels[0]`. Keyed on `activeId`, a failure
  // against the channel actually on screen matched nothing and a destructive action failed with
  // no notice anywhere -- the pre-diff `fail()` path always rendered one. Matches `clearDone`
  // and `clearBusyHere`.
  const shownClearError =
    clearError && (!clearError.channelId || clearError.channelId === shownChannelId) ? clearError : null

  useEffect(() => {
    setClearError(prev => (prev?.channelId && prev.channelId !== shownChannelId ? null : prev))
  }, [shownChannelId])

  useEffect(() => {
    if (!shownClearError) return
    errorNoticeRef.current?.scrollIntoView({ block: 'nearest' })
  }, [shownClearError])

  // A result whose channel is no longer active is not shown, and so must not scroll either.
  useEffect(() => {
    if (!clearDone) return
    clearDoneRef.current?.scrollIntoView({ block: 'nearest' })
  }, [clearDone])

  // Load full channel (with messages) when switching
  useEffect(() => {
    if (!activeId) return
    api.channelGet(activeId).then(res => {
      const full = mapChannel(res)
      setChannels(prev => prev.map(c => c.id === activeId ? full : c))
    }).catch(e => fail('pages.channelPage.failed_to_load_channel', e))
  }, [activeId, fail])

  // Re-read one channel from the server and let ITS answer replace the row: after
  // a refused optimistic change, when a departure moved the orchestrator seat
  // (see the `channel_agent_left` handler), and after a context clear. A
  // hand-rolled rollback cannot tell the optimistic value from one a socket event
  // (`channel_agent_left`) or a newer request wrote in the meantime, so it could
  // resurrect a genuinely removed agent or overwrite a later, successful change.
  // If the re-read fails too, the row is left as is; the notice already names
  // the failure. `agentsOnly` takes just the member list from the answer and
  // keeps the held transcript: the read returns only the newest messages, so a
  // full replacement would drop older ones the page already shows. Only a
  // channel-wide context clear, which wipes the shared history, takes the
  // whole answer.
  const reconcileChannel = useCallback(async (channelId: string, { agentsOnly = false } = {}) => {
    try {
      const res = await api.channelGet(channelId)
      const fresh = mapChannel(res)
      setChannels(prev => prev.map(c => c.id !== channelId ? c : agentsOnly ? { ...c, agents: fresh.agents } : fresh))
    } catch (e) {
      fail('pages.channelPage.failed_to_load_channel', e, { keepExisting: true })
    }
  }, [fail])

  // Channel WS events dispatched via existing useWebSocket in shell/appShell.tsx
  // Listen for custom events on window
  useEffect(() => {
    const handler = (e: Event) => {
      const { type, data } = (e as CustomEvent).detail
      if (type === 'channel_message' && data.message) {
        const msg = mapMsg(data.message)
        // The server bumps a thread parent's reply_count but broadcasts only the
        // reply, so the parent's "N replies" button is kept in step here. A message
        // already held (the channel read raced the event) is not counted twice.
        setChannels(prev => prev.map(c => c.id !== data.channel_id || c.messages.some(m => m.id === msg.id) ? c : {
          ...c,
          messages: [
            ...c.messages.map(m => msg.threadId && m.id === msg.threadId ? { ...m, replyCount: m.replyCount + 1 } : m),
            msg,
          ],
        }))
      } else if (type === 'channel_agent_status') {
        setChannels(prev => prev.map(c => c.id === data.channel_id ? {
          ...c, agents: c.agents.map(a => a.id === data.agent_id ? { ...a, state: data.state } : a)
        } : c))
      } else if (type === 'channel_created') {
        const ch = mapChannel(data)
        setChannels(prev => prev.some(c => c.id === ch.id) ? prev : [ch, ...prev])
      } else if (type === 'channel_closed') {
        setChannels(prev => prev.filter(c => c.id !== data.channel_id))
      } else if (type === 'channel_agent_joined') {
        reload()
      } else if (type === 'channel_agent_left') {
        // The server hands a dismissed orchestrator's seat to another member and
        // switches it to listen to all messages, but broadcasts only the departure,
        // so the successor's row is re-read from the server.
        const left = channelsRef.current.find(c => c.id === data.channel_id)?.agents.find(a => a.id === data.agent_id)
        if (left?.isOrchestrator) reconcileChannel(data.channel_id, { agentsOnly: true })
        setChannels(prev => prev.map(c => c.id === data.channel_id ? {
          ...c, agents: c.agents.map(a => a.id === data.agent_id ? { ...a, state: 'done' as const, departed: true } : a)
        } : c))
      } else if (type === 'channel_context_cleared' && data.scope === 'all') {
        // Another client cleared shared context — drop our stale message buffer.
        setChannels(prev => prev.map(c => c.id === data.channel_id ? { ...c, messages: [] } : c))
      }
    }
    window.addEventListener('kirocrew-channel', handler)
    return () => window.removeEventListener('kirocrew-channel', handler)
  }, [reload, reconcileChannel])

  // Scroll the list itself: `scrollIntoView` would also scroll every scrollable
  // ancestor, dragging the page past the composer. It runs again when the list
  // mounts after a crew room, which unmounts it.
  useEffect(() => {
    const el = messagesRef.current
    el?.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
  }, [channel?.messages.length, activeId, crewRoomOpen])

  // Resolves true only when the post was accepted; callers keep the composer
  // text on false so a rejected send does not also drop the message.
  const sendMessage = async (text: string, tid?: string): Promise<boolean> => {
    if (!text.trim() || !channel) return false
    const msg = text.trim()
    const mentionIds = resolveMentions(msg, channel.agents)
    setPostError(null)
    try {
      await api.channelPost(channel.id, msg, mentionIds.length ? mentionIds : undefined, tid)
      return true
    } catch (e) {
      setPostError({ message: apiError(e, i18nT('pages.channelPage.failed_to_send_message')), threadId: tid ?? null })
      return false
    }
  }

  const threadInput = threadId ? (threadDrafts[threadId] ?? '') : ''
  const setThreadInput = (v: string) => {
    if (threadId) setThreadDrafts(d => ({ ...d, [threadId]: v }))
  }
  const discardThreadDraft = (id: string) => {
    setThreadDrafts(d => { const { [id]: _gone, ...rest } = d; return rest })
  }

  const openThread = (id: string) => {
    setThreadId(id)
    // Exclusivity is a narrow-viewport concern: both overlays are `w-full` there, so
    // opening the second would split the viewport. A desktop shows them side by side
    // and that capability is left alone.
    if (isMobile) setShowAgents(false)
  }

  const handleSend = async () => {
    if (!input.trim()) return
    if (await sendMessage(input)) setInput('')
  }

  // One entry per outstanding clear, so a per-agent clear settling while the channel-wide one
  // is still open does not re-enable the destructive button.
  const [clearBusyTargets, setClearBusyTargets] = useState<string[]>([])
  const runClear = useCallback(
    async (target: string, scope: ClearScope, agentId?: string) => {
      setClearBusyTargets(prev => [...prev, target])
      try {
        const r = scope === 'agent'
          ? await api.channelClearContext(target, 'agent', agentId)
          : await api.channelClearContext(target, 'all')
        noteClearResult(target, r, scope, agentId)
        await reconcileChannel(target, { agentsOnly: scope === 'agent' })
        return r
      } catch (e) {
        failClearContext(target, e, agentId)
        return undefined
      } finally {
        // Removes ONE occurrence, not every match: two concurrent clears on the same channel
        // must each be counted, or the first to settle would clear the other's busy state.
        setClearBusyTargets(prev => {
          const at = prev.indexOf(target)
          return at === -1 ? prev : [...prev.slice(0, at), ...prev.slice(at + 1)]
        })
      }
    },
    [noteClearResult, reconcileChannel, failClearContext],
  )

  // Scoped to THIS channel: a clear still running on the channel the user left must not
  // disable the button on the one they moved to, which is a different operation.
  const clearBusyHere = channel?.id !== undefined && clearBusyTargets.includes(channel.id)

  const { confirm: askConfirm, cancel: cancelConfirm, confirmDialog, confirmOpen } = useConfirm()
  // The channel the open confirm was raised for. `channel` is recomputed every render, so
  // without pinning it a close mid-dialog redirects the confirm onto one nobody chose.
  // A per-agent confirm also pins its agent: a row that leaves mid-dialog withdraws it.
  const pendingClearRef = useRef<{ channelId: string; agentId?: string } | null>(null)
  const clearTargetLive = useCallback((cs: Channel[], channelId: string, agentId?: string) => {
    const ch = cs.find(c => c.id === channelId)
    return !!ch && (!agentId || ch.agents.some(a => a.id === agentId && a.state !== 'done'))
  }, [])
  useEffect(() => {
    const target = pendingClearRef.current
    if (target && !clearTargetLive(channels, target.channelId, target.agentId)) {
      pendingClearRef.current = null
      cancelConfirm()
    }
  }, [channels, cancelConfirm, clearTargetLive])

  const askClearAll = useCallback(async (target: string) => {
    pendingClearRef.current = { channelId: target }
    const ok = await askConfirm({
      title: i18nT('pages.channelPage.clear_all_context'),
      body: i18nT('pages.channelPage.this_will_reset_conversation_history_for_all_age'),
      confirmLabel: i18nT('pages.channelPage.clear_context_and_delete_messages'),
    })
    pendingClearRef.current = null
    // The answer arrives an arbitrary time later, so the target is re-checked rather than
    // trusted: the channel can be gone by now, and clearing its successor was never asked for.
    if (!ok || !channels.some(c => c.id === target)) return
    await runClear(target, 'all')
  }, [channels, askConfirm, runClear])

  const askClearAgent = useCallback(async (channelId: string, agent: ChannelAgent, begin: () => void) => {
    pendingClearRef.current = { channelId, agentId: agent.id }
    const ok = await askConfirm({
      title: i18nT('pages.channelPage.clear_context'),
      body: i18nT('pages.channelPage.reset_role_s_llm_session_the_channel_s_shared_me', { role: agent.role }),
      confirmLabel: i18nT('pages.channelPage.clear_context'),
    })
    pendingClearRef.current = null
    if (!ok || !clearTargetLive(channels, channelId, agent.id)) return
    begin()
    await runClear(channelId, 'agent', agent.id)
  }, [channels, askConfirm, runClear, clearTargetLive])

  // Optimistic, but a refusal reconciles the row from the server: a notice that
  // says "Failed to dismiss agent" beside a row that shows it dismissed would
  // contradict itself until the next reload.
  const handleDismiss = async (agentId: string) => {
    if (!channel) return
    setChannels(prev => prev.map(c => c.id !== channel.id ? c : { ...c, agents: c.agents.map(a => a.id === agentId ? { ...a, state: 'done' as const, departed: true } : a) }))
    try { await api.channelDismissAgent(channel.id, agentId) } catch (e) {
      await reconcileChannel(channel.id, { agentsOnly: true })
      fail('pages.channelPage.failed_to_dismiss_agent', e)
    }
  }

  const handleListenChange = async (agentId: string, mode: ChannelAgent['listenMode']) => {
    if (!channel) return
    setChannels(prev => prev.map(c => c.id !== channel.id ? c : { ...c, agents: c.agents.map(a => a.id === agentId ? { ...a, listenMode: mode } : a) }))
    try { await api.channelUpdateAgent(channel.id, agentId, { listen: mode }) } catch (e) {
      await reconcileChannel(channel.id, { agentsOnly: true })
      fail('pages.channelPage.failed_to_update_agent', e)
    }
  }

  if (loading) return <>{confirmDialog}<div className="flex items-center justify-center h-full text-muted">{i18nT('pages.channelPage.loading_channels')}</div></>

  // The dialog stays open until the create lands (it then closes itself):
  // closing it first unmounted the typed topic and preset, so a refused create
  // threw them away.
  const handleCreateChannel = async (topic: string, presetId: string): Promise<string | null> => {
    const tmpl = presets.find(p => p.id === presetId) || presets[0]
    try {
      const res = await api.channelCreate(topic, (tmpl?.agents || []).map(a => ({
        role: a.role, task: (a.task || '{topic}').replace('{topic}', topic),
        is_orchestrator: a.is_orchestrator || false,
      })))
      if (res.channel) {
        const ch = mapChannel(res.channel)
        setChannels(prev => prev.some(c => c.id === ch.id) ? prev : [ch, ...prev])
        // An open crew room would otherwise keep the pane and hide the new room.
        setCrewRoom(null)
        setActiveId(res.channel.id)
        openDetail()
      }
      return null
    } catch (err) {
      return apiError(err, i18nT('pages.channelPage.failed_to_create_channel'))
    }
  }

  return (
    <>
      <PageHeader title={i18nT('pages.channelPage.channels')} subtitle={i18nT('pages.channelPage.multi_agent_collaboration_spaces')} />
      <div className="px-4 md:px-6 pb-8 overflow-y-auto flex-1 min-h-0 flex flex-col">
    {/* Failed create / add-agent / clear-context / load requests. Every input
        behind these was already submitted (or never existed), so the hand-off
        risks nothing; the composer's own failure renders beside it instead.
        `apiError` falls back to the title when the backend sent no text, so
        the title is dropped rather than shown twice. */}
    <div>
      <ErrorNotice
        title={error && error.message !== error.title ? error.title : undefined}
        message={error?.message}
        onDismiss={() => setError(null)}
        askAgent
        className="mb-2"
        testId="channel-error"
      />
      {/* No hand-off: the unsent message text (`input`) and thread replies (`threadDrafts`) */}
      <div ref={errorNoticeRef}>
        <ErrorNotice
          title={shownClearError && shownClearError.message !== shownClearError.title ? shownClearError.title : undefined}
          message={shownClearError?.message}
          onDismiss={() => setClearError(null)}
          className="mb-2"
          testId="clear-context-error"
        />
      </div>
    </div>
    <div className={`flex flex-1 min-h-0 relative ${isMobile ? '-mx-4 -mb-8' : ''}`}>
      {showNew && <NewChannelDialog onClose={() => setShowNew(false)} presets={presets} onCreate={handleCreateChannel}
        onClosedError={message => failWithMessage('pages.channelPage.failed_to_create_channel', message)} />}


      {/* Channel list sidebar */}
      <div className={`flex flex-col ${showList ? '' : 'hidden'} ${isMobile ? 'w-full' : 'w-64 shrink-0 border-r border-border'}`}>
        <div className="pl-rail-offset-3 pr-rail-offset-3 py-3 border-b border-border flex items-center justify-between">
          <span className="text-sm font-semibold text-text-strong">{i18nT('pages.channelPage.channels')}</span>
          <Btn onClick={() => setShowNew(true)} primary title={i18nT('pages.channelPage.new_channel_2')}>{i18nT('pages.channelPage.new')}</Btn>
        </div>
        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          {/* An empty list is only "no channels yet" when the read succeeded:
              under a load failure the onboarding copy would claim zero channels. */}
          {channels.length === 0 && !listFailed && <EmptyState icon={<MessageSquare className="lucide-inline" />} title={i18nT(crewsShown ? 'pages.channelPage.no_channels_on_this_computer' : 'pages.channelPage.no_channels_yet')} />}
          {channels.map(ch => (
            <ChannelListItem key={ch.id} ch={ch} active={!openCrewRoom && ch.id === activeId} onClick={() => { setCrewRoom(null); setActiveId(ch.id); openDetail() }} />
          ))}
          <CrewRoomSections open={openCrewRoom} onOpen={room => { setCrewRoom(room); openDetail() }} />
        </div>
      </div>

      {/* Channel content */}
      {openCrewRoom ? (
        <CrewRoomPane key={crewRoomKey} room={openCrewRoom} shown={showDetail} isMobile={isMobile} onBack={closeDetail} />
      ) : channel ? (
        <div className={`flex-1 flex-col min-w-0 ${showDetail ? 'flex' : 'hidden'}`}>
          <div className="border-b border-border pl-rail-offset-4 pr-rail-offset-4 py-2.5 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
            <div className="flex flex-1 items-center gap-1 min-w-0 basis-full sm:basis-auto">
              {isMobile && (
                <ListDetailBack label={i18nT('pages.channelPage.channels')} onBack={closeDetail} />
              )}
              <h2 className="text-base font-semibold text-text-strong truncate min-w-0">{channel.topic}</h2>
            </div>
            <div className="flex flex-wrap items-center gap-1.5 min-w-0 max-w-full shrink-0">
              <Btn onClick={() => { setShowAgents(v => !v); if (isMobile) setThreadId(null) }}>
                <Users className="lucide-inline" /> {i18nT('pages.channelPage.agent_2', { count: channel.agents.filter(a => !a.departed).length })}
                {channel.agents.some(a => a.state === 'working' || a.state === 'tool_running') && <Badge variant="ok"><Circle className="lucide-inline scale-75" fill="currentColor" strokeWidth={0} aria-label={i18nT('pages.channelPage.state_working')} /></Badge>}
              </Btn>
              {/* `aria-disabled` plus an early return, NOT `disabled`: the dialog's focus trap
                  restores focus to this button on unmount, and its FOCUSABLE selector excludes
                  `button:not([disabled])`. Closing the modal commits the close and the busy flip
                  together, so a truly disabled button made that restore a silent no-op and left a
                  keyboard user on `<body>`. `aria-disabled` announces the same state while
                  keeping the element focusable. */}
              <Btn onClick={() => { if (clearBusyHere) return; void askClearAll(channel.id) }}
                className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed aria-disabled:hover:border-border aria-disabled:hover:bg-transparent"
                aria-disabled={clearBusyHere} aria-busy={clearBusyHere} title={i18nT('pages.channelPage.clear_all_context')}>
                {clearBusyHere
                  ? <Loader2 className="lucide-inline animate-spin" aria-hidden="true" />
                  : <RotateCcw className="lucide-inline" />} {i18nT('pages.channelPage.clear_context_2')}
              </Btn>
              <Btn disabled={closeHeld} onClick={async () => {
                if (confirmOpen) return
                const channelId = channel.id
                const ok = await askConfirm({
                  title: i18nT('pages.channelPage.close_channel'),
                  body: i18nT('pages.channelPage.close_this_channel_all_agents_will_be_dismissed'),
                  confirmLabel: i18nT('pages.channelPage.close'),
                })
                if (!ok) return
                // A refused close keeps the channel in the list: removing it
                // would show the action as done under a notice saying it failed.
                try { await api.channelClose(channelId) } catch (e) { fail('pages.channelPage.failed_to_close_channel', e); return }
                setChannels(prev => prev.filter(c => c.id !== channelId))
                setActiveId(current => current === channelId ? null : current)
                // Without this the narrow layout keeps the transcript pane while no
                // channel exists: the list holding "+ New" stays hidden and the Back
                // control unmounted with the channel, leaving no way out. A channel
                // or crew room opened while the question or the close was pending
                // keeps its pane.
                // Decided by what the user selected, not by what is rendered: a
                // `channel_closed` notice that beat this response already removed the
                // channel, and the page then shows a fallback nobody picked.
                const selected = selectedIdRef.current
                const keepsPane = selected !== null && selected !== channelId
                  && channelsRef.current.some(c => c.id === selected)
                if (!keepsPane && !crewRoomOpenRef.current) closeDetail()
              }} danger title={closeHeld ? i18nT('sharedCrew.owner_only') : i18nT('pages.channelPage.close_channel')}>
                <X className="lucide-inline" /> {i18nT('pages.channelPage.close')}
              </Btn>
            </div>
            {/* Above the channel layout this line displaced the header itself,
                so every success dropped the controls by its own height. */}
            {clearDone && channel.id === clearDone.channelId && (
              <p
                ref={clearDoneRef}
                role="status"
                className={
                  clearDone.messagesDeleted
                    ? 'basis-full flex items-center gap-1.5 text-[13px] text-text-strong font-medium'
                    : 'basis-full text-[12px] text-muted'
                }
                data-testid="clear-context-done"
              >
                {clearDone.roles
                  ? i18nT('pages.channelPage.clear_context_cleared_roles', { roles: clearDone.roles })
                  : clearDone.messagesDeleted
                    ? i18nT('pages.channelPage.clear_context_done_messages_deleted')
                    : i18nT('pages.channelPage.clear_context_done')}
                {clearDone.messagesDeleted && (
                  <Btn
                    onClick={() => setClearDone(null)}
                    aria-label={i18nT('pages.channelPage.dismiss')}
                    title={i18nT('pages.channelPage.dismiss')}
                    data-testid="clear-context-done-dismiss"
                  >
                    <X className="lucide-inline" />
                  </Btn>
                )}
              </p>
            )}
          </div>

          <div className="flex flex-1 min-h-0">
            <div ref={messagesRef} className={`flex-1 overflow-y-auto py-3 space-y-1 ${isMobile ? 'px-0' : 'px-2'} ${isMobile && (showAgents || threadId) ? 'hidden' : ''}`}>
              {topLevelMessages.length === 0 && (
                <EmptyState icon={<Zap className="lucide-inline" />} title={i18nT('pages.channelPage.setting_up_channel')} subtitle={i18nT('pages.channelPage.agent_joining', { count: channel.agents.length })} />
              )}
              {topLevelMessages.map(msg => (
                <MessageBubble key={msg.id} msg={msg} agents={channel.agents}
                  onReply={() => openThread(msg.id)}
                  onOpenThread={() => openThread(msg.id)}
                  onApprove={msg.msgType === 'approval' ? (action, pattern, reason) => api.channelApproveAgent(channel.id, msg.fromId, action, pattern, msg.meta?.approval_id, reason) : undefined} />
              ))}
              {channel.agents.filter(a => a.state === 'working' || a.state === 'tool_running').map(a => (
                <div key={a.id + '-typing'} className="flex items-center gap-2 px-3 py-1.5 text-[13px] text-muted animate-pulse">
                  <Badge variant="ok">{a.state === 'tool_running' ? <Wrench className="lucide-inline" /> : <Circle className="lucide-inline scale-75" fill="currentColor" strokeWidth={0} />}</Badge> <span className="font-medium">{a.role}</span> {a.state === 'tool_running' ? i18nT('pages.channelPage.running_tool') : i18nT('pages.channelPage.is_working')}
                </div>
              ))}
            </div>

            {/* Thread panel */}
            <AnimatePresence>
            {threadId && (() => {
              const parent = channel.messages.find(m => m.id === threadId)
              const replies = channel.messages.filter(m => m.threadId === threadId)
              return (
                <DetailPanel key="thread-panel" title={i18nT('pages.channelPage.thread')} onClose={() => setThreadId(null)} initialWidth={320} minWidth={260} storageKey="mc-channel-thread-width" footer={
                  <>
                    {/* No hand-off: the unsent thread reply (threadDrafts[threadId]) */}
                    <ErrorNotice
                      title={i18nT('pages.channelPage.failed_to_send_message')}
                      message={postError?.threadId === threadId ? postError.message : null}
                      onDismiss={() => setPostError(null)}
                      className="mb-2"
                    />
                    <MentionInput agents={channel.agents} value={threadInput} onChange={setThreadInput} onSend={async () => {
                      if (!threadInput.trim() || !threadId) return
                      if (await sendMessage(threadInput, threadId)) discardThreadDraft(threadId)
                    }} />
                  </>
                }>
                  <div className="flex flex-col gap-1 -mx-3 -mt-2">
                    {parent && <MessageBubble key={parent.id} msg={parent} agents={channel.agents}
                      onApprove={parent.msgType === 'approval' ? (action, pattern, reason) => api.channelApproveAgent(channel.id, parent.fromId, action, pattern, parent.meta?.approval_id, reason) : undefined} />}
                    {replies.length > 0 && <div className="border-t border-border my-2" />}
                    {replies.map(msg => (
                      <MessageBubble key={msg.id} msg={msg} agents={channel.agents}
                        onApprove={msg.msgType === 'approval' ? (action, pattern, reason) => api.channelApproveAgent(channel.id, msg.fromId, action, pattern, msg.meta?.approval_id, reason) : undefined} />
                    ))}
                    {channel.agents.filter(a => a.state === 'working' || a.state === 'tool_running').map(a => (
                      <div key={a.id + '-typing-t'} className="flex items-center gap-2 px-2 py-1 text-[13px] text-muted animate-pulse">
                        <Badge variant="ok">{a.state === 'tool_running' ? <Wrench className="lucide-inline" /> : <Circle className="lucide-inline scale-75" fill="currentColor" strokeWidth={0} />}</Badge> <span className="font-medium">{a.role}</span> {a.state === 'tool_running' ? i18nT('pages.channelPage.running_tool') : i18nT('pages.channelPage.is_working')}
                      </div>
                    ))}
                  </div>
                </DetailPanel>
              )
            })()}
            </AnimatePresence>

            {showAgents && (
              <div className={`flex flex-col bg-bg-elevated ${isMobile ? 'w-full' : 'w-64 shrink-0 border-l border-border'}`}>
                <div className="px-3 py-2.5 border-b border-border flex items-center justify-between">
                  <span className="text-sm font-semibold text-text-strong">{i18nT('pages.channelPage.agents')}</span>
                  <Btn onClick={() => setShowAgents(false)} aria-label={i18nT('pages.channelPage.close_agents_panel')} className="!p-0 !border-none !rounded-none text-muted hover:text-text text-sm"><X className="lucide-inline" /></Btn>
                </div>
                <div className="flex-1 overflow-y-auto p-2 space-y-1">
                  {channel.agents.map((agent) => (
                    <AgentControlRow key={agent.id} agent={agent}
                      justCleared={clearDone?.channelId === channel.id && clearDone.agentId === agent.id}
                      onDismiss={() => handleDismiss(agent.id)}
                      onListenChange={m => handleListenChange(agent.id, m)}
                      onClearContext={begin => askClearAgent(channel.id, agent, begin)} />
                  ))}
                </div>
                <div className="p-2 border-t border-border">
                  {showAddAgent ? (
                    <AddAgentForm onCancel={() => setShowAddAgent(false)}
                      onClosedError={message => failWithMessage('pages.channelPage.failed_to_add_agent', message)}
                      onAdd={async (role, task, agent) => {
                        // The form closes itself once the add lands, so a refused add keeps what was typed.
                        try {
                          await api.channelAddAgent(channel.id, { role, task: task || channel.topic, agent })
                        } catch (err) {
                          return apiError(err, i18nT('pages.channelPage.failed_to_add_agent'))
                        }
                        return null
                      }} />
                  ) : (
                    <Btn onClick={() => setShowAddAgent(true)} primary className="w-full">{i18nT('pages.channelPage.add_agent')}</Btn>
                  )}
                </div>
              </div>
            )}
          </div>

          <div className={`border-t border-border px-4 py-3 ${isMobile && (threadId || showAgents) ? 'hidden' : ''}`}>
            {/* No hand-off: the unsent message text (`input`) */}
            <ErrorNotice
              title={i18nT('pages.channelPage.failed_to_send_message')}
              message={postError && postError.threadId === null ? postError.message : null}
              onDismiss={() => setPostError(null)}
              className="mb-2"
            />
            <div className="flex gap-2">
              <MentionInput agents={channel.agents} value={input} onChange={setInput} onSend={handleSend} />
              <Btn onClick={handleSend} primary>{i18nT('pages.channelPage.send')}</Btn>
            </div>
          </div>
        </div>
      ) : (
        // The phone's list view says the same on its own, at full width.
        <div className={`flex-1 items-center justify-center ${showDetail ? 'flex' : 'hidden'}`}>
          {!listFailed && <EmptyState icon={<Users className="lucide-inline" />} title={i18nT(crewsShown ? 'pages.channelPage.open_a_channel_from_the_list_or_create_one' : 'pages.channelPage.create_a_channel_to_get_started')} />}
        </div>
      )}
    </div>
      </div>
      {confirmDialog}
    </>
  )
}
