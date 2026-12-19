/**
 * The text the transcript's live region should be holding right now.
 *
 * Owns the one decision that makes a chat live region bearable: WHEN to speak.
 * The region itself is in `TranscriptScrollShell`, which is deliberately not the
 * scroller — see the comment on that element for why a virtualized container
 * cannot carry `aria-live` at all.
 *
 * Speaks a reply, or the error a turn ended in, when its settled tail has not
 * been seen before. A tail is not marked seen while a turn runs, so the final
 * row remains new even when it keeps the streaming row's identity. Announcing
 * per flush reads a growing reply repeatedly; announcing a tail already seen
 * reads an old reply back when a turn ends without writing one.
 *
 * A row that arrives already finished has no transition: a Telegram or Discord
 * turn is appended whole, and a turn can fail before it streams. Such a row is
 * spoken when it is a new tail row by identity, and so is a new message above
 * the tail, or a turn's last reply, that a polling host passes, ahead of the
 * tail. The transcript a session shows
 * when its host says it has loaded, or when the reader sends before that, is
 * its baseline and is never spoken, so first load and a session switch stay
 * silent with no clock involved: the gateway's timestamps and the browser's
 * clock are never compared. An empty loaded transcript is a baseline too, so
 * the first message into it is new.
 *
 * The user's own message is spoken too, at the moment it is sent, so a reader
 * hears what went out before the reply comes back. That one is driven by the
 * send itself (`announceSent`, or `announceSentIn` for a send made outside the
 * transcript's composer) rather than by watching the transcript, because a
 * user row at the tail is also what a session that is still running looks
 * like on first load, and only the send knows the row is new.
 *
 * Both are prefixed with the same speaker label the transcript's offscreen
 * headings use, so what is heard matches what H navigation lands on.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { fmtList } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { isInvisibleOnly } from '../utils/invisibleText'
import { isSystemNoticeKind } from '../lib/systemNotice'
import { displayBasename, stripTrailingSeparators } from '../utils/pathBasename'
import { resolveGatewayNotice } from '../pages/chat/gatewayNotice'
import { readPinnedMemoryRef } from '../cards/ConversationCard'
import { pinnedMemoryText } from '../cards/LessonSavedRow'
import type { ChatMessage } from '../types'
import { messageAnnouncementText } from '../utils/messageAnnouncement'
import { extractInlineThinking } from '../app-sdk/protocol/inlineThinking'
import { extractSteeringAcks, parseOptions } from '../app-sdk/protocol'
import { parseGrill } from '../app-sdk/protocol/grillMarker'
import { isNoteRow } from '../lib/noteContract'
import { isStopEvent } from '../lib/stopEvent'
import { resolveInjectCard } from '../pages/chat/RecoveryCard'
import { isEnvelopeRow, isTurnEnd, opensRunTurn, stripAppEnvelope, stripWebhookFrame } from '../pages/chat/groupDisplayItems'

/**
 * How long the region keeps a settled reply before releasing it, in ms.
 *
 * Two pressures set this. It must outlast the moment a screen reader takes the
 * region's new text — that happens on the mutation, so any delay suffices and
 * clearing later cannot cut off speech already under way. And it must be short,
 * because while the text is there it is a SECOND copy of the reply in the DOM,
 * sitting ahead of the whole transcript in browse order. Five seconds is far
 * past any capture latency and over before a reader who has finished listening
 * starts arrowing back through the conversation.
 */
export const ANNOUNCEMENT_HOLD_MS = 5000

/** The tail of the transcript, as much of it as this decision reads. */
export interface AnnouncementTail {
  role?: string
  content?: string
  /** The server timestamp, one of the row's identities (`rowIdentity`). */
  ts?: string
  /** The row's kind (a system notice such as `compaction`), when it has one. */
  kind?: string
  /** Carries the row's identities (`clientTs`, `mid`) and, on some rows, its kind. */
  meta?: Record<string, unknown> | null
}

/**
 * The transcript's last row as the live region should read it. A gateway
 * status row (a timeout, a retry) is drawn from localized copy keyed on its
 * notice token rather than from its English `content`, so its spoken text is
 * that same copy (`resolveGatewayNotice`); a pinned-memory change is drawn from
 * localized copy keyed on its status, and is spoken as that copy too
 * (`pinnedMemoryText`); every other row is passed through.
 */
