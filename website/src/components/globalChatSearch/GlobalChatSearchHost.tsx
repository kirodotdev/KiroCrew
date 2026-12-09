/** The shell's mount point for Search all chats.
 *
 *  The dialog's code is fetched when it is first opened, so it stays out of the
 *  first load. It is kept mounted after that, so closing it still plays the
 *  dialog's own exit. A chunk that fails to load shows `lazyRetry`'s notice (Try
 *  Again, Reload page, the agent hand-off) at the top of the page while Search
 *  all chats is open, instead of reaching the root boundary. */
import { useRef, useState } from 'react'

import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { i18nT } from '../../i18n/t'
import { lazyRetry } from '../lazyRetry'
import { closeGlobalChatSearch, useGlobalChatSearchOpen } from './globalChatSearchStore'

const GlobalChatSearchDialog = lazyRetry(() => import('./GlobalChatSearchDialog'), {
  layout: 'block',
  title: () => i18nT('components.globalChatSearch.error'),
  scope: 'global-chat-search',
})

/** The failure notice's frame: shown while Search all chats is open, hidden once it closes. */
function NoticeFrame() {
  const open = useGlobalChatSearchOpen()
  const frame = useRef<HTMLDivElement>(null)
  // Escape closes Search all chats while the load-failure notice shows: the dialog's own
  // Escape handler is in the chunk that failed. With the dialog loaded the frame is empty,
  // so the press passes to the dialog and anything open inside it.
  useEscapeLayer(open, () => {
    if (!frame.current?.childElementCount) return 'pass'
    closeGlobalChatSearch()
  }, ESCAPE_PRIORITY.dialog)
  return (
    <div hidden={!open} className="fixed left-safe right-safe top-safe-offset-[calc(1rem_+_var(--offline-band-h,0px))] z-50 flex justify-center pointer-events-none">
      {/* An opaque card behind the notice, as dialogs have, so the page does not show through it.
          It is empty while the loaded dialog draws in its own portal. */}
      <div ref={frame} className="pointer-events-auto max-w-[640px] rounded-xl bg-card shadow-2xl empty:hidden">
        <GlobalChatSearchDialog onHandoff={closeGlobalChatSearch} />
      </div>
    </div>
  )
}

export default function GlobalChatSearchHost() {
  const open = useGlobalChatSearchOpen()
  const [opened, setOpened] = useState(open)
  if (open && !opened) setOpened(true)
  // The loaded dialog draws in its own portal; the frame holds only the failure notice.
  return opened ? <NoticeFrame /> : null
}
