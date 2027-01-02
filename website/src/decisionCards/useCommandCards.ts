/**
 * The commands that wait for the owner, as cards of the decision tray.
 *
 * None of them is a decision card: each is a tool approval the gateway holds
 * (`pending_approval_info` of the chat's row). That list alone says which ones wait, so one
 * that is answered elsewhere, runs out of time, is stopped or is lost to a restart leaves the
 * tray with the row's next frame, and nothing the page knows of the chat itself counts
 * (`stands`).
 *
 * What a card is comes from `commandOf` alone, which only this file fills: nothing in a
 * Bot's own card can make it one, and no answer of a decision card reaches an approval.
 */
import { createContext, useCallback, useMemo, useRef, useState, type ReactNode } from 'react'
import { useQueries } from '@tanstack/react-query'
import { shallowEqual } from 'react-redux'
import { useTranslation } from 'react-i18next'
import type { DecisionCard } from '../api/decisionCards'
import { commandFaceQuery, type CommandFace } from '../api/commandCards'
import type { ApprovalTarget, ChatSlot, PendingApproval } from '../types'
import { coordinatorTarget, nativeTarget, approvalTargetKey } from '../types/approvalTarget'
import { useAppSelector } from '../store'
import { crewApprovalDecidableHere, mateRootOf } from '../lib/crewMode'
import { useOptionalTheme } from '../hooks/useTheme'
import { showInvisible } from '../utils/invisibleText'
import { spawnPromptLabel } from '../utils/spawnApprovalText'
import { lookOf } from './cardLook'
import { headline, ownLook } from './commandLook'
import { memberSlugOf } from './memberSlug'

export interface TrayCommand { slot: string; target: ApprovalTarget; info: PendingApproval; waiting: number; words: CardWords; picture?: string }

/** The Bot's words under the title. *titled*: the title itself is the Bot's words too, else it is the dashboard's. */
export interface CardWords { titled: boolean; rest: string }

/** What a command card's end goes under in the tray, which a question's answers go through too. A question's own
 *  answer ids start with a letter or a digit (`_ANSWER_ID_RE`), so none of them can be one of these. */
export const COMMAND_TAKEN = '_taken'
/** One answered with no (`DoneFace`). */
export const COMMAND_REFUSED = '_refused'
/** One whose request was over before the answer: nothing was sent. */
export const COMMAND_OVER = '_over'

/** How a card ended. *label*: what it says as it goes. *receipt*: what the answer covers and until when. */
export interface CommandEnd { label: string; as: 'taken' | 'refused' | 'over'; receipt?: ReactNode }

const commands = new WeakMap<DecisionCard, TrayCommand>()
/** The command *card* stands for; nothing for a decision card. */
export const commandOf = (card: DecisionCard | null | undefined): TrayCommand | undefined => (card ? commands.get(card) : undefined)

export interface CommandCardHost {
  /** Its answer is on the way. */
  hold: (card: DecisionCard) => void
  /** The gateway ended nothing with that answer, or nobody hears it any more. */
  release: (card: DecisionCard) => void
  /** The request is over: the gateway took the answer, or says that it ended without it. */
  finish: (card: DecisionCard, end: CommandEnd) => void
  /** What went wrong with its answer, told where it stays when the card is gone. */
  tell: (card: DecisionCard, message: string) => void
  /** The owner goes to the card's chat: the tray makes room. */
  putAway?: () => void
}
export const CommandCards = createContext<CommandCardHost | null>(null)

const NO_ROWS: readonly ChatSlot[] = []

/** What a press on the card came to: its answer is on the way, or the gateway said that the request is over. */
type Press = 'sent' | 'ended'

/** The one rule for whether a card stands: while the gateway lists its request as waiting. A press on
 *  the card itself is the only thing beside it. Until its answer is back the card stays to tell it, and
 *  once the gateway said the request is over, a list read before that does not bring the card back. */
export const stands = (listed: boolean, press?: Press): boolean => (press ? press === 'sent' : listed)

