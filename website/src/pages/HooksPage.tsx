import { compareText, fmtList, fmtNumber } from '../i18n/format'
import { Fragment, useCallback, useEffect, useState, useMemo, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Anchor, ChevronDown, Link2, Loader2, Lock, MoreHorizontal, Pencil, Play } from 'lucide-react'
import { api } from '../api/client'
import type { ChatTag } from '../types'
import { membersRosterQuery } from '../api/membersQuery'
import { useHeldReadError } from '../utils/queryReadFailed'
import { crewDisplayName } from '../components/AgentSelector'
import { crewmateForJob } from './ScheduleBotSections'
import { useProvider } from '../providers'
import SkillsMultiSelect from '../components/HookSkillsSelect'
import { Card, CardTitle, PageHeader, StatCard, Btn, SendBtn, Input, Textarea, Badge, SearchInput, EmptyState } from '../components/ui'
import ErrorNotice, { HiddenWhileWaiting } from '../components/ErrorNotice'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from '../components/ui/dropdown-menu'
import InfoTip from '../components/InfoTip'
import TruncatedText from '../components/TruncatedText'
import SimpleSelect from '../components/SimpleSelect'
import { timeAgo as _timeAgo } from '../utils/timeAgo'
import { useSortableTable } from '../hooks/useSortableTable'
import { useScrollEdges } from '../hooks/useScrollEdges'
import { useArmedDelete } from '../hooks/useArmedDelete'
import SortableHeader from '../components/SortableHeader'
import { EVENTS, KAS_ONLY_EVENTS, AGENT_REQUESTED_EVENTS, TOOL_MATCHER_EVENTS } from './hookEventWireValues'
import HookLaneMatcherHelp, { laneSelector } from './HookLaneMatcherHelp'
import { twMerge } from 'tailwind-merge'
import HooksPhoneList, { HooksPhoneSort, PhoneFact, PHONE_CHIP, PHONE_CONTROL } from './HooksPhoneList'
import { useIsMobile } from '../hooks/useIsMobile'

import { i18nT } from '../i18n/t'
interface Hook {
  id: string; name: string; event: string; matcher: string
  matcher_mode: string; command: string; skills: string[]
  timeout: number; enabled: boolean
  last_run: number; last_status: string; last_error: string; run_count: number
  /** The bot (its member id) and the folder the hook is limited to; both empty = every chat. */
  scope_bot?: string; scope_folder?: string
}

/** A bot a hook can be limited to: a Bots roster row, named the way the Schedule page names it. */
interface ScopeBot { id: string; name: string }

/** A scope bot as the picker and the Runs in cell name it: "{name} and its tasks",
 *  so a bot named "Bot" never reads as a yes/no choice. */
function botScopeLabel(id: string, bots: ScopeBot[]): string {
  const bot = bots.find(b => b.id === id)
  return bot ? i18nT('pages.hooksPage.scope_bot_tasks', { name: bot.name }) : i18nT('pages.hooksPage.scope_bot_deleted')
}

/** Whether *h* names a bot that no longer exists: that half of its scope matches nothing. */
function botDeleted(h: Pick<Hook, 'scope_bot'>, bots: ScopeBot[]): boolean {
  return Boolean(h.scope_bot) && !bots.some(b => b.id === h.scope_bot)
}

/** *text* with a line break allowed after each `/`, so a wrapped folder path breaks
 *  between its parts rather than inside one. `<wbr>` adds no character. */
function pathBreaks(text: string) {
  return text.split('/').map((part, i, all) => (
    <Fragment key={i}>{part}{i < all.length - 1 && <>/<wbr /></>}</Fragment>
  ))
}

/** A hook whose only scope is a deleted bot: it runs nowhere, and its line says what to
 *  do, so that line wraps instead of being cut. */
function deletedOnly(h: Pick<Hook, 'scope_bot' | 'scope_folder'>, bots: ScopeBot[]): boolean {
  return !h.scope_folder && botDeleted(h, bots)
}

function scoped(h: Pick<Hook, 'scope_bot' | 'scope_folder'>): boolean {
  return Boolean(h.scope_bot || h.scope_folder)
}

/** Where a hook runs, in the picker's words: "{name} and its tasks", "Chats working
 *  in {folder}", or "All chats". A bot and a folder read "{bot}, and chats working in
 *  {folder}", because a call matching either one fires it. */
function scopeLabel(h: Pick<Hook, 'scope_bot' | 'scope_folder'>, bots: ScopeBot[]): string {
  // A deleted bot matches nothing, so with a folder the hook still runs there.
  if (h.scope_folder && botDeleted(h, bots)) return i18nT('pages.hooksPage.scope_folder_chats', { folder: h.scope_folder })
  const bot = h.scope_bot ? botScopeLabel(h.scope_bot, bots) : ''
  if (bot && h.scope_folder) return i18nT('pages.hooksPage.scope_either', { bot, folder: h.scope_folder })
  if (bot) return bot
  return h.scope_folder ? i18nT('pages.hooksPage.scope_folder_chats', { folder: h.scope_folder }) : i18nT('pages.hooksPage.scope_all_chats')
}

/** Result payload from POST /api/hooks/:id/test. */
interface HookTestResult {
  exit_code?: number
  duration_ms?: number
  error?: string
  stdout?: string
  stderr?: string
}

const MATCHER_MODES = ['glob', 'regex', 'contains']

const EVENT_STYLE: Record<string, string> = {
  AgentSpawn: 'bg-accent/15 text-accent border-accent/30',
  UserPromptSubmit: 'bg-ok-subtle text-ok-text border-ok/30',
  PreToolUse: 'bg-aim-subtle text-aim border-aim/30',
  PostToolUse: 'bg-aim-subtle text-aim border-aim/30',
  Stop: 'bg-warn-subtle text-warn-text border-warn/30',
  PreTaskExecution: 'bg-aim-subtle text-aim border-aim/30',
  PostTaskExecution: 'bg-aim-subtle text-aim border-aim/30',
  FileCreated: 'bg-ok-subtle text-ok-text border-ok/30',
  FileEdited: 'bg-ok-subtle text-ok-text border-ok/30',
  FileDeleted: 'bg-warn-subtle text-warn-text border-warn/30',
  UserTriggered: 'bg-accent/15 text-accent border-accent/30',
  SessionLaneChanged: 'bg-accent/15 text-accent border-accent/30',
  ApprovalRequested: 'bg-warn-subtle text-warn-text border-warn/30',
  ApprovalDecided: 'bg-warn-subtle text-warn-text border-warn/30',
}

const EVENT_BADGE: Record<string, 'ok' | 'err' | 'warn' | 'aim'> = {
  AgentSpawn: 'ok', UserPromptSubmit: 'ok',
  PreToolUse: 'aim', PostToolUse: 'aim', Stop: 'warn',
  PreTaskExecution: 'aim', PostTaskExecution: 'aim',
  FileCreated: 'ok', FileEdited: 'ok', FileDeleted: 'warn',
  UserTriggered: 'ok',
  SessionLaneChanged: 'ok',
  ApprovalRequested: 'warn', ApprovalDecided: 'warn',
}

const EVENT_ORDER = Object.fromEntries(EVENTS.map((e, i) => [e, i]))

/** The padding and rule every hooks-table cell carries. */
const BASE_CELL = 'px-2.5 py-2 border-b border-border'

/** The mark an event carries when no event fires it, or undefined when one does.
 *
 *  Two marks, not one: the distance to running differs. A task trigger is asked
 *  for by an agent and waits only on this side answering; a file or manual
 *  trigger is not asked for at all. One mark for both would be a promise to
 *  four of them that nothing has made. */
const dormantMark = (event: string): string | undefined =>
  !KAS_ONLY_EVENTS.includes(event) ? undefined
    : AGENT_REQUESTED_EVENTS.includes(event)
      ? i18nT('pages.hooksPage.awaiting_agent')
      : i18nT('pages.hooksPage.stored_only')

/** What the mark means, in user terms, for the badge's own tooltip.
 *
 *  Two hints, because the two marks differ on the only thing a reader cares
 *  about: whether it will ever run by itself. One shared sentence made a reader
 *  read the help twice and still not know which of their hooks would run. */
const dormantHint = (event: string): string | undefined =>
  !KAS_ONLY_EVENTS.includes(event) ? undefined
    : AGENT_REQUESTED_EVENTS.includes(event)
      ? i18nT('pages.hooksPage.runs_on_no_event_yet')
      : i18nT('pages.hooksPage.runs_only_via_test')

/** Extra badge classes that tell the two marks apart at pill size.
 *
 *  The words reached their limit: `not fired yet` and `never fires` state their own
 *  facts, which fixed reading `stored` as "saved" -- and left a pair sharing one verb
 *  that a reader scanning STATUS said they would still mix up. Renaming again was the
 *  fourth round of churn on this element, so the difference moved to the pill itself.
 *
 *  SOLID for the two an agent asks for, HOLLOW and dashed for the four it does not:
 *  an outline reads as "less real than the filled one" without either pill becoming a
 *  fault. Both stay `muted` -- amber beside a green OK read as an error, which a
 *  designed dormant state is not. */
const dormantBadgeClass = (event: string): string =>
  AGENT_REQUESTED_EVENTS.includes(event)
    ? ''
    : 'bg-transparent border border-dashed border-border'

/** What an ON switch means on a row nothing fires, per mark.
 *
 *  Split for the same reason the save note is: one shared sentence ending in "yet"
 *  told the four triggers nothing asks for that something would fire them later,
 *  which is the single promise they must never make. The two an agent does ask for
 *  keep the "yet", because for them it is true. */
const dormantOnNote = (event: string): string | undefined =>
  !KAS_ONLY_EVENTS.includes(event) ? undefined
    : AGENT_REQUESTED_EVENTS.includes(event)
      ? i18nT('pages.hooksPage.on_but_nothing_fires')
      : i18nT('pages.hooksPage.on_but_never_fires')

/** Why a configured hook was not handed to the provider, from the gateway's
 *  reason code. The codes are the gateway's own decision
 *  (`hook_document_unsent_reason`); a code this page does not know, from a newer
 *  gateway, still says the hook was left out rather than nothing. */
const unsentReason = (code: string): string => {
  switch (code) {
    case 'trigger': return i18nT('pages.hooksPage.unsent_reason_trigger')
    case 'agent_action': return i18nT('pages.hooksPage.unsent_reason_agent_action')
    case 'disabled': return i18nT('pages.hooksPage.unsent_reason_disabled')
    case 'confirm': return i18nT('pages.hooksPage.unsent_reason_confirm')
    default: return i18nT('pages.hooksPage.unsent_reason_unknown')
  }
}

/** One row cell's classes, faded when the hook is switched off.
 *
 *  The fade says "this hook is off", so it belongs on the cells that DESCRIBE the
 *  hook and not on what you can still do to it. On the `<tr>` it dimmed the
 *  ACTIONS cell along with everything else, and opacity is inherited -- a child
 *  cannot undo its parent's -- so Test and Delete rendered as disabled while
 *  staying clickable. The six triggers no event fires pay the most for that,
 *  because Test is their whole run path, and the visible way to restore the
 *  contrast is flipping the switch on: the pre-authorisation the off state exists
 *  to prevent. So the fade sits on the describing cells, in one place. */
const rowCell = (enabled: boolean, extra = ''): string =>
  `${BASE_CELL}${extra ? ' ' + extra : ''}${enabled ? '' : ' opacity-50'}`

/** The gloss for an event whose wire name reads as its own opposite, PARENTHESISED.
 *
 *  Bare, the two words read as a second label rather than an explanation -- `board
 *  column` beside `SessionLaneChanged` could be part of the name. The brackets are
 *  what make it an aside, and they are the same shape on all three surfaces (the
 *  open list, the native label, the saved row) so the reader learns it once. */
const eventGloss = (event: string): string | undefined =>
  event === 'SessionLaneChanged'
    ? `(${i18nT('pages.hooksPage.matcher_lane_pill_gloss')})`
    : undefined

