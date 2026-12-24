import { useEffect, useRef, type ReactNode } from 'react'
import { CloudOff } from 'lucide-react'
import { readsOffline, useOfflineNow } from '../lib/offlineReading'
import { i18nT } from '../i18n/t'
import { offlineProps } from '../utils/offline'

/**
 * Holds a card that writes to the gateway (an approval, a question, option
 * chips, an elicitation) while an embedded pane is offline: the card stays
 * readable, and the shell's capture guard (OfflineWatcher) refuses every press
 * inside it, so a press made offline can never be replayed later. One line under it says when it comes
 * back (`hint`: only while the card still offers an answer). A top-level page renders its children as they are, and reads no store,
 * so a card rendered on its own still works.
 */
export function OfflineInert({ children, hint = true }: { children: ReactNode; hint?: boolean }) {
  return readsOffline() ? <Lockable hint={hint}>{children}</Lockable> : <>{children}</>
}

/**
 * Holds a group of write controls in place (the busy composer's Stop, steer and
 * queue) while `on`: dimmed, `aria-disabled`, and inside a region whose presses
 * the capture guard refuses. Off, it is `display: contents`.
 */
export function OfflineHold({ on, children }: { on: boolean; children: ReactNode }) {
  return on ? (
    <span data-offline-inert="" aria-disabled="true" title={offlineProps(false, i18nT('utils.offline.stop_or_steer_replies')).title}
      className="inline-flex items-center opacity-45 grayscale-[.6] cursor-not-allowed">
      {children}
    </span>
  ) : <span className="contents">{children}</span>
}

/** The controls a held card refuses; a `data-offline-local` one (paging,
 *  Show full command) keeps working, so it is neither dimmed nor marked. */
const HELD = 'button, input, textarea, select, [role="button"], [role="radio"], [role="checkbox"], [role="option"]'

/** Marks each refused control `aria-disabled` while offline, including ones
 *  that mount meanwhile, and leaves a control's own value alone. */
function useHeldControls(offline: boolean) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const root = ref.current
    if (!offline || !root) return
    const mark = () => root.querySelectorAll(HELD).forEach(el => {
      if (el.hasAttribute('data-offline-local') || el.hasAttribute('aria-disabled')) return
      el.setAttribute('aria-disabled', 'true')
      el.setAttribute('data-offline-held', '')
    })
    mark()
    const watch = new MutationObserver(mark)
    watch.observe(root, { subtree: true, childList: true })
    return () => {
      watch.disconnect()
      root.querySelectorAll('[data-offline-held]').forEach(el => { el.removeAttribute('aria-disabled'); el.removeAttribute('data-offline-held') })
    }
  }, [offline])
  return ref
}

// One wrapper for both states, so going offline never remounts the card and
// loses what was typed into it; online it is `display: contents`.
function Lockable({ children, hint }: { children: ReactNode; hint: boolean }) {
  const offline = useOfflineNow()
  const ref = useHeldControls(offline)
  return (
    <div data-offline-inert={offline ? '' : undefined} className={offline ? undefined : 'contents'}>
      {/* Not `inert`: that would take the card's text out of the accessibility
          tree. OfflineWatcher refuses every press inside this region instead.
          Only the controls dim: the question and the card's text keep full
          contrast. No filter on this wrapper either: a filter here changes
          what a Glass card's backdrop blur samples, and greys the card. */}
      <div ref={ref} className={offline ? '[&_:is(button,input,textarea,select):not([data-offline-local])]:opacity-60 [&_:is(button,input,textarea,select):not([data-offline-local])]:saturate-50 [&_:is(button,input,textarea,select):not([data-offline-local])]:cursor-not-allowed' : 'contents'}>
        {children}
      </div>
      {offline && hint && (
        <p className="mt-1.5 flex items-center gap-1.5 text-[12px] text-muted">
          <CloudOff aria-hidden="true" size={12} strokeWidth={2} />
          {i18nT('components.offlineReading.answer_when_back')}
        </p>
      )}
    </div>
  )
}
