import { Loader } from 'lucide-react'

import { i18nT } from '../../i18n/t'

/**
 * The transcript's one "older messages are loading" sign. The chat page draws
 * it in chrome, never over rows: inside the pinned prompt card while one is
 * shown, otherwise in the chat's title row (the phone's top bar) during a jump
 * to a message, or in the earlier-messages bar at the top of the list. Each
 * home gives it a line of its own height, so it appears and leaves without
 * moving the transcript. It is a sign, not a control: a deliberate scroll is
 * what ends a waiting jump (`useEndJumpOnScroll`).
 */
export default function OlderMessagesSpinner({ newer = false }: { /** It stands below old rows, for the page after them (`NewerMessagesBar`). */ newer?: boolean }) {
  const loading = newer ? i18nT('pages.chatPage.loading') : i18nT('pages.chatPage.loading_earlier_messages')
  return (
    <span role="status" aria-label={loading} data-testid={newer ? 'newer-messages-loading' : 'older-messages-loading'} className="shrink-0 inline-flex items-center justify-center h-5 text-muted" style={{ overflowAnchor: 'none' }}>
      <Loader size={14} className="animate-spin" aria-hidden />
    </span>
  )
}
