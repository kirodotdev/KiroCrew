/** Stage a Dashboard suggestion or append a card reply in the chat that requested it. */
import { getViewedThreadSlot } from '../../lib/viewedThread'
import { appendPaneDraftReply, suggestPaneDraft } from '../../utils/chatPaneDrafts'
import { queryComposerOrExpand, revealComposerElement } from '../chat/composerFocus'

export function stageDashboardDraft(slot: string, text: string, keep: boolean): void {
  if (keep) appendPaneDraftReply(slot, text)
  else suggestPaneDraft(slot, text)
  // A refused send may settle after a Bot switch. Check on the focus frame,
  // including the input that actually mounted if the composer had to expand.
  requestAnimationFrame(() => {
    if (getViewedThreadSlot() !== slot) return
    queryComposerOrExpand(input => {
      if (input.closest<HTMLElement>('[data-chat-pane]')?.dataset.paneSlot === slot) revealComposerElement(input)
    })
  })
}
