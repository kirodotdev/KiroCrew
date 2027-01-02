import { Fragment, useEffect, useId, useLayoutEffect, useRef, useState, type ComponentPropsWithoutRef, type KeyboardEvent, type ReactNode } from 'react'
import { Handshake, Shield, ShieldPlus, ShieldCheck, BookOpen, ChevronDown } from 'lucide-react'
import { Trans } from 'react-i18next'
import {
  DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem, DropdownMenuRadioItem, DropdownMenuRadioSegments, DropdownMenuSeparator,
} from './ui/dropdown-menu'
import { baseCommandLabel, trustBasePattern } from '../utils/trustPatterns'
import { GRANT_DURATIONS, grantEndsAt, type GrantDuration } from '../utils/grantDuration'
import { fmtTime } from '../i18n/format'

import { i18nT } from '../i18n/t'
import { usePaneOnline } from '../lib/offlineReading'
import { offlineMenuRow } from '../utils/offline'
import { guideTrustRoot, GuideTrustRootProvider } from '../guide/trustRoot'
import { CommandFamily } from './chat-input/commandFamily'
import { showInvisible } from '../utils/invisibleText'
import { COMMAND_WRAP, CommandText, CuedMenuContent, CuedScrollBox, MenuChatNote, PendingCallItem, pageScrollBox, type PendingCall } from './chat-input/CuedScrollBox'
import { Btn } from './ui'
import { CONFIRM_DEAD_TIME_MS } from './useOverLimitSendConfirm'
interface TrustDropdownProps {
  fullCommand: string
  baseCommand: string
  isShell: boolean
  /** Whether the approval carries an actual tool command. Agent-role channel
      approvals pass false because command-scoped tiers would describe the
      wrong thing and emit decisions (`trust_command` / `trust_base`) the
      channel backend refuses; shell-command channel approvals pass true.
      Explicit rather than inferred from `fullCommand`, so command-bearing
      surfaces keep every tier no matter what the command text looks like. */
  hasCommand?: boolean
  /** Whether the base tier can be granted, when that differs from `hasCommand`: in a
      chained command one program can refuse the exact grant and another still take
      its own. Omitted, it follows `hasCommand`. */
  hasBase?: boolean
  disabled?: boolean
  className?: string
  // Overrides the catalog key for the "trust all tools" option. The default
  // label reads as session-scoped; a surface whose `trust` decision grants
  // something wider (e.g. channel-wide and persisted to disk) must pass a key
  // that names the actual grant, so consent matches what is being consented to.
  trustAllLabelKey?: string
  /** Catalog key for the read-only tier ("Trust reads"), which grants standing
      approval for read-only commands. Set only by a surface whose pending call
      IS read-only; omitted, the tier does not render. It lives in this menu
      rather than beside it because the approval row is capped at the three
      controls it already carries (`max-two-buttons-per-row`), and a dropdown
      trigger counts as one however many tiers it holds. */
  trustReadsLabelKey?: string
  /** False withholds the session-wide tier, for a card that carries no
      server proof that a standing grant can be recorded. Offering it there
      would name a decision the backend refuses (#5400, #5434, #5486). */
  showTrustAll?: boolean
  /** False withholds the base tier on the server's own word that no base is
      derivable from the pending command (compound, quoted, env-prefixed): the
      endpoint would refuse the grant, and a first-token label would describe
      a scope it never records. Default true keeps every other surface's
      shell-title derivation. */
  showTrustBase?: boolean
  /** Catalog keys for the two per-command tiers, for a surface whose grants
      are scoped differently from chat's (a channel grant is agent-scoped and
      lasts until restart). Same contract as `trustAllLabelKey`: the label must
      name the actual grant. Both keys place the command or base with a
      `<mono/>` slot, which this component fills, and take `labelValues`. */
  trustCommandLabelKey?: string
  trustBaseLabelKey?: string
  /** The plain menu's all-tools row takes two clicks, as the timed menu's does:
      the first arms it, the second grants. For the chat approval card when it
      keeps the plain menu (a browser site grant), so every card asks the same. */
  confirmTrustAll?: boolean
  /** Extra interpolation values for the tier labels (e.g. `role`). */
  labelValues?: Record<string, string>
  /** Gives the command-scoped tiers a lifetime: the menu opens with one
      duration choice (an hour, the rest of today, this session) above one row
      per scope, and each command row names the lifetime it would grant, so no
      row reads as permanent. Only a surface whose endpoint records
      `ttl_seconds` on the grant sets it; elsewhere the menu keeps its plain
      rows, because a label naming a lifetime the backend never records would
      be consent to a grant that is not the one made.

      The exact-command row prints `fullCommand` whole itself, so the string
      being consented to is read where it is chosen (see `TimedTrustMenu`). */
  timedGrants?: boolean
  /** The server-derived `@server/tool` an approval card may grant for good
      ("Always allow this tool"). Fired as `always_allow_tool` with this ref as
      its pattern, which the server only checks against the card's own. */
  alwaysAllowTool?: string
  /** Why that grant is refused for this card; renders the row disabled with it. */
  alwaysAllowRefusal?: string
  /** With `timedGrants`: what the exact-match row grants. A shell command is
      an exact "command", shown on the card; any other tool's grant is a
      "call" scope, the tool (and file) the server keys it on, which the row
      prints itself. */
  commandNoun?: 'command' | 'call'
  /** With `timedGrants`: the pending call as the card shows it, its command (if
      any) and the rest of its input. Every row here also approves that call, and
      the open menu covers the card, so the menu prints it at its top unless the
      exact-command row already prints all of it. */
  pendingCall?: PendingCall
  /** Which chat "this chat" means in the rows, from a view outside that chat (`MenuChatNote`). */
  chatNote?: string
  /** Passed to the menu. The approval card sets it, so on touch an outside tap
      only closes the menu instead of also reaching the control under it (see
      `DropdownMenu`). */
  modal?: boolean
  /** Keeps the menu when one tier is left. The decision tray sets it: its row sits
      under a thumb, where the widest grant as a wide button of its own is one slip
      from Allow once. The tier, what it grants and its two clicks stay the same. */
  alwaysMenu?: boolean
  /** `ttlSeconds` is present only for a timed grant, and is the grant's
      lifetime in whole seconds. */
  onAction: (action: string, pattern?: string, ttlSeconds?: number) => void
}

