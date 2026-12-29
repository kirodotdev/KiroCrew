import { sliceCodePoints } from '../../../utils/codePoints'
import { createElement, useMemo } from 'react'
import { selectPersonSlots } from '../../../store/dashboardSlice'
import { MessageSquare, Clock } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import i18next from 'i18next'

import { api } from '../../../api/client'
import { useSimplifiedToolNames } from '../../../hooks/useSimplifiedToolNames'
import { useAppDispatch, useAppSelector, useAppStore } from '../../../store'
import { selectSlotsWithLiveLastTs } from '../../../store/slotLastTs'
import { resumeFromHistory, selectSlotStreamState, switchSlot } from '../../../store/chatSlice'
import { createChatForView, reportCreateFailure, showCreatedChat } from '../../../lib/createdChatView'
import { useAskingNavigate } from '../../NavigationLeaveGuard'
import { focusComposerForOpenedSession, focusComposerForResumedSession } from '../../../pages/chat/composerFocus'
import type { ChatSlot, ChatFolder, CronJob } from '../../../types'
import type { Result, ResourceProvider } from '../types'
import { toolStatusLabel, type ToolStatusDetail } from '../../../utils/toolStatusLabel'

import { i18nT } from '../../../i18n/t'
import { isBackendPlaceholderTitle, sessionDisplayTitle } from '../../../utils/sessionDisplayTitle'
import { fmtDateFields, fmtRelative, toDate } from '../../../i18n/format'
import { slotRecency } from '../slotRecency'

/**
 * Recents / quick-switcher — the unscoped empty-query default view. Unlike
 * the Sessions tab (content search, min 2 chars,
 * empty-returns-nothing), this assembles three grouped buckets so opening the
 * palette with nothing typed reads like a switcher, and it's obvious whether a
 * row is live vs archived:
 *
 *   • Current  — live open dashboard slots (redux), current first then MRU,
 *                with a status dot (needs-approval / running / unread / current).
 *                Enter switches to the slot.
 *   • Planned  — scheduled cron jobs that surface as sessions, by next run.
 *                Enter opens the Schedule page.
 *   • Older    — archived history (`/api/sessions`), deduped against live slots,
 *                faded, day-bucketed (Today / Yesterday / Earlier). Enter
 *                resumes the archived session.
 *
 * It is NOT registered as a tab; the palette uses it only for the unscoped
 * empty state. The `groupLabel` on each Result drives the section headers.
 */

const RECENTS_STALE_MS = 10_000
const HISTORY_LIMIT = 20
const PLANNED_LIMIT = 6

export interface HistorySession {
  key: string
  title?: string
  agent?: string
  modified?: number
  folder_id?: string
  preview?: string
}
interface HistoryResponse {
  sessions?: HistorySession[]
}

/** True when the slot still carries the backend's synthetic placeholder title.
 * Exact match on both ellipsis spellings — a prefix test would misclassify
 * user-named sessions like "New Session Planning". */
export function hasPlaceholderTitle(s: ChatSlot): boolean {
  return isBackendPlaceholderTitle(s.title || '')
}

/** An empty untitled slot: placeholder title AND no messages yet. Only these
 * double as the "+ New Session…" create affordance — an untitled slot that
 * already carries messages is a real conversation and renders as a normal
 * row. */
export function isEmptyNewSlot(s: ChatSlot): boolean {
  return hasPlaceholderTitle(s) && (s.messages ?? 0) === 0
}

/** Order live slots (empty-new first, then pure recency) and keep at most ONE
 * empty-new slot, the most recent, so the palette never shows duplicate
 * "+ New Session…" rows when several empty chats are open.
 *
 * Pinning deliberately does NOT float a slot here, and that is the difference
 * between this surface and the sidebar. A pin says "keep this reachable", which is
 * an ordering instruction to a list the user browses; this list answers "what was
 * I just in", and a pin from last week floating above today's work makes the
 * switcher open on the one thing the reader cannot have meant. The pin still
 * RENDERS on the row, so nothing about the mark is lost — only its claim on the
 * top of a recency list. */
