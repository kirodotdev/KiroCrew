/**
 * The approval a run's step waits on, as the desktop agent's panel shows it:
 * its own card face, grown out of the orb, answered here as in any chat.
 *
 * - An ordinary approval: the run's Stop in the slot, under it the request in
 *   full (never cut), then Deny and Allow at the last row's right end. 248 pt
 *   wide, growing to 352 for a longer request. It spans the face, so a notice
 *   under it that widens the face keeps Deny and Allow at the face's right
 *   end.
 * - An approval that would override a security rule: the 352 pt card. Its
 *   title is the rule family's line, so the command shows once, in its box.
 *   Under it the chat's own warning, compact (`DenyOverrideWarning`,
 *   `role=alert`): `It has not run.`, the whole command in mono, and the
 *   rule's collapsed Details (its description and id), then Deny and Choose
 *   how to allow (`OverrideScopes`). That control only shows the two scopes, in
 *   the card's own flow under it, so the panel grows to hold them: nothing
 *   covers the command, and each scope reads in full. The refused command runs only from a scope picked there, one deliberate step away. When
 *   the server takes one answer only, there is nothing to choose, so that answer
 *   is the button itself (`OverrideAnswer`).
 * - A yes that covers more than this call (Trust) says every scope it covers on
 *   its button, on a line of its own.
 * - A cloud command that cannot be undone says so over the answers, with the
 *   reason, and its Allow is outlined, not filled, in every mode, as in the chat.
 *   A shell call and a call that the safety check flagged show what they do it with, and a
 *   call titled in the agent's own words what the tool says it does. The check's reason
 *   stands first, right under the title. A command that does not fit a title is in its box
 *   alone, and the title says only that one runs. On a card that is taller than the room the
 *   reason is there once more, in a line of its own over Allow, where the one above is out of sight.
 *
 * The head row (Stop, then Stopping once a Stop is on its way) stays where it
 * is and holds no words of the request. The request and its answers are the
 * body under it, one scroll. A card taller than the room keeps Stop in view
 * and, in a row under the body, Deny; Allow (or Choose how to allow) stays at
 * the end of what is scrolled, so the person passes the whole request on the
 * way to it; until the end is in view, words beside Deny say where to go. A
 * card that fits keeps the two side by side (`useTooTall`).
 *
 * Nothing in the card takes the focus when it comes, so a stray Enter allows
 * nothing. The click that brings the panel its keys counts on the card once it was in sight for a
 * second and the pointer came onto it since (`firstClickCounts`). Allow, the two scopes and a rule's one answer take no press for `ARM_MS` after the
 * control appears, moves or comes into view (`usePressArm`), so the scopes wait out
 * the time again once they show; Deny and Choose how to allow always take
 * one, but for Deny the rest of a double-click that began on Allow or a scope. From the person's Stop on, the card is locked
 * (`DesktopAgentPanel.cardsOpen`): the Stop refuses it at the gateway, and an
 * Allow sent before that lands would let the run act.
 */
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { CheckCircle, ChevronDown, Clock, ShieldAlert } from 'lucide-react'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { CompactCommandBox, DenyOverrideWarning, denyOverrideFamilyLine, denyOverrideSessionLabel, denyOverrideSessionScope, type DenyOverrideAction } from '../../components/DenyOverrideDropdown'
import { approvalBtnClass, callPayload, type useToolApproval } from '../../components/chat-input/approval'
import { isIrreversible, sessionAllowLabel } from '../../components/chat-input/sessionAllow'
import { HighRiskLine } from '../../components/HighRiskLine'
import { SafetyFlagReason, safetyFlagText } from '../../components/SafetyFlagLine'
import { cn } from '../../lib/utils'
import { showInvisible } from '../../utils/invisibleText'
import { spawnApprovalParts } from '../../utils/spawnApprovalText'
import { formatRawCommand, MAX_RAW_TITLE_CHARS } from '../../utils/toolCallTitle'
import { isToolPurposeKey } from '../../utils/toolPurpose'
import { ArmFade, COMMITS, usePressArm, type PressArm } from '../../components/pressArm'
import { CARD_BUTTON, CARD_BUTTON_SM, CARD_BUTTON_TONE, CARD_FOCUS, CARD_ROOT } from '../../components/compactCard'
import { edgeAttrs, edgeMask } from '../../components/chat-input/CuedScrollBox'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { i18nT } from '../../i18n/t'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'