/** How long a command-scoped grant lasts: one of the two timed choices, or the
 *  rest of the chat session (no `ttl_seconds`, the grant the row always made). */
type Lifetime = GrantDuration | 'session'

/** Menu order: shortest first, so the widest lifetime is the last one read. */
const LIFETIMES: readonly Lifetime[] = [...GRANT_DURATIONS, 'session']

/** The rows the duration choice applies to: only these grants record a lifetime. */
const TIMED_ROWS = new Set(['trust_command', 'trust_base'])
/** The rows under the "Until this chat ends" heading: their grant lasts the
 *  chat whatever the duration says. All tools has its own section, whose
 *  caption says the same. */
const SESSION_ROWS = new Set(['trust_reads'])

const DURATION_KEYS: Record<Lifetime, string> = {
  hour: 'components.trustDropdown.duration_hour',
  today: 'components.trustDropdown.duration_today',
  session: 'components.trustDropdown.duration_session',
}

/** The caption under the duration choice: when the chosen lifetime ends. The
 *  rows name only what they trust, so this is where the lifetime is read, and
 *  each timed row is described by it. The hour's line takes the clock time. */
const DURATION_ENDS_KEYS: Record<Lifetime, string> = {
  hour: 'components.trustDropdown.duration_hour_until',
  today: 'components.trustDropdown.duration_today_until',
  session: 'components.trustDropdown.duration_session_until',
}

/** True while a confirm would land inside the dead time after arming: the
 *  second click of a double click, or a held key's repeat, is not a second
 *  decision (as for the over-limit send, `useOverLimitSendConfirm`). */
const tooSoonToConfirm = (armedAt: number) => Date.now() - armedAt < CONFIRM_DEAD_TIME_MS

/** A held Enter or Space: the browser (and Radix, for a menu row) clicks again
 *  on each repeat, so a key held past the dead time would confirm All tools
 *  from one press. A repeat is never a second decision; it is dropped. */
const isHeldSelectKey = (e: KeyboardEvent<HTMLElement>) => e.repeat && (e.key === 'Enter' || e.key === ' ')

/** The all-tools grant as the menu's only control. It is the widest grant and
 *  names no command, so it takes two clicks: the first arms it and it says what
 *  the second does. It disarms when it loses focus, on Escape, or on a press
 *  anywhere else (Safari and Firefox on macOS do not focus a clicked button, so
 *  it never loses focus there). */
function LoneTrustAllButton({ disabled, className, idleLabel, confirmLabel, onConfirm }: { disabled?: boolean; className?: string; idleLabel: string; confirmLabel: string; onConfirm: () => void }) {
  const [armed, setArmed] = useState(false)
  const armedAt = useRef(0)
  const ref = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const button = ref.current
    if (!armed || !button) return
    const disarm = (e: PointerEvent) => { if (!(e.target instanceof Node && button.contains(e.target))) setArmed(false) }
    document.addEventListener('pointerdown', disarm, true)
    return () => document.removeEventListener('pointerdown', disarm, true)
  }, [armed])
  return (
    <Btn
      ref={ref}
      disabled={disabled}
      className={className}
      onClick={() => {
        if (!armed) { armedAt.current = Date.now(); setArmed(true); return }
        if (!tooSoonToConfirm(armedAt.current)) onConfirm()
      }}
      onBlur={() => setArmed(false)}
      onKeyDown={e => {
        if (isHeldSelectKey(e)) { e.preventDefault(); return }
        if (e.key === 'Escape') setArmed(false)
      }}
    >
      <ShieldCheck size={12} className="shrink-0 text-warn" />
      {/* Both labels share one grid cell, the other one drawn invisibly from
          an attribute, so the button is as wide armed as idle and the second
          click lands where the first did. The reserve is not in the text. */}
      <span className="grid min-w-0">
        <span className="col-start-1 row-start-1" aria-live="polite">{armed ? confirmLabel : idleLabel}</span>
        <span aria-hidden className="col-start-1 row-start-1 invisible after:content-[attr(data-reserve)]" data-reserve={armed ? idleLabel : confirmLabel} />
      </span>
    </Btn>
  )
}

