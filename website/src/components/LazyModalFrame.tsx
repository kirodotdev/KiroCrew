/** The frame a lazily loaded modal mounts in, so its load-failure notice can be seen.
 *
 *  A loaded `Modal` draws in its own portal, so this frame stays empty. Only
 *  `lazyRetry`'s failure notice (Try Again, Reload page) lands in it, at the top
 *  of the page while the modal is open, instead of in the page flow where the
 *  shell clips it. Escape closes the modal while the notice shows: the modal's
 *  own Escape handler is in the chunk that failed. Same frame as Search all
 *  chats' (`globalChatSearch/GlobalChatSearchHost.tsx`). It portals, as `Modal`
 *  does, because fixed positioning does not escape an ancestor's clip-path (the
 *  sessions drawer clips its content to the sidebar). */
import { useRef, type ReactNode } from 'react'

import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { OverlayPortal } from './overlayRoot'

export default function LazyModalFrame({ open, onClose, children }: { open: boolean; onClose: () => void; children: ReactNode }) {
  const frame = useRef<HTMLDivElement>(null)
  useEscapeLayer(open, () => {
    if (!frame.current?.childElementCount) return 'pass'
    onClose()
  }, ESCAPE_PRIORITY.dialog)
  return (
    <OverlayPortal>
      <div hidden={!open} className="fixed left-safe right-safe top-safe-offset-4 z-50 flex justify-center pointer-events-none">
        {/* An opaque card behind the notice, as dialogs have, so the page does not show through it. */}
        <div ref={frame} className="pointer-events-auto max-w-[640px] rounded-xl bg-card shadow-2xl empty:hidden">
          {children}
        </div>
      </div>
    </OverlayPortal>
  )
}