export function prepareCurrentSlots(slots: ChatSlot[]): {
  ordered: ChatSlot[]
  hasEmptyNew: boolean
} {
  const sorted = [...slots].sort((a, b) => {
    const na = isEmptyNewSlot(a) ? 0 : 1
    const nb = isEmptyNewSlot(b) ? 0 : 1
    if (na !== nb) return na - nb
    return recencyEpoch(b) - recencyEpoch(a)
  })
  let hasEmptyNew = false
  const ordered = sorted.filter((s) => {
    if (!isEmptyNewSlot(s)) return true
    if (hasEmptyNew) return false
    hasEmptyNew = true
    return true
  })
  return { ordered, hasEmptyNew }
}

/** History rows worth showing: drop sessions that never got past creation —
 * placeholder/blank title AND no preview. They resume into an empty session
 * and render as dead "New Session…" rows in the Older group. */
export function shouldShowHistorySession(s: HistorySession): boolean {
  const t = (s.title || '').trim()
  const placeholder = !t || isBackendPlaceholderTitle(t)
  return !placeholder || Boolean((s.preview || '').trim())
}

function sessionIcon() {
  return createElement(MessageSquare, { className: 'lucide-inline' })
}
function plannedIcon() {
  return createElement(Clock, { className: 'lucide-inline' })
}

/** Strip the `dashboard_` prefix so a live slot and its history key compare equal.
 *
 * Exported for test: the Older-group dedupe below hinges on it, and the two key
 * spaces it reconciles are not symmetric. An ordinary dashboard session is
 * `chat-1-1` live and `dashboard_chat-1-1` in the session index, so the prefix
 * must come off. A channel-born session is `slack_<ts>` on BOTH sides (the
 * backend mints the slot key from the channel key, and the history layer folds
 * `:` to `_` to the same string), so it must pass through untouched — stripping
 * or rewriting it would make the two sides unequal and the conversation would
 * render twice, once live and once as a faded archive row. */
export function normalizeKey(key: string): string {
  return key.startsWith('dashboard_') ? key.slice('dashboard_'.length) : key
}

/** Telegram-style relative time: today → "09:46", "yesterday 21:12", weekday
 * this week, short/full date.
 *
 * ChatSidebar.tsx has a parallel implementation that resolves against the host
 * locale rather than the app language.
 *
 * Every branch resolves against the app language (not the browser locale), so
 * a Chinese dashboard on an en-US browser renders localized times/dates; the
 * "Yesterday" literal comes from CLDR. */
function fmtRelativeTime(ts: string | number | undefined): string | undefined {
  if (ts == null) return undefined
  const d = toDate(ts)
  if (!d) return undefined
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const startOfYesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)
  const startOf6DaysAgo = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6)
  // `fmtDateFields`, not `fmtTime`: a style preset cannot be combined with
  // explicit hour/minute components (ECMA-402 CreateDateTimeFormat step 37).
  const time = fmtDateFields(d, { hour: '2-digit', minute: '2-digit' })
  if (d >= startOfToday) return time
  // `fmtRelative` with a whole-day delta yields the locale's own "yesterday".
  if (d >= startOfYesterday) {
    return `${fmtRelative(startOfYesterday, { style: 'long', now: startOfToday.getTime() })} ${time}`
  }
  if (d >= startOf6DaysAgo) return fmtDateFields(d, { weekday: 'short' })
  if (d.getFullYear() === now.getFullYear())
    return fmtDateFields(d, { month: 'short', day: 'numeric' })
  return fmtDateFields(d, { year: 'numeric', month: 'short', day: 'numeric' })
}

/** Recency epoch (ms) for sorting live slots.
 *
 * Activity and message timestamps are independent views of the transcript, so
 * the later parseable value defines recency. Creation time applies only when
 * neither message-derived timestamp parses. Numeric values are epoch seconds. */