/** The Duration row's track (`[role="group"]`) on one line while that line
 *  fits the row, else stacked (`data-stacked`: one full-width row per
 *  choice). Measured, not a width breakpoint: how wide the one line is depends
 *  on the language, and a fixed breakpoint that held German or the
 *  pseudolocale would stack English too. Re-measured on every resize of the
 *  row, before paint, with the track back on one line first. */
function useStackWhenOverflowing(open: boolean) {
  const [row, setRow] = useState<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    if (!open || !row) return
    const measure = () => {
      const track = row.querySelector<HTMLElement>('[role="group"]')
      if (!track) return
      track.removeAttribute('data-stacked')
      const s = getComputedStyle(row)
      const room = row.clientWidth - parseFloat(s.paddingLeft || '0') - parseFloat(s.paddingRight || '0')
      if (track.scrollWidth > room + 0.5) track.setAttribute('data-stacked', '')
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(row)
    return () => ro.disconnect()
  }, [open, row])
  return setRow
}

/** One grant row, at the size both shapes of the menu share. The icon sits
 *  on the label's first line (12px icon in an 18px line), not centred on the
 *  whole row, which on the exact-command row is mostly the command's box. */
function TrustRow({ onSelect, ...props }: ComponentPropsWithoutRef<typeof DropdownMenuItem>) {
  // A grant is a gateway write: in a pane reading offline the row stays in its
  // menu, dimmed, and refuses (the menu stays open on the refusal).
  const paneOnline = usePaneOnline()
  // PageUp / PageDown page through a row's own bounded box (the exact command)
  // before they move between rows.
  // A held Enter or Space selects once (`isHeldSelectKey`): Radix skips its
  // own select when this handler prevents the key's default.
  return <DropdownMenuItem className="items-start gap-2 text-[12px] [&>svg]:mt-[3px]" onKeyDown={e => { if (isHeldSelectKey(e)) e.preventDefault(); else pageScrollBox(e) }} {...props}
    {...(paneOnline ? { onSelect } : offlineMenuRow(false, i18nT('utils.offline.answer_approvals'), '', () => {}))} />
}

/** The always-allow row's body, in every shape: the `@server/tool` ref it grants
 *  for good, whole, or the reason it is refused. The ref is printed here because
 *  the card chips that name the tool sit under the open menu. A menu row
 *  (`undoHint`) also says where the grant is turned off again, as a caption
 *  like the All tools row's; a lone button stays a compact control without it. */
function AlwaysAllowBody({ tool, refusal, undoHint = false }: { tool?: string; refusal?: string; undoHint?: boolean }) {
  return (
    <span className="min-w-0">
      {i18nT('components.trustDropdown.always_allow_this_tool')}
      {tool
        ? <> <span data-testid="trust-always-ref" className={`bg-bg-elevated px-1.5 py-0.5 rounded font-mono ${COMMAND_WRAP} border border-border`}>{showInvisible(tool)}</span>
          {undoHint && <span data-testid="trust-always-undo" className="block text-muted text-[11px]">{i18nT('components.trustDropdown.always_allow_undo_hint')}</span>}</>
        : refusal ? <span className="block text-muted text-[11px]">{refusal}</span> : null}
    </span>
  )
}

export default function TrustDropdown(props: TrustDropdownProps) {
  // Two shapes of one menu. Which one is the surface's choice, made once and
  // never changed for a mounted card, so each shape owns its own state.
  return props.timedGrants ? <TimedTrustMenu {...props} /> : <PlainTrustMenu {...props} />
}