export function announcementTail(messages: readonly ChatMessage[]): ChatMessage | undefined {
  const index = messages.length - 1
  const last = messages[index]
  if (!last) return undefined
  const notice = resolveGatewayNotice(last, messages, index)
  return notice ? { ...last, content: notice.text } : withPinnedText(last)
}

/** *row* with a pinned-memory change's content in the reader's language; any other row as it is. */
function withPinnedText<T extends { role?: string, content?: string, meta?: Record<string, unknown> | null }>(row: T): T {
  const pinned = readPinnedMemoryRef({ role: row.role ?? '', meta: row.meta ?? undefined } as Pick<ChatMessage, 'role' | 'meta'>)
  return pinned ? { ...row, content: pinnedMemoryText(pinned) } : row
}

/** Ids minted for rows that carry none of their own (`rowIdentity`). */
const mintedRowIds = new WeakMap<object, string>()
let mintedRowCount = 0

/**
 * A row's identity, the same key the renderer uses: `meta.clientTs` (a row
 * born in this browser, carried onto its server copy by the reload), then the
 * server `mid`, then the server `ts`. A row the browser added with none of
 * them (a local send failure) gets an id minted once for that row, so an older
 * page loading above it does not make it new again. The id is keyed on the
 * row's `meta` when it has one, because `announcementTail` copies a gateway
 * status row to reword it and the copy keeps the same `meta`.
 */
export function rowIdentity(row: AnnouncementTail | undefined): string {
  if (!row) return ''
  const meta = row.meta ?? {}
  for (const v of [meta.clientTs, meta.mid, row.ts, meta.sendId]) {
    if ((typeof v === 'string' && v) || typeof v === 'number') return String(v)
  }
  const key: object = row.meta ?? row
  let id = mintedRowIds.get(key)
  if (!id) mintedRowIds.set(key, (id = `#${++mintedRowCount}`))
  return id
}

/**
 * The part of an assistant reply its bubble actually shows as prose, in the
 * order `AssistantMessage` strips the rest: collapsed inline reasoning, a
 * `[GRILL:]` card, the `[OPTIONS:]` pills, and steering acknowledgments.
 * Speaking the raw content would read those out as if they were the answer.
 */
export function assistantSpokenSource(content: string): string {
  const thinkingCleaned = extractInlineThinking(content).cleaned
  const { text: grillCleaned, grill } = parseGrill(thinkingCleaned)
  const prose = extractSteeringAcks(parseOptions(grillCleaned).text).cleaned
  // A `[GRILL:]` line draws a proposal card the reader has to answer, so its
  // question is spoken after the prose. Without it a reply that is only the
  // card would arrive silently while the agent waits.
  return grill?.q ? [prose.trim(), grill.q].filter(Boolean).join('\n\n') : prose
}

/** One approval the agent is waiting on, as the live region needs it. */
export interface PendingApproval {
  /** The request's identity, so each one is spoken once. */
  id: string
  /** The short operation title the approval card shows. */
  label: string
}

/**
 * The approvals still waiting in a transcript: every `permission` row without
 * a `resolved` decision. The whole transcript, not only its tail, because a
 * tool row can land after the request it is waiting on.
 */
export function pendingApprovalsOf(
  messages: ReadonlyArray<{ role?: string, content?: string, ts?: string, meta?: Record<string, unknown> | null }>,
): PendingApproval[] {
  const out: PendingApproval[] = []
  for (const m of messages) {
    if (m.role !== 'permission' || m.meta?.resolved) continue
    // The row's own identity, not the request id: a request id can be reused
    // by a later request in the same session, and keying on it would leave
    // that new request unspoken while the agent waits.
    const mid = m.meta?.mid
    const approvalId = m.meta?.approval_id
    const id = typeof mid === 'string' && mid
      ? mid
      : [typeof approvalId === 'string' ? approvalId : '', m.ts ?? ''].filter(Boolean).join('@')
    if (!id) continue
    const purpose = typeof m.meta?.purpose === 'string' ? m.meta.purpose.trim() : ''
    // The row's content is `[<source>] <tool>`; the source tag is not the operation.
    const label = purpose || (m.content ?? '').replace(/^\[[^\]]*\]\s*/, '').split('\n')[0].trim()
    out.push({ id, label })
  }
  return out
}