export type Approval = ReturnType<typeof useToolApproval>

/** The card's title: the request, or for a security rule's card what the
 *  rule protects, since its request is the command, which the card shows
 *  once, in its box. */
function approvalTitle(approval: Approval): string {
  if (approval.approvalDenyRule) return denyOverrideFamilyLine(approval.approvalDenyFamily)
  // The chat's card already joined the call's words and the agent's own.
  if (approval.approvalStep) return showInvisible(approval.approvalTitle)
  const task = helperTask(approval)
  if (task) return i18nT('desktopAgent.panel.start_helper', { task: task.short })
  return boxedCommand(approval) ? i18nT('desktopAgent.step.run_command') : approval.approvalLabel
}

/** Whether the title is a shell call's command: a short one, of one line, with no character a
 *  title cannot show. */
const titledCommand = ({ approvalLabel: label, approvalFullCommand: command }: Approval): boolean =>
  label === command && showInvisible(command) === command && command.length <= MAX_RAW_TITLE_CHARS && !command.includes('\n')

/** Whether the call's label is only its command, or the start of it, which a box shows whole:
 *  the command's own, or that of the arguments, when the gateway took a credential out of it. */
function boxedCommand(approval: Approval): boolean {
  const { approvalIsShell: shell, approvalLabel: label, approvalFullCommand: full, approvalToolInput: input } = approval
  const command = full || argumentsOf(input)?.find(([key]) => key === 'command')?.[1]
  return !!shell && typeof command === 'string' && !!command && !namesAccount(approval) && !titledCommand(approval) && (label === command || label === formatRawCommand(command))
}

/** How much of a sub-agent's task its card's one sentence names. */
const HELPER_TASK_CHARS = 80
/** What the gateway puts after the part of a task it shows, the number of characters
 *  it leaves out between the two (`spawn_preview.py`). */
const TASK_CUT = ['… [+', ' characters not shown]']

/** Where the gateway cut *task*, or -1: the notice ends the text, and only a task longer
 *  than the sentence has one, so the same words in a shorter task are the task's own. */
function taskCut(task: string): number {
  const [from, to] = TASK_CUT
  const cut = task.endsWith(to) ? task.lastIndexOf(from) : -1
  return cut >= 0 && cut + Number(task.slice(cut + from.length, -to.length)) > HELPER_TASK_CHARS ? cut : -1
}

/** The task of a sub-agent start: *short* for the card's sentence, and *whole*, all the
 *  gateway shows of it, for the card's Details when that is more. Null for any other call. */
function helperTask(approval: Approval): { short: string; whole: string } | null {
  const id = approval.pendingApproval?.meta?.approval_id
  if (!approval.approvalSpawnReason && !(typeof id === 'string' && id.startsWith('spawn:'))) return null
  const { task } = spawnApprovalParts(approval.approvalLabel)
  const cut = taskCut(task)
  const line = [...task.slice(0, cut < 0 ? undefined : cut).split('\n').map(part => part.trim()).filter(Boolean).join(' ')]
  const short = `${line.slice(0, HELPER_TASK_CHARS).join('').trimEnd()}${line.length > HELPER_TASK_CHARS || cut >= 0 ? '…' : ''}`
  return { short, whole: short === task ? '' : task }
}

/** The call the card names under its title. On a security rule's card the
 *  request, when no command came with the rule, so no box shows it. On any
 *  other, what the tool itself says it does, when the title is the agent's own
 *  words for it and no box shows the command: a box of arguments alone does not
 *  name what is done. '' when the title says it. */
