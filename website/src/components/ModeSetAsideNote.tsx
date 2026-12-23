/** Why an approval card asks although the chat is on Trust or YOLO: the rule the
 *  gateway named (`mode_set_aside`, set in `chat_turn/tool_approval.py`). */
import { i18nT } from '../i18n/t'

function reasonText(reason: string | undefined): string {
  switch (reason) {
    case 'wake_shared_crew': return i18nT('components.modeSetAside.wake_shared_crew')
    case 'wake_others_wrote': return i18nT('components.modeSetAside.wake_others_wrote')
    case 'card_turn': return i18nT('components.modeSetAside.card_turn')
    default: return ''
  }
}

/** Nothing for a card no rule kept from the mode, or a reason this build does not know. */
export default function ModeSetAsideNote({ reason, className = '' }: { reason?: string; className?: string }) {
  const text = reasonText(reason)
  return text ? <p className={`m-0 text-[12px] leading-5 text-muted min-w-0 break-words ${className}`} data-testid="mode-set-aside">{text}</p> : null
}