/** One lane, one direction (`*added:<id>;*`), the form's "Insert a lane" writes. */
const LANE_MOVE = /^\*(added|removed):([a-z0-9_.-]+);\*$/

/** A lane hook's matcher in words ("Enters Done"), or ``undefined`` when it is not one
 *  lane in one direction, or that lane is no longer on the board. Only a glob matcher
 *  reads that way: in `contains` or `regex` mode the stars are taken literally, so the
 *  hook would not run on entering the lane. */
function laneWords(h: Pick<Hook, 'event' | 'matcher' | 'matcher_mode'>, lanes: Map<string, string>): string | undefined {
  if (h.event !== 'SessionLaneChanged' || h.matcher_mode === 'contains' || h.matcher_mode === 'regex') return undefined
  const move = LANE_MOVE.exec(h.matcher || '')
  const lane = move ? lanes.get(move[2]) : undefined
  if (!move || !lane) return undefined
  return i18nT(move[1] === 'added' ? 'pages.hooksPage.lane_enters' : 'pages.hooksPage.lane_leaves', { lane })
}

const normalizeEvent = (e: string) => e.charAt(0).toUpperCase() + e.slice(1)

function timeAgo(ts: number): string {
  if (!ts) return 'never'
  return _timeAgo(ts)
}

function HookForm({ hook, bots, onSave, onCancel, focusScope, saving, onChecking }: {
  hook?: Hook; bots: ScopeBot[]; onSave: (data: Partial<Hook>) => void; onCancel: () => void
  /** An update from this form is in flight: Save waits for it, so a second Save is
   *  not diffed against values the first one has already changed on the server. */
  saving?: boolean
  /** A grouped save's reread, named by its own `ticket`, started (`busy`) or ended;
   *  `sent` when the save goes on to send its update. */
  onChecking?: (ticket: object, busy: boolean, sent?: boolean) => void
  /** Opened from a row that says to choose another bot or folder: bring the Runs in
   *  picker into view and focus it. */
  focusScope?: boolean
}) {
  const scopePicker = useRef<HTMLElement | null>(null)
  useEffect(() => {
    if (!focusScope || !scopePicker.current) return
    scopePicker.current.scrollIntoView?.({ block: 'center' })
    scopePicker.current.focus()
  }, [focusScope])
  const [name, setName] = useState(hook?.name || '')
  const [event, setEvent] = useState(hook?.event || 'UserPromptSubmit')
  const [matcher, setMatcher] = useState(hook?.matcher || '')
  const [matcherMode, setMatcherMode] = useState(hook?.matcher_mode || 'glob')
  const [command, setCommand] = useState(hook?.command || '')
  const [skills, setSkills] = useState<string[]>(hook?.skills || [])
  const [timeout, setTimeout_] = useState(hook?.timeout || 30)
  const [scopeBot, setScopeBot] = useState(hook?.scope_bot || '')
  const [scopeFolder, setScopeFolder] = useState(hook?.scope_folder || '')
  // A stored bot that no longer exists stays selectable under its own id, so an
  // edit does not quietly widen the hook to every chat.
  const botOptions = ['', ...bots.map(b => b.id), ...(scopeBot && !bots.some(b => b.id === scopeBot) ? [scopeBot] : [])]
  // The empty choice names where the hook then runs: every chat, or, with a folder
  // typed, the chats working in that folder.
  const folderTyped = scopeFolder.trim()
  // A deleted bot is a short entry here; its row on the list says why and what to do.
  const botLabels = botOptions.map(id => id === ''
    ? (folderTyped ? i18nT('pages.hooksPage.scope_folder_chats', { folder: folderTyped }) : i18nT('pages.hooksPage.scope_all_chats'))
    : bots.some(b => b.id === id) ? botScopeLabel(id, bots) : i18nT('pages.hooksPage.scope_bot_deleted_option'))
  const eitherLabel = scopeBot && folderTyped ? scopeLabel({ scope_bot: scopeBot, scope_folder: folderTyped }, bots) : ''
  const isToolHook = TOOL_MATCHER_EVENTS.includes(event)
  // A lane matcher keys on a tag id inside `added:<id>;`, so a glob copied from the
  // generic `*deploy*` hint matches nothing, or matches leaving the lane as well.
  const isLaneGlob = event === 'SessionLaneChanged' && matcherMode === 'glob'
  // Skills fire only for a standalone skills hook (no command) on
  // UserPromptSubmit/AgentSpawn — a command makes them inert, and other events
  // have no consumer for the injected directive.
  const isSkillsCapable =
    (event === 'UserPromptSubmit' || event === 'AgentSpawn') && !command.trim()
  // A legacy/edited hook can arrive with skills that can no longer fire. Show
  // them read-only with a warning (never silently delete on mount — that would
  // be data loss the user never asked for). The backend validates the hook as
  // merged with an edit and rejects the invalid pairing with an actionable
  // field-level error, and the warning banner tells the user what to change.
  const inertSkills = !isSkillsCapable && skills.length > 0

  // The matcher is dropped HERE, for a trigger whose payload cannot be
  // filtered, so the value survives a round trip through the picker.
  const body: Partial<Hook> = { name, event, matcher: dormantMark(event) ? '' : matcher, matcher_mode: isToolHook ? 'glob' : matcherMode, command, skills, timeout, scope_bot: scopeBot, scope_folder: scopeFolder.trim() }
  // The fields as the form shows them (the folder untrimmed, so removing stray
  // spaces is a change), kept as they opened. An edit sends only the fields that
  // differ: the server merges per key, so a tab opened before another tab or an
  // agent changed this hook does not put back the fields this tab never touched.
  // An event, its matcher and its mode mean something only together, so a change to
  // one sends all three; the scope's bot and folder likewise go together, so two tabs
  // that each cleared one cannot leave a hook running in every chat. An edit that
  // changes nothing sends nothing.
  const shown: Partial<Hook> = { ...body, scope_folder: scopeFolder }
  // The mode as stored, not as shown: a tool hook always saves glob, so a stored mode
  // other than glob is a change the save sends.
  const [opened] = useState<Partial<Hook>>(() => (hook ? { ...shown, matcher_mode: hook.matcher_mode || 'glob' } : shown))
  // The hook as stored when the form opened, and why a save was refused.
  const [stored] = useState<Partial<Hook>>(() => ({ ...hook }))
  const [checking, setChecking] = useState(false)
  const [refusal, setRefusal] = useState<string | null>(null)
  // A refused save would be refused again (the form still holds the values it opened
  // with), so Save stays off and the notice stays up until the form closes. Save is
  // turned off with aria-disabled, not native disabled, so a keyboard user who just
  // pressed it keeps focus on it.
  const [refused, setRefused] = useState(false)
  const queryClient = useQueryClient()
  // A reread that lands after Cancel belongs to an editor the person ended: it must
  // neither save nor close the one opened since. A form closed any other way (the page
  // left) still sends a save its reread clears.
  const cancelled = useRef(false)
  const cancel = () => { cancelled.current = true; onCancel() }
  const save = async () => {
    if (saving || checking || refused) return
    if (!hook) { onSave(body); return }
    const keys = (Object.keys(shown) as (keyof Hook)[]).filter(k => JSON.stringify(shown[k]) !== JSON.stringify(opened[k])
      // Spaces only added around the folder it opened with are not a change; removing any is.
      && (k !== 'scope_folder' || body.scope_folder !== opened.scope_folder?.trim() || !shown.scope_folder?.includes(opened.scope_folder ?? '')))
    const groups: (keyof Hook)[][] = [['event', 'matcher', 'matcher_mode'], ['scope_bot', 'scope_folder']]
    const sent = groups.filter(g => g.some(k => keys.includes(k))).flat()
    const data = Object.fromEntries([...keys, ...sent].map(k => [k, body[k]])) as Partial<Hook>
    // A group sent whole would put back what another tab changed in it since this form
    // opened, so the hook is read again first and the save refused when any field it
    // sends moved or the hook is gone; the draft stays. shortcut: a change landing between
    // this read and the update still goes through, leaving one editor's whole group
    // as main's full save does; closing that needs the server to compare the values.
    if (sent.length) {
      setChecking(true)
      // This reread's own ticket: a cancelled one that lands late ends no other wait.
      const ticket = {}
      onChecking?.(ticket, true)
      let go = false
      try {
        const row = () => queryClient.getQueryData<Hook[]>(['hooks'])?.find(h => h.id === hook.id)
        const listed = row()
        const fresh = ((await api.hooks()) as { hooks?: Hook[] }).hooks || []
        if (cancelled.current) return
        const now = fresh.find(h => h.id === hook.id)
        const cur = row()
        // A list read still in flight is older than this one and must not land over it.
        const refuse = async (hint: string, list: (old: Hook[]) => Hook[]) => {
          await queryClient.cancelQueries({ queryKey: ['hooks'] })
          queryClient.setQueryData<Hook[]>(['hooks'], old => old && list(old))
          void queryClient.invalidateQueries({ queryKey: ['hooks'] })
          setRefusal(i18nT(hint))
          setRefused(true)
        }
        if (!now || (listed && !cur)) { await refuse('pages.hooksPage.deleted_elsewhere_refused', old => old.filter(h => h.id !== hook.id)); return }
        // Refused when this read, or a refresh that landed meanwhile, shows a field it
        // sends moved; the page's list then takes this hook from the read (a newer
        // refresh's row is kept), so a reopen starts from it as stored now.
        const moved = (h: Partial<Hook>) => (Object.keys(data) as (keyof Hook)[]).some(k => JSON.stringify(h[k] ?? '') !== JSON.stringify(stored[k] ?? ''))
        if (moved(now) || (cur && cur !== listed && moved(cur))) {
          await refuse('pages.hooksPage.changed_elsewhere_refused', old => (cur === listed ? old.map(h => (h.id === now.id ? now : h)) : old))
          return
        }
        go = true
      } catch (e) {
        if (cancelled.current) return
        setRefusal(e instanceof Error ? e.message : String(e))
        return
      } finally {
        setChecking(false)
        onChecking?.(ticket, false, go)
      }
    }
    setRefusal(null)
    onSave(data)
  }

  // Dynamic placeholder text per matcher mode
  const matcherPlaceholder = isToolHook
    ? i18nT('pages.hooksPage.matcher_tool_filter_e_g_fs_write_git')
    : matcherMode === 'regex'
      ? i18nT('pages.hooksPage.matcher_placeholder_regex')
      : matcherMode === 'contains'
        ? i18nT('pages.hooksPage.matcher_placeholder_contains')
        : isLaneGlob
          ? i18nT('pages.hooksPage.matcher_placeholder_lane', { example: laneSelector('added', '<id>') })
          : i18nT('pages.hooksPage.matcher_optional_e_g_deploy')

  return (
    <Card>
      <CardTitle>{hook ? i18nT('pages.hooksPage.edit_hook') : i18nT('pages.hooksPage.new_hook_2')} <InfoTip text={i18nT('pages.hooksPage.script_hooks_fire_shell_commands_on_chat_lifecyc')} /></CardTitle>
      <div className="flex flex-col gap-3">
      {/* The fields are held while an update is in flight, so nothing typed then is
          dropped when it lands; Save stays focusable and refuses the press (busy). */}
      <fieldset disabled={saving || checking} className="flex flex-col gap-3 min-w-0">
        <div className="flex gap-2 items-center flex-wrap">
          <Input placeholder={i18nT('pages.hooksPage.hook_name')} aria-label={i18nT('pages.hooksPage.hook_name')} value={name} onChange={e => setName(e.target.value)} />
          <SimpleSelect
            options={EVENTS}
            // The panel is the trigger's width by default, and the trigger hugs a
            // short value like `Stop` — so `PostTaskExecution` plus its mark clipped
            // to "waiti". Wide enough for the longest option with its badge, and for
            // `SessionLaneChanged` with its gloss in the longest locale.
            //
            // The floor itself is CLAMPED, inside `min()`. A floor alone is a pinned
            // width: `SelectContent` sets no max-width of its own, and the touch
            // diversion is `(pointer: coarse)`, not a width query — so a 320px desktop
            // window or 400% zoom takes this same panel and a bare 26rem floor hangs
            // 96px off-screen, clipping the badge and the check indicator.
            //
            // It has to be `min-w-[min(...)]` and NOT a sibling `max-w-*`: where the two
            // conflict CSS resolves min-width LAST, so a 26rem floor beats any cap and
            // the panel still overflows. Captured at 320px to confirm — the `max-w`
            // spelling left the mark reading "not fired ye". The other floating panels
            // here pair a floor with a cap safely only because their floors already fit
            // (`RejectDropdown` 240px, `AgentTemplateDetail` 300px); this is the first
            // floor above 320px, so it is the first that has to clamp itself.
            contentClassName="min-w-[min(26rem,calc(100vw-2rem))]"
            // The mark rides the OPTION, which is where the choice is made; the
            // option's value and accessible name stay the bare wire value, and the
            // touch path spells the same fact as `name -- mark`.
            optionBadges={EVENTS.map(e => {
              const mark = dormantMark(e)
              // The hint rides the badge, not just the table's copy of it:
              // the moment of choice is here, and a reader who has never
              // seen the table cannot tell `waiting` from `stored`.
              //
              // `note` carries the gloss for the same reason: this row renders the
              // bare wire value, so a label-borne gloss reached the native list and
              // the typeahead only, never the open list.
              const note = eventGloss(e)
              if (mark) return { label: mark, source: 'kirocrew', hint: dormantHint(e), note }
              return note ? { note } : undefined
            })}
            // Choosing a dormant trigger does NOT clear `matcher`, it only hides
            // the field and drops the value AT SAVE. Clearing it on selection let
            // an ordinary two-click exploration — PreToolUse to FileEdited and back —
            // silently widen a stored `fs_write` hook to every tool call, with no
            // restore path and nothing on screen saying so. Nothing is discarded
            // invisibly either, which was the original objection: while the field is
            // gone the line in its place says the trigger takes no matcher.
            // The native list and the typeahead take TEXT and nothing else, so one
            // label carries both facts there. Parenthesised gloss, dashed mark: two
            // kinds of suffix in one list need two shapes, or a reader cannot tell
            // which they are reading. The label carries the gloss only: `SimpleSelect`
            // appends the badge's mark after it.
            optionLabels={EVENTS.map(e => (eventGloss(e) ? `${e} ${eventGloss(e)}` : e))}
            onChange={setEvent}
            value={event}
            // A hook stored with an event this picker no longer offers (legacy
            // or hand-edited config) matches no row. A native <select> silently
            // displayed the FIRST option while state held the stale value; show
            // the stored value instead.
            triggerFallback={event}
            aria-label={i18nT('pages.hooksPage.event')}
          />
        </div>
        <div>
          <Textarea className="w-full font-mono" placeholder={i18nT('pages.hooksPage.echo_hook_fired')} aria-label={i18nT('pages.hooksPage.command')} value={command} onChange={e => setCommand(e.target.value)} />
        </div>
        <div className="flex gap-2 items-center flex-wrap">
          {/* The shared Input is `flex-1 min-w-0`, i.e. `flex-basis: 0%`, so its
              hypothetical main size is ZERO. Flex line-breaking uses that size,
              so the three non-shrinking siblings below never wrap to their own
              line — they all stay on line 1 and this field absorbs the entire
              shortfall. Measured across pane widths 320-760px: 45px at a 360px
              pane, 105px at 420px, under 120px at six widths. `basis-full` while
              narrow and `basis-auto` above restores intrinsic-size-aware
              breaking, so a sibling that does not fit wraps instead: 231px worst
              case, never below 120px. Same idiom as the tokens row in
              WebhooksPage, which had the identical defect. */}
          {/* No matcher for a trigger no event fires: the store refuses one there,
              because a matcher filters something in the event's payload and these
              events have no payload yet. Offering the field would be a form that
              cannot save. Timeout stays — Test honours it. */}
          {!dormantMark(event) && (
            <Input className="basis-full sm:basis-auto" placeholder={matcherPlaceholder} aria-label={i18nT('pages.hooksPage.matcher')} value={matcher} onChange={e => setMatcher(e.target.value)} />
          )}
          {!isToolHook && !dormantMark(event) && (
            <SimpleSelect
              options={MATCHER_MODES}
              value={matcherMode}
              onChange={setMatcherMode}
              aria-label={i18nT('pages.hooksPage.matcher_mode')}
            />
          )}
          {/* Two fields disappearing with no word for it left the reader
              guessing at a bug. One line where they were says which fact
              removed them. */}
          {dormantMark(event) && (
            <span className="basis-full sm:basis-auto text-[13px] text-muted">
              {i18nT('pages.hooksPage.no_matcher_for_trigger')}
            </span>
          )}
          <div className="flex items-center gap-1.5 text-[13px] text-muted shrink-0">
            <span>{i18nT('pages.hooksPage.timeout')}</span>
            <Input type="number" min={1} max={300} className="w-16" aria-label={i18nT('pages.hooksPage.timeout')} value={timeout} onChange={e => setTimeout_(parseInt(e.target.value, 10) || 30)} />
            <span>{i18nT('pages.hooksPage.s')}</span>
          </div>
        </div>
        <div className="flex gap-2 items-center flex-wrap">
          <span className="text-[13px] text-muted shrink-0">{i18nT('pages.hooksPage.scope_runs_in')}</span>
          <SimpleSelect
            ref={scopePicker}
            options={botOptions}
            optionLabels={botLabels}
            value={scopeBot}
            onChange={setScopeBot}
            aria-label={i18nT('pages.hooksPage.scope_bot')}
            // A long folder in the shown value must not push the control past the card.
            style={{ minWidth: 0, maxWidth: '100%' }}
            className="max-w-full"
            truncateLabels
            // The open list is as wide as its longest row, never narrower than the
            // trigger and never wider than the room beside it, so "All chats" stays
            // on one line and a long row is cut like the shown value.
            contentClassName="w-max min-w-[var(--radix-select-trigger-width)] max-w-[min(var(--radix-select-content-available-width),32rem)]"
            // With a bot and a folder, the shown value says the hook runs in either.
            triggerContent={eitherLabel ? <span className="block min-w-0 truncate">{eitherLabel}</span> : undefined}
            title={eitherLabel || undefined}
          />
          <Input className="basis-full sm:basis-auto font-mono" placeholder={i18nT('pages.hooksPage.scope_folder_placeholder')} aria-label={i18nT('pages.hooksPage.scope_folder')} value={scopeFolder} onChange={e => setScopeFolder(e.target.value)} />
        </div>
        {isLaneGlob && <HookLaneMatcherHelp onInsert={setMatcher} />}
        {isSkillsCapable && (
          <div>
            <SkillsMultiSelect selected={skills} onChange={setSkills} />
          </div>
        )}
        {/* The skills row disappearing with no word for it read as a bug, the same
            way the matcher's did. The sentence states the REAL rule and never blames
            the trigger, because dormancy is not the cause -- skills also vanish on
            `Stop` and on a prompt hook that has a command.

            Shown on the dormant path only, even so. Rendering it for the five as well
            changed what an untouched form says on events this PR is not about, which
            is a ride-along however small. The `Stop` case keeps its existing silence
            and belongs to whoever fixes it deliberately. Suppressed when `inertSkills`
            already has its own warning, which says more. */}
        {dormantMark(event) && !isSkillsCapable && !inertSkills && (
          <div className="text-[13px] text-muted">
            {i18nT('pages.hooksPage.skills_only_for_prompt_hooks')}
          </div>
        )}
        {inertSkills && (
          <div className="flex items-start gap-2 text-[13px] text-warn-text bg-warn-subtle border border-warn/30 rounded-lg px-3 py-2">
            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>
              {i18nT('pages.hooksPage.skills_inert_warning', { skills: fmtList(skills, { style: 'narrow' }) })}
            </span>
          </div>
        )}
        {/* A `title` tooltip is the wrong and only home for the decode: no touch
            device and no keyboard reaches it, and a reader who does not hover never
            learns what `waiting` and `stored` mean. Here it is ordinary text, beside
            the very mark it explains, at the moment the trigger is chosen. */}
        {dormantMark(event) && (
          <div className="flex items-center gap-2 text-[13px] text-muted">
            <Badge variant="muted" className={dormantBadgeClass(event)}>{dormantMark(event)}</Badge>
            <span>{dormantHint(event)}</span>
          </div>
        )}
        {/* A NEW hook on a dormant trigger is stored switched off, and a row that
            came back dimmed with its switch off read as a failed save — whose
            natural repair, flipping it on, is exactly the pre-authorisation the
            off state exists to prevent. Say it before Save, not after.

            Shown for a create, and for an edit that MOVES a hook off a live
            event onto one of the six -- the store switches it off on that
            transition too. Not for a hook already on one of the six: that one
            keeps the state it has, so the line would be false there. */}
        {dormantMark(event) && (!hook || !dormantMark(hook.event)) && (
          <div className="text-[13px] text-muted">
            {/* Per mark, not one shared sentence: beside "Never runs on its own",
                a trailing "nothing fires this trigger YET" read as "it might
                later", which is the promise these four must never make. */}
            {AGENT_REQUESTED_EVENTS.includes(event)
              ? i18nT('pages.hooksPage.saved_switched_off')
              : i18nT('pages.hooksPage.saved_switched_off_never')}
          </div>
        )}
      </fieldset>
        {/* No hand-off: the form's unsaved edits stay here for the person to note. */}
        {refusal && <ErrorNotice variant="inline" message={refusal} askAgent={false} onDismiss={refused ? undefined : () => setRefusal(null)} testId="hook-save-refused" />}
        <div className="flex gap-2 items-center">
          <SendBtn onClick={save} busy={saving || checking} aria-disabled={refused || saving || checking || undefined}>{i18nT('pages.hooksPage.save')}</SendBtn>
          <Btn onClick={cancel} className="h-9 px-4 text-sm font-semibold rounded-lg">{i18nT('pages.hooksPage.cancel')}</Btn>
        </div>
      </div>
    </Card>
  )
}

