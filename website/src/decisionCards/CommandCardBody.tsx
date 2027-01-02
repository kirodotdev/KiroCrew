/**
 * What an open command card shows (`useCommandCards`).
 *
 * From the top: who asks, the thing itself in the Bot's own words, the picture the Bot drew for it
 * if it drew one, and the command. The command and the choices are the gateway's own record of the
 * request, read and answered through the same hook as the chat's card (`useToolApproval`,
 * `ApprovalChoices`), as the owner. It stands on a dark ground of its own, which neither the Bot's
 * picture (an `<img>`) nor its colours reach. The choices wait until this page holds the very
 * request the card is of.
 *
 * A command to run oneself has no record behind it: it is a reply's text and says so. Its button
 * only opens today's confirm dialog, and the command then runs in the owner's own terminal
 * (`useRunInTerminal`), as from the card in the chat.
 */
import { useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import { clsx } from 'clsx'
import { ChevronDown, Lock, MessageSquare } from 'lucide-react'
import type { DecisionCard } from '../api/decisionCards'
import type { PendingApproval } from '../types'
import { permissionRowTarget, sameApprovalTarget } from '../types/approvalTarget'
import { useAppDispatch } from '../store'
import { warmSlotCache } from '../store/chatSlice'
import { useToolApproval } from '../components/chat-input/approval'
import { ApprovalChoices, useApprovalCall, type ApprovalButtonLook } from '../components/chat-input/ApprovalChoices'
import { sessionAllowLabel } from '../components/chat-input/sessionAllow'
import { SoftConfirmWarning } from '../components/chat-input/SoftConfirmCard'
import { COMMAND_WRAP, CommandText, edgeAttrs, edgeMask } from '../components/chat-input/CuedScrollBox'
import { DenyOverrideWarning } from '../components/DenyOverrideDropdown'
import ErrorNotice from '../components/ErrorNotice'
import ModeSetAsideNote from '../components/ModeSetAsideNote'
import { SafetyFlagLine } from '../components/SafetyFlagLine'
import { ApprovalSpawnReason, ApprovalSubagentTask, AskedBySubagent } from '../components/chat-input/ApprovalSubagent'
import { RaisedBy } from '../components/chat-input/TypingLockBanner'
import { useRunInTerminal, WithTerminalCopySetting } from '../components/RunInTerminalBtn'
import { useCopyCommand } from '../components/RunYourselfCard'
import { RunInTerminalOriginSlot, RunInTerminalScope } from '../components/runInTerminalScope'
import { Btn } from '../components/ui'
import { useOpenChat } from '../hooks/useOpenChat'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { fmtNumber } from '../i18n/format'
import { showInvisible } from '../utils/invisibleText'
import { isToolPurposeKey } from '../utils/toolPurpose'
import { useTerminalEnabled } from '../utils/terminalRegistry'
import { useMeant } from './CardActions'
import { allowLook, leadOf, ownLook, stripLook } from './commandLook'
import { callNameOf, CommandCards, commandLine, toolNameOf, type TrayCommand } from './useCommandCards'

interface BodyProps<C extends TrayCommand = TrayCommand> {
  card: DecisionCard
  command: C
  botName: string
  titleId: string
  front: boolean
  still?: () => boolean
}
const STILL = () => true

export function CommandCardBody(props: BodyProps) {
  const { command } = props
  return command.is === 'approval'
    ? <ApprovalBody {...props} command={command} />
    : <WithTerminalCopySetting>{willCopy => <RunHost {...props} command={command} willCopy={willCopy} />}</WithTerminalCopySetting>
}

const PAD = 'px-5'

/** *said* with the name in it drawn heavier, wherever the language puts it. */
function Named({ said, name }: { said: string; name: string }) {
  const [before, after = ''] = said.split(NAME)
  return <>{before}<b className="font-semibold text-text">{name}</b>{after}</>
}
const NAME = '\u0000'

/** A chat's title can be its whole first message. At 310 px more of it would take the command's room. */
const CHAT_NAME = 30
function shortName(name: string): string {
  const letters = [...showInvisible(name)]
  return letters.length > CHAT_NAME ? `${letters.slice(0, CHAT_NAME - 1).join('').trimEnd()}…` : letters.join('')
}

/** Who asks, the title's place (the title drawn there is the tray card's shared one) and the Bot's other words. */
function Head({ said, note, card, command, botName, titleId }: { said: string; note?: string; card: DecisionCard; command: TrayCommand; botName: string; titleId: string }) {
  const { titled, rest } = command.words
  // A picture tells the rest of it, and is read out with these very words.
  const drawn = titled && !!command.picture
  return (
    <>
      <div className="flex items-center gap-2 shrink-0 pl-[52px] pr-3.5 pt-3 text-[13px] leading-5 text-muted">
        <span className="min-w-0 truncate"><Named said={said} name={botName} />{note && <> · {note}</>}</span>
        <OpenChat slot={command.slot} />
      </div>
      {/* The shared title goes to this heading's own box, so the edges are its parent's. */}
      <div className={`shrink-0 ${PAD} pt-3`}><h3 id={titleId} data-testid="decision-card-title" data-title-slot="" className="m-0 text-[22px] leading-[1.3] font-bold text-text break-words opacity-0">{card.title}</h3></div>
      {rest && !drawn && (titled
        ? <p data-testid="command-card-said" className={`m-0 shrink-0 ${PAD} pt-1 text-[14px] leading-[1.5] text-muted break-words line-clamp-4`}>{showInvisible(rest)}</p>
        : <Said name={botName} words={rest} />)}
    </>
  )
}

/** The Bot's own words, never to be taken for the gateway's. They go in as an element, not as a value: `Trans` reads tags and
 *  placeholders in its values, and would drop them from what the Bot wrote. */
const Said = ({ name, words }: { name: string; words: string }) => (
  <p data-testid="command-card-said" className={`m-0 shrink-0 ${PAD} pt-1 text-[14px] leading-[1.5] text-muted break-words line-clamp-4`}>
    <Trans i18nKey="decisionCards.command_said" values={{ name }} components={{ words: <Words text={words} /> }} />
  </p>
)
const Words = ({ text }: { text: string }) => <span className="text-text">{showInvisible(text)}</span>

/** The mark every redaction pass of the gateway leaves where it took something out. */
const HIDDEN = '[REDACTED'

/** *input* without the reason the engine puts beside a call's own arguments, when the card
 *  already shows that very reason as the Bot's words. Anything else stays, whatever it is named. */
export function withoutPurpose(input: string, said = ''): string {
  try {
    const v = JSON.parse(input) as Record<string, unknown> | null
    if (!said || !v || typeof v !== 'object' || Array.isArray(v)) return input
    const kept = Object.entries(v).filter(([k, x]) => !(isToolPurposeKey(k) && typeof x === 'string' && x.trim() === said.trim()))
    return kept.length === Object.keys(v).length ? input : kept.length ? JSON.stringify(Object.fromEntries(kept), null, 2) : ''
  } catch { return input }
}

/** Whether *shown* is known to be the call's whole input as it was made: the gateway changed nothing in it, and
 *  neither did this card. Not a start's task, which can be cut and is one of its arguments, and not a file
 *  change drawn as a diff. Only such text is called exact. */
function isWhole(info: PendingApproval, shown: string): boolean {
  if (info.input_whole !== '1' || shown !== info.tool_input) return false
  try { return typeof JSON.parse(shown) === 'object' } catch { return false }
}

/** The Bot's picture. An image can hold no script, no link and no button, and paints nothing outside its own box. */
const Picture = ({ src, words }: { src: string; words: TrayCommand['words'] }) => <div className="shrink-0 px-[18px] pt-3"><img src={src} alt={words.titled ? showInvisible(words.rest) : ''} draggable={false} data-testid="command-card-picture" className="block w-full h-auto pointer-events-none" /></div>

/** The ground the command stands on: across the card down to its foot, or a block of its own under a picture or a warning. */
function Strip({ card, inset, children }: { card: DecisionCard; inset: boolean; children: ReactNode }) {
  return (
    <div data-testid="command-card-strip" style={stripLook((card.look ?? ownLook(false)).accent, inset)} className={`flex flex-col min-h-0 bg-card text-card-fg ${inset ? 'mx-[18px] mt-3.5 px-3.5 py-3 gap-2 rounded-xl' : `mt-4 ${PAD} pt-[18px] pb-3.5 gap-2.5 rounded-b-[inherit] border-t border-border`}`}>
      {children}
    </div>
  )
}

/** A command, whole: it wraps, scrolls in its own box and is never cut short. */
function Exact({ label, tag, text, locked, shell, small }: { label: string; tag?: string; text: string; locked: boolean; shell: boolean; small: boolean }) {
  const { t } = useTranslation()
  const [attach, edges] = useScrollEdgesY<HTMLPreElement>()
  const lines = text.split('\n').length, lead = shell ? leadOf(text) : ''
  // The mark is paint, never a part of the text a person selects or a reader hears.
  const mark = shell && !/^\s*[$#>] /.test(text) ? clsx("before:content-['$_'] before:text-[color:var(--command-mark)]") : ''
  return (
    <div data-testid={locked ? 'command-card-locked' : 'command-card-written'} className={`flex flex-col gap-1.5 shrink ${edges.bottom || edges.top ? 'min-h-[104px]' : 'min-h-[48px]'}`}>
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users scroll the exact command. */}
      <pre ref={attach} tabIndex={0} role="region" aria-label={label} data-testid="command-card-text" {...edgeAttrs(edges)} className={`m-0 min-h-0 overflow-y-auto overscroll-contain whitespace-pre-wrap ${COMMAND_WRAP} font-mono ${!shell ? 'text-[12.5px] leading-[1.55]' : small ? 'text-[13.5px] leading-[1.55]' : 'text-[15px] leading-[1.6]'} text-[color:var(--command)] ${mark} ${edgeMask(edges)}`}>{lead && <b className="font-semibold text-[color:var(--command-lead)]"><CommandText text={lead} /></b>}<CommandText text={text.slice(lead.length)} /></pre>
      <div className="flex items-center gap-1.5 shrink-0 text-[12px] leading-[18px] text-muted">
        {locked && <Lock size={13} strokeWidth={1.75} className="shrink-0" aria-hidden />}
        <span className="min-w-0 break-words">{[label, tag, lines > 1 && t('decisionCards.command_lines', { n: fmtNumber(lines) })].filter(Boolean).join(' · ')}</span>
        {/* The fade alone is invisible when the cut falls on a blank line, and a command that looks whole must be whole. */}
        {edges.bottom && (
          <Btn data-testid="command-card-more" className="relative ml-auto shrink-0 border-0 bg-transparent p-0 text-[12px] font-semibold text-text hover:bg-transparent after:absolute after:-inset-2.5 after:content-['']" onClick={e => { const box = e.currentTarget.parentElement?.previousElementSibling; box?.scrollBy({ top: box.clientHeight * 0.8 }) }}>
            {t('decisionCards.command_more_below')} <ChevronDown size={13} aria-hidden />
          </Btn>
        )}
      </div>
    </div>
  )
}

function OpenChat({ slot }: { slot: string }) {
  const { t } = useTranslation()
  const openChat = useOpenChat()
  const host = useContext(CommandCards)
  return (
    <Btn aria-label={t('decisionCards.command_open_chat')} title={t('decisionCards.command_open_chat')} className="relative ml-auto shrink-0 border-0 bg-transparent p-1 text-muted hover:text-text hover:bg-transparent after:absolute after:-inset-2 after:content-['']" onClick={() => openChat(slot, host?.putAway)}>
      <MessageSquare size={14} aria-hidden />
    </Btn>
  )
}

const FACE = 'relative isolate rounded-[inherit] flex flex-col min-h-0 max-h-full'
const ACTIONS = 'flex flex-wrap items-center justify-end gap-1 shrink-0 [&_button]:min-h-10 [&_button]:text-[14px] [&_button]:leading-none [&_button]:font-semibold [&_button]:rounded-[10px]'
/** The buttons' place on the card's own ground, under a block of its own. */
const ON_CARD = 'px-[18px] pt-3 pb-4'

/** The tray's own buttons: Trust and the solid Allow once stand together at the right, and Reject by itself at the
 *  card's other edge, so no group holds more than two (`max-two-buttons-per-row`). */
const TEXT_KEY = clsx('inline-flex items-center gap-1.5 px-3.5 bg-transparent border border-transparent text-text cursor-pointer font-body hover:bg-[color-mix(in_srgb,var(--text)_8%,transparent)] transition-colors disabled:opacity-50 [&>svg:first-of-type:not(:last-of-type)]:hidden')
const SOLID_KEY = 'inline-flex items-center justify-center gap-1.5 px-5 ml-1.5 bg-accent border border-transparent text-accent-fg cursor-pointer font-body hover:bg-accent-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed'
const TRAY_LOOK: ApprovalButtonLook = { quiet: TEXT_KEY, reject: clsx(TEXT_KEY, 'mr-auto -ml-3.5'), primary: SOLID_KEY }
/** A refused command has two choices, which stay side by side. */
const PAIR_LOOK: ApprovalButtonLook = { ...TRAY_LOOK, reject: TEXT_KEY }

/** The wait before a failed read of the chat is made again: twice as long each time, up to a minute. */
const readAgainMs = (tries: number) => Math.min(3000 * 2 ** tries, 60_000)

/** The answers that are for the one chat, for a time or until it ends. Always allow is not one of them. */
const FOR_THE_CHAT = new Set(['trust_command', 'trust_base', 'trust_reads', 'trust'])

const DONE_WORDS = (decision: string) => (decision === 'approved' || decision === 'deny_override_once' ? 'decisionCards.command_allowed'
  : decision.startsWith('reject') ? 'decisionCards.command_rejected' : 'decisionCards.command_trusted')

function ApprovalBody({ card, command, botName, titleId, front, still = STILL }: BodyProps<Extract<TrayCommand, { is: 'approval' }>>) {
  const { t } = useTranslation()
  const dispatch = useAppDispatch()
  const host = useContext(CommandCards)
  const { slot, info, target, waiting, chat } = command
  // The gateway's and the chat's own words say "this chat". The tray stands on every page, so it says which one:
  // the chat the request is in, also for a worker, whose card goes by its Bot.
  const chatNote = t('decisionCards.command_this_chat', { name: shortName(chat ?? botName) })
  // What this card cannot say itself the tray says: a lesson that was not saved, since the card goes with its
  // answer, and an answer that was not taken once the card no longer stands open: closed, or behind the next one.
  const behind = useRef(false), told = useRef('')
  useLayoutEffect(() => { behind.current = !front; return () => { behind.current = true } }, [front])
  const tell = useCallback((message: string, about: 'lesson' | 'answer') => {
    if (!host || (about === 'answer' && !behind.current)) return false
    told.current = message
    host.tell(card, message)
    return true
  }, [host, card])
  const live = useToolApproval({ slotId: slot, slotApprovalChrome: true, dispatch, only: target, tell })
  // The request on this card and no other: until this page holds its row nothing here can be pressed.
  const here = sameApprovalTarget(permissionRowTarget(live.pendingApproval?.meta as Record<string, unknown> | undefined, slot), target)
  const [tries, setTries] = useState(0)
  useEffect(() => {
    if (here) return
    let again: ReturnType<typeof setTimeout> | undefined, gone = false
    // A read that failed is made again while the card stands open in front: until one lands, it has no buttons.
    void dispatch(warmSlotCache(slot)).then(r => { if (!gone && front && warmSlotCache.rejected.match(r)) again = setTimeout(() => setTries(n => n + 1), readAgainMs(tries)) })
    return () => { gone = true; clearTimeout(again) }
  }, [here, slot, dispatch, tries, front])
  const pressed = useRef('')
  const decide = live.handleApprovalAction
  const approval = useMemo(() => ({
    ...live,
    handleApprovalAction: ((decision, ...rest) => {
      pressed.current = decision
      told.current = ''
      return decide(decision, ...rest)
    }) as typeof decide,
  }), [live, decide])
  // What a press came to, told to the one rule for the card (`stands`). Only the gateway's own word ends it:
  // an answer it did not take leaves the card with the reason on it.
  const { approvalSubmitting, approvalEnd, approvalNotice, approvalNoticeKind } = live
  const sent = useRef(false)
  // Closed while its answer is on the way: nothing here hears the end.
  const leave = useRef(() => {})
  leave.current = () => { if (sent.current) host?.release(card) }
  useEffect(() => () => leave.current(), [])
  useEffect(() => {
    if (sent.current === approvalSubmitting) return
    sent.current = approvalSubmitting
    if (approvalSubmitting) { host?.hold(card); return }
    const decision = pressed.current
    // The request is over without this answer: someone answered it first, yes or no, or it is no
    // longer pending. The gateway says which, and the card ends with that.
    // A success may leave no notice, and the kind is then an older one's.
    const kind = approvalNotice ? approvalNoticeKind : ''
    if (approvalEnd === 'over') host?.finish(card, { label: told.current || String(approvalNotice), as: 'over' })
    else if (!approvalEnd) host?.release(card)
    // The chat's own words for what the answer covers and until when, where it has any: once the card is gone no other line here says it.
    else host?.finish(card, { label: t(DONE_WORDS(decision)), as: decision.startsWith('reject') ? 'refused' : 'taken', receipt: decision !== 'approved' && (kind === 'granted' || kind === 'rejected') ? approvalNotice : undefined, ...(kind === 'granted' && FOR_THE_CHAT.has(decision) && { chatNote }) })
  }, [approvalSubmitting, approvalEnd, approvalNotice, approvalNoticeKind, host, card, t, chatNote])
  const call = useApprovalCall(approval)
  // As on the chat's card: the command, and beside it whatever else the call carries.
  const line = commandLine(info)
  const shown = here ? (approval.approvalIsShell ? call.shownCommand : '') : line, rest = withoutPurpose(here ? call.payload : line ? '' : info.tool_input, info.tool_purpose)
  const hidden = `${shown}${rest}`.includes(HIDDEN)
  const label = t(shown ? (hidden ? 'decisionCards.command_hidden' : 'decisionCards.command_locked') : hidden ? 'decisionCards.tool_hidden' : isWhole(info, rest) ? 'decisionCards.tool_locked' : 'decisionCards.tool_request')
  const denied = here && !!approval.approvalDenyRule
  // Not the row's title, which the model may have written.
  const named = toolNameOf(info), tag = showInvisible(here && call.kindLabel ? [call.kindLabel, info.tool_name].filter(Boolean).join(' · ') : named === 'other' ? '' : named)
  const { guard } = useMeant(still)
  const down = useRef(true)
  const { picture } = command, name = callNameOf(info)
  // The command stands in a block of its own under a picture or the refusal's warning, which states the command itself.
  const inset = !!picture || denied, lone = !shown && !rest && !denied
  const texts = [
    shown && !denied && <Exact key="command" locked shell label={label} text={shown} small={inset} />,
    rest && <Exact key="rest" locked shell={false} small label={shown || denied ? t('components.chatInput.approval_input_label') : label} tag={shown ? undefined : tag} text={rest} />,
    lone && name && <Exact key="name" locked shell={false} small label={t(name.includes(HIDDEN) ? 'decisionCards.tool_hidden' : 'decisionCards.tool_request')} text={name} />,
  ].filter(Boolean)
  const strip = texts.length > 0
  const foot = (
    <>
      {/* No hand-off: what the page under the tray holds (a chat draft, a form) is unsaved local state. */}
      {approvalNotice && approvalNoticeKind === 'error' && <div className={`shrink-0 ${strip && !inset ? '' : `${PAD} pt-3`}`}><ErrorNotice message={String(approvalNotice)} variant="inline" onDismiss={() => live.setApprovalNotice(null)} /></div>}
      {approvalNotice && approvalNoticeKind === 'status' && <p role="status" className={`m-0 shrink-0 text-[13px] text-text ${strip && !inset ? '' : `${PAD} pt-3`}`}>{String(approvalNotice)}</p>}
      <div
        data-decision-actions=""
        className={`${ACTIONS} ${strip && !inset ? 'pt-1 -mr-0.5' : ON_CARD}`}
        style={allowLook(strip && !inset ? undefined : (card.look ?? ownLook(false)).surface)}
        {...guard}
        // A press counts only on a card that stands still, and never as the second click of a double one.
        onPointerDownCapture={() => { down.current = still() }}
        onClickCapture={e => { if (e.detail > 1 || !(e.detail === 0 ? still() : down.current)) { e.preventDefault(); e.stopPropagation() } }}
      >
        {here ? <ApprovalChoices approval={approval} activeSlot={slot} trustInMenu chatNote={chatNote} look={denied ? PAIR_LOOK : TRAY_LOOK} /> : <span role="status" className="min-h-10 inline-flex items-center text-[13px] text-muted">{t('decisionCards.command_reading')}</span>}
      </div>
    </>
  )
  return (
    <div data-testid="command-card-approval" className={FACE}>
      <Head said={t(shown ? 'decisionCards.command_asks' : 'decisionCards.tool_asks', { name: NAME })} note={waiting > 1 ? t('decisionCards.command_more', { n: fmtNumber(waiting - 1) }) : undefined} card={card} command={command} botName={botName} titleId={titleId} />
      {here && <CallNotes approval={approval} chatNote={chatNote} />}
      {denied && <div className={`shrink-0 ${PAD} pt-3`}><DenyOverrideWarning rule={approval.approvalDenyRule} family={approval.approvalDenyFamily} detail={approval.approvalDenyDetail} command={approval.approvalDenyCommand} irreversible={approval.approvalDenyIrreversible} /></div>}
      {here && call.softConfirm && <div className={`shrink-0 ${PAD} pt-3`}><SoftConfirmWarning why={approval.approvalSoftConfirmWhy} sessionAllow={approval.approvalSessionAllow} /></div>}
      {/* Nothing but a title: it is told as the Bot's words, never as the gateway's. */}
      {lone && !name && info.tool && <Said name={botName} words={info.tool} />}
      {picture && <Picture src={picture} words={command.words} />}
      {strip && <Strip card={card} inset={inset}>{texts}{!inset && foot}</Strip>}
      {(!strip || inset) && foot}
    </div>
  )
}

/** What the chat's card says of the call beside its command: who raised it, the gateway's own
 *  warnings and why it asks. A Computer Use call is told in plain words, with the gateway's
 *  warning about one it could not verify. */
function CallNotes({ approval, chatNote }: { approval: ReturnType<typeof useToolApproval>; chatNote: string }) {
  const { approvalRaisedBy, approvalAskedBySubagent, approvalSubagentTask, approvalStep, approvalSpawnReason, approvalModeSetAside, pendingApproval, approvalDenyRule, approvalDenyOnly, approvalSessionAllow } = approval
  return (
    <div data-testid="command-card-notes" className={`flex flex-col gap-1.5 shrink-0 ${PAD} pt-2 text-[12px] empty:hidden [&_p]:!px-0 [&_p]:!py-0 [&_p]:!mt-0`}>
      {(approvalRaisedBy || approvalAskedBySubagent) && <div><RaisedBy name={approvalRaisedBy} /><AskedBySubagent name={approvalAskedBySubagent} /></div>}
      <ApprovalSubagentTask task={approvalSubagentTask} />
      {approvalStep && <p className="m-0 text-[13px] text-text break-words">{approvalStep}</p>}
      <SafetyFlagLine flagged={pendingApproval?.meta?.safety_flagged} />
      <ApprovalSpawnReason reason={approvalSpawnReason} />
      <ModeSetAsideNote reason={approvalModeSetAside} />
      {/* That note says "this chat", and an allow that lasts the session can be a button, with no menu to name the chat in. */}
      {(approvalModeSetAside === 'wake_shared_crew' || (approvalDenyRule ? approvalDenyOnly === 'session' : !!sessionAllowLabel(approvalSessionAllow))) && <p data-testid="command-card-chat" className="m-0 leading-5 text-muted break-words">{chatNote}</p>}
    </div>
  )
}

type RunProps = BodyProps<Extract<TrayCommand, { is: 'run' }>> & { willCopy: boolean }

function RunHost(props: RunProps) {
  const host = useContext(CommandCards)
  return (
    <RunInTerminalScope.Provider value={host?.scope ?? null}>
      <RunInTerminalOriginSlot.Provider value={props.command.slot}>
        <RunBody {...props} />
      </RunInTerminalOriginSlot.Provider>
    </RunInTerminalScope.Provider>
  )
}

function RunBody({ card, command, botName, titleId, willCopy, still = STILL }: RunProps) {
  const { t } = useTranslation()
  const host = useContext(CommandCards)
  const terminal = useTerminalEnabled()
  const { code, picture } = command
  const { status, noAnswer, clearNoAnswer, askToRun, dialog } = useRunInTerminal({ code, willCopy, source: 'run_yourself', elsewhere: true })
  const { copied, copyFailed, copy, clearCopyFailed } = useCopyCommand(code)
  const { guard, meant } = useMeant(still)
  const runs = terminal && !noAnswer, inset = !!picture, failed = host?.runErrors.get(card.card_id)
  const told = (message: string, onDismiss: () => void) => <div className={`shrink-0 ${inset ? `${PAD} pt-3` : ''}`}><ErrorNotice message={message} variant="inline" onDismiss={onDismiss} /></div>
  // How a run ends is heard by the tray (`useCommandCards`): this card may be closed by then.
  const foot = (
    <>
      {!terminal && <p className={`m-0 shrink-0 text-[13px] leading-[1.45] text-muted ${inset ? `${PAD} pt-3` : ''}`}>{t('components.runYourselfCard.no_terminal')}</p>}
      {failed ? told(failed, () => host?.clearRunError(card)) : terminal && noAnswer && told(t('components.runYourselfCard.run_unanswered'), clearNoAnswer)}
      {copyFailed && told(t('components.runYourselfCard.copy_failed'), clearCopyFailed)}
      <div data-decision-actions="" className={`${ACTIONS} ${inset ? ON_CARD : 'pt-1 -mr-0.5'}`} {...guard}>
        <Btn type="button" className={clsx(runs ? TEXT_KEY : SOLID_KEY, 'hover:border-transparent')} onClick={() => void copy()}>{t(copied ? 'components.monacoCodeBlock.copied' : 'components.monacoCodeBlock.copy')}</Btn>
        {runs && <Btn type="button" className={clsx(SOLID_KEY, 'hover:border-transparent')} onClick={e => meant(e, askToRun)}>{t(status === 'copied' ? 'components.runInTerminalBtn.copied_paste_into_terminal' : 'components.runInTerminalBtn.run_in_terminal')}</Btn>}
      </div>
    </>
  )
  return (
    <div data-testid="command-card-run" className={FACE}>
      <Head said={t('decisionCards.command_hands', { name: NAME })} card={card} command={command} botName={botName} titleId={titleId} />
      {picture && <Picture src={picture} words={command.words} />}
      <Strip card={card} inset={inset}>
        {/* The tray stands on every page, so "this chat" would be another one. */}
        <Exact locked={false} shell small={inset} label={t(card.owner_kind === 'bot' ? 'decisionCards.command_written' : 'decisionCards.command_written_chat', { name: shortName(botName) })} text={code} />
        {!inset && foot}
      </Strip>
      {inset && foot}
      {dialog}
    </div>
  )
}