export function recencyEpoch(slot: ChatSlot): number {
  return slotRecency(slot).epoch
}

function shortMsg(slot: ChatSlot): string {
  const m = (slot.last_message || slot.prompt_preview || '').replace(/\s+/g, ' ').trim()
  return m.length > 80 ? `${sliceCodePoints(m, 0, 80).trimEnd()}…` : m
}

/**
 * Live status for a slot, mirroring the chat sidebar's row treatment. The
 * agent name and last-message live in dedicated Result fields (top metadata
 * line + line-3 preview); this only decides the status line 3 accent:
 *  - needs-approval → amber "Approve" pill + " <action>"
 *  - running        → accent pulsing dot + "Thinking…", or the chat footer's
 *                     "Compacting…" while the slot's run state is compacting
 *  - your-turn      → last-message preview + right blue dot
 *  - idle           → last-message preview
 */
export function sessionStatus(
  slot: ChatSlot,
  unread: string[],
  statusDetail?: ToolStatusDetail,
  // Defaults to the ChatSettings default (on) so callers that don't care about
  // the preference keep the purpose-first behavior.
  simplifiedToolNames = true,
  // The slot's run state is compacting: the status detail still holds the
  // phase from before the compaction, so only this says one is running.
  compacting = false,
): {
  style?: 'pill' | 'dot'
  colorVar?: string
  pulse?: boolean
  label?: string
  detail?: string
  rightDot?: { colorVar: string }
  subtitle?: string
} {
  if (slot.pending_approval) {
    return {
      style: 'pill',
      colorVar: '--warn',
      label: i18nT('components.commandPalette.providers.recentsProvider.approve'),
      detail: shortMsg(slot) || undefined,
    }
  }
  if (slot.needs_input) {
    // Ranked with the approval pill and above "Thinking…": both are things the
    // user owes the session, and a blocking question card leaves `running` true.
    return {
      style: 'pill',
      colorVar: '--info',
      label: i18nT('components.commandPalette.providers.recentsProvider.answer'),
      detail: shortMsg(slot) || undefined,
    }
  }
  if (slot.running) {
    return {
      style: 'dot',
      colorVar: '--accent',
      pulse: true,
      label: compacting
        ? i18nT('pages.chat.chatFooter.compacting')
        : toolStatusLabel(statusDetail, simplifiedToolNames, i18next.language) ||
          i18nT('components.commandPalette.providers.recentsProvider.thinking'),
    }
  }
  if (unread.includes(slot.key) || slot.waiting_for_input) {
    return { rightDot: { colorVar: '--info' }, subtitle: shortMsg(slot) || undefined }
  }
  return { subtitle: shortMsg(slot) || undefined }
}

/**
 * Live recents provider wired to redux (live slots) + React-Query (history,
 * crons) + the router. Rebuilds when the live slots / active / unread /
 * history-order change so the Current group stays fresh.
 */
