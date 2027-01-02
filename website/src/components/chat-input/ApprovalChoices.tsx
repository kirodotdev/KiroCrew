import { useMemo } from 'react'
import { clsx } from 'clsx'
import DenyOverrideDropdown from '../DenyOverrideDropdown'
import RejectDropdown from '../RejectDropdown'
import TrustDropdown, { TrustUnavailable } from '../TrustDropdown'
import { Btn } from '../ui'
import { i18nT } from '../../i18n/t'
import { showInvisible } from '../../utils/invisibleText'
import { useAppSelector } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { isRelayedPane } from '../../lib/basePath'
import { approvalBtnClass, approvalPrimaryBtnClass, callPayload, type useToolApproval } from './approval'
import { SoftConfirmActions } from './SoftConfirmCard'
import { allowLabel } from './sessionAllow'

/** The site-grant row's label, per class (#39990). A site grant lasts this session only. */
const BROWSER_SITE_KEYS = {
  read: 'components.trustDropdown.trust_site_read_session',
  act: 'components.trustDropdown.trust_site_act_session',
} as const

/** What a card says of the call that its choices are about. */
export function useApprovalCall(approval: ReturnType<typeof useToolApproval>) {
  const { approvalBrowserTrustClass, approvalIsShell, approvalMcpServer, approvalDenyRule, approvalDenyCommand, approvalFullCommand, approvalToolInput, approvalSoftConfirm } = approval
  // A cloud command that cannot be undone (`security.soft_confirm`): Allow once,
  // Always allow and Reject, and no Trust. A deny-rule override keeps its own.
  const softConfirm = !!approvalSoftConfirm && !approvalDenyRule
  const siteKey = approvalBrowserTrustClass ? BROWSER_SITE_KEYS[approvalBrowserTrustClass] : undefined
  const kindLabel = approvalIsShell
    ? i18nT('components.chatInput.approval_kind_shell')
    : approvalMcpServer ? i18nT('components.chatInput.approval_kind_mcp', { server: showInvisible(approvalMcpServer) }) : ''
  // An override card states the refused command in its own warning below.
  // A browser site grant's `full_command` is the site's host, the grant's
  // scope, not what Allow once runs: the call itself is its input, below, and
  // the Trust row names the host.
  const command = approvalDenyRule || siteKey ? '' : approvalFullCommand
  // The string the card already shows whole, in the command box or the
  // override warning, and so leaves out of the payload.
  const shownCommand = approvalDenyRule ? approvalDenyCommand : command
  const payload = useMemo(() => callPayload(approvalIsShell, shownCommand, approvalToolInput), [approvalIsShell, shownCommand, approvalToolInput])
  return { softConfirm, siteKey, kindLabel, command, shownCommand, payload }
}

/** The classes the row's buttons wear. A look changes how a button is painted and never which there are. */
export interface ApprovalButtonLook {
  /** Trust, the override, Allow once on a soft-confirm card: all that is not one of the two below. */
  quiet: string
  reject: string
  /** The one filled Allow once. */
  primary: string
}

/** The chat card's own. */
const chatLook = (): ApprovalButtonLook => ({
  quiet: approvalBtnClass,
  reject: clsx(approvalBtnClass, 'hover:!text-danger hover:!bg-[color-mix(in_srgb,var(--danger)_10%,transparent)]'),
  primary: approvalPrimaryBtnClass,
})

/**
 * Every way to answer a pending tool approval: Reject, Trust and Allow once, or
 * what an override or a soft-confirm card has in their place. The chat's card
 * (`ToolApprovalCard`) and the decision tray's draw this one row, so the two can
 * never offer different choices.
 *
 * Each menu here is `modal`: it opens over the request, so on touch an outside
 * tap only closes it and never also lands on Allow once.
 */