/** A sent message as its bubble shows it. The wire text carries one
 *  `[attached_file N] <path>` (or `[attached_dir N]`) line per attachment,
 *  which the bubble draws as a card named after the file; the file's name is
 *  what is spoken in its place, never the marker or the full path. */
export function sentSpokenSource(markdown: string): string {
  return markdown.replace(/^\[attached_(?:file|dir) \d+\] (.+)$/gm, (_m, path: string) => {
    // The shared path helpers: a backslash separates segments only in a
    // Windows-shaped path, so a POSIX file named `foo\bar` keeps its name.
    const name = displayBasename(stripTrailingSeparators(path.trim()))
    return name || path.trim()
  })
}

/** An `inject` row the transcript draws as a message under its source label
 *  (the `inject` renderer): a scheduled task's name or the sending app's, with
 *  the envelope its bubble strips removed. Any other `inject` row draws as a
 *  card or not at all, and has nothing to speak. */
function injectSpoken(row: AnnouncementTail | undefined): { speaker: string; source: string } | null {
  if (row?.role !== 'inject') return null
  const cronLabel = typeof row.meta?.cronLabel === 'string' ? row.meta.cronLabel : ''
  const appLabel = typeof row.meta?.appLabel === 'string' ? row.meta.appLabel.split('/')[0] : ''
  const webhookLabel = typeof row.meta?.webhookLabel === 'string' ? row.meta.webhookLabel : ''
  const content = row.content ?? ''
  if ((!cronLabel && !appLabel && !webhookLabel) || resolveInjectCard({ content, meta: row.meta })) return null
  const text = cronLabel
    ? content.replace(/^\[Cron notification from ".*"\]\n/, '').replace(/\n\[End of cron notification\]$/, '')
    : appLabel ? stripAppEnvelope(content) : stripWebhookFrame(content)
  return { speaker: cronLabel || appLabel || webhookLabel, source: isNoteRow(row) ? parseOptions(text).text : text }
}

/** Every mounted hook's way to speak a send into the session it shows. */
const sentListeners = new Set<(slot: string, markdown: string) => void>()

/** Speak a message the reader sent from outside a transcript's composer (a
 *  Dashboard card's one-click reply, the sidebar's quick reply, the top bar's
 *  feature request) in each transcript showing `slot`, as `announceSent` does
 *  for the composer. Its echo is the reader's own row, which is never spoken
 *  from the transcript. */
export function announceSentIn(slot: string, markdown: string): void {
  for (const listener of sentListeners) listener(slot, markdown)
}

/** "<speaker>: <text>", with the speaker label the offscreen headings use. */
function spoken(speaker: string, markdown: string): string {
  return i18nT('pages.chat.transcriptAnnouncement.spoken', {
    speaker,
    text: messageAnnouncementText(markdown),
  })
}

/** A row above the tail, with the speaker its heading resolves (`useUserRowSpeaker`). */
export interface PriorRow {
  row: AnnouncementTail
  speaker: { speaker: string; own: boolean }
  /** The identity of the superseded steer this row replaces: the same
   *  message, which is not spoken again once that steer was heard. */
  supersedes?: string
}

/** What a row above the tail would speak: nothing, or a text; `wait` when it
 *  cannot be judged yet and is left unseen. */
interface PriorJudgement { text: string; wait: boolean }

/** The role a row is announced as: a pinned-memory change is a `card` row drawn as a
 *  quiet line, spoken as a notice is. Shared by the tail and the rows above it. */
function announcedRole(row: AnnouncementTail | undefined): string | undefined {
  return row?.role === 'card' && (row.meta?.card as { surface?: unknown } | undefined)?.surface === 'pinned' ? 'notice' : row?.role
}

/** The switch line a typed `/agent` asked the route to announce: a notice that
 *  confirms the reader's own command, so it is spoken, alone, as a status. Only
 *  the route's assistant row carries the mark. */
function isAnnouncedSwitch(row: AnnouncementTail | undefined): boolean {
  return row?.role === 'assistant' && (row.kind ?? row.meta?.kind) === 'session_switch' && row.meta?.announced === true
}