function PlainTrustMenu({ fullCommand, baseCommand, isShell, hasCommand = true, hasBase = hasCommand, disabled, className, trustAllLabelKey, trustReadsLabelKey, showTrustAll = true, showTrustBase = true, trustCommandLabelKey, trustBaseLabelKey, labelValues, alwaysAllowTool, alwaysAllowRefusal, confirmTrustAll = false, pendingCall, chatNote, modal, alwaysMenu = false, onAction }: TrustDropdownProps) {
  const [open, setOpen] = useState(false)
  // `confirmTrustAll`: the all-tools row is armed by its first choice; closing
  // the menu disarms it.
  const [armed, setArmed] = useState(false)
  const chatNoteId = useId()
  const armedAt = useRef(0)

  // Pattern shaping lives in utils/trustPatterns so every surface that offers
  // tiered trust grants an identical scope for the same click.
  const basePattern = trustBasePattern(baseCommand)
  // What the menu SHOWS draws hidden characters as their code; each grant
  // still sends the original command and base.
  const baseLabel = showInvisible(baseCommandLabel(baseCommand))
  const commandKey = trustCommandLabelKey ?? 'components.trustDropdown.trust_this_command'
  const baseKey = trustBaseLabelKey ?? 'components.trustDropdown.trust_all_base'

  // One list, built once, so the count below and the items rendered can never
  // disagree. The command label is interpolated INTO a whole sentence rather
  // than glued between two fragments: word order around a quoted operand
  // differs per language, and a fragment pair can only express the English one.
  const tiers: {
    action: string
    /** Fires this tier's decision. A closure rather than an (action, pattern)
     *  pair so a pattern-less tier calls ``onAction`` with ONE argument, the
     *  shape every consuming surface is written against. */
    fire: () => void
    icon: ReactNode
    /** The menu item's body, and the whole label of the collapsed button. */
    body: ReactNode
    /** A row shown with its reason but not choosable. */
    disabled?: boolean
    /** Replaces `fire` when choosing the row does something else first (arms it). */
    select?: (e: Event) => void
  }[] = []
  if (hasCommand) {
    tiers.push({
      action: 'trust_command',
      fire: () => onAction('trust_command', fullCommand),
      icon: <Shield size={12} className="shrink-0 text-accent" />,
      // The WHOLE command, never a shortened one. This grant is an exact-STRING
      // match, so the label is not a description of the scope -- it IS the
      // scope. Any elision leaves two commands that differ only inside the cut
      // rendering identically, and the `title` below was the only way back to
      // the rest: `title` needs a pointer, so on touch the elided label was the
      // entire basis for the grant (#4700). No `truncate` either -- a CSS
      // ellipsis would clip what the string kept. The label wraps instead, over
      // as many lines as it needs: `COMMAND_WRAP` breaks at spaces and splits a
      // token only when it alone is wider than the line (a sha, a base64
      // argument), the menu's viewport-aware max-width bounds the width,
      // and DropdownMenuContent's own max-height + `overflow-y-auto` bound the
      // height, so even a pathological command scrolls inside the menu rather
      // than running off screen. `title` stays for the pointer user, who gets
      // the command as one unwrapped line.
      //
      // `whitespace-pre-wrap` because HTML's default `white-space: normal`
      // COLLAPSES runs of whitespace, which is the same defect as an elision:
      // `grep "a  b" f` would render as `grep "a b" f` and ask for consent to a
      // string the user never saw. `COMMAND_WRAP` governs where a word may
      // break, not whether spaces survive, so it does not cover this.
      //
      // `COMMAND_WRAP` sits on the COMMAND span alone. The words around it are
      // prose in the reader's language and wrap at spaces only; the command,
      // which may have no spaces, also splits a token too long for the line.
      // No `aria-label` beside the visible text: the row's accessible name is
      // its own content, which is now the whole command, so an added label
      // could only duplicate it -- and would silently stop matching the visible
      // one the day either changes (WCAG 2.5.3).
      //
      // The command is the <mono/> chip's child, never a value: <Trans> parses
      // its string as markup, so a value would be parsed with it.
      body: (
        <span className="min-w-0 whitespace-pre-wrap" title={showInvisible(fullCommand)}>
          <Trans
            i18nKey={commandKey}
            values={labelValues}
            components={{ mono: <span className={`bg-bg-elevated px-1.5 py-0.5 rounded font-mono ${COMMAND_WRAP} border border-border`}><CommandText text={fullCommand} /></span> }}
          />
        </span>
      ),
    })
  }
  if (hasBase && isShell && showTrustBase) {
    tiers.push({
      action: 'trust_base',
      fire: () => onAction('trust_base', basePattern),
      icon: <ShieldPlus size={12} className="shrink-0 text-ok" />,
      body: (
        <span className="truncate">
          <Trans
            i18nKey={baseKey}
            values={labelValues}
            components={{ mono: <span className="font-mono">{baseLabel}</span> }}
          />
        </span>
      ),
    })
  }
  if (trustReadsLabelKey) {
    tiers.push({
      action: 'trust_reads',
      fire: () => onAction('trust_reads'),
      icon: <BookOpen size={12} className="shrink-0 text-accent" />,
      body: <span className="min-w-0">{i18nT(trustReadsLabelKey)}</span>,
    })
  }
  if (alwaysAllowTool || alwaysAllowRefusal) {
    tiers.push({
      action: 'always_allow_tool',
      fire: () => { if (alwaysAllowTool) onAction('always_allow_tool', alwaysAllowTool) },
      icon: <ShieldCheck size={12} className="shrink-0 text-ok" />,
      disabled: !alwaysAllowTool,
      body: <AlwaysAllowBody tool={alwaysAllowTool} refusal={alwaysAllowRefusal} undoHint />,
    })
  }
  const confirmLabel = i18nT('components.trustDropdown.scope_all_confirm')
  const trustAllLabel = trustAllLabelKey
    ? i18nT(trustAllLabelKey)
    : i18nT('components.trustDropdown.trust_all_tools')
  if (showTrustAll) {
    tiers.push({
      action: 'trust',
      fire: () => onAction('trust'),
      // With `confirmTrustAll` the first choice only arms the row: the menu
      // stays open and the row says what the next choice does.
      select: confirmTrustAll ? e => {
        // The confirm closes the menu, as the timed menu's does, so the armed
        // row cannot send the grant again while the decision is in flight.
        if (armed && !tooSoonToConfirm(armedAt.current)) { onAction('trust'); return }
        // The arming click, and a second click inside the dead time (the same
        // gesture), keep the menu open.
        e.preventDefault()
        if (!armed) { armedAt.current = Date.now(); setArmed(true) }
      } : undefined,
      icon: <ShieldCheck size={12} className="shrink-0 text-warn" />,
      // min-w-0 lets a long scope-qualified label wrap inside the menu's
      // viewport-aware width cap instead of overflowing it.
      body: <span className={`min-w-0 ${armed ? 'font-semibold' : ''}`} aria-live={confirmTrustAll ? 'polite' : undefined}>{armed ? confirmLabel : trustAllLabel}</span>,
    })
  }

  if (tiers.length === 0) return null
  // Always allow is no grant for the chat.
  const noted = !!chatNote && tiers.some(tier => tier.action !== 'always_allow_tool')

  // A ONE-tier menu is not a menu. Cold readers took the lone floating item for
  // a tooltip and the bare "Trust" trigger for something that might already be
  // the grant, so the one control they could safely reach for was the one that
  // said nothing. With a single tier the trigger IS that tier: it carries the
  // tier's own label, so the scope is on the control the user clicks. Two or
  // more tiers keep the disclosure, where the verb plus a chevron reads as
  // "there are choices behind this".
  if (tiers.length === 1 && !alwaysMenu) {
    const only = tiers[0]
    if (only.action === 'trust' && confirmTrustAll) {
      return <LoneTrustAllButton disabled={disabled} className={className} idleLabel={trustAllLabel} confirmLabel={confirmLabel} onConfirm={only.fire} />
    }
    return (
      <Btn
        disabled={disabled || only.disabled}
        className={className}
        onClick={only.fire}
      >
        {only.icon}
        {only.action === 'always_allow_tool' ? <AlwaysAllowBody tool={alwaysAllowTool} refusal={alwaysAllowRefusal} /> : only.body}
      </Btn>
    )
  }

  return (
    // A trust grant is the agent's own ceiling, wherever the menu is used:
    // the provider marks what it portals, the content says so itself as well.
    <GuideTrustRootProvider>
      <DropdownMenu open={open} onOpenChange={next => { if (!next) setArmed(false); setOpen(next) }} modal={modal}>
        <DropdownMenuTrigger asChild>
          <button disabled={disabled} className={className}>
            <Handshake size={12} className="shrink-0" />{i18nT('components.trustDropdown.trust')}<ChevronDown size={10} className="shrink-0 opacity-70" />
          </button>
        </DropdownMenuTrigger>
        {/* The width cap is viewport-aware: a flat max-w overflows a narrow screen
            (measured at 320px, the menu reached 440px and ran off the right edge),
            which hides the very label this menu exists to make readable. */}
        <DropdownMenuContent side="top" align="end" className="min-w-[min(220px,calc(100vw-16px))] max-w-[min(450px,calc(100vw-2rem))]" aria-describedby={noted ? chatNoteId : undefined} {...guideTrustRoot}>
          {noted && <MenuChatNote id={chatNoteId} text={chatNote!} />}
          {/* Every row also runs the pending call, which the open menu covers
              on the approval card (a browser site grant's op and arguments):
              printed first, as the timed menu prints it. Only the card passes
              one; a surface that keeps its request in view passes none. */}
          {pendingCall && (pendingCall.command || pendingCall.input || pendingCall.tool?.name) && (
            <PendingCallItem testId="trust-pending-call" label={i18nT('components.trustDropdown.pending_call_label')} call={pendingCall} />
          )}
          {tiers.map(tier => (
            <TrustRow key={tier.action} disabled={tier.disabled} onSelect={tier.select ?? tier.fire}>
              {tier.icon}
              {tier.body}
            </TrustRow>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </GuideTrustRootProvider>
  )
}

/**
 * The chat approval card's menu: one duration choice on top, one row per scope.
 *
 * WHERE THE COMMAND IS READ. The exact-command grant is an exact-STRING match,
 * so the string is the scope (see the command row in `PlainTrustMenu`, which
 * prints it for that reason). This row prints it too, whole and verbatim, in a
 * bounded box that fades at whichever edge hides text. The card's own box may
 * be covered by this menu, scrolled, or out of the pane on a short screen; the
 * row never depends on it, so the menu needs no placement of its own. Every
 * row also approves the pending call, so the menu prints that call at its top
 * (`pendingCall`) when the exact-command row does not already hold all of it.
 *
 * WHAT THE DURATION COVERS. Only the command and family rows take a lifetime,
 * because only those grants record one. The read-only and all-tools rows last
 * the session whatever the choice above says, and each says so itself; the
 * always-allow row lasts until it is removed in settings.
 *
 * The duration choice is three `menuitemradio` rows laid out as one segmented
 * control, not buttons: a Radix menu takes Tab for itself, so a plain button
 * inside it is out of the keyboard's reach, while radio items sit in the same
 * arrow-key order as the rows below and announce which lifetime is in effect.
 */
function TimedTrustMenu({ fullCommand, baseCommand, isShell, hasCommand = true, hasBase = hasCommand, disabled, className, trustAllLabelKey, trustReadsLabelKey, showTrustAll = true, showTrustBase = true, alwaysAllowTool, alwaysAllowRefusal, commandNoun = 'command', pendingCall, chatNote, modal, alwaysMenu = false, onAction }: TrustDropdownProps) {
  const [open, setOpen] = useState(false)
  const [lifetime, setLifetime] = useState<Lifetime>('session')
  // When a timed lifetime ends, fixed at the moment it is chosen: the caption
  // states this time and a row sends the seconds left until it, so the grant
  // never outlasts what the caption said however long the menu stays open.
  const [deadline, setDeadline] = useState(0)
  // The caption names the clock time for the hour, and for Today whenever its
  // end is not midnight: on a 25-hour day (a DST fall-back) the server's
  // one-day ceiling ends the grant an hour before midnight.
  const end = new Date(deadline)
  const endsAtClock = lifetime === 'hour' || (lifetime === 'today' && !!(end.getHours() || end.getMinutes() || end.getSeconds()))
  const chooseLifetime = (choice: Lifetime) => {
    setLifetime(choice)
    setDeadline(choice === 'session' ? 0 : grantEndsAt(choice, new Date()))
  }
  // The all-tools grant is the widest one here and names no command, so it
  // takes two clicks: the first arms the row, which then says what a second
  // click does. In the menu, choosing a duration or closing the menu disarms
  // it; the lone all-tools control is `LoneTrustAllButton`.
  const [armed, setArmed] = useState(false)
  const chatNoteId = useId()
  const armedAt = useRef(0)
  const durationLabelId = useId()
  const durationEndsId = useId()
  const durationRowRef = useStackWhenOverflowing(open)
  const basePattern = trustBasePattern(baseCommand)
  const showCommand = hasCommand
  const showBase = hasBase && isShell && showTrustBase
  const showReads = !!trustReadsLabelKey
  const showAlways = !!(alwaysAllowTool || alwaysAllowRefusal)
  const allConfirmLabel = i18nT('components.trustDropdown.scope_all_confirm')
  const allLabel = armed ? allConfirmLabel : i18nT(trustAllLabelKey ?? 'components.trustDropdown.scope_all')
  const idleAllLabel = i18nT(trustAllLabelKey ?? 'components.trustDropdown.trust_all_tools_chat')
  // The lone button's body. A refused grant stays visible, with its reason. The
  // menu row builds its own, with the undo hint.
  const loneAlwaysBody = <AlwaysAllowBody tool={alwaysAllowTool} refusal={alwaysAllowRefusal} />
  // Every row also runs the pending call, which the open menu covers on the
  // card. Printed once at the top, unless the exact-command row's box already
  // holds all of it (a shell command with nothing else in its input).
  const hasCall = !!pendingCall && !!(pendingCall.command || pendingCall.input || pendingCall.tool?.name)
  const rowPrintsCall = showCommand && commandNoun === 'command' && !!pendingCall && pendingCall.command === fullCommand && !pendingCall.input
  const showCall = hasCall && !rowPrintsCall
  const fireAlways = () => { if (alwaysAllowTool) onAction('always_allow_tool', alwaysAllowTool) }

  if (!showCommand && !showBase && !showReads && !showTrustAll && !showAlways) return null

  // The lifetime is measured at the click, so "until midnight" ends at the
  // midnight the user is in when they choose it.
  const ttl = (): [] | [number] => (lifetime === 'session' ? [] : [Math.ceil((deadline - Date.now()) / 1000)])
  // A timed row picked after its lifetime has run out (the hour passed, or
  // midnight did) grants nothing: the menu stays open on that lifetime taken
  // afresh, with its new end in the caption, for a second, informed pick.
  const timed = (fire: () => void) => (e: Event) => {
    if (lifetime !== 'session' && deadline - Date.now() < 1000) {
      e.preventDefault()
      chooseLifetime(lifetime)
      return
    }
    fire()
  }

  // A ONE-tier menu is not a menu (see `PlainTrustMenu`): the control carries
  // the tier's own label. Only the tiers that take no lifetime can stand
  // alone this way; a lone command tier still has a duration to choose.
  if (!alwaysMenu && !showCommand && !showBase && [showReads, showTrustAll, showAlways].filter(Boolean).length === 1) {
    if (showAlways) {
      return (
        <Btn disabled={disabled || !alwaysAllowTool} className={className} onClick={fireAlways}>
          <ShieldCheck size={12} className="shrink-0 text-ok" />
          {loneAlwaysBody}
        </Btn>
      )
    }
    if (showReads) {
      return (
        <Btn disabled={disabled} className={className} onClick={() => onAction('trust_reads')}>
          <BookOpen size={12} className="shrink-0 text-accent" />
          <span className="min-w-0">{i18nT(trustReadsLabelKey!)}</span>
        </Btn>
      )
    }
    return <LoneTrustAllButton disabled={disabled} className={className} idleLabel={idleAllLabel} confirmLabel={allConfirmLabel} onConfirm={() => onAction('trust')} />
  }

  // One row per scope, built once so the menu renders exactly what was decided
  // above. Each row closes the menu and fires, except the all-tools row's
  // first click.
  const rows: { id: string; icon: ReactNode; body: ReactNode; disabled?: boolean; select: (e: Event) => void }[] = []
  if (showCommand) {
    rows.push({
      id: 'trust_command',
      icon: <Shield size={12} className="shrink-0 text-accent" />,
      // A shell grant is an exact-string match, and the card shows that string.
      // A non-shell grant is not: the server keys it on the tool (and, for a
      // file write, its one file), whatever the call's other arguments. So that
      // row prints the server's own label for the scope, whole, as
      // `PlainTrustMenu` does, rather than claim this exact call.
      // The lifetime is the duration choice's, read in its caption.
      body: commandNoun === 'call' ? (
        <span className="min-w-0 whitespace-pre-wrap">
          <span data-testid="trust-call-scope" className={`bg-bg-elevated px-1.5 py-0.5 rounded font-mono ${COMMAND_WRAP} border border-border`}><CommandText text={fullCommand} /></span>
        </span>
      ) : (
        <span className="min-w-0">
          {i18nT('components.trustDropdown.scope_command')}
          {/* The whole command, verbatim: the grant is an exact-string match,
              so the string must be readable where it is chosen. In its own
              bounded box with edge cues, so the rows below stay in view. */}
          <CuedScrollBox testId="trust-command-full" className={`mt-1 max-h-[30vh] bg-bg-elevated px-1.5 py-0.5 rounded font-mono whitespace-pre-wrap ${COMMAND_WRAP} border border-border`}><CommandText text={fullCommand} /></CuedScrollBox>
        </span>
      ),
      select: timed(() => onAction('trust_command', fullCommand, ...ttl())),
    })
  }
  if (showBase) {
    rows.push({
      id: 'trust_base',
      icon: <ShieldPlus size={12} className="shrink-0 text-accent" />,
      body: (
        <span className="min-w-0">
          <Trans i18nKey="components.trustDropdown.scope_base" components={{ mono: <span data-testid="trust-base-scope"><CommandFamily baseCommand={baseCommand} /></span> }} />
        </span>
      ),
      select: timed(() => onAction('trust_base', basePattern, ...ttl())),
    })
  }
  if (showAlways) {
    rows.push({
      id: 'always_allow_tool',
      icon: <ShieldCheck size={12} className="shrink-0 text-ok" />,
      body: <AlwaysAllowBody tool={alwaysAllowTool} refusal={alwaysAllowRefusal} undoHint />,
      disabled: !alwaysAllowTool,
      select: fireAlways,
    })
  }
  if (showReads) {
    rows.push({
      id: 'trust_reads',
      icon: <BookOpen size={12} className="shrink-0 text-accent" />,
      body: <span className="min-w-0">{i18nT('components.trustDropdown.scope_reads')}</span>,
      select: () => onAction('trust_reads'),
    })
  }
  if (showTrustAll) {
    rows.push({
      id: 'trust',
      icon: <ShieldCheck size={12} className="shrink-0 text-warn" />,
      // The widest grant reads in the warning tone, and heavier once armed. Its
      // caption says it lasts the chat whatever the duration choice says.
      body: (
        <span className="min-w-0">
          <span className={`block text-warn-text ${armed ? 'font-semibold' : ''}`} aria-live="polite">{allLabel}</span>
          {/* "ignores How long" only where the How long row is drawn (`showCommand || showBase`, as below). */}
          <span data-testid="trust-all-caption" className="block text-[11px] text-muted">{i18nT(showCommand || showBase ? 'components.trustDropdown.scope_all_caption' : 'components.trustDropdown.scope_all_caption_chat')}</span>
        </span>
      ),
      select: e => {
        if (armed && !tooSoonToConfirm(armedAt.current)) { onAction('trust'); return }
        // The first click only arms the row: the menu stays open and the row
        // now says what the next click does. A second click inside the dead
        // time is the same gesture, so it keeps the menu open too.
        e.preventDefault()
        if (!armed) { armedAt.current = Date.now(); setArmed(true) }
      },
    })
  }

  // Always allow is no grant for the chat.
  const noted = !!chatNote && rows.some(row => row.id !== 'always_allow_tool')

  const onOpenChange = (next: boolean) => {
    if (!next) {
      // A choice made and then left belongs to that opening only.
      setArmed(false)
      chooseLifetime('session')
    }
    setOpen(next)
  }

  return (
    // A trust grant is the agent's own ceiling, wherever the menu is used:
    // the provider marks what it portals, the content says so itself as well.
    <GuideTrustRootProvider>
      <DropdownMenu open={open} onOpenChange={onOpenChange} modal={modal}>
        <DropdownMenuTrigger asChild>
          <button disabled={disabled} className={className}>
            <Handshake size={12} className="shrink-0" />{i18nT('components.trustDropdown.trust')}<ChevronDown size={10} className="shrink-0 opacity-70" />
          </button>
        </DropdownMenuTrigger>
        {/* On a short screen the menu itself scrolls; it fades the edge that hides rows. */}
        <CuedMenuContent side="top" align="end" data-testid="trust-menu" aria-describedby={noted ? chatNoteId : undefined} {...guideTrustRoot}>
          {noted && <MenuChatNote id={chatNoteId} text={chatNote!} />}
          {showCall && pendingCall && <PendingCallItem testId="trust-pending-call" label={i18nT('components.trustDropdown.pending_call_label')} call={pendingCall} />}
          {(showCommand || showBase) && (
            // The label sits beside the track, or above it where the menu is
            // too narrow for both; the track is one line, every segment on it
            // whole, or, where that line does not fit, one full-width row per
            // choice (`useStackWhenOverflowing`).
            <div ref={durationRowRef} className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2 pt-1 pb-1.5">
              <span id={durationLabelId} className="shrink-0 max-w-full text-[12px] text-muted">{i18nT('components.trustDropdown.duration_label')}</span>
              <DropdownMenuRadioSegments value={lifetime} aria-labelledby={durationLabelId} aria-describedby={durationEndsId}>
                {LIFETIMES.map(choice => (
                  <DropdownMenuRadioItem
                    key={choice}
                    value={choice}
                    segment
                    // Choosing a lifetime changes what the rows below grant; it
                    // grants nothing itself, so the menu stays open.
                    onSelect={e => { e.preventDefault(); chooseLifetime(choice); setArmed(false) }}
                  >
                    {i18nT(DURATION_KEYS[choice])}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioSegments>
              {/* When the chosen lifetime ends (for the hour, the clock time as of
                  this render): a caption under the track, so no segment grows a
                  second line, and the one place the rows' lifetime is read. */}
              <span id={durationEndsId} data-testid="trust-duration-ends" className="basis-full text-[11px] text-muted">
                {endsAtClock ? i18nT(DURATION_ENDS_KEYS.hour, { time: fmtTime(deadline) }) : i18nT(DURATION_ENDS_KEYS[lifetime])}
              </span>
            </div>
          )}
          {rows.map((row, i) => (
            <Fragment key={row.id}>
              {/* A rule under the rows the duration covers, so it reads as theirs
                  alone; a heading over the rows that always last the chat; and
                  All tools in a section of its own. */}
              {i > 0 && ((!TIMED_ROWS.has(row.id) && TIMED_ROWS.has(rows[i - 1].id)) || row.id === 'trust') && <DropdownMenuSeparator />}
              {SESSION_ROWS.has(row.id) && (i === 0 || !SESSION_ROWS.has(rows[i - 1].id)) && (
                // A plain line, as the Duration label above is: it names the rows, it is not one.
                <div data-testid="trust-session-rows" className="px-2 pt-1 pb-0.5 text-[11px] text-muted">{i18nT('components.trustDropdown.session_rows_label')}</div>
              )}
              <TrustRow disabled={row.disabled} onSelect={row.select} aria-describedby={TIMED_ROWS.has(row.id) ? durationEndsId : undefined}>
                {row.icon}
                {row.body}
              </TrustRow>
            </Fragment>
          ))}
        </CuedMenuContent>
      </DropdownMenu>
    </GuideTrustRootProvider>
  )
}

/** Trust's place on an approval bar whose request takes no standing grant: the
    menu's own trigger, disabled and just as wide, so Allow once and Reject sit
    where they do beside the Trust menu and a reflex click there never lands on a
    grant. Native `disabled` keeps it out of the tab order and the approve chord's
    probe. The reason is a `title` on the wrapper, since a disabled button gets no
    pointer events, rather than an InfoTip, which would add a control to the row. */
export function TrustUnavailable({ className, coversSession }: { className?: string; coversSession?: boolean }) {
  const reasonId = useId()
  const reason = i18nT(coversSession ? 'components.trustDropdown.trust_not_needed' : 'components.trustDropdown.trust_unavailable')
  return (
    <span title={reason} className="inline-flex cursor-not-allowed">
      <button disabled aria-describedby={reasonId} className={`${className ?? ''} pointer-events-none`}>
        <Handshake size={12} className="shrink-0" />{i18nT('components.trustDropdown.trust')}<ChevronDown size={10} className="shrink-0 opacity-70" />
      </button>
      <span id={reasonId} hidden>{reason}</span>
    </span>
  )
}