function approvalCall(approval: Approval): string {
  if (approval.approvalDenyRule) return approval.approvalDenyCommand ? '' : approval.approvalLabel
  if (approval.approvalStep) return showInvisible(approval.approvalPurposeLine)
  const { approvalLabel: label, approvalLabelRaw: raw, approvalPurpose: purpose } = approval
  const boxed = (approval.approvalIsShell || namesAccount(approval)) && approvalBoxes(approval).length > 0
  return !boxed && purpose && label === purpose.trim() && raw !== label ? raw : ''
}

/** A first-use AWS card, whose text is the gateway's own: the account and role
 *  the call resolved to, which every form of the card shows (`aws_card_mark`). */
const namesAccount = (approval: Approval): boolean => approval.pendingApproval?.meta?.aws_first_use === '1'

/** Whether the engine's own safety check left this call to the person, and why, which a
 *  sub-agent's call comes without. */
const safetyFlag = (approval: Approval): { flagged: unknown; reason: unknown } => {
  const { safety_flagged: flagged, safety_flag_reason: reason } = approval.pendingApproval?.meta ?? {}
  return { flagged, reason }
}

/** The arguments in *payload*, or null when it holds none by name. */
function argumentsOf(payload: string): [string, unknown][] | null {
  try {
    const args: unknown = JSON.parse(payload)
    return args && typeof args === 'object' && !Array.isArray(args) ? Object.entries(args) : null
  } catch {
    return null
  }
}

/** *payload* with no word on why the agent makes the call (`isToolPurposeKey`): it
 *  is no argument of the tool, and the title says it. Of a *shell* call neither its
 *  `description`, which the card says in plain text. '' with nothing left. */
function withoutPurpose(payload: string, shell: boolean): string {
  const args = argumentsOf(payload)
  const own = args?.filter(([key, value]) => !isToolPurposeKey(key) && !(shell && isDescription(key, value)))
  return !own || own.length === args?.length ? payload : own.length > 0 ? JSON.stringify(Object.fromEntries(own)) : ''
}

const isDescription = (key: string, value: unknown): value is string => key === 'description' && typeof value === 'string'

/** What the agent says that its shell call is for, unless the title is those words. */
function commandDescription(approval: Approval): string {
  if (!approval.approvalIsShell || namesAccount(approval)) return ''
  const said = argumentsOf(approval.approvalToolInput)?.find(([key, value]) => isDescription(key, value))?.[1]
  const words = typeof said === 'string' ? showInvisible(said.trim()) : ''
  return words === approvalTitle(approval).trim() ? '' : words
}

/** What a card shows of its call in boxes, each with its name: a
 *  first-use AWS card's text, or a shell call's command, unless the title is
 *  that command (`titledCommand`), and the call's other
 *  arguments, a working directory say, as the chat's card does. */
function approvalBoxes(approval: Approval): { name: string; text: string }[] {
  const { approvalLabel: label, approvalToolInput: input, approvalFullCommand: command, approvalIsShell: shell } = approval
  const args = (shown: string) => ({ name: i18nT('components.chatInput.approval_input_label'), text: withoutPurpose(callPayload(true, shown, input), !!shell) })
  // A rule's command is in the warning's own box.
  if (approval.approvalDenyRule) return shell && approval.approvalDenyCommand ? [args(approval.approvalDenyCommand)].filter(box => box.text) : []
  if (namesAccount(approval)) return [{ name: label, text: input }]
  // A flagged call shows what it does with, as the chat's card shows of any call.
  if (!shell) return safetyFlag(approval).flagged ? [args('')].filter(box => box.text) : []
  return [
    { name: i18nT('components.chatInput.approval_command_key'), text: titledCommand(approval) ? '' : command },
    args(command),
  ].filter(box => box.text)
}

/** What the page says as the card comes: its title, or in place of `Run a command` the start of
 *  that command, the call it names, then why it was flagged. */