function priorJudgement({ row, speaker }: PriorRow, assistantName: string | undefined, next: RowKind, running: boolean): PriorJudgement {
  const silent = (wait = false): PriorJudgement => ({ text: '', wait })
  // `speaker` empty: a notice, whose text is spoken alone.
  const said = (who: string, source: string): PriorJudgement => isInvisibleOnly(messageAnnouncementText(source))
    ? silent()
    : { text: who ? spoken(who, source) : messageAnnouncementText(source), wait: false }
  const inject = injectSpoken(row)
  if (inject) return said(inject.speaker, inject.source)
  const role = announcedRole(row)
  // The reader's own row may yet resolve to a teammate's, as the tail's does.
  if (role === 'user') return speaker.own ? silent(true) : said(speaker.speaker, sentSpokenSource(row.content ?? ''))
  if (isAnnouncedSwitch(row)) return said('', row.content ?? '')
  if (isSystemNoticeKind(row.kind ?? (row.meta?.kind as string | undefined))) return silent()
  // A reply is spoken once it has settled; a row above a later turn's tail has.
  if (role === 'streaming') return silent(true)
  // A turn is spoken by its last reply, as on the chat page. A reply that more
  // of its turn, or the error or stop it ended in, follows is not that (a
  // segment, one per model call, or text a failed or stopped turn left), and is
  // never spoken; one that the next turn follows, or that ends a turn no longer
  // running, is. Until then it waits.
  if (role === 'assistant' && (next === 'more' || next === 'end')) return silent()
  if (role === 'assistant' && next === '' && running) return silent(true)
  if (role !== 'assistant' && role !== 'error' && role !== 'notice') return silent()
  if (role === 'notice') return said('', withPinnedText(row).content ?? '')
  const source = role === 'assistant' ? assistantSpokenSource(row.content ?? '') : (row.content ?? '')
  return said(assistantName || i18nT('pages.chat.assistantMessage.speaker_heading'), source)
}

type RowKind = 'turn' | 'more' | 'end' | ''

/** The roles that are a turn's own work: its text, a tool call, an approval
 *  request. */
const TURN_WORK_ROLES = new Set(['assistant', 'streaming', 'tool', 'permission'])

/** A row above the tail as the transcript's own predicates read it. */
const asMessage = (row: AnnouncementTail): ChatMessage =>
  ({ role: row.role ?? '', content: row.content ?? '', cls: '', kind: row.kind, meta: row.meta ?? undefined })

/** What a row says about a reply above it: it opens the next run turn
 *  (`opensRunTurn`), it is more of the reply's own turn (its work), it reports
 *  how that turn ended (an error, a stop), or neither (a notice, a card, a
 *  steer, another writer's envelope). The reader's own send not yet on the
 *  server opens none while the page reads a turn running: it is a steer, or a
 *  send made during a stall. */
function rowKind(row: AnnouncementTail | undefined, running: boolean): RowKind {
  if (!row) return ''
  const msg = asMessage(row)
  if (opensRunTurn(msg)) return running && row.meta?.optimistic === true ? '' : 'turn'
  // A workflow result or a sub-agent completion is appended under the
  // assistant role by another writer, never as the turn's reply (`isEnvelopeRow`).
  if (isSystemNoticeKind(row.kind ?? (row.meta?.kind as string | undefined)) || isEnvelopeRow(msg)) return ''
  if (msg.role === 'error' || isStopEvent(msg)) return 'end'
  return TURN_WORK_ROLES.has(msg.role) ? 'more' : ''
}

export interface TranscriptAnnouncement {
  /** The text the live region should hold right now. */
  announcement: string
  /** Speak the user's own message; call it when a send puts the message in the transcript. */
  announceSent: (markdown: string) => void
}

