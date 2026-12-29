/** Why an approval card asks although the chat is on Trust or YOLO: the job-wake
 *  hold the gateway named (`mode_set_aside`, set by `_note_wake_hold` in
 *  `chat_turn/tool_approval.py`). */
import { i18nT } from '../i18n/t'

/** The card's sentence for *reason*, or '' for none or a reason this build does not know. */
export function modeSetAsideText(reason: string | undefined): string {
  switch (reason) {
    case 'wake_shared_crew': return i18nT('components.modeSetAside.wake_shared_crew')
    case 'wake_outside_turn': return i18nT('components.modeSetAside.wake_outside_turn')
    default: return ''
  }
}

export default function ModeSetAsideNote({ reason, className = '' }: { reason?: string; className?: string }) {
  const text = modeSetAsideText(reason)
  return text ? <p className={`m-0 text-[12px] leading-5 text-text min-w-0 break-words ${className}`} data-testid="mode-set-aside">{text}</p> : null
}