export function approvalSaid(approval: Approval): string {
  const { reason, flagged } = safetyFlag(approval)
  const start = boxedCommand(approval) && !approval.approvalDenyRule
  return [start ? formatRawCommand(approval.approvalLabel) : approvalTitle(approval), approvalCall(approval), safetyFlagText(reason, flagged)].filter(Boolean).join(' ')
}

/** A scope's look: a full-width row whose words wrap, so a long scope reads
 *  in full in the card's width. */
const SCOPE = 'w-full items-start justify-start gap-1.5 rounded-lg px-2.5 py-1 text-left text-[12px] leading-4 font-medium break-words'

interface OverrideScopesProps {
  arm: PressArm
  family?: string
  locked: boolean
  /** The scopes show. The card holds it, so showing them renders the card
   *  and its arm sees the new size. */
  open: boolean
  onOpen: (open: boolean) => void
  /** Sends a scope's decision. */
  onPick: (action: DenyOverrideAction) => void
  /** Deny, the row's first control, unless the card shows it under its body. */
  deny: ReactNode
}

/** Deny and Choose how to allow, then the two scopes it shows: Allow once
 *  first, the narrower grant, then Allow for this session, named for the
 *  rule's family. In flow, not a menu over the card. */
function OverrideScopes({ arm, family, locked, open, onOpen, onPick, deny }: OverrideScopesProps) {
  const list = useId()
  const box = useRef<HTMLDivElement>(null)
  // A card taller than the room scrolls its body: the scopes come into view.
  useEffect(() => { if (open) box.current?.scrollIntoView?.({ block: 'nearest' }) }, [open])
  const waiting = !arm.armed
  const scope = (action: DenyOverrideAction, Icon: typeof Clock, words: string, testId: string) => (
    <Btn type="button" {...COMMITS} onClick={arm.press(() => onPick(action))} disabled={locked} aria-disabled={waiting || undefined} className={cn(SCOPE, CARD_BUTTON_TONE)} data-testid={testId}>
      <Icon size={12} className="mt-0.5 shrink-0 text-warn" aria-hidden="true" />
      <span className="min-w-0">{words}</span>
    </Btn>
  )
  return (
    <>
      <div className="flex flex-wrap justify-end gap-1.5 pt-1 pr-2 pb-2 pl-3">
        {deny}
        <Btn
          type="button"
          onClick={() => onOpen(!open)}
          disabled={locked}
          aria-expanded={open}
          aria-controls={list}
          className={cn(approvalBtnClass, CARD_BUTTON_SM, CARD_BUTTON_TONE)}
          data-testid="deny-override-trigger"
        >
          <ShieldAlert size={12} className="shrink-0 text-warn" aria-hidden="true" />
          {i18nT('components.denyOverride.override')}
          <ChevronDown size={12} className={`shrink-0 ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
        </Btn>
      </div>
      {open && (
        <div ref={box} id={list} role="group" aria-label={i18nT('components.denyOverride.override')} className="pr-2.5 pb-2 pl-(--da-words)" data-testid="deny-override-scopes">
          <ArmFade arm={arm} className="w-full flex-col gap-1">
            {scope('deny_override_once', CheckCircle, i18nT('components.denyOverride.allow_once'), 'deny-override-once')}
            {scope('deny_override_session', Clock, denyOverrideSessionLabel(family), 'deny-override-session')}
          </ArmFade>
        </div>
      )}
    </>
  )
}

/** A yes that says all it covers: as wide as the card, its words wrapped. */
const LONG_ANSWER = 'h-auto max-w-full justify-start py-1 text-left leading-4 whitespace-normal break-words'

/** The row of a security rule's card whose server takes one answer: Deny, then
 *  that answer, which names every scope it covers. */
function OverrideAnswer({ arm, only, words, locked, onPick, deny }: { arm: PressArm; only: 'once' | 'session'; words: string; locked: boolean; onPick: (action: DenyOverrideAction) => void; deny: ReactNode }) {
  return (
    <div className="flex flex-wrap justify-end gap-1.5 pt-1 pr-2 pb-2 pl-3">
      {deny}
      <ArmFade arm={arm} className={only === 'session' ? 'w-full justify-end' : ''}>
        <Btn type="button" {...COMMITS} onClick={arm.press(() => onPick(only === 'once' ? 'deny_override_once' : 'deny_override_session'))} disabled={locked} aria-disabled={!arm.armed || undefined} className={cn(approvalBtnClass, CARD_BUTTON_SM, CARD_BUTTON_TONE, LONG_ANSWER)} data-testid={`deny-override-${only}`}>
          <ShieldAlert size={12} className="mt-0.5 shrink-0 self-start text-warn" aria-hidden="true" />
          <span className="min-w-0">{words}</span>
        </Btn>
      </ArmFade>
    </div>
  )
}

/** Whether the card's body holds more than the card has room for with Deny and
 *  Allow in one row. Read before a paint, and again as the body or what it
 *  holds changes size. *foot*, the row Deny takes then, counts as room: the
 *  two rows are one again only once what the body holds got shorter and fits,
 *  so the card never goes back and forth between them. */
function useTooTall() {
  const [tall, setTall] = useState(false)
  const body = useRef<HTMLDivElement | null>(null)
  const content = useRef<HTMLDivElement | null>(null)
  const foot = useRef<HTMLDivElement | null>(null)
  /** What the body held as Deny left its row. */
  const held = useRef<number | null>(null)
  const look = useCallback(() => {
    const el = body.current
    if (!el) return
    const holds = el.scrollHeight
    const fits = holds <= el.clientHeight + (foot.current?.offsetHeight ?? 0) + 1
    if (!foot.current) {
      held.current = null
      if (!fits) setTall(true)
      return
    }
    held.current ??= holds
    if (fits && holds < held.current) setTall(false)
  }, [])
  useLayoutEffect(look, [look, tall])
  useLayoutEffect(() => {
    if (typeof ResizeObserver !== 'function') return
    const sizes = new ResizeObserver(look)
    for (const box of [body.current, content.current]) if (box) sizes.observe(box)
    return () => sizes.disconnect()
  }, [look])
  return { tall, body, content, foot }
}

export interface ApprovalCardProps {
  approval: Approval
  panel: DesktopAgentPanel
  /** The head row's first control, in the slot: the run's Stop. */
  lead?: ReactNode
  /** A voice speaks: a screen reader reads no warning over it. */
  quiet?: boolean
}

/** The card for `approval.pendingApproval`. Keyed by its request
 *  (`approval.approvalKey`), so a new request arms again. The body scrolls
 *  with its scrollbar hidden at rest, so it fades the edge that hides more of
 *  it (`edgeMask`): a cut never reads as the end of what the person is asked
 *  to allow. */
export function ApprovalCard({ approval, panel, lead, quiet = false }: ApprovalCardProps) {
  const arm = usePressArm(0, desktopAgentBridge()?.pointerAt)
  const [scopes, setScopes] = useState(false)
  const { approvalDenyRule: denyRule, approvalDenyFamily: family, approvalDenyCommand: command, approvalDenyDetail: detail, approvalDenyOnly: only, approvalSessionAllow: sessionAllow } = approval
  const covers = sessionAllowLabel(sessionAllow)
  // A cloud command that cannot be undone: the gateway's word for this one call
  // (`soft_confirm`), or the scopes a yes covers under Trust. Its Allow is never
  // the filled button, as in the chat.
  const risky = !denyRule && isIrreversible(approval.approvalSoftConfirm, sessionAllow)
  const boxes = approvalBoxes(approval)
  const described = commandDescription(approval)
  // What the check or the rule warns of can stand anywhere in the call, so the way to Allow leads past all of it.
  const { flagged, reason } = safetyFlag(approval)
  const why = safetyFlagText(reason, flagged)
  const whole = !!denyRule || !!why
  const helper = helperTask(approval)
  const locked = approval.approvalSubmitting || panel.stopping
  const waiting = !arm.armed
  const decide = (action: string) => { if (panel.cardsOpen()) approval.handleApprovalAction(action) }
  const answer = denyRule ? CARD_BUTTON_SM : CARD_BUTTON
  const [attachBody, bodyEdges, , attachBodyContent] = useScrollEdgesY<HTMLDivElement>()
  const { tall, body, content, foot } = useTooTall()
  const setBody = useCallback((el: HTMLDivElement | null) => { body.current = el; attachBody(el) }, [body, attachBody])
  const setContent = useCallback((el: HTMLDivElement | null) => { content.current = el; attachBodyContent(el) }, [content, attachBodyContent])
  const denyButton = (
    <Btn type="button" onClick={arm.beside(() => decide('rejected'))} disabled={locked} className={`${answer} ${CARD_BUTTON_TONE}`} {...CARD_FOCUS} data-testid="desktop-agent-deny">
      {i18nT('desktopAgent.panel.deny')}
    </Btn>
  )
  return (
    <div
      ref={arm.ref}
      {...CARD_ROOT}
      className={`flex min-h-0 flex-col ${denyRule ? 'w-88 max-w-full' : 'max-w-full min-w-[min(240px,var(--da-room-w,240px))]'}`}
      data-testid="desktop-agent-approval"
      data-deny-override={denyRule ? 'true' : 'false'}
      data-armed={arm.armed ? 'true' : 'false'}
      data-too-tall={tall ? 'true' : 'false'}
    >
      {lead && <div className="flex h-(--da-row) shrink-0 items-center pr-4 pl-(--da-slot)" data-testid="desktop-agent-approval-head">{lead}</div>}
      <div ref={setBody} className={`min-h-0 overflow-y-auto ${edgeMask(bodyEdges)}`} {...edgeAttrs(bodyEdges)} data-testid="desktop-agent-approval-body">
        <div ref={setContent}>
          <p className={`${lead ? '' : 'pt-[calc((var(--da-row)-20px)/2)] '}pr-2.5 pl-(--da-words) text-[14px] leading-5 font-medium break-words whitespace-pre-wrap ${denyRule ? 'text-warn-text' : 'text-text-strong'}`} data-testid="desktop-agent-approval-request">
            {approvalTitle(approval)}
            {approvalCall(approval) && (
              <span className="block font-normal text-text" data-testid="desktop-agent-approval-call">{approvalCall(approval)}</span>
            )}
          </p>
          <SafetyFlagReason flagged={flagged} reason={reason} clamp="line-clamp-3" className="pt-0.5 pr-2.5 pl-(--da-words)" />
          {denyRule && <DenyOverrideWarning compact quiet={quiet} rule={denyRule} family={family} detail={detail} command={command} irreversible={approval.approvalDenyIrreversible} className="pt-0.5 pr-2.5 pb-1.5 pl-(--da-words) leading-4" />}
          {boxes.map(({ name, text }) => (
            <div key={name} className="pt-1 pr-2.5 pl-(--da-words)">
              {/* Two boxes say which is which; the box itself carries the name. */}
              {(boxes.length > 1 || denyRule) && <span aria-hidden="true" className="block pb-0.5 text-[11px] leading-4 text-muted first-letter:uppercase">{name}</span>}
              <CompactCommandBox command={text} label={name} whole={whole} />
            </div>
          ))}
          {described && <p className="m-0 pt-1 pr-2.5 pl-(--da-words) text-[12px] leading-4 break-words whitespace-pre-wrap text-muted" data-testid="desktop-agent-approval-description">{i18nT('desktopAgent.panel.agent_says', { words: described })}</p>}
          {helper?.whole && (
            <details className="pt-1 pr-2.5 pl-(--da-words) text-[12px]" data-testid="desktop-agent-approval-details">
              <summary className="w-fit cursor-pointer text-muted select-none">{i18nT('components.denyOverride.details')}</summary>
              <CompactCommandBox command={helper.whole} label={i18nT('components.chatInput.approval_input_label')} />
            </details>
          )}
          {risky && <div role={quiet ? undefined : 'alert'} className="pt-1 pr-2.5 pl-(--da-words) text-[12px] leading-4 text-text" data-testid="desktop-agent-approval-risk"><HighRiskLine why={approval.approvalSoftConfirmWhy} session={!!covers} /></div>}
          {approval.approvalSpawnReason && <p className="m-0 pt-1 pr-2.5 pl-(--da-words) text-[12px] leading-4 break-words text-warn-text" data-testid="desktop-agent-approval-spawn">{approval.approvalSpawnReason}</p>}
          {denyRule && only ? (
            <OverrideAnswer arm={arm} only={only} words={only === 'once' ? i18nT('components.chatInput.allow_once') : denyOverrideSessionScope(family, approval.approvalDenySession)} locked={locked} onPick={decide} deny={tall ? null : denyButton} />
          ) : denyRule ? (
            <OverrideScopes arm={arm} family={family} locked={locked} open={scopes} onOpen={setScopes} onPick={decide} deny={tall ? null : denyButton} />
          ) : (
            <div className="flex flex-wrap justify-end gap-1.5 pt-1 pr-2 pb-2 pl-(--da-words)">
              {tall && why && <span className="w-full truncate text-[12px] leading-4 text-warn-text" data-testid="desktop-agent-approval-flag-again">{why}</span>}
              {!tall && denyButton}
              <ArmFade arm={arm} className={covers ? 'w-full justify-end' : 'gap-1.5'}>
                <Btn primary={!risky} type="button" {...COMMITS} onClick={arm.press(() => decide('approved'))} disabled={locked} aria-disabled={waiting || undefined} className={cn(answer, covers && LONG_ANSWER, risky && CARD_BUTTON_TONE)} data-testid="desktop-agent-allow">
                  {covers || i18nT(approval.approvalSoftConfirm ? 'components.chatInput.allow_once' : 'desktopAgent.panel.allow')}
                </Btn>
              </ArmFade>
            </div>
          )}
        </div>
      </div>
      {tall && (
        <div ref={foot} className="flex shrink-0 items-center justify-end gap-2 pt-1.5 pr-2 pb-2 pl-(--da-slot)" data-testid="desktop-agent-approval-foot">
          {/* Two lines at most, no taller than Deny. */}
          {bodyEdges.bottom && <span className="min-w-0 flex-1 text-[11px] leading-3.5 text-muted" data-testid="desktop-agent-allow-at-end">{i18nT('desktopAgent.panel.allow_at_end')}</span>}
          {denyButton}
        </div>
      )}
    </div>
  )
}

/** Why the last answer did not land, or what it did: under the card while it
 *  waits, and on the run's face once it is gone. Nothing at all without a
 *  notice, so the box around it stays empty and holds no width on the face.
 *  *quiet*: a voice speaks, and a screen reader reads neither over it.
 *  The error is the panel's own sentence, which reads in full on two or three
 *  lines in every shipped language. */
export function ApprovalNotices({ approval, quiet = false }: { approval: Approval; quiet?: boolean }) {
  const { approvalNotice: notice, approvalNoticeKind: noticeKind } = approval
  // The chat's own words for it name a console this window does not have.
  const failed = noticeKind === 'error' && notice ? i18nT('desktopAgent.panel.answer_not_sent') : null
  const settled = noticeKind !== 'error' && notice ? notice : null
  if (!failed && !settled) return null
  return (
    // No hand-off: the request field's unsent words (`panel.text`); the hand-off
    // would load the chat page over this window. The card stays pending for
    // another try.
    <div className="shrink-0 pr-3 pb-2 pl-(--da-words)">
      <ErrorNotice variant="inline" announce={!quiet} message={failed} onDismiss={() => approval.setApprovalNotice(null)} testId="desktop-agent-approval-error" />
      {settled && <div className="text-[12px] text-muted" role={quiet ? undefined : 'status'} data-testid="desktop-agent-approval-status">{settled}</div>}
    </div>
  )
}
