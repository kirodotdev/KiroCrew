/**
 * A Dashboard click that puts text in a Bot's own chat box: a suggested prompt
 * or Refresh replaces the untouched one before it, a page's reply is added
 * after the others. With the Bot's home channel on its page, the click also
 * shows the Bot's own chat, where the draft is; the text never goes to the
 * shared channel. The composer is revealed so the result is where the reader looks.
 */
import { appendPaneDraftReply, suggestPaneDraft } from '../../utils/chatPaneDrafts'
import { revealComposer } from '../chat/composerFocus'
import { botMessagingView } from './botMessaging/useBotMessaging'

export function stageDashboardDraft(slot: string, bot: string, text: string, keep: boolean): void {
  if (keep) appendPaneDraftReply(slot, text)
  else suggestPaneDraft(slot, text)
  // Only for the Bot still on screen: a late refusal leaves its draft and moves nothing.
  if (botMessagingView.showOwnChat(bot)) revealComposer()
}