export default function HooksPage({ embedded }: { embedded?: boolean } = {}) {
  const provider = useProvider()
  // Below the dashboard's phone width the table's columns cannot fit, so the hooks
  // read as a stacked list instead (HooksPhoneList): no sideways scroll on a phone.
  const phone = useIsMobile()
  const { data: hooksData, isLoading: loading, error: hooksErr, errorUpdatedAt: hooksErrAt, refetch: refresh } = useQuery<Hook[]>({
    queryKey: ['hooks'],
    queryFn: () => api.hooks().then((r: { hooks?: Hook[] }) => r.hooks || []),
  })
  const hooks = useMemo(() => hooksData ?? [], [hooksData])
  const queryClient = useQueryClient()
  // A read that failed before any list arrived leaves the list unknown, not empty: the
  // page then claims no count and no "No hooks yet", only the failure and Retry.
  const hooksUnknown = Boolean(hooksErr) && hooksData === undefined
  // The dashboard's one Bots roster, matched by member id with the Schedule page's rule
  // (`crewmateForJob`). Read again each time the page opens, so a bot made or deleted on
  // the Bots page shows here. Until it has loaded, a scoped hook names its bot by id and
  // no row reads as deleted.
  const rosterRead = useQuery({ ...membersRosterQuery, refetchOnMount: 'always' })
  const { data: roster, isSuccess: rosterReady, errorUpdatedAt: rosterErrAt, refetch: refetchRoster } = rosterRead
  // Held through the 30s re-read of a failed roster, which clears `error` while
  // it runs: keyed on `error`, the notice would blink out for each re-read.
  const { error: rosterErr } = useHeldReadError(rosterRead)
  // Closed for this page view; a new failure shows again.
  const [rosterErrClosed, setRosterErrClosed] = useState(0)
  // Only a bot with a saved member id can be matched when a hook fires
  // (`hook_scope`), so a legacy row without one is not offered.
  const bots = useMemo<ScopeBot[]>(() => (rosterReady && roster
    ? roster.flatMap(r => (r.has_member_id && crewmateForJob(r.slug, roster) ? [{ id: r.slug, name: crewDisplayName(r) }] : []))
    : [...new Set(hooks.map(h => h.scope_bot).filter((id): id is string => Boolean(id)))].map(id => ({ id, name: id }))
  ), [rosterReady, roster, hooks])
  // A phone row says a lane hook's lane by name, from the board's tag list the form's
  // "Insert a lane" reads (the same query key); a failed read leaves the matcher as written.
  const hasLaneHook = hooks.some(h => h.event === 'SessionLaneChanged')
  const { data: chatTags, error: laneErr, errorUpdatedAt: laneErrAt, refetch: refetchLanes } = useQuery<ChatTag[]>({ queryKey: ['chat-tags'], queryFn: () => api.chatTags(), enabled: phone && hasLaneHook })
  const laneNames = useMemo(() => new Map((chatTags ?? []).filter(t => t.status).map(t => [t.id, t.name] as const)), [chatTags])
  const error = hooksErr ? i18nT('pages.hooksPage.failed_to_load_hooks', { error: hooksErr instanceof Error ? hooksErr.message : String(hooksErr) }) : null
  const { data: providerHooks = {}, error: providerHookErr, errorUpdatedAt: providerHookErrAt, refetch: refetchProviderHooks } = useQuery({
    queryKey: ['provider-hooks', provider.id],
    queryFn: () => provider.fetchProviderHooks(),
    enabled: provider.capabilities.hooks,
  })
  // Configured hooks the gateway accepted but did not hand the provider. Its own
  // request, so its failure is reported beside the provider read's: a silent
  // empty list would read as "every configured hook was sent".
  const { data: unsentHooks = [], error: unsentHookErr, errorUpdatedAt: unsentHookErrAt, refetch: refetchUnsentHooks } = useQuery({
    queryKey: ['provider-hooks-unsent', provider.id],
    queryFn: () => provider.fetchUnsentProviderHooks?.() ?? Promise.resolve([]),
    enabled: provider.capabilities.hooks && !!provider.fetchUnsentProviderHooks,
  })
  // A failed read is reported by the two above: all three read the same endpoint, so
  // Retry and Rescan read all three again.
  const { data: rejectedDir, refetch: refetchRejectedDir } = useQuery({
    queryKey: ['provider-hooks-rejected-dir', provider.id],
    queryFn: () => provider.fetchRejectedHooksDir?.() ?? Promise.resolve(null),
    enabled: provider.capabilities.hooks && !!provider.fetchRejectedHooksDir,
  })
  const refetchProviderCard = () => Promise.all([refetchProviderHooks(), refetchUnsentHooks(), refetchRejectedDir()])
  // The refetch is awaited so the "rescanned" line appears with the list it describes.
  // Claimed synchronously on press: `isPending` only flips on the next render,
  // so two quick presses could both read it as false.
  const rescanClaim = useRef(false)
  const rescanMut = useMutation({
    mutationFn: () => provider.rescanProviderHooks!(),
    onSuccess: refetchProviderCard,
    onSettled: () => { rescanClaim.current = false },
  })
  // Failure notices and the rescan result line close for this page view only: each is
  // stamped with the failure (or the rescan) it reports, and a new one shows again. The
  // Retry and Rescan buttons are the page's own, so closing a notice never hides them.
  const [closed, setClosed] = useState<Record<string, number>>({})
  const open = (key: string, stamp: number) => closed[key] !== stamp
  const closer = (key: string, stamp: number) => () => setClosed(c => ({ ...c, [key]: stamp }))
  // A closed read failure still leaves its list missing, so Retry keeps a one-line
  // notice that says what failed; only the closed notice's detail goes away. The
  // hooks list is the page's main read (`blocking`); the provider and unsent reads
  // are one part of it (`partial`).
  const closedReason = (text: string, impact: 'blocking' | 'partial') => <ErrorNotice variant="inline" impact={impact} message={text} askAgent={handoffSafe} className="flex-1 self-center" testId="read-failure-closed" />
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<string | null>(null)
  // The edited hook as last listed: a hook deleted elsewhere leaves the list, and its
  // form stays open on the person's draft until they close it (a delete from this page
  // closes it).
  const [kept, setKept] = useState<Hook | undefined>(undefined)
  const listed = editing ? hooks.find(x => x.id === editing) : undefined
  if (listed && listed !== kept) setKept(listed)
  // Set when the editor was opened by a row's "choose another bot or folder" line, so
  // the form lands on its Runs in picker.
  const [editFocusScope, setEditFocusScope] = useState(false)
  // Opening an editor (another hook's, or New hook: id null) replaces the open form.
  // While that form's grouped save rereads its hook, the switch waits: it happens once
  // the save is sent, and a refused or failed save keeps its form and draft on screen.
  // Closing that form (Cancel, Delete) ends the wait and drops the switch; only the
  // reread holding the wait (its ticket) can end it otherwise.
  const checking = useRef<{ id: string; ticket: object } | null>(null)
  const nextEditor = useRef<{ id: string | null; focusScope: boolean } | null>(null)
  const showEditor = (id: string | null, focusScope: boolean) => { setCreating(id === null); setEditFocusScope(focusScope); setEditing(id) }
  const openEditor = (id: string | null, focusScope = false) => {
    if (checking.current) nextEditor.current = { id, focusScope }
    else showEditor(id, focusScope)
  }
  const release = (owns: (held: { id: string; ticket: object }) => boolean) => {
    if (!checking.current || !owns(checking.current)) return null
    checking.current = null
    const next = nextEditor.current
    nextEditor.current = null
    return next
  }
  const closeForm = (id: string) => { release(held => held.id === id) }
  const onChecking = (id: string, ticket: object, busy: boolean, sent = false) => {
    if (busy) { checking.current = { id, ticket }; return }
    const next = release(held => held.ticket === ticket)
    if (sent && next) showEditor(next.id, next.focusScope)
  }
  // A HookForm holds unsaved name/command/matcher text while open, and the
  // agent hand-off unmounts this page — so every ErrorNotice below hands off
  // only when no form is open.
  const handoffSafe = !creating && !editing
  // Which row has its persisted last_error expanded beneath it (one at a time).
  const [openErrorId, setOpenErrorId] = useState<string | null>(null)
  const [testResult, setTestResult] = useState<{ id: string; data: HookTestResult } | null>(null)
  // Inline failure state for a rejected hook-test request (network error, 5xx,
  // etc.). This is distinct from testResult (a completed run, which can itself
  // report a non-zero exit) and from the global mutError banner: the request
  // never produced a HookTestResult, so the panel would otherwise render empty.
  const [testError, setTestError] = useState<{ id: string; message: string } | null>(null)
  const [filter, setFilter] = useState('')
  // React Query's pending render is asynchronous. Claim request ownership in a
  // ref before mutate() so two same-tick clicks cannot launch overlapping tests
  // whose callbacks would race to populate one shared result panel.
  const testInFlight = useRef(false)

  const mutOpts = { onSuccess: () => refresh(), onError: (e: Error) => e }
  const createMut = useMutation({ mutationFn: (data: Partial<Hook>) => api.createHook(data), ...mutOpts, onSuccess: () => { setCreating(false); refresh() } })
  // Updates are tracked per hook, not in one shared mutation: a save of another hook
  // must not take over this one's pending state (its editor stays held) or its refusal.
  const [updating, setUpdating] = useState<ReadonlySet<string>>(new Set())
  const [updateErrors, setUpdateErrors] = useState<Readonly<Record<string, string>>>({})
  const dropUpdateError = (id: string) => setUpdateErrors(({ [id]: _gone, ...rest }) => rest)
  const runUpdate = async (id: string, data: Partial<Hook>) => {
    setUpdating(s => new Set(s).add(id))
    dropUpdateError(id)
    try {
      const saved = ((await api.updateHook(id, data)) as { hook?: Hook } | undefined)?.hook
      // Until the refresh lands, a reopened form starts from the hook as the server stored it.
      queryClient.setQueryData<Hook[]>(['hooks'], old => old?.map(h => (h.id === id ? { ...h, ...data, ...saved } : h)))
      setEditing(e => (e === id ? null : e))
      refresh()
    } catch (e) {
      setUpdateErrors(m => ({ ...m, [id]: e instanceof Error ? e.message : String(e) }))
    } finally {
      setUpdating(s => { const next = new Set(s); next.delete(id); return next })
    }
  }
  const deleteMut = useMutation({
    mutationFn: (id: string) => api.deleteHook(id),
    // Refetch BEFORE the armed-delete hook re-enables the row (mutateAsync
    // resolves only after this settles, and useArmedDelete removes the
    // pending id after deleteFn resolves): a deleted row must disappear
    // rather than flash a re-enabled Delete. Deliberately NOT ...mutOpts —
    // its `onSuccess: () => refresh()` does not await, so it cannot carry
    // this ordering.
    // The row leaves the list now, so its Edit cannot reopen the hook before the refresh.
    onSuccess: (_r: unknown, id: string) => {
      closeForm(id)
      setEditing(e => (e === id ? null : e))
      dropUpdateError(id)
      queryClient.setQueryData<Hook[]>(['hooks'], old => old?.filter(h => h.id !== id))
    },
    onSettled: async () => { await refresh() },
  })
  const toggleMut = useMutation({ mutationFn: (id: string) => api.toggleHook(id), ...mutOpts })
  const testMut = useMutation({
    mutationFn: (id: string) => api.testHook(id),
    onSuccess: (r: { result: HookTestResult }, id: string) => { setTestError(null); setTestResult({ id, data: r.result }); refresh() },
    // Populate the inline panel on rejection so a failed request is not shown as
    // an empty result. The global mutError banner still fires (testMut.error is
    // read into it below), so the global error path is preserved, not replaced.
    onError: (e: Error, id: string) => { setTestError({ id, message: e instanceof Error ? e.message : String(e) }) },
    onSettled: () => { testInFlight.current = false },
  })

  // Delete is the shared arm→Confirm→decay machine (useArmedDelete). A
  // menu that closes on select cannot host the armed state, which is why
  // Delete stays out of the ⋯ overflow below. Failures surface through
  // deleteMut.error via the mutError banner, so the rejection confirm
  // swallows is already reported. mutateAsync is referentially stable, so it
  // is handed over directly.
  const { armedId: confirmDeleteId, arm: armDelete, confirm: confirmDelete, isDeleting } = useArmedDelete(deleteMut.mutateAsync)

  // `testMut` is deliberately absent: a failed hook test is owned by the
  // titled `hook-test-error` notice beside the row, and a second, bare copy
  // at the top of the page reads as a page-wide outage.
  // One failed update shows at a time; its dismiss clears that hook's alone.
  const shownUpdate = createMut.error ? undefined : Object.keys(updateErrors)[0]
  const mutError = createMut.error?.message || (shownUpdate && updateErrors[shownUpdate]) || deleteMut.error?.message || toggleMut.error?.message || null
  // Each read notice's text, also given to the Retry beside it (HiddenWhileWaiting).
  const hooksNotice = (error && open('hooks', hooksErrAt) ? error : null) || mutError
  const laneNotice = laneErr ? (laneErr instanceof Error ? laneErr.message : String(laneErr)) : null
  const rosterNotice = rosterErr ? (rosterErr instanceof Error ? rosterErr.message : String(rosterErr)) : null
  const unsentNotice = unsentHookErr && open('unsent', unsentHookErrAt) ? (unsentHookErr instanceof Error ? unsentHookErr.message : String(unsentHookErr)) : null
  const providerNotice = providerHookErr && open('provider', providerHookErrAt) ? (providerHookErr instanceof Error ? providerHookErr.message : String(providerHookErr)) : null
  const handleCreate = (data: Partial<Hook>) => createMut.mutate(data)
  const handleUpdate = (id: string, data: Partial<Hook>) => {
    // Nothing changed: no request, but close as a save does, clearing this hook's own
    // failed update. Another hook's pending or failed update keeps its notice.
    if (Object.keys(data).length === 0) {
      if (!updating.has(id)) dropUpdateError(id)
      setEditing(null)
      return
    }
    void runUpdate(id, data)
  }
  const handleToggle = (id: string) => toggleMut.mutate(id)
  const handleTest = (id: string) => {
    if (testInFlight.current) return
    testInFlight.current = true
    setTestResult(null)
    setTestError(null)
    testMut.mutate(id)
  }

  // A hook whose only scope is a deleted bot is stored on but runs nowhere, so it is
  // not counted as enabled; its row is dimmed like an off hook.
  /** A deleted bot's line, as the control that does what it says: it opens this hook's
   *  editor on its Runs in picker. A real button, so a keyboard and a screen reader
   *  reach it; 44px tall on a phone. */
  const scopeFix = (h: Hook) => (
    <button
      type="button"
      className="min-h-11 sm:min-h-0 text-left underline decoration-dotted underline-offset-2 hover:decoration-solid cursor-pointer"
      onClick={() => openEditor(h.id, true)}
    >{scopeLabel(h, bots)}</button>
  )
  const runs = (h: Hook) => h.enabled && !deletedOnly(h, bots)
  const enabled = hooks.filter(runs).length
  const totalRuns = hooks.reduce((s, h) => s + h.run_count, 0)
  const lastErr = hooks.filter(h => h.last_status === 'error').length
  const filtered = useMemo(
    () => hooks.filter(h => !filter.trim() || (h.name + ' ' + h.event + ' ' + h.command + ' ' + h.matcher)
      .toLowerCase().includes(filter.trim().toLowerCase())),
    [hooks, filter],
  )
  const hookComparators = useMemo(() => ({
    name: (a: Hook, b: Hook) => compareText(a.name, b.name),
    event: (a: Hook, b: Hook) => compareText(a.event, b.event),
    runs: (a: Hook, b: Hook) => a.run_count - b.run_count,
    status: (a: Hook, b: Hook) => compareText(a.last_status || '', b.last_status || ''),
    lastRun: (a: Hook, b: Hook) => (a.last_run || 0) - (b.last_run || 0),
  }), [])
  const { sorted: sortedHooks, sort: hookSort, toggle: toggleHookSort, set: setHookSort } = useSortableTable(filtered, 'hooks', hookComparators, { key: 'name', dir: 'asc' })
  // Measured overflow state for the hooks table's scroller — gates the pinned
  // Actions column's seam (border + fade). Measured, not breakpoint-inferred:
  // the table overflows whenever its container is narrower than the declared
  // column widths, which a resizable nav rail can cause at any viewport size.
  const [attachHooksScroller, hooksTableEdges, , attachHooksTable] = useScrollEdges<HTMLDivElement>()
  // The scroller's visible width, for the expanded last_error row: the table
  // can be wider than its scroller (sticky Actions column, #4296), and a row
  // that simply spanned the columns would paint its far end under that column
  // and scroll out of view. The row's notice is instead a sticky-left block
  // exactly as wide as the viewport onto the table, so it reads in full at
  // any scroll position.
  const [hooksScrollerWidth, setHooksScrollerWidth] = useState(0)
  const hooksScrollerRo = useRef<ResizeObserver | null>(null)
  const attachHooksScrollerMeasured = useCallback((node: HTMLDivElement | null) => {
    attachHooksScroller(node)
    hooksScrollerRo.current?.disconnect()
    hooksScrollerRo.current = null
    if (!node) return
    setHooksScrollerWidth(node.clientWidth)
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(() => setHooksScrollerWidth(node.clientWidth))
      ro.observe(node)
      hooksScrollerRo.current = ro
    }
  }, [attachHooksScroller])

  // One renderer per fact, shared by the desktop table and the phone list, so the
  // two layouts can never say different things about the same hook.
  const toggleFor = (h: Hook) => (
    <button
      className={`w-9 h-5 rounded-full relative transition-colors cursor-pointer ${h.enabled ? 'bg-accent' : 'bg-border'}`}
      onClick={() => handleToggle(h.id)}
      // "Everything is enabled" and "this never runs on its own" read
      // as a contradiction on the same row. They are both true: the
      // switch is the author's intent, the mark is what the gateway
      // does, and for these triggers the two do not meet yet.
      //
      // In the NAME, not only the `title`: a tooltip reaches a pointer
      // and nothing else, so a keyboard or touch user met an ON switch
      // beside `never fires` with nothing reconciling them. The action
      // stays first, so the control still announces what it does.
      // A switch that is on for a hook that cannot run is described by the
      // row's own sentence, so a screen reader hears why it does not run.
      aria-describedby={deletedOnly(h, bots) ? `hook-scope-${h.id}` : undefined}
      aria-label={!h.enabled ? i18nT('pages.hooksPage.enable_hook')
        : dormantOnNote(h.event)
          ? i18nT('pages.hooksPage.disable_hook_with_note', { note: dormantOnNote(h.event) })
          : i18nT('pages.hooksPage.disable_hook')}
      title={h.enabled ? dormantOnNote(h.event) : undefined}
    >
      <span className={`absolute top-0.5 w-4 h-4 rounded-full bg-white shadow transition-transform ${h.enabled ? 'left-[18px]' : 'left-0.5'}`} />
    </button>
  )
  const eventStyle = (h: Hook) => EVENT_STYLE[h.event] || 'bg-bg-elevated text-muted border-border'
  // On a phone the chip stands alone: its gloss goes to the block's meta line.
  const eventFor = (h: Hook, phone = false) => phone
    ? <span className={twMerge(PHONE_CHIP, eventStyle(h))}>{h.event}</span>
    : <span className="inline-flex flex-col items-start gap-0.5"><span className={`px-1.5 py-[2px] rounded-full text-[11px] font-bold border font-mono ${eventStyle(h)}`}>{h.event}</span>{eventGloss(h.event) && <span className="text-[11px] text-text/80 whitespace-nowrap" data-testid="lane-pill-gloss">{eventGloss(h.event)}</span>}</span>
  const statusFor = (h: Hook, phone = false) => (
    /* The persisted last_error is not tooltip-only: the
        chevron expands it beneath the row as an ErrorNotice
        (the status column is too narrow to hold it inline). */
    /* The mark and the result are different kinds of fact —
        whether anything fires this trigger, and how the last run
        went — so they SHARE the cell rather than replace each
        other. A Tested dormant hook otherwise lost the row's only
        "this never fires on its own" statement for good, and the
        reader was left with a bare OK on a hook nothing runs.
    
        `muted`, not `warn`: amber beside a green OK read as a
        fault, and a designed dormant state is not one. The mark
        is short enough to fit the column, so it carries its own
        decode in `title` rather than sending the reader to the
        panel's "?".
    
        STACKED, not side by side: this table is AUTO layout inside
        an `overflow-x-auto` scroller whose ACTIONS column is `sticky
        right-0`, so a pixel the cell adds is a pixel the sticky column
        takes from LAST RUN rather than one the reader can scroll to.
        Measured at 1440px, the MARK alone takes Status from 67px to
        92px; a Tested dormant row adding its result beside it would
        take more again, and stacking caps the column at the wider of
        the two. The 18px the marks cost overall is given back by
        COMMAND, which truncates with a tooltip. */
    <span className={phone ? "contents" : "inline-flex flex-col items-start gap-0.5"}>
      {dormantMark(h.event) && (
        // The mark WRAPS here rather than widening the column. Marks
        // that state the fact ("not fired yet") are longer than the
        // words they replaced, and on one line they cost 45px -- enough
        // to slide LAST RUN back under the sticky ACTIONS column. Two
        // short lines in a capped badge cost less than the single line
        // did before.
        <Badge
          variant="muted"
          title={dormantHint(h.event)}
          // A `title` reaches a pointer and nothing else. The
          // accessible name carries the whole sentence so a
          // screen reader hears which of the two marks this is
          // and why, while the visible text stays the short
          // mark the column can hold.
          aria-label={`${dormantMark(h.event)} — ${dormantHint(h.event)}`}
          className={phone ? twMerge(PHONE_CHIP, dormantBadgeClass(h.event)) : `text-[11px] leading-[1.15] whitespace-normal max-w-[4.75rem] ${dormantBadgeClass(h.event)}`}
        >{dormantMark(h.event)}</Badge>
      )}
      {/* An em dash reads as "has not run yet", which is the
          wrong story for a row nothing will ever run — so the
          mark stands alone there instead. */}
      {/* A result under `never fires` reads as a contradiction
          until the row says where the run came from: Test is the
          only thing that can have run it. */}
      {h.last_status && dormantMark(h.event) && (
        <span className={phone ? 'inline-flex h-6 items-center text-[11px] text-muted' : 'text-muted text-[11px]'}>{i18nT('pages.hooksPage.via_test')}</span>
      )}
      {!h.last_status
      ? (dormantMark(h.event) ? null : <span className="text-muted italic">—</span>)
      : h.last_status === 'ok' ? <Badge variant="ok" className={phone ? PHONE_CHIP : undefined}>{i18nT('pages.hooksPage.ok')}</Badge>
      : phone && h.last_error ? (
        // On a phone the result chip IS the button that opens the error: one chip,
        // not a chip and a smaller button beside it. The pseudo-element gives it a
        // 44px hit area without making the chip row taller.
        <button
          type="button"
          className={twMerge(PHONE_CHIP, 'relative cursor-pointer before:absolute before:-inset-y-2.5 before:inset-x-0 before:content-[""]', h.last_status === 'error' ? 'bg-danger-subtle text-danger-text' : 'bg-warn-subtle text-warn-text')}
          aria-expanded={openErrorId === h.id}
          aria-label={i18nT('pages.hooksPage.show_last_error', { name: h.name })}
          onClick={() => setOpenErrorId(openErrorId === h.id ? null : h.id)}
        >
          {h.last_status === 'error' ? i18nT('pages.hooksPage.error') : h.last_status}
          <ChevronDown size={12} className={`transition-transform ${openErrorId === h.id ? 'rotate-180' : ''}`} aria-hidden="true" />
        </button>
      )
      : (
        <span className="inline-flex items-center gap-1">
          <Badge variant={h.last_status === 'error' ? 'err' : 'warn'} className={phone ? PHONE_CHIP : undefined}>{h.last_status === 'error' ? i18nT('pages.hooksPage.error') : h.last_status}</Badge>
          {h.last_error && (
            <Btn
              type="button"
              className="px-1 py-0 border-transparent text-muted hover:text-text"
              aria-expanded={openErrorId === h.id}
              aria-label={i18nT('pages.hooksPage.show_last_error', { name: h.name })}
              onClick={() => setOpenErrorId(openErrorId === h.id ? null : h.id)}
            >
              <ChevronDown size={13} className={`transition-transform ${openErrorId === h.id ? 'rotate-180' : ''}`} aria-hidden="true" />
            </Btn>
          )}
        </span>
      )}
    </span>
  )
  const lastRunFor = (h: Hook) => (
    <>
      {!h.last_run && dormantMark(h.event)
        ? <span className="italic">—</span>
        : timeAgo(h.last_run)}
    </>
  )

  const stats = [
    { label: i18nT('pages.hooksPage.total'), value: hooks.length, accent: true },
    { label: i18nT('pages.hooksPage.enabled'), value: enabled, accent: false },
    { label: i18nT('pages.hooksPage.total_runs'), value: totalRuns, accent: false },
    { label: i18nT('pages.hooksPage.errors'), value: lastErr, accent: false },
  ]

  if (loading) return <div className="p-6 text-muted">{i18nT('pages.hooksPage.loading')}</div>

  const content = (
    <>
      {hooksUnknown ? null : phone ? (
        // One compact strip on a phone: the four counters as label over number, so they
        // cost one line of the screen instead of four cards. Four equal columns 12px
        // apart; below 380px two by two, where four would bring a label within 12px
        // of the next one.
        <dl className="mb-3 grid grid-cols-2 gap-3 rounded-lg border border-border bg-card p-3 min-[380px]:grid-cols-4" data-testid="hooks-phone-stats">
          {stats.map(s => (
            <div key={s.label} className="min-w-0">
              <dt className="truncate text-[12px] leading-4 text-muted" title={s.label}>{s.label}</dt>
              <dd className={`m-0 text-[15px] font-semibold leading-[22px] ${s.accent ? 'text-accent' : 'text-text'}`}>{fmtNumber(s.value)}</dd>
            </div>
          ))}
        </dl>
      ) : (
      <div className="grid gap-3.5 grid-cols-[repeat(auto-fit,minmax(150px,1fr))] mb-6">
        {stats.map((s, i) => (
          <StatCard key={s.label} label={s.label} value={fmtNumber(s.value)} delay={i * 60} accent={s.accent} />
        ))}
        </div>
      )}

        {(error || mutError) && (
          <div className="mb-4 flex items-start gap-2 animate-rise">
            {/* No hand-off while a HookForm is open (`creating` / `editing`) —
                its fields are unsaved. With no form open the failures here are
                the hooks read or an action on an already-saved hook. A failed
                READ's notice closes for this page view; Retry stays beside it
                with one line that names what failed; a failed action's notice closes and has no Retry — so the
                row never holds more than two controls (max-two-buttons-per-row). */}
            <ErrorNotice
              message={hooksNotice}
              onDismiss={error && open('hooks', hooksErrAt) ? closer('hooks', hooksErrAt) : shownUpdate ? () => dropUpdateError(shownUpdate) : () => { createMut.reset(); deleteMut.reset(); toggleMut.reset(); testMut.reset() }}
              askAgent={handoffSafe}
              className="flex-1"
              testId="hooks-error"
            />
            {error && !open('hooks', hooksErrAt) && !mutError && closedReason(i18nT('pages.hooksPage.failed_to_load', { section: i18nT('pages.hooksPage.hooks') }), 'blocking')}
            {hooksErr && <HiddenWhileWaiting message={hooksNotice}><Btn onClick={() => refresh()} className={`shrink-0 ${phone ? PHONE_CONTROL : ''}`}>{i18nT('pages.hooksPage.retry')}</Btn></HiddenWhileWaiting>}
          </div>
        )}

        {/* The board's lane names are only for the phone list's words; without them a
            lane hook shows its matcher as written, and this says why. */}
        {phone && hasLaneHook && laneErr && open('lanes', laneErrAt) && (
          <div className="mb-4 flex items-start gap-2" data-testid="lane-names-error">
            <ErrorNotice
              title={i18nT('pages.hooksPage.lane_names_failed')}
              message={laneNotice}
              askAgent={handoffSafe}
              onDismiss={closer('lanes', laneErrAt)}
              className="flex-1"
            />
            <HiddenWhileWaiting message={laneNotice}><Btn onClick={() => refetchLanes()} className={`shrink-0 ${PHONE_CONTROL}`}>{i18nT('pages.hooksPage.retry')}</Btn></HiddenWhileWaiting>
          </div>
        )}

        {rosterErr && rosterErrClosed !== rosterErrAt && (
          // Partial impact: hooks still list and run; only the bot picker and the
          // bot names wait for the roster.
          <div className="mb-4 flex items-start gap-2" data-testid="hooks-roster-error">
            <ErrorNotice
              title={i18nT('pages.hooksPage.failed_to_load', { section: i18nT('nav.crew_members') })}
              impact="partial"
              message={rosterNotice}
              askAgent={handoffSafe}
              onDismiss={() => setRosterErrClosed(rosterErrAt)}
              className="flex-1"
            />
            <HiddenWhileWaiting message={rosterNotice}><Btn onClick={() => { void refetchRoster() }} className="shrink-0">{i18nT('pages.hooksPage.retry')}</Btn></HiddenWhileWaiting>
          </div>
        )}

        {creating ? (
          <HookForm bots={bots} onSave={handleCreate} onCancel={() => setCreating(false)} />
        ) : (
          <div className={`flex items-center gap-2 ${phone ? 'mb-3' : 'mb-4'}`}>
            <SendBtn className={phone ? PHONE_CONTROL : undefined} onClick={() => openEditor(null)}>{i18nT('pages.hooksPage.new_hook')}</SendBtn>
          </div>
        )}

        {editing && (() => {
          const h = hooks.find(x => x.id === editing) ?? (kept?.id === editing ? kept : undefined)
          return h ? <HookForm key={h.id} hook={h} bots={bots} focusScope={editFocusScope} saving={updating.has(h.id)} onSave={data => handleUpdate(h.id, data)} onCancel={() => { closeForm(h.id); setEditing(null) }} onChecking={(ticket, busy, sent) => onChecking(h.id, ticket, busy, sent)} /> : null
        })()}

        <Card>
          <CardTitle>{i18nT('pages.hooksPage.hooks')} <InfoTip text={i18nT('pages.hooksPage.hooks_run_shell_commands_on_chat_events_agentspa')} /></CardTitle>
          {/* On a phone the sort pair moves under the filter when the filter would be
              left too narrow to show its placeholder, as on a 360px screen. */}
          {!hooksUnknown && <div className={phone ? 'flex flex-wrap items-center gap-2' : 'mb-3'}>
            <SearchInput className={phone ? `min-w-[128px] flex-1 [&>input]:h-11 [&>input]:text-sm` : ''} placeholder={i18nT('pages.hooksPage.filter_hooks')} value={filter} onChange={e => setFilter(e.target.value)} />
            {phone && hooks.length > 0 && <HooksPhoneSort sort={hookSort} onChange={setHookSort} />}
          </div>}
          {hooksUnknown ? null : hooks.length === 0 ? (
            <EmptyState icon={<Anchor className="lucide-inline" />} title={i18nT('pages.hooksPage.no_hooks_yet')} subtitle={i18nT('pages.hooksPage.create_a_hook_to_run_scripts_on_chat_events')} />
          ) : phone ? (
            <>
              {filtered.length === 0 ? (
                <p className="text-muted italic py-3.5 text-sm">{i18nT('pages.hooksPage.no_matching_hooks')}</p>
              ) : (
                <HooksPhoneList
                  hooks={sortedHooks}
                  toggleFor={toggleFor}
                  eventFor={h => eventFor(h, true)}
                  matcherFor={h => laneWords(h, laneNames) ?? h.matcher}
                  // A hook with no run and no mark has no status to show.
                  statusFor={h => (h.last_status || dormantMark(h.event) ? statusFor(h, true) : null)}
                  lastRunFor={lastRunFor}
                  errorFor={h => openErrorId === h.id && h.last_error ? <ErrorNotice message={h.last_error} askAgent={handoffSafe} /> : null}
                  onTest={handleTest}
                  testPending={testMut.isPending}
                  onEdit={id => openEditor(id)}
                  armedId={confirmDeleteId}
                  isDeleting={isDeleting}
                  onArmDelete={armDelete}
                  onConfirmDelete={id => { void confirmDelete(id) }}
                  // Where the hook runs, under its name; a deleted bot's line opens the editor.
                  scopeFor={h => (deletedOnly(h, bots) ? scopeFix(h) : scopeLabel(h, bots))}
                  scopeId={h => `hook-scope-${h.id}`}
                  scopeMuted={h => !scoped(h)}
                  rowMuted={h => !runs(h)}
                />
              )}
            </>
          ) : (
            <div ref={attachHooksScrollerMeasured} className="overflow-x-auto">
              {/* This table is AUTO layout (`w-full border-collapse`, no
                  table-fixed), so column edges depend on content and a
                  wrapper-anchored cue cannot know where the pinned column
                  starts. The seam therefore lives INSIDE the pinned cells —
                  but NOT as a cell border: under Preflight's
                  `border-collapse: collapse` a cell border belongs to the
                  collapsed table grid and paints at the cell's LAYOUT slot,
                  so it stays behind while the sticky cell travels. It is a
                  1px child div instead (`left-0 w-px bg-border`), which the
                  sticky cell carries, painted alongside a `right-full`
                  gradient child hanging just left of it — both gated on the
                  measured overflow flag, so a table that fits renders
                  neither. Same treatment as the Schedule jobs table. The
                  table itself is the observed content node: auto layout means
                  the ROWS set scrollWidth, which the scroller's own box never
                  reports. */}
              <table ref={attachHooksTable} className="w-full border-collapse table-striped">
                <thead>
                  <tr>
                    <th aria-label={i18nT('pages.hooksPage.enabled')} className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium w-[52px]"></th>
                    <SortableHeader label={i18nT('pages.hooksPage.name')} sortKey="name" sort={hookSort} onToggle={toggleHookSort} className="w-[120px]" />
                    <SortableHeader label={i18nT('pages.hooksPage.event')} sortKey="event" sort={hookSort} onToggle={toggleHookSort} className="w-[130px]" />
                    {/* 160px, not 200: the six long event names widen EVENT and STATUS
                        by 32px between them, which pushed this AUTO-layout table 18px
                        past its scroller and slid LAST RUN under the `sticky right-0`
                        ACTIONS column, unreadable as "1m ag…". COMMAND gives the room
                        back because it is the only column that already truncates with
                        its full text in a tip, so nothing here becomes unrecoverable. The capture asserts the
                        overlap is zero, which is what caught 176px being 1px short on a
                        row whose Status holds both a mark and a result. */}
                    <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium min-w-[160px]">{i18nT('pages.hooksPage.command')}</th>
                    <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium w-[120px]">{i18nT('pages.hooksPage.matcher')}</th>
                    <th className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium w-[140px]">{i18nT('pages.hooksPage.scope_runs_in')}</th>
                    <SortableHeader label={i18nT('pages.hooksPage.runs')} sortKey="runs" sort={hookSort} onToggle={toggleHookSort} className="w-[60px]" />
                    <SortableHeader label={i18nT('pages.hooksPage.status')} sortKey="status" sort={hookSort} onToggle={toggleHookSort} className="w-[80px]" />
                    <SortableHeader label={i18nT('pages.hooksPage.last_run')} sortKey="lastRun" sort={hookSort} onToggle={toggleHookSort} className="w-[90px]" />
                    {/* Pinned sticky-right per #4296. No width hint: under auto
                        table layout a specified width is only a preferred width
                        — the nowrap content's minimum still wins when larger —
                        and this cell's widest state (the armed "Delete?" label)
                        varies by locale, so a hint is either redundant or
                        overridden. */}
                    <th className="sticky right-0 bg-card text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium">
                      {hooksTableEdges.right && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
                      {hooksTableEdges.right && <div aria-hidden="true" className="pointer-events-none absolute right-full top-0 bottom-0 w-6 bg-gradient-to-l from-card to-transparent" />}
                      {i18nT('pages.hooksPage.actions')}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.length === 0 ? (
                    <tr><td colSpan={10} className="text-muted italic px-2.5 py-3.5 text-sm">{i18nT('pages.hooksPage.no_matching_hooks')}</td></tr>
                  ) : sortedHooks.map((h, i) => (
                    // Named by the hook: every row has the same switch and menu, and the
                    // name is what tells the rows apart for a guide or a screen reader.
                    <Fragment key={h.id}>
                    <tr className="group/hookrow hover:bg-bg-hover transition-colors" aria-labelledby={`hook-name-${h.id}`}>
                      <td className={rowCell(runs(h))}>{toggleFor(h)}</td>
                      <td className={rowCell(runs(h), 'text-sm font-medium text-text')} id={`hook-name-${h.id}`}>{h.name}</td>
                      {/* The gloss STACKS under the pill rather than sitting beside it.
                          This table is auto-layout inside an overflow-x scroller whose
                          ACTIONS column is `sticky right-0`, so a cell's min-content is
                          width the sticky column can take from a neighbour: side by side,
                          pill + gloss on one unbreakable line makes this column's
                          min-content their SUM and the sticky cell lands on LAST RUN.
                          Stacked, it is max(pill, gloss) instead. Same idiom the Status
                          cell already uses for its mark and result. */}
                      <td className={rowCell(runs(h), 'text-sm')}>{eventFor(h)}</td>
                      {/* 280px plus the cell's 20px padding caps this column at 300px. */}
                      <td className={rowCell(runs(h), 'text-sm font-mono text-text/80')}>{h.command ? <TruncatedText full={h.command} className="block max-w-[280px]" /> : null}</td>
                      <td className={rowCell(runs(h), 'text-sm text-muted')}>{h.matcher ? h.matcher : <span className="italic">—</span>}</td>
                      {/* Wrapped, never cut: which chats a guard covers is the fact a
                          reader checks, and a cut path hides the folder it names. */}
                      <td className={rowCell(runs(h), `text-sm whitespace-normal break-words min-w-[160px] max-w-[160px]${scoped(h) ? '' : ' text-muted'}`)} id={`hook-scope-${h.id}`} data-testid="hook-scope">{deletedOnly(h, bots) ? scopeFix(h) : pathBreaks(scopeLabel(h, bots))}</td>
                      <td className={rowCell(runs(h), 'text-sm font-mono')}>{h.run_count}</td>
                      <td className={rowCell(runs(h), 'text-sm')}>{statusFor(h)}</td>
                      {/* `timeAgo(0)` is the word "never", which one column from a
                          `never fires` badge reads as the same fact twice — and it is
                          not: one is "no run recorded", the other "no event fires
                          this". An em dash for a dormant row that has not run says
                          the first without borrowing the second's word. */}
                      <td className={rowCell(runs(h), 'text-sm text-muted')}>{lastRunFor(h)}</td>
                      {/* Pinned like the header cell, on an OPAQUE `bg-card`.
                          The row states live on the <tr>, which the opaque base
                          would hide, so the overlay re-applies them: even rows
                          mirror `.table-striped`'s translucent `--card-hl` zebra
                          (which outranks the row's hover utility by specificity,
                          so hover is deliberately NOT mirrored there), odd rows
                          mirror the hover tint via the named row group. No
                          aria-label: the header already names the column, and a
                          cell label would triple-name the ⋯ trigger for screen
                          readers. */}
                      <td className="sticky right-0 bg-card px-2.5 py-2 border-b border-border text-sm whitespace-nowrap">
                        <div aria-hidden className={`absolute inset-0 -z-10 transition-colors ${i % 2 === 1 ? 'bg-[var(--card-hl)]' : 'group-hover/hookrow:bg-bg-hover'}`} />
                        {hooksTableEdges.right && <div aria-hidden="true" className="pointer-events-none absolute left-0 top-0 bottom-0 w-px bg-border" />}
                        {/* The fade must ramp toward the surface it abuts: on a
                            hovered odd row that is the hover tint, not the card
                            (even rows keep from-card — zebra outranks the row's
                            hover utility, so their surface never changes). */}
                        {hooksTableEdges.right && <div aria-hidden="true" className={`pointer-events-none absolute right-full top-0 bottom-0 w-6 bg-gradient-to-l from-card to-transparent ${i % 2 === 1 ? '' : 'group-hover/hookrow:from-bg-hover'}`} />}
                        {/* Two controls plus the overflow menu (max-two-buttons-per-row,
                            following CronRowActions). Test stays in the row as the
                            per-glance action; Edit lives in the ⋯ menu. Delete stays a
                            row-level button — its arm→Confirm state needs the button
                            visible, and a menu that closes on select cannot host the
                            armed state. The armed label explains itself IN THE LABEL:
                            the `title` tooltip is hover-only, so on touch it does not
                            exist. The visible text is also the accessible name — no
                            aria-label, which would override the label a sighted user
                            reads (WCAG 2.5.3, Label in Name); the row names the hook. */}
                        <div className="flex items-center gap-1.5">
                          {/* For a row nothing fires, Test is not a rehearsal -- it is
                              the only way the hook runs at all, which a reader who
                              expects a dry run should know BEFORE pressing it. The
                              mark's own hint is already that sentence, so it is
                              reused rather than translated again. `aria-disabled`
                              while a test runs, not `disabled`: the press that started
                              it holds focus here (as Rescan does), and handleTest's
                              in-flight claim keeps a second press inert. */}
                          <Btn aria-disabled={testMut.isPending} aria-busy={testMut.isPending} title={dormantHint(h.event)} onClick={() => handleTest(h.id)} className="bg-accent/10 text-accent border-accent/30 hover:bg-accent/20 aria-disabled:opacity-30 aria-disabled:cursor-not-allowed aria-disabled:hover:bg-accent/10 aria-disabled:active:scale-100">{i18nT('pages.hooksPage.test')}</Btn>
                          {/* While the delete runs: `aria-disabled`, not `disabled`, so the
                              confirming press keeps focus (useArmedDelete ignores a press
                              on a pending row), and a spinner over the hidden label. */}
                          <Btn
                            danger
                            aria-disabled={isDeleting(h.id) || undefined}
                            aria-busy={isDeleting(h.id) || undefined}
                            className="relative aria-disabled:cursor-progress"
                            title={confirmDeleteId === h.id ? i18nT('pages.hooksPage.click_again_to_confirm') : i18nT('pages.hooksPage.delete_hook', { name: h.name })}
                            onClick={() => { if (confirmDeleteId === h.id) void confirmDelete(h.id); else armDelete(h.id) }}
                          >{isDeleting(h.id) && <Loader2 aria-hidden className="absolute inset-0 m-auto lucide-inline motion-safe:animate-spin" />}<span className={isDeleting(h.id) ? 'opacity-0' : undefined}>{confirmDeleteId === h.id ? i18nT('pages.hooksPage.confirm_delete_hook') : i18nT('pages.hooksPage.delete')}</span></Btn>
                          <DropdownMenu>
                            <DropdownMenuTrigger asChild>
                              <Btn
                                className="!px-1.5"
                                aria-label={i18nT('pages.hooksPage.more_actions')}
                                title={i18nT('pages.hooksPage.more_actions')}
                              >
                                <MoreHorizontal size={14} />
                              </Btn>
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="end" className="min-w-[160px]">
                              {/* Test is also in the row; repeated here so the menu is a
                                  complete account of what can be done to the hook. */}
                              <DropdownMenuItem disabled={testMut.isPending} onSelect={() => handleTest(h.id)}>
                                <Play size={13} className="shrink-0 text-accent" />
                                <span>{i18nT('pages.hooksPage.test')}</span>
                              </DropdownMenuItem>
                              <DropdownMenuItem onSelect={() => openEditor(h.id)}>
                                <Pencil size={13} className="shrink-0 text-muted" />
                                <span>{i18nT('pages.hooksPage.edit')}</span>
                              </DropdownMenuItem>
                            </DropdownMenuContent>
                          </DropdownMenu>
                        </div>
                      </td>
                    </tr>
                    {openErrorId === h.id && h.last_error && (
                      <tr>
                        <td colSpan={10} className="p-0 border-b border-border">
                          {/* Sticky-left, scroller-wide: see hooksScrollerWidth. */}
                          <div className="sticky left-0 px-2.5 py-2" style={hooksScrollerWidth ? { width: hooksScrollerWidth } : undefined}>
                            {/* No hand-off while a HookForm is open (`creating` /
                                `editing`) — its fields are unsaved. Otherwise the
                                last_error is persisted server-side; nothing to lose. */}
                            <ErrorNotice message={h.last_error} askAgent={handoffSafe} />
                          </div>
                        </td>
                      </tr>
                    )}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {testResult && (() => {
            const h = hooks.find(x => x.id === testResult.id)
            return (
              <div className="mt-3 bg-bg-elevated border border-border rounded-lg p-4 animate-scale-in">
                <div className="flex items-center gap-3 mb-2">
                  <span className="min-w-0 break-words text-sm font-medium text-text">{i18nT('pages.hooksPage.test_result')}{h ? `: ${h.name}` : ''}</span>
                  <Badge variant={testResult.data.exit_code === 0 ? 'ok' : 'err'}>{testResult.data.exit_code === 0 ? 'OK' : `exit ${testResult.data.exit_code}`}</Badge>
                  <span className="text-[12px] text-muted font-mono">{testResult.data.duration_ms}{i18nT('pages.hooksPage.ms')}</span>
                  <Btn aria-label={i18nT('app.dismiss')} onClick={() => setTestResult(null)} className="ml-auto shrink-0">×</Btn>
                </div>
                {/* No hand-off while a HookForm is open (`creating` / `editing`) —
                    its fields are unsaved. Otherwise the test ran against a saved
                    hook and nothing is lost. */}
                <ErrorNotice variant="inline" message={testResult.data.error} askAgent={handoffSafe} className="mb-1" />
                {testResult.data.stdout && <pre className="whitespace-pre-wrap text-[12px] font-mono text-text/80 bg-bg border border-border rounded-md p-3 max-h-[200px] overflow-auto">{testResult.data.stdout}</pre>}
                {testResult.data.stderr && <pre className="whitespace-pre-wrap text-[12px] font-mono text-warn bg-bg border border-border rounded-md p-3 max-h-[100px] overflow-auto mt-2">{testResult.data.stderr}</pre>}
              </div>
            )
          })()}
          {testError && (() => {
            const h = hooks.find(x => x.id === testError.id)
            return (
              <>
                {/* Same draft decision as the banner: no hand-off while a HookForm
                    (`creating` / `editing`) is open, otherwise safe. */}
                <ErrorNotice
                  title={h ? i18nT('pages.hooksPage.test_failed_for', { name: h.name }) : i18nT('pages.hooksPage.test_failed')}
                  message={testError.message}
                  onDismiss={() => setTestError(null)}
                  askAgent={handoffSafe}
                  className="mt-3 animate-scale-in"
                  testId="hook-test-error"
                />
              </>
            )
          })()}
        </Card>
        {provider.capabilities.hooks && (
        <Card>
          {/* On a phone Rescan moves under the title rather than squeezing both onto two lines. */}
          <CardTitle className={phone ? 'flex-wrap' : undefined}>
            {provider.labels.hooksSection} <InfoTip text={i18nT('pages.hooksPage.read_only_view_of_provider_hooks', { path: provider.labels.configFile || i18nT('pages.hooksPage.config') })} />
            {provider.rescanProviderHooks && (
              // `aria-disabled` while rescanning, not `disabled`: the click that
              // started it holds focus here, and a disabled button would drop
              // that focus to <body>. The claim keeps a second press inert.
              <span className="ml-auto"><Btn onClick={() => { if (rescanClaim.current) return; rescanClaim.current = true; rescanMut.mutate() }} aria-disabled={rescanMut.isPending} aria-busy={rescanMut.isPending}
                className={`${phone ? `${PHONE_CONTROL} whitespace-nowrap` : ''} aria-disabled:opacity-30 aria-disabled:cursor-not-allowed aria-disabled:hover:bg-transparent aria-disabled:hover:border-border aria-disabled:active:scale-100`}>{i18nT('pages.hooksPage.rescan')}</Btn></span>
            )}
          </CardTitle>
          {rescanMut.data === true && open('rescan', rescanMut.submittedAt) && (
            <p role="status" className="mb-3 flex items-center gap-2 text-[12px] text-muted" data-testid="rescan-done">
              {i18nT('pages.hooksPage.rescan_done')}
              <Btn aria-label={i18nT('app.dismiss')} title={i18nT('app.dismiss')} onClick={closer('rescan', rescanMut.submittedAt)} className={`shrink-0 justify-center border-transparent ${phone ? `${PHONE_CONTROL} w-11 !px-0` : 'px-1.5 py-0'}`}>×</Btn>
            </p>
          )}
          {rescanMut.data === false && open('rescan', rescanMut.submittedAt) && <ErrorNotice variant="inline" message={i18nT('pages.hooksPage.rescan_not_applied')} askAgent={handoffSafe} onDismiss={closer('rescan', rescanMut.submittedAt)} className="mb-3" testId="rescan-not-applied" />}
          {rescanMut.error && open('rescan', rescanMut.submittedAt) && <ErrorNotice title={i18nT('pages.hooksPage.rescan_failed')} message={rescanMut.error.message} askAgent={handoffSafe} onDismiss={closer('rescan', rescanMut.submittedAt)} className="mb-3" testId="rescan-failed" />}
          {rejectedDir && (
            <ErrorNotice
              title={i18nT('pages.hooksPage.hooks_folder_not_used', { path: rejectedDir.path })}
              message={rejectedDir.code === 'parent_segment'
                ? i18nT('pages.hooksPage.hooks_folder_parent_segment', { folder: rejectedDir.readFrom })
                : i18nT('pages.hooksPage.hooks_folder_other_reason', { folder: rejectedDir.readFrom, reason: rejectedDir.reason })}
              askAgent={handoffSafe}
              className="mb-3"
              testId="hooks-folder-not-used"
            />
          )}
          {/* The unsent-hooks read is its own request. When only it fails, the
              sent hooks below still render, so its notice sits above them rather
              than replacing the table; an empty list would read as "everything
              was sent". Same draft rule as the notice below. */}
          {!providerHookErr && unsentHookErr && (
            <div className="flex items-start gap-2 mb-3" data-testid="unsent-hooks-error">
              <ErrorNotice
                title={i18nT('pages.hooksPage.failed_to_load_unsent')}
                message={unsentNotice}
                askAgent={handoffSafe}
                onDismiss={closer('unsent', unsentHookErrAt)}
                className="flex-1"
              />
              {!open('unsent', unsentHookErrAt) && closedReason(i18nT('pages.hooksPage.failed_to_load_unsent'), 'partial')}
              <HiddenWhileWaiting message={unsentNotice}><Btn onClick={() => { void refetchProviderCard() }} className={`shrink-0 ${phone ? PHONE_CONTROL : ''}`}>{i18nT('pages.hooksPage.retry')}</Btn></HiddenWhileWaiting>
            </div>
          )}
          {providerHookErr ? (
            <div className="flex items-start gap-2">
              {/* A read failure dressed as an empty state hid the cause. No
                  hand-off while a HookForm (`creating` / `editing`) is open;
                  otherwise this read-only view holds nothing to lose. */}
              <ErrorNotice
                title={i18nT('pages.hooksPage.failed_to_load', { section: provider.labels.hooksSection })}
                message={providerNotice}
                askAgent={handoffSafe}
                onDismiss={closer('provider', providerHookErrAt)}
                className="flex-1"
              />
              {!open('provider', providerHookErrAt) && closedReason(i18nT('pages.hooksPage.failed_to_load', { section: provider.labels.hooksSection }), 'partial')}
              <HiddenWhileWaiting message={providerNotice}><Btn onClick={() => { void refetchProviderCard() }} className={`shrink-0 ${phone ? PHONE_CONTROL : ''}`}>{i18nT('pages.hooksPage.retry')}</Btn></HiddenWhileWaiting>
            </div>
          ) : phone && (Object.values(providerHooks).some(entries => entries.length > 0) || unsentHooks.length > 0) ? (
            // On a phone the read-only table's 700px of columns become one stacked block
            // per hook, with the table's own header words: no sideways scroll.
            <ul className="m-0 list-none divide-y divide-border p-0" data-testid="provider-hooks-phone-list">
              {(() => {
                let order = 0
                return Object.entries(providerHooks).sort(([a], [b]) => (EVENT_ORDER[normalizeEvent(a)] ?? 999) - (EVENT_ORDER[normalizeEvent(b)] ?? 999)).flatMap(([event, entries]) =>
                  entries.map((entry, i) => {
                    order++
                    return (
                      <li key={`${event}-${i}`} className="flex flex-col gap-1.5 py-3 text-sm">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-[12px] text-muted">{order}</span>
                          <Badge variant={EVENT_BADGE[normalizeEvent(event)] || 'warn'}>{normalizeEvent(event)}</Badge>
                          {entry.source === 'bundled' ? <span className="inline-flex items-center gap-1"><Lock className="w-3 h-3 text-muted" /><Badge variant="ok">{i18nT('pages.hooksPage.bundled')}</Badge></span> : <Badge variant="warn">{i18nT('pages.hooksPage.user')}</Badge>}
                        </div>
                        <PhoneFact label={i18nT('pages.hooksPage.matcher')}>{entry.matcher ? <span className="text-muted">{entry.matcher}</span> : <span className="italic text-muted">—</span>}</PhoneFact>
                        {entry.command && <div className="whitespace-pre-wrap font-mono text-[12px] text-text/80 [overflow-wrap:anywhere]">{entry.command}</div>}
                      </li>
                    )
                  }),
                )
              })()}
              {unsentHooks.map((u, i) => {
                const reason = unsentReason(u.reason)
                return (
                  <li key={`unsent-${i}`} data-testid="unsent-hook-row" className="flex flex-col gap-1.5 py-3 text-sm">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant="muted">{u.trigger}</Badge>
                      <Badge variant="warn">{i18nT('pages.hooksPage.user')}</Badge>
                      <Badge variant="muted" title={reason} aria-label={i18nT('pages.hooksPage.stored_only_reason', { reason })} className="bg-transparent border border-dashed border-border">{i18nT('pages.hooksPage.stored_only')}</Badge>
                    </div>
                    <PhoneFact label={i18nT('pages.hooksPage.matcher')}>{u.matcher ? <span className="text-muted">{u.matcher}</span> : <span className="italic text-muted">—</span>}</PhoneFact>
                    {u.command && <div className="whitespace-pre-wrap font-mono text-[12px] text-text/80 [overflow-wrap:anywhere]">{u.command}</div>}
                    <div className="text-[11px] text-muted">{reason}</div>
                  </li>
                )
              })}
            </ul>
          ) : Object.values(providerHooks).some(entries => entries.length > 0) || unsentHooks.length > 0 ? (
            // Focusable, named scrollport. This table is read-only — no cell holds
            // a control; a command line is a tab stop only so its tip opens, and a
            // row with no command has none — and its columns reserve 700px, so at phone width
            // ~412px of the Command column is clipped and can only be reached by
            // scrolling. Two separate problems, and the tabIndex is not the whole
            // fix for either:
            //   Reach. Chromium >=130 already focuses a scroller that has no
            //   focusable children, so Chrome alone is fine. That behaviour came
            //   through blink-dev and no other engine has shipped it, and the
            //   accessibility rule engines (axe scrollable-region-focusable, IBM,
            //   BrowserStack) still require the explicit stop, so we keep it.
            //   Name. Even where the scroller IS auto-focused, it lands focus on
            //   an anonymous <div>. role + aria-label are what stop it announcing
            //   as nothing in particular, in every engine including Chrome.
            // Do NOT copy this onto the hooks table above. Its rows hold tabbable
            // controls, which is exactly the case Chromium excludes and where
            // focus already arrives via the control; a stop there would insert a
            // redundant Tab press between every row.
            <div
              className="overflow-x-auto"
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the tab stop IS the a11y fix, per the note above: a scrollport whose content holds no focusable child is unreachable by keyboard in every engine but Chromium >=130, and axe/IBM still require the explicit stop. `role="region"` + `aria-label` are what keep it from announcing as an anonymous div.
              tabIndex={0}
              role="region"
              aria-label={provider.labels.hooksSection}
            >
              <table className="w-full border-collapse table-striped">
                <thead>
                  <tr>
                    {[{ h: '#', w: 'w-[40px]' }, { h: i18nT('pages.hooksPage.event'), w: 'w-[150px]' }, { h: i18nT('pages.hooksPage.source'), w: 'w-[90px]' }, { h: i18nT('pages.hooksPage.matcher'), w: 'w-[120px]' }, { h: i18nT('pages.hooksPage.command'), w: 'min-w-[300px]' }].map(c => (
                      <th key={c.h} className={`text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium ${c.w}`}>{c.h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {(() => {
                    let order = 0
                    return Object.entries(providerHooks).sort(([a], [b]) => (EVENT_ORDER[normalizeEvent(a)] ?? 999) - (EVENT_ORDER[normalizeEvent(b)] ?? 999)).map(([event, entries]) =>
                      entries.map((entry, i) => {
                        order++
                        return (
                          <tr key={`${event}-${i}`} className={`hover:bg-bg-hover transition-colors ${entry.source === 'bundled' ? 'bg-bg-elevated/50' : ''}`}>
                            <td className="px-2.5 py-2 border-b border-border text-[12px] text-muted font-mono">{order}</td>
                            <td className="px-2.5 py-2 border-b border-border text-sm"><Badge variant={EVENT_BADGE[normalizeEvent(event)] || 'warn'}>{normalizeEvent(event)}</Badge></td>
                            <td className="px-2.5 py-2 border-b border-border text-sm">{entry.source === 'bundled' ? <span className="inline-flex items-center gap-1"><Lock className="w-3 h-3 text-muted" /><Badge variant="ok">{i18nT('pages.hooksPage.bundled')}</Badge></span> : <Badge variant="warn">{i18nT('pages.hooksPage.user')}</Badge>}</td>
                            <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{entry.matcher ? entry.matcher : <span className="italic">—</span>}</td>
                            <td className="px-2.5 py-2 border-b border-border text-sm font-mono text-text/80">{entry.command ? <TruncatedText full={entry.command} className="block max-w-[400px]" /> : null}</td>
                          </tr>
                        )
                      })
                    )
                  })()}
                  {/* Hooks the user wrote that the provider was never handed. Same
                      columns, after the ones it was, so a reader looking for their
                      hook finds it in the list they expected. No order number: it
                      holds no place in the provider's list. The mark is the Hooks
                      table's own `never fires` pill, with the reason in place of
                      that table's "only Test runs it" -- here nothing runs it. The
                      reason is also visible text under the command, because a
                      `title` reaches a pointer and nothing else. */}
                  {unsentHooks.map((u, i) => {
                    const reason = unsentReason(u.reason)
                    return (
                      <tr key={`unsent-${i}`} data-testid="unsent-hook-row" className="hover:bg-bg-hover transition-colors">
                        <td className="px-2.5 py-2 border-b border-border text-[12px] text-muted font-mono"><span className="italic">—</span></td>
                        <td className="px-2.5 py-2 border-b border-border text-sm"><Badge variant="muted">{u.trigger}</Badge></td>
                        <td className="px-2.5 py-2 border-b border-border text-sm">
                          <span className="inline-flex flex-col items-start gap-0.5">
                            <Badge variant="warn">{i18nT('pages.hooksPage.user')}</Badge>
                            <Badge
                              variant="muted"
                              title={reason}
                              aria-label={i18nT('pages.hooksPage.stored_only_reason', { reason })}
                              className="whitespace-normal text-[11px] leading-[1.15] max-w-[4.75rem] bg-transparent border border-dashed border-border"
                            >{i18nT('pages.hooksPage.stored_only')}</Badge>
                          </span>
                        </td>
                        <td className="px-2.5 py-2 border-b border-border text-sm text-muted">{u.matcher ? u.matcher : <span className="italic">—</span>}</td>
                        <td className="px-2.5 py-2 border-b border-border text-sm">
                          {u.command ? <TruncatedText full={u.command} className="block max-w-[400px] font-mono text-text/80" /> : null}
                          <div className="text-[11px] text-muted mt-0.5">{reason}</div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          ) : unsentHookErr ? null : (
            // A failed unsent read leaves the list unknown: its notice above says so,
            // and "none configured" would claim what nobody read.
            phone ? (
              // On a phone the empty state is one line of text, not a tall card.
              <div className="text-[13px] text-muted" data-testid="empty-state">
                <div className="font-medium">{i18nT('pages.hooksPage.none_configured', { section: provider.labels.hooksSection })}</div>
              </div>
            ) : (
            <EmptyState icon={<Link2 className="lucide-inline" />} title={i18nT('pages.hooksPage.none_configured', { section: provider.labels.hooksSection })} />
            )
          )}
        </Card>
        )}
      </>
  )

  if (embedded) return content

  return (
    <>
      <PageHeader title={i18nT('pages.hooksPage.hooks')} subtitle={i18nT('pages.hooksPage.shell_commands_that_run_automatically_on_agent_e')} />
      <div className="px-4 md:px-6 pb-8 overflow-y-auto flex-1 min-h-0">
        {content}
      </div>
    </>
  )
}