const targetOf = (slot: string, a: PendingApproval): ApprovalTarget | null => (a.origin === 'coordinator'
  ? coordinatorTarget(a.request_id, slot, a.request_instance)
  : nativeTarget(a.request_id, slot, a.request_mid))

const approvalId = (target: ApprovalTarget) => `approval:${approvalTargetKey(target)}`

interface Waiting { row: ChatSlot; info: PendingApproval; target: ApprovalTarget; id: string; waiting: number }

/** The request *row*'s one card is of, among all that wait in it: the one it already shows while that one
 *  waits, else the first. A later request can come to stand before it in the row, and takes no card away. */
function waitingIn(row: ChatSlot, press: ReadonlyMap<string, { is: Press }>, shown: { has: (id: string) => boolean }): Waiting[] {
  const first = row.pending_approval_info
  const open = (first ? [first, ...(first.more ?? [])] : []).flatMap(info => {
    const target = targetOf(row.key, info), id = target ? approvalId(target) : ''
    return target && stands(true, press.get(id)?.is) ? [{ row, info, target, id }] : []
  })
  const one = open.find(w => shown.has(w.id)) ?? open[0]
  return one ? [{ ...one, waiting: open.length }] : []
}

/** A start of a sub-agent or of a workflow: it runs no command, and its input is words the model wrote. */
const isStart = (a: Pick<PendingApproval, 'origin' | 'request_id' | 'tool_kind'>): boolean => (
  a.origin === 'coordinator' && (a.tool_kind === 'spawn' || a.request_id.startsWith('workflow:')))

/** The command of a shell call's input; '' for any other call, also for one that takes a `command` of its own.
 *  The small card says this and none of the Bot's words. Only the chat's own requests say whether they are a
 *  shell call (`is_shell`): a sub-agent's is taken for one by its input. */
export function commandLine(a: Pick<PendingApproval, 'origin' | 'request_id' | 'is_shell' | 'tool_input' | 'tool_kind'>): string {
  if (a.origin === 'native' ? a.is_shell !== '1' : isStart(a)) return ''
  try {
    const v = JSON.parse(a.tool_input) as { command?: unknown } | null
    return typeof v?.command === 'string' ? v.command : ''
  } catch { return '' }
}

/** What a call with no command is named by: the gateway's trusted tool name and server, else
 *  the kind the engine gave. Never its title, which the model may have written. A workflow's
 *  start has neither, and its name heads the gateway's own prompt, `workflow_run(<task>)`. */