export function useRecentsProvider(): ResourceProvider {
  const dispatch = useAppDispatch()
  // A store HANDLE for the current rows' post-switch focus: the palette has
  // closed by the time a `switchSlot` settles, so only the store can still say
  // which slot is active. Read, never subscribed.
  const store = useAppStore()
  const navigate = useNavigate()
  const askingNavigate = useAskingNavigate()
  const queryClient = useQueryClient()
  // The person's list: a Crew Mode root's workers are its side panel's to show.
  const slots = useAppSelector(selectPersonSlots)
  // Every live row, workers included: a worker is left out of Current, and must
  // not come back as an Older history row either.
  const liveSlots = useAppSelector(selectSlotsWithLiveLastTs)
  const unread = useAppSelector((s) => s.dashboard.unreadSlots)
  const slotStatusDetail = useAppSelector((s) => s.chat.slotStatusDetail ?? {})
  const simplifiedToolNames = useSimplifiedToolNames()
  // A joined string, so the selector's result compares by value between renders.
  const compactingKeys = useAppSelector((st) =>
    slots.filter((s) => selectSlotStreamState(st, s.key) === 'compacting').map((s) => s.key).join('\n'),
  )

  return useMemo(() => {
    const { ordered: orderedSlots, hasEmptyNew } = prepareCurrentSlots(slots)
    // Dedupe Older against ALL live slots (not just rendered ones) so a
    // filtered-out empty duplicate can't resurface as a history row.
    const currentKeys = new Set(liveSlots.map((s) => normalizeKey(s.key)))
    const compacting = new Set(compactingKeys.split('\n'))

    return {
      id: 'recents',
      label: i18nT('components.commandPalette.providers.recentsProvider.recent'),
      icon: sessionIcon(),
      async search(): Promise<Result[]> {
        const [hist, crons, foldersResp] = await Promise.all([
          queryClient
            .fetchQuery<HistoryResponse>({
              queryKey: ['palette', 'recents', 'history'],
              // The full inventory this list always read: closed channel conversations
              // and subagent transcripts belong in Older. `/api/sessions` carries no
              // crew signal yet, so a CLOSED Crew Mode worker is still an Older row
              // until the history rows carry one; a live one is dropped above.
              queryFn: () => api.sessions(HISTORY_LIMIT, 0, true),
              staleTime: RECENTS_STALE_MS,
            })
            .catch(() => ({ sessions: [] as HistorySession[] })),
          queryClient
            .fetchQuery<CronJob[] | { jobs?: CronJob[] }>({
              queryKey: ['palette', 'recents', 'crons'],
              queryFn: () => api.crons(),
              staleTime: RECENTS_STALE_MS,
            })
            .catch(() => [] as CronJob[]),
          queryClient
            .fetchQuery<ChatFolder[]>({
              queryKey: ['chat-folders'],
              queryFn: () => api.chatFolders(),
              staleTime: RECENTS_STALE_MS,
            })
            .catch(() => [] as ChatFolder[]),
        ])
        const folders = Array.isArray(foldersResp) ? foldersResp : []
        const folderName = (fid?: string): string | undefined =>
          fid ? folders.find((f) => f.id === fid)?.name : undefined

        // CURRENT — live slots (folder-labeled), ordered by recency.
        const current: Result[] = orderedSlots.map((s) => {
          // Only an EMPTY untitled slot renders as the bare "+ New Session…"
          // create affordance (no agent line, status, preview, or timestamp).
          // An untitled slot that already has messages is a real conversation
          // and keeps its normal row treatment.
          const isNew = isEmptyNewSlot(s)
          const st = isNew ? {} : sessionStatus(s, unread, slotStatusDetail[s.key], simplifiedToolNames, compacting.has(s.key))
          return {
            id: `recents:cur:${s.key}`,
            providerId: 'recents',
            title: sessionDisplayTitle(s),
            subtitle: st.subtitle,
            icon: sessionIcon(),
            score: 0,
            indices: [],
            groupLabel: i18nT('components.commandPalette.providers.recentsProvider.current'),
            statusDot: st.rightDot,
            statusStyle: st.style,
            statusColorVar: st.colorVar,
            statusPulse: st.pulse,
            statusLabel: st.label,
            statusDetail: st.detail,
            pinned: isNew ? undefined : s.pinned || undefined,
            folder: isNew ? undefined : folderName(s.folder_id),
            isNew: isNew || undefined,
            timestamp: isNew ? undefined : fmtRelativeTime(slotRecency(s).timestamp),
            onActivate: () => {
              // The slot is entered at `switchSlot.pending`, synchronously, and the
              // composer's own autofocus skips a same-key open; the composer is
              // focused once the switch has LANDED (#15732), never while the gateway
              // round trip is still in flight -- a caret placed before that would
              // file the keystrokes typed meanwhile under a slot a 404 then evicts.
              const switched = dispatch(switchSlot({ key: s.key, announceOnMissing: true, gesture: true, opensTab: true })).unwrap()
              navigate('/chat')
              focusComposerForOpenedSession(switched, s.key, store)
            },
          }
        })

        // "+ New Session" must ALWAYS be available as a create affordance.
        // When an empty untitled live slot exists it doubles as that row
        // (clicking it lands in the fresh session); otherwise synthesize a
        // create action so the row never disappears with the untitled slot.
        if (!hasEmptyNew) {
          current.unshift({
            id: 'recents:new-session',
            providerId: 'recents',
            title: i18nT('components.commandPalette.providers.recentsProvider.new_session'),
            icon: sessionIcon(),
            score: 0,
            indices: [],
            groupLabel: i18nT('components.commandPalette.providers.recentsProvider.current'),
            isNew: true,
            onActivate: () => {
              // Await the create BEFORE navigating: landing on /chat with no
              // active slot triggers ChatPage's auto-create, which would race
              // this thunk into a duplicate session. A failed create, or one
              // the user moved away from, leaves the user where they are; a
              // failure goes to the shell notice, as the palette has closed.
              void createChatForView(dispatch, store.getState, { defaultFolder: true, crewModeDefault: true, previousProject: true })
                .then((view) => { showCreatedChat(view, askingNavigate) }, (err) => reportCreateFailure(dispatch, err))
            },
          })
        }

        // PLANNED — enabled crons that surface as sessions, soonest first.
        const jobs = (Array.isArray(crons) ? crons : crons?.jobs ?? []) as CronJob[]
        const planned: Result[] = jobs
          .filter((j) => j.enabled && !j.hide_in_chat)
          .sort((a, b) => (a.next_run_ts ?? Infinity) - (b.next_run_ts ?? Infinity))
          .slice(0, PLANNED_LIMIT)
          .map((j) => ({
            id: `recents:plan:${j.id}`,
            providerId: 'recents',
            title: j.name,
            subtitle: j.schedule || j.agent || undefined,
            icon: plannedIcon(),
            score: 0,
            indices: [],
            // NOT localized: `CommandPalette.tsx` compares `groupLabel ===
            // 'Scheduled'` to pick the Clock header icon, so this value is
            // dual-role (copy AND control). Translating it here alone would
            // silently swap the icon for every non-English language. Fixing it
            // needs a `groupKind` discriminant on `Result` — see types.ts.
            groupLabel: 'Scheduled',
            onActivate: () => navigate('/schedule'),
          }))

        // OLDER — archived history not already open, faded, one group
        // ("Older Sessions"), newest first, with a last-message preview.
        // Sessions that never got past creation (placeholder title, no
        // preview) are dropped — they'd render as dead "New Session…" rows.
        const sessions = hist?.sessions ?? []
        const older: Result[] = sessions
          .filter((s) => !currentKeys.has(normalizeKey(s.key)) && shouldShowHistorySession(s))
          .map((s) => ({
            id: `recents:old:${s.key}`,
            providerId: 'recents',
            title: sessionDisplayTitle(s),
            subtitle: s.preview || undefined,
            icon: sessionIcon(),
            score: 0,
            indices: [],
            groupLabel: i18nT('components.commandPalette.providers.recentsProvider.older_sessions'),
            faded: true,
            folder: folderName(s.folder_id),
            timestamp: fmtRelativeTime(s.modified),
            onActivate: () => {
              // Same contract as the sessions provider's openSession: focus once
              // the resume has entered the session, nothing on failure (#15732).
              focusComposerForResumedSession(
                dispatch(resumeFromHistory({ key: s.key, title: s.title || s.key, opensTab: true })).unwrap(),
                store,
              )
              navigate('/chat')
            },
          }))

        return [...current, ...planned, ...older]
      },
    }
  }, [dispatch, store, navigate, askingNavigate, queryClient, slots, liveSlots, unread, slotStatusDetail, simplifiedToolNames, compactingKeys])
}
