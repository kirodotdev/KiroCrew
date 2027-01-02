import { useId, useLayoutEffect, useState } from 'react'
import { ShieldAlert, ChevronDown, CheckCircle, Clock } from 'lucide-react'
import {
  DropdownMenu, DropdownMenuTrigger, DropdownMenuItem
} from './ui/dropdown-menu'

import { Btn } from './ui'
import { OverrideScrollBox } from './chat-input/OverrideScrollBox'
import { COMMAND_WRAP } from './chat-input/commandWrap'
import { showInvisible } from '../utils/invisibleText'
import { i18nT } from '../i18n/t'
import { sessionLabel } from './chat-input/sessionAllow'
import { HighRiskLine } from './HighRiskLine'
import { CuedMenuContent, edgeAttrs, edgeMask, MenuChatNote, PendingCallItem, type PendingCall } from './chat-input/CuedScrollBox'
import { useScrollEdgesY } from '../hooks/useScrollEdges'

/** One plain-language line on what a rule FAMILY protects, keyed by the slug the
 *  server sends (`deny_override_family`, from `dashboard.deny_override
 *  .deny_key_family`). Literal keys, so the catalog checks see every one. A slug
 *  this map does not know, or none, gets the generic line. */
export function denyOverrideFamilyLine(family: string | undefined): string {
  switch (family) {
    case 'git_publish': return i18nT('components.denyOverride.family.git_publish')
    case 'self_protection': return i18nT('components.denyOverride.family.self_protection')
    case 'sandbox_escape': return i18nT('components.denyOverride.family.sandbox_escape')
    case 'credentials': return i18nT('components.denyOverride.family.credentials')
    case 'file_upload': return i18nT('components.denyOverride.family.file_upload')
    case 'remote_control': return i18nT('components.denyOverride.family.remote_control')
    case 'cloud': return i18nT('components.denyOverride.family.cloud')
    case 'wipe': return i18nT('components.denyOverride.family.wipe')
    case 'permissions': return i18nT('components.denyOverride.family.permissions')
    case 'discard_changes': return i18nT('components.denyOverride.family.discard_changes')
    case 'download_run': return i18nT('components.denyOverride.family.download_run')
    case 'database': return i18nT('components.denyOverride.family.database')
    default: return i18nT('components.denyOverride.family.generic')
  }
}

/** The "Allow for this session" row, naming what it lets through for the rest of the
 *  chat. It opens with the verb and says the rule stops blocking those commands:
 *  the grant waives this one rule, not its whole family, so the family (the same
 *  slug as the warning line) only describes the commands this rule blocks. A slug this map does not know, or none (a
 *  user rule, a rule no family covers), gets the generic row. Literal keys, so
 *  the catalog checks see every one. */
export function denyOverrideSessionLabel(family: string | undefined): string {
  switch (family) {
    case 'git_publish': return i18nT('components.denyOverride.session.git_publish')
    case 'self_protection': return i18nT('components.denyOverride.session.self_protection')
    case 'sandbox_escape': return i18nT('components.denyOverride.session.sandbox_escape')
    case 'credentials': return i18nT('components.denyOverride.session.credentials')
    case 'file_upload': return i18nT('components.denyOverride.session.file_upload')
    case 'remote_control': return i18nT('components.denyOverride.session.remote_control')
    case 'cloud': return i18nT('components.denyOverride.session.cloud')
    case 'wipe': return i18nT('components.denyOverride.session.wipe')
    case 'permissions': return i18nT('components.denyOverride.session.permissions')
    case 'discard_changes': return i18nT('components.denyOverride.session.discard_changes')
    case 'download_run': return i18nT('components.denyOverride.session.download_run')
    case 'database': return i18nT('components.denyOverride.session.database')
    default: return i18nT('components.denyOverride.session.generic')
  }
}

/** The one allow a card offers under Trust: it names every scope a yes covers for the
 *  rest of the session, which *covers* lists (`session_approvals.card_value`): first the
 *  rule's whole family, or this one rule when no family covers it or the list says so. */
export function denyOverrideSessionScope(family: string | undefined, covers: string): string {
  return sessionLabel(covers, denyScopeName(covers.split('\n', 1)[0] === 'rule' ? undefined : family))
}

/** That first scope. Literal keys, so the catalog checks see every one. */
function denyScopeName(family: string | undefined): string {
  switch (family) {
    case 'cloud': return i18nT('components.denyOverride.scope.cloud')
    case 'permissions': return i18nT('components.denyOverride.scope.permissions')
    case 'wipe': return i18nT('components.denyOverride.scope.wipe')
    case 'download_run': return i18nT('components.denyOverride.scope.download_run')
    case 'database': return i18nT('components.denyOverride.scope.database')
    case 'file_upload': return i18nT('components.denyOverride.scope.file_upload')
    case 'discard_changes': return i18nT('components.denyOverride.scope.discard_changes')
    default: return i18nT('components.denyOverride.scope.rule')
  }
}