export function useTranscriptAnnouncement(
  lastMsg: AnnouncementTail | undefined,
  isStreaming: boolean,
  /** The name a reply is spoken under when it is not the product's (a
   *  crewmate's chat). Matches `AssistantMessage`'s `speakerName`. */
  assistantName: string | undefined,
  /** The session this transcript belongs to. A host that mounts the hook once
   *  for every session (the chat page) passes it, so a switch is not taken for
   *  a landing. */
  sessionKey: string | null | undefined,
  /** The approvals waiting in this transcript (`pendingApprovalsOf`). A new
   *  one is spoken once, ahead of anything else the region holds. */
  pendingApprovals: readonly PendingApproval[] | undefined,
  /** How many rows the transcript shows, which tells a reloaded copy of the
   *  row just spoken from a new row. */
  rowCount: number,
  /** The speaker and ownership that the newest user row's heading resolves.
   *  Every host passes the result of `useUserRowSpeaker`, so the fallback text
   *  and own-send decision use exactly the heading's attribution. */
  tailUserSpeaker: { speaker: string; own: boolean },
  /** Whether the transcript shown is this session's loaded page, not one
   *  still being fetched. The first render it is true takes the baseline,
   *  unless a send already has. */
  loaded: boolean,
  /** The rows above the tail, oldest first, each with the speaker its heading
   *  resolves. A polling host (the app embed) can receive several rows in one
   *  page, and passes them so each new message not the reader's own, and
   *  each turn's last reply, is spoken ahead of the tail. The first loaded
   *  render that passes them takes their baseline. */
  priorRows?: readonly PriorRow[],
  /** The identity of the superseded steer the tail replaces (`PriorRow`'s
   *  `supersedes`, for the tail). */
  tailSupersedes?: string,
): TranscriptAnnouncement {
  const [announcement, setAnnouncement] = useState('')
  const releaseRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  // Whether the region holds the user's sent message. The reply's streaming
  // start must not clear that one: it usually begins well under a second after
  // the send, and the reader should hear what they sent in full.
  const holdingSentRef = useRef(false)
  const sessionKeyRef = useRef(sessionKey)
  // The session the held sent message was sent from, and the session shown on
  // this render (read by `announceSent`, which runs outside the effects).
  const sentSessionRef = useRef<string | null | undefined>(undefined)
  const renderedKeyRef = useRef(sessionKey)
  renderedKeyRef.current = sessionKey
  // Approvals and an inbound message delivered during a turn must remain in
  // the region when the streaming clear runs. Both belong to the session that
  // raised them and are dropped on a switch.
  const holdingThroughTurnRef = useRef(false)
  // The row above the tail spoken on this commit, which a hold later in the
  // same commit (its reply, an approval) is spoken after rather than over.
  const priorHeardRef = useRef('')
  const hold = useCallback((said: string, sent: boolean, throughTurn = false) => {
    const text = priorHeardRef.current ? `${priorHeardRef.current}\n${said}` : said
    clearTimeout(releaseRef.current)
    holdingSentRef.current = sent
    holdingThroughTurnRef.current = throughTurn
    // A live region speaks a CHANGE. When the text equals what it already
    // holds (the same message sent twice inside the hold), a trailing no-break
    // space, which is not spoken, makes the second one a change too.
    setAnnouncement(prev => (prev === text ? text + String.fromCharCode(0xa0) : text))
    releaseRef.current = setTimeout(() => {
      holdingSentRef.current = false
      holdingThroughTurnRef.current = false
      setAnnouncement('')
    }, ANNOUNCEMENT_HOLD_MS)
  }, [])
  useEffect(() => () => clearTimeout(releaseRef.current), [])
  // The tail identities this session has shown, whether this session's baseline
  // (its loaded transcript) has been taken, and what was last spoken
  // from the tail. Together they let a row that arrives already finished be
  // spoken once without reading history back, and keep a row that becomes the
  // tail again from being spoken twice.
  const seenTailsRef = useRef<Set<string>>(new Set())
  // The messages this session has spoken, so a superseded steer that was heard
  // is not heard again through its successor.
  const heardRef = useRef<Set<string>>(new Set())
  const tailBaselineRef = useRef(false)
  const lastSpokenTailRef = useRef({ said: '', mid: '', count: -1 })
  // The settled tail this render shows, for a send that starts the baseline.
  const settledTailRef = useRef('')
  const announceSent = useCallback((markdown: string) => {
    if (isInvisibleOnly(messageAnnouncementText(sentSpokenSource(markdown)))) return
    sentSessionRef.current = renderedKeyRef.current
    // A send before the host reads loaded (a failed open) starts the baseline.
    if (!tailBaselineRef.current) {
      tailBaselineRef.current = true
      if (settledTailRef.current) seenTailsRef.current.add(settledTailRef.current)
    }
    hold(spoken(i18nT('pages.chat.userMessage.speaker_heading'), sentSpokenSource(markdown)), true)
  }, [hold])
  useEffect(() => {
    const listener = (slot: string, markdown: string) => { if (slot === renderedKeyRef.current) announceSent(markdown) }
    sentListeners.add(listener)
    return () => { sentListeners.delete(listener) }
  }, [announceSent])
  const role = announcedRole(lastMsg)
  // A system notice (compaction, a session reload) is an assistant row the
  // transcript draws as a status card, not a reply, so it is never spoken as one.
  const systemNotice = isSystemNoticeKind(lastMsg?.kind ?? (lastMsg?.meta?.kind as string | undefined))
  const announcedSwitch = isAnnouncedSwitch(lastMsg)
  const content = lastMsg?.content
  const tailId = rowIdentity(lastMsg)
  settledTailRef.current = isStreaming ? '' : tailId
  const tailMid = typeof lastMsg?.meta?.mid === 'string' ? lastMsg.meta.mid : ''
  const tailGatewayNotice = !!lastMsg?.meta?.notice
  const userSpeaker = tailUserSpeaker.speaker
  const tailOwn = tailUserSpeaker.own
  const inject = injectSpoken(lastMsg)
  const injectSpeaker = inject?.speaker ?? ''
  const injectSource = inject?.source ?? ''
  const tailKind = rowKind(lastMsg, isStreaming)
  // The effect reads the rows themselves; their identities and speakers are
  // what makes it run again.
  const priorRowsRef = useRef(priorRows)
  priorRowsRef.current = priorRows
  const priorsPassed = priorRows !== undefined
  // Whether the rows above the tail took their baseline from a loaded page,
  // and the rows left waiting to be judged again (`priorJudgement`'s `wait`).
  const priorBaselineRef = useRef(false)
  const waitingRef = useRef<Set<string>>(new Set())
  const priorKey = useMemo(
    () => (priorRows ?? []).map(p => [rowIdentity(p.row), p.row.role, p.speaker.own, p.speaker.speaker].join('\u0001')).join('\u0000'),
    [priorRows],
  )
  useEffect(() => {
    // A session switch starts a new baseline. A held sent message is kept only
    // when it was sent from a chat with no session yet, which gets its key on
    // that very send; every other held line belongs to the session left behind.
    if (sessionKeyRef.current !== sessionKey) {
      const keepSent = holdingSentRef.current && (!sentSessionRef.current || sentSessionRef.current === sessionKey)
      sessionKeyRef.current = sessionKey
      tailBaselineRef.current = false
      seenTailsRef.current = new Set()
      heardRef.current = new Set()
      priorBaselineRef.current = false
      waitingRef.current = new Set()
      lastSpokenTailRef.current = { said: '', mid: '', count: -1 }
      if (!keepSent) {
        clearTimeout(releaseRef.current)
        holdingSentRef.current = false
        holdingThroughTurnRef.current = false
        setAnnouncement('')
      }
    }
    // The loaded transcript is the baseline, an empty one included: recorded,
    // never spoken. No row is new before it.
    const baseline = loaded && !tailBaselineRef.current
    if (baseline) tailBaselineRef.current = true
    const seenTails = seenTailsRef.current
    const newTail = tailBaselineRef.current && !baseline && tailId !== '' && !seenTails.has(tailId)
    // A row above the tail is new when it was never seen, as the tail or above
    // it, since the baseline: rows that arrived in one page with the tail. New
    // ones are spoken first, in transcript order, held through the turn, and
    // whatever the tail speaks on this commit follows them. A row still waiting
    // (read as the reader's own, a reply still streaming, or a reply whose turn
    // still runs with nothing of it or the next turn after it yet) is judged
    // again.
    // Only rows after the newest one already seen arrived since: rows above it
    // are older history (a wider window, or the first loaded page after a send
    // took the baseline) and are recorded silently, as the loaded page is.
    const priorBaseline = loaded && priorsPassed && !priorBaselineRef.current
    if (priorBaseline) priorBaselineRef.current = true
    const priors = priorBaselineRef.current ? priorRowsRef.current ?? [] : []
    // A tail already seen sits after every row above it.
    let newestSeen = tailId !== '' && seenTails.has(tailId) ? priors.length : -1
    if (newestSeen < 0) priors.forEach((p, i) => { if (seenTails.has(rowIdentity(p.row))) newestSeen = i })
    // For each row above the tail, the kind of the next row after it that has
    // one, the tail included (`rowKind`): the next turn, more of its own, or
    // how it ended.
    const nextKind: RowKind[] = []
    priors.reduceRight((next, p, i) => { nextKind[i] = next; return rowKind(p.row, isStreaming) || next }, tailKind)
    // A send parked behind a running turn (`queuedEntryId`) opens the next turn
    // when that turn ends: at the first stamped reply below it (`isTurnEnd`)
    // that more work follows, not the error or stop the turn ended in.
    let parked = false
    priors.forEach((p, i) => {
      if (rowKind(p.row, isStreaming) === 'turn') parked = false
      else if (p.row.meta?.queuedEntryId) parked = true
      else if (parked && nextKind[i] === 'more' && isTurnEnd(asMessage(p.row))) { parked = false; nextKind[i] = 'turn' }
    })
    const heard: string[] = []
    priors.forEach((p, i) => {
      const id = rowIdentity(p.row)
      if (id === '' || id === tailId || seenTails.has(id)) return
      if (p.supersedes && heardRef.current.has(p.supersedes)) { seenTails.add(id); return }
      const old = priorBaseline || (i < newestSeen && !waitingRef.current.has(id))
      const judged = old ? null : priorJudgement(p, assistantName, nextKind[i], isStreaming)
      if (judged?.wait) { waitingRef.current.add(id); return }
      waitingRef.current.delete(id)
      seenTails.add(id)
      if (judged?.text) { heard.push(judged.text); heardRef.current.add(id) }
    })
    if (heard.length) {
      hold(heard.join('\n'), false, true)
      priorHeardRef.current = heard.join('\n')
    }
    // A streaming tail is not seen yet, so its settled form remains new even when
    // both forms carry the same identity; an inbound row is seen once judged,
    // except a new user row still read as the reader's own, whose heading may
    // yet name a teammate. A notice, typed switch line or gateway status row in
    // the loaded page is history, as the mid-turn branch below records it once
    // spoken.
    const loadedNotice = baseline && (role === 'notice' || announcedSwitch || (role === 'error' && tailGatewayNotice))
    if ((!isStreaming || role === 'user' || injectSpeaker || loadedNotice) && !(newTail && role === 'user' && tailOwn) && tailId !== '') seenTails.add(tailId)

    if (newTail && announcedSwitch) {
      const text = messageAnnouncementText(content ?? '')
      const last = lastSpokenTailRef.current
      // Its server copy back from a reload, at the same position with the same text, is not new.
      const sameCopy = !last.mid && tailMid !== '' && rowCount === last.count && text === last.said
      if (!isInvisibleOnly(text) && !sameCopy) {
        seenTails.add(tailId)
        lastSpokenTailRef.current = { said: text, mid: tailMid, count: rowCount }
        hold(text, false, isStreaming)
      }
      return
    }

    // A new teammate, app, or relayed row, or an app's or scheduled task's
    // labelled `inject` row, can arrive while an assistant turn is still
    // running. Speak it before the streaming return and hold it through the
    // clear. The reader's own send was already spoken by `announceSent` and is
    // identified by the same heading attribution.
    if (role === 'user' || injectSpeaker) {
      if (newTail && !(role === 'user' && tailOwn) && !(tailSupersedes && heardRef.current.has(tailSupersedes))) {
        const source = role === 'user' ? sentSpokenSource(content ?? '') : injectSource
        if (!isInvisibleOnly(messageAnnouncementText(source))) {
          const said = `${role}\n${source}`
          const last = lastSpokenTailRef.current
          const sameCopy = rowCount === last.count && said.trim() === last.said.trim()
            && (tailMid === last.mid || (!last.mid && tailMid !== ''))
          if (!sameCopy) {
            lastSpokenTailRef.current = { said, mid: tailMid, count: rowCount }
            heardRef.current.add(tailId)
            hold(spoken(role === 'user' ? userSpeaker : injectSpeaker, source), false, true)
          }
        }
      }
      return
    }
    // A notice, or a gateway status row (a retry, a model fallback), can also
    // arrive while the turn runs. It is held through the clear in the same way,
    // with the text its branch below speaks, and marked seen so the turn's end
    // does not speak it again.
    if (isStreaming && newTail && !systemNotice && (role === 'notice' || (role === 'error' && tailGatewayNotice))) {
      const text = messageAnnouncementText(content ?? '')
      if (!isInvisibleOnly(text)) {
        seenTails.add(tailId)
        const speaker = assistantName || i18nT('pages.chat.assistantMessage.speaker_heading')
        hold(role === 'notice' ? text : spoken(speaker, content ?? ''), false, true)
        return
      }
    }

    // Cleared while a turn streams, so the settled reply is a change the region
    // speaks even when two replies read identically. A sent message, approval,
    // or inbound user row held through the turn is left alone.
    if (isStreaming) {
      if (!holdingSentRef.current && !holdingThroughTurnRef.current) {
        clearTimeout(releaseRef.current)
        setAnnouncement('')
      }
      return
    }
    if (!newTail || systemNotice) return
    // A notice row (a delivery warning) draws as a status card with no speaker,
    // so its text is spoken alone, from the row's own content.
    if (role === 'notice') {
      const text = messageAnnouncementText(content ?? '')
      if (!isInvisibleOnly(text)) hold(text, false)
      return
    }
    if (role !== 'assistant' && role !== 'error') return
    // An error row's content is the prose its card shows; a reply's source is
    // reduced the way its bubble shows it. A row whose text is invisible (a
    // quiet monitor cycle's zero-width reply) is not spoken.
    const source = role === 'assistant' ? assistantSpokenSource(content ?? '') : (content ?? '')
    if (isInvisibleOnly(messageAnnouncementText(source))) return
    const said = `${role}\n${source}`
    // The row just spoken, back from the reload as a server copy that did not
    // keep its browser identity, is not a new row: it is at the same position,
    // reads the same, and is the first copy to carry a `mid`.
    const last = lastSpokenTailRef.current
    if (!last.mid && tailMid !== '' && rowCount === last.count && said.trim() === last.said.trim()) return
    lastSpokenTailRef.current = { said, mid: tailMid, count: rowCount }
    const speaker = assistantName || i18nT('pages.chat.assistantMessage.speaker_heading')
    hold(spoken(speaker, source), false)
  }, [isStreaming, role, systemNotice, announcedSwitch, content, tailId, tailMid, tailGatewayNotice, userSpeaker, tailOwn, injectSpeaker, injectSource, rowCount, hold, assistantName, sessionKey, loaded, priorKey, priorsPassed, tailKind, tailSupersedes])
  // Approvals. The scroller's old live region read a permission row as it
  // appeared; without it, and with the banner suppressed for the chat on
  // screen, the agent would sit blocked with nothing said. Each request is
  // spoken once. Requests in a session's loaded transcript (first load, a
  // switch) are recorded silently, as an old reply is: the approvals ride the
  // same rows as the tail, so that render is the load. An empty loaded
  // transcript arms them too, so a request that comes with its first row is new.
  const seenApprovalsRef = useRef<Set<string>>(new Set())
  const approvalsSessionRef = useRef<string | null | undefined>(undefined)
  const approvalsArmedRef = useRef(false)
  const hasRows = tailId !== ''
  const approvalKey = (pendingApprovals ?? []).map(a => a.id).join('\n')
  useEffect(() => {
    const list = pendingApprovals ?? []
    if (approvalsSessionRef.current !== sessionKey) {
      approvalsSessionRef.current = sessionKey
      approvalsArmedRef.current = false
      seenApprovalsRef.current = new Set()
      if (holdingThroughTurnRef.current) {
        clearTimeout(releaseRef.current)
        holdingSentRef.current = false
        holdingThroughTurnRef.current = false
        setAnnouncement('')
      }
    }
    const seen = seenApprovalsRef.current
    const fresh = list.filter(a => !seen.has(a.id))
    for (const a of fresh) seen.add(a.id)
    if (!approvalsArmedRef.current) {
      if (hasRows || loaded) approvalsArmedRef.current = true
      return
    }
    if (!fresh.length) return
    // Held like a sent message: a reply starting to stream must not clear it,
    // because the agent is blocked until the reader acts on it. Requests that
    // arrive together are named together, so none is marked seen unspoken.
    hold(i18nT('pages.chat.transcriptAnnouncement.approval', {
      speaker: assistantName || i18nT('pages.chat.assistantMessage.speaker_heading'),
      operation: fmtList(fresh.map(a => a.label)),
    }), false, true)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- approvalKey stands in for the list identity
  }, [approvalKey, sessionKey, hasRows, loaded, hold, assistantName])
  // Runs after both effects above on every commit, so a later hold (a send,
  // the next page) does not repeat the row above the tail.
  useEffect(() => { priorHeardRef.current = '' })
  return { announcement, announceSent }
}