export const toolNameOf = (a: PendingApproval): string => (
  [a.mcp_server, a.tool_name].filter(Boolean).join(' · ') || a.tool_kind || (isStart(a) ? /^\w+(?=\()/.exec(a.tool)?.[0] ?? '' : ''))

/** What stands for a call that shows neither a command nor an input. A start is the gateway's
 *  own prompt, which has the task; its reason, if any, stands above it as in the chat. */
export const callNameOf = (a: PendingApproval): string => (
  isStart(a) && a.tool ? spawnPromptLabel(a.request_id, a.tool) : toolNameOf(a))

/** Whose card it is: the Bot whose thread it is or that sent the worker, else the chat itself. */
function ownerOf(row: ChatSlot): { slot: string; owner_kind: string; owner_name: string } {
  const root = mateRootOf(row) || row.key, slug = memberSlugOf(root)
  return slug ? { slot: root, owner_kind: 'bot', owner_name: slug } : { slot: row.key, owner_kind: 'chat', owner_name: row.title || row.key }
}

/** Each waiting card's face, by its id: its Bot's page colours and picture. A card is listed once its
 *  face is known, or cannot be, and keeps that one, so an open card never changes its look. */
function useFaces(asked: readonly Waiting[]): (id: string, row: ChatSlot) => CommandFace | null {
  const known = useRef(new Map<string, CommandFace>())
  const wanted = asked.flatMap(({ row, info, id }) => {
    const owner = ownerOf(row)
    return owner.owner_kind === 'bot' ? [{ id, slot: owner.slot, picture: info.picture }] : []
  })
  const reads = useQueries({ queries: wanted.map(w => commandFaceQuery(w.id, w.slot, w.picture)) })
  const settled = wanted.map((w, i) => `${w.id}${reads[i].isPending ? '' : '+'}`).join('\n')
  for (const id of [...known.current.keys()]) if (!wanted.some(w => w.id === id)) known.current.delete(id)
  reads.forEach((r, i) => { if (!r.isPending && !known.current.has(wanted[i].id)) known.current.set(wanted[i].id, r.data ?? {}) })
  // eslint-disable-next-line react-hooks/exhaustive-deps -- *settled* is what changes an answer below.
  return useCallback((id, row) => (ownerOf(row).owner_kind === 'bot' ? known.current.get(id) ?? null : {}), [settled])
}

export function useCommandCards(on: boolean) {
  const { t } = useTranslation()
  const rows = useAppSelector(s => (on ? s.dashboard.slots.filter(r => r.pending_approval_info) : NO_ROWS), shallowEqual)
  const [press, setPress] = useState<ReadonlyMap<string, { is: Press; card?: DecisionCard }>>(() => new Map())
  const made = useRef(new Map<string, { sign: string; card: DecisionCard }>())
  const asked = useMemo(() => rows.filter(row => crewApprovalDecidableHere(row, 'decision_tray')).flatMap(row => waitingIn(row, press, made.current)), [rows, press])
  const faceOf = useFaces(asked), dark = useOptionalTheme()?.theme === 'dark'
  const cards = useMemo(() => {
    const was = made.current, now = new Map<string, { sign: string; card: DecisionCard }>()
    const add = (id: string, row: ChatSlot, of: (face: CommandFace, said: ReturnType<typeof headline>) => TrayCommand, said: string, plainTitle: string, subtitle: string, at?: string, warned = false) => {
      const face = faceOf(id, row)
      if (!face) return
      const head = headline(said), command = of(face, head), title = command.words.titled && head ? head.title : plainTitle
      const look = (warned ? null : lookOf(face)) ?? ownLook(dark), sign = JSON.stringify([command, title, subtitle, look, ownerOf(row)]), had = was.get(id)
      if (had?.sign === sign) { now.set(id, had); return }
      const card: DecisionCard = { ...ownerOf(row), card_id: id, kind: 'approval', title, subtitle, look, answers: [], created_at: had?.card.created_at ?? (at || new Date().toISOString()) }
      commands.set(card, command)
      now.set(id, { sign, card })
    }
    for (const { row, info, target, id, waiting } of asked) {
      const line = commandLine(info)
      // A command a rule refused, or one that cannot be undone, is told by the gateway: the title and
      // the colours are the dashboard's and no picture stands over the warning.
      const warned = !!info.deny_override || !!info.soft_confirm, said = info.tool_purpose ?? ''
      add(id, row, (face, head) => ({
        slot: row.key, target, info, waiting, picture: warned ? undefined : face.picture,
        words: { titled: !warned && !!head, rest: !warned && head ? head.rest : said },
      }), said, line ? t('decisionCards.command_allow_title') : t('decisionCards.tool_allow_title'), showInvisible(line || callNameOf(info)), info.asked_at, warned)
    }
    for (const [id, { is, card }] of press) if (card && !now.has(id) && stands(false, is)) now.set(id, { sign: '', card })
    made.current = now
    return [...now.values()].map(m => m.card)
  }, [asked, press, t, faceOf, dark])

  const mark = useCallback((card: DecisionCard, is?: Press) => setPress(p => { const n = new Map(p); if (is) n.set(card.card_id, is === 'sent' ? { is, card } : { is }); else n.delete(card.card_id); return n }), [])
  const hold = useCallback((card: DecisionCard) => mark(card, 'sent'), [mark])
  const release = useCallback((card: DecisionCard) => mark(card), [mark])
  const drop = useCallback((card: DecisionCard) => mark(card, 'ended'), [mark])

  return { cards, hold, release, drop }
}