/** The command box's look, the same in the chat's card and the compact one, but
 *  for how it wraps: the compact one breaks between words (`COMMAND_WRAP`). */
const COMMAND_BOX = 'overflow-y-auto whitespace-pre-wrap rounded-md bg-bg-hover px-2 py-1 font-mono text-[12px]'

/** The refused command in its box: 30 % of the view in the chat's
 *  card, as main draws it, and whole on the compact card, whose way to allow
 *  it comes after all of it (`CompactCommandBox`). */
function CommandBox({ compact, command }: { compact: boolean; command: string }) {
  if (compact) return <CompactCommandBox command={command} whole />
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users scroll the exact command.
    <code tabIndex={0} role="region" aria-label={i18nT('components.denyOverride.command_label')} className={`mt-0.5 block max-h-[30vh] break-all ${COMMAND_BOX}`}>{showInvisible(command)}</code>
  )
}

/** The compact card's command box, 96 pt at most. Its scrollbar is hidden at rest, so
 *  the edge that hides more of the command fades (`edgeMask`): a cut at a
 *  newline never reads as its end. *label* names its region on a card whose
 *  command no rule refused. *whole*: it is as tall as what it holds, so the card
 *  scrolls instead, with its way to allow at the end. */
export function CompactCommandBox({ command, label, whole = false }: { command: string; label?: string; whole?: boolean }) {
  const [attach, edges, remeasure] = useScrollEdgesY<HTMLElement>()
  // A box at its cap keeps its size when the next card's command takes its
  // place, so no observer reports it: measure again.
  useLayoutEffect(() => { remeasure() }, [command, remeasure])
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users scroll the exact command.
    <code ref={attach} tabIndex={0} role="region" aria-label={label ?? i18nT('components.denyOverride.command_label')} {...edgeAttrs(edges)} className={`block ${whole ? '' : 'max-h-24'} ${COMMAND_WRAP} ${COMMAND_BOX} ${edgeMask(edges)}`}>{showInvisible(command)}</code>
  )
}

/** The lines under an override card's buttons: what the rule protects, in one
 *  plain sentence in the person's language, that the command did not run, and
 *  the refused command itself. The rule's own expert description and its id sit
 *  behind "Details": they are for someone who knows the catalog, and the
 *  description is not translated. How far an allow reaches is said once, on
 *  each menu row, so no line here restates one scope. `role="alert"` so a screen
 *  reader announces it with the card, since it is the reason the card asks at
 *  all. Placed under the buttons so the menu, which opens upward, never covers
 *  it while the person chooses. *irreversible* is the reason the command cannot be
 *  undone, which leads the lines as it does on a soft-confirm card.
 *
 *  `compact` is the desktop agent panel's card, whose title already says what
 *  the rule protects: the lines start at `It has not run.`, the command's box
 *  has no visible label (its region keeps the name) and stands whole.
 *  `className` places the lines in the card that holds them. `quiet` keeps a
 *  screen reader from reading them by itself while a voice speaks. */
export function DenyOverrideWarning({ rule, family, detail, command, irreversible, compact = false, quiet = false, className = 'px-3.5 pb-2.5 -mt-1' }: { rule: string; family?: string; detail?: string; command?: string; irreversible: string; compact?: boolean; quiet?: boolean; className?: string }) {
  return (
    <OverrideScrollBox role={quiet ? undefined : 'alert'} data-testid="deny-override-warning" className={`${className} text-[12px] text-text select-text`}>
      {irreversible && <HighRiskLine why={irreversible} session />}
      {!compact && (
        <div className="flex items-start gap-1.5 font-medium text-warn">
          <ShieldAlert size={12} className="shrink-0 mt-[3px]" />
          <span className="min-w-0 break-words" data-testid="deny-override-protects">{denyOverrideFamilyLine(family)}</span>
        </div>
      )}
      <p className={compact ? 'break-words text-warn-text' : 'mt-0.5 break-words'}>{i18nT('components.denyOverride.not_run')}</p>
      {command && (
        <div className="mt-1" data-testid="deny-override-command">
          {!compact && <span className="text-muted">{i18nT('components.denyOverride.command_label')}</span>}
          {/* Bounded and scrollable in the chat: a long command must not push the card's
              buttons out of the pane. The whole command stays readable, and
              the tab stop lets a keyboard user scroll it. */}
          <CommandBox compact={compact} command={command} />
        </div>
      )}
      <details className="mt-1 text-muted" data-testid="deny-override-details">
        <summary className="cursor-pointer select-none w-fit">{i18nT('components.denyOverride.details')}</summary>
        {detail && <p className="mt-0.5 break-words" data-testid="deny-override-detail">{detail}</p>}
        <p className="mt-0.5 break-all font-mono text-[11px]">{i18nT('components.denyOverride.rule_label', { rule })}</p>
      </details>
    </OverrideScrollBox>
  )
}