export function ApprovalChoices({ approval, activeSlot, memoryWritable = true, held = false, heldId, look = chatLook(), trustInMenu, chatNote }: {
  approval: ReturnType<typeof useToolApproval>
  activeSlot: string | null
  memoryWritable?: boolean
  /** The request cannot be read whole now: what approves waits, Reject does not. */
  held?: boolean
  /** The line that says why. */
  heldId?: string
  /** Another view's own buttons. Without one, the chat card's. */
  look?: ApprovalButtonLook
  /** Trust stays a menu when one grant is left (`TrustDropdown`'s `alwaysMenu`). */
  trustInMenu?: boolean
  /** Which chat the menus' "this chat" is, where the row stands outside it. */
  chatNote?: string
}) {
  const {
    approvalKey, approvalSubmitting, approvalIsReadOnly, approvalFullCommand, approvalBaseCommand, approvalIsShell, approvalTakesReason,
    approvalTrustCommandGrantable, approvalTrustBaseGrantable, approvalTrustAllGrantable, approvalTrustGrantable,
    approvalAlwaysAllowRef, approvalAlwaysAllowRefusal, approvalBrowserTrustClass, approvalMcpServer, approvalToolName,
    approvalDenyRule, approvalDenyFamily, approvalDenyOnly, approvalDenySession, approvalSessionAllow,
    approvalSoftConfirm, approvalSoftConfirmAlways, approvalSoftConfirmExact, approvalSoftConfirmRoot, approvalSoftConfirmRule, showApprovalError, handleApprovalAction,
  } = approval
  const { softConfirm, siteKey, kindLabel, shownCommand, payload } = useApprovalCall(approval)
  const slotMemoryMode = useAppSelector(s => slotRowByKey(s.dashboard.slots, activeSlot)?.memory_mode)
  const canKeepLesson = memoryWritable && slotMemoryMode !== 'incognito' && slotMemoryMode !== 'temporary' && !isRelayedPane()
  // The `@server/tool` form Always allow names a tool by (`toolGrantRef`), written here
  // so the card does not load the MCP page's module. A browser site grant's
  // `full_command` is its host, the grant's scope, so that lesson names the tool with
  // the host in parentheses: no English word inside a lesson saved in another language.
  const toolRef = approvalMcpServer ? `@${approvalMcpServer}/${approvalToolName}` : approvalToolName
  const lessonCall = approvalBrowserTrustClass && approvalFullCommand ? `${toolRef} (${approvalFullCommand})` : approvalFullCommand || toolRef
  // The call every Trust row and override row also approves, as the card shows it:
  // the menus that open over the request print it themselves.
  // A call with no command is named by its kind and tool chips, also under the menu.
  const pendingCall = { command: shownCommand ?? '', input: payload, tool: { kind: kindLabel, name: approvalToolName } }
  // Keyed per card row, as Trust and Reject are: a menu left open never acts for the next request.
  const denyAllow = <DenyOverrideDropdown key={`override:${activeSlot}:${approvalKey}`} modal disabled={approvalSubmitting || held} className={look.quiet} family={approvalDenyFamily} only={approvalDenyOnly} covers={approvalDenySession} pendingCall={pendingCall} chatNote={chatNote} onAction={(action) => { handleApprovalAction(action) }} />
  return (
    <>
      {approvalDenyRule && !approvalDenyOnly && denyAllow}
      {/* Keyed per card row: a typed reason never reaches another card. */}
      <RejectDropdown
        key={`${activeSlot}:${approvalKey}`}
        modal disabled={approvalSubmitting} takesReason={approvalTakesReason}
        // The lesson names the call by its trusted identity: the exact command
        // when present, otherwise the MCP grant ref or standalone tool name.
        lessonCall={canKeepLesson && activeSlot ? lessonCall : undefined}
        className={look.reject}
        onAction={(action, reason, lesson) => { handleApprovalAction(action, undefined, undefined, reason, true, lesson) }}
      />
      {/* A card with one allow keeps the other cards' order: Reject, then the allow. */}
      {approvalDenyRule && approvalDenyOnly && denyAllow}
      {/* A soft-confirm card's Allow once is outlined, not the filled
          primary, and so not where the focus-approval chord lands: a command
          that cannot be undone is never one keystroke from running. */}
      {softConfirm && (
        <SoftConfirmActions modal rule={approvalSoftConfirm} always={approvalSoftConfirmAlways} exact={approvalSoftConfirmExact} root={approvalSoftConfirmRoot} ruleLabel={approvalSoftConfirmRule} sessionAllow={approvalSessionAllow} disabled={approvalSubmitting || held} className={look.quiet} onAllowOnce={() => handleApprovalAction('approved')} onAlwaysSaved={() => handleApprovalAction('approved', undefined, undefined, undefined, false)} onError={showApprovalError} />
      )}
      {!approvalDenyRule && !softConfirm && <>
        {/* One dropdown carries every standing grant (trust-reads is a tier in it), and a card with none
            keeps its place disabled: `max-two-buttons-per-row` grandfathers Reject + Trust + Allow once; no fourth. */}
        {approvalTrustGrantable && (approvalTrustCommandGrantable || approvalTrustAllGrantable || approvalIsReadOnly || !!approvalAlwaysAllowRef || !!approvalAlwaysAllowRefusal) ? (
          <TrustDropdown
            // Keyed per card row, as Reject is: an armed confirmation or a
            // chosen lifetime belongs to this request and never reaches another.
            key={`${activeSlot}:${approvalKey}`}
            fullCommand={approvalFullCommand}
            baseCommand={approvalBaseCommand}
            isShell={approvalIsShell && approvalTrustBaseGrantable}
            hasCommand={approvalTrustCommandGrantable}
            hasBase={approvalTrustBaseGrantable}
            // A browser site grant: the command row names the site and what is
            // trusted on it, and has one lifetime, so it keeps the plain menu.
            trustCommandLabelKey={siteKey}
            // The plain menu's all-tools row, in this card's one scope word.
            trustAllLabelKey={siteKey ? 'components.trustDropdown.trust_all_tools_chat' : undefined}
            confirmTrustAll
            trustReadsLabelKey={approvalIsReadOnly ? 'components.chatInput.trust_reads' : undefined}
            showTrustAll={approvalTrustAllGrantable || approvalTrustCommandGrantable}
            disabled={approvalSubmitting || held}
            className={look.quiet}
            timedGrants={!siteKey}
            modal
            alwaysMenu={trustInMenu}
            pendingCall={pendingCall}
            chatNote={chatNote}
            alwaysAllowTool={approvalAlwaysAllowRef}
            alwaysAllowRefusal={approvalAlwaysAllowRefusal}
            commandNoun={approvalIsShell ? 'command' : 'call'}
            onAction={(action, pattern, ttlSeconds) => { handleApprovalAction(action, pattern, ttlSeconds) }}
          />
        ) : <TrustUnavailable className={look.quiet} coversSession={!!approvalSessionAllow} />}
        {/* The one filled control, last in the row and so nearest the
            composer. `data-approval-primary` is where the focus-approval
            chord lands; a trust grant is never one keystroke from it. */}
        <Btn data-approval-primary disabled={approvalSubmitting || held} aria-describedby={held ? heldId : undefined} className={look.primary} onClick={() => handleApprovalAction('approved')}>{allowLabel(approvalSessionAllow)}</Btn>
      </>}
    </>
  )
}