/** The two decisions an override card sends; only the owner's dashboard may. */
export type DenyOverrideAction = 'deny_override_once' | 'deny_override_session'

/** The one scope a card offers when the server takes no other. */
export type DenyOverrideOnly = 'once' | 'session'

interface DenyOverrideDropdownProps {
  disabled?: boolean
  className?: string
  /** The rule's family slug; picks what the "Allow for this session" row names. */
  family?: string
  /** Set when the server takes one answer only: under Trust a yes covers this kind
   *  of command for the session, and a rule held for a person covers one call. */
  only?: DenyOverrideOnly
  /** Every scope the session answer covers, when it is the *only* one: the button names
   *  each (`denyOverrideSessionScope`). Required, so no surface leaves a scope unsaid. */
  covers: string
  onAction: (action: DenyOverrideAction) => void
  /** The refused call as the card shows it: its command and the rest of its
   *  input. Either row runs it. The command is also in the warning under the
   *  buttons, which this menu never covers, but the rest of the input sits in
   *  the card's region under the menu, so when there is any the menu prints the
   *  whole call at its top. */
  pendingCall?: PendingCall
  /** Which chat "this chat" means in the menu, from a view outside that chat (`MenuChatNote`). */
  chatNote?: string
  /** Passed to the menu: the approval card sets it so that, on touch, an
   *  outside tap only closes the menu (see `DropdownMenu`). */
  modal?: boolean
}

/**
 * The allow half of a security-rule override card: one trigger holding both
 * scopes, beside the usual reject control. The trigger only opens the menu, so
 * its label asks the person to choose and carries a chevron; nothing runs until
 * a row in the menu is picked.
 *
 * WHY A DROPDOWN: `AUTOSDE.yaml`'s `max-two-buttons-per-row` caps the row at
 * two controls, and this card already has the reject control. It also keeps
 * the override one deliberate step away: the person opens the menu and picks
 * a scope, rather than meeting a primary button that runs a refused command.
 *
 * Allow once is first because it is the narrower grant. A card the server takes one
 * answer for (*only*) has nothing to choose, so it is a plain button.
 */
export default function DenyOverrideDropdown({ disabled, className, family, only, covers, onAction, pendingCall, chatNote, modal }: DenyOverrideDropdownProps) {
  const [open, setOpen] = useState(false)
  const chatNoteId = useId()
  // The refused command alone is in the warning under the buttons, which this
  // menu never covers; anything more, or a call with no command, is printed here.
  const showCall = !!pendingCall && (!!pendingCall.input || (!pendingCall.command && !!pendingCall.tool?.name))

  if (only) return (
    <Btn type="button" disabled={disabled} className={`text-left ${className ?? ''}`} data-testid={`deny-override-${only}`} onClick={() => onAction(only === 'once' ? 'deny_override_once' : 'deny_override_session')}>
      <ShieldAlert size={12} className="shrink-0 text-warn" />
      {only === 'once' ? i18nT('components.chatInput.allow_once') : denyOverrideSessionScope(family, covers)}
    </Btn>
  )

  return (
    <DropdownMenu open={open} onOpenChange={setOpen} modal={modal}>
      <DropdownMenuTrigger asChild>
        <button
          disabled={disabled}
          className={className}
          aria-label={i18nT('components.denyOverride.override')}
          aria-haspopup="menu"
          data-testid="deny-override-trigger"
        >
          {/* Warn, not danger: nothing has failed (the command has not run),
              so this trigger and the warning line under the buttons both use
              the warn tone. */}
          <ShieldAlert size={12} className="shrink-0 text-warn" />{i18nT('components.denyOverride.override')}
          <ChevronDown size={12} className="shrink-0" />
        </button>
      </DropdownMenuTrigger>
      {/* Fades the edge its own scroll hides, as the Trust menu does. */}
      <CuedMenuContent side="top" align="end" data-testid="deny-override-menu" aria-describedby={chatNote ? chatNoteId : undefined}>
        {chatNote && <MenuChatNote id={chatNoteId} text={chatNote} />}
        {showCall && pendingCall && <PendingCallItem testId="deny-override-pending-call" label={i18nT('components.denyOverride.pending_call_label')} call={pendingCall} />}
        <DropdownMenuItem onSelect={() => onAction('deny_override_once')}>
          <CheckCircle size={12} className="shrink-0 text-warn" />
          <span className="min-w-0 text-[12px]">{i18nT('components.denyOverride.allow_once')}</span>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => onAction('deny_override_session')}>
          <Clock size={12} className="shrink-0 text-warn" />
          <span className="min-w-0 text-[12px]">{denyOverrideSessionLabel(family)}</span>
        </DropdownMenuItem>
      </CuedMenuContent>
    </DropdownMenu>
  )
}
