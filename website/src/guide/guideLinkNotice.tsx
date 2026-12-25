/**
 * The notice a guide link shows when it opens nothing: the id is not in this
 * build, or the link may not open that place (rules B1-B4 of
 * `docs/request-for-change/rfc-guide-links.md`). It can be closed, and it
 * always carries the way forward: check for updates, or open Settings.
 *
 * Rendered in the notification region beside the other result toasts
 * (`notificationSheet.tsx`); a press anywhere announces it through one window
 * event, so the press and the notice need no shared state. One notice at a
 * time: the next press replaces it. It leaves when the person closes it or
 * moves to another page; an automatic redirect that replaces the page keeps it.
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { X } from 'lucide-react'
import Glass from '../components/Glass'
import { useGuardedLeave } from '../components/NavigationLeaveGuard'
import { Btn, IconButton } from '../components/ui'
import { i18nT } from '../i18n/t'
import { GUIDE_LINK_NOTICE_EVENT, type GuideLinkNoticeReason } from './guideLinkEvents'
import ErrorNotice from '../components/ErrorNotice'
import type { ErrorReport } from '../utils/errorReport'

export default function GuideLinkNotice() {
  // `seq` tells a repeated notice from the one it replaces.
  const [notice, setNotice] = useState<{ reason: GuideLinkNoticeReason; seq: number; failure?: { report?: ErrorReport } } | null>(null)
  const navigate = useNavigate()
  const guardedLeave = useGuardedLeave()
  const { pathname } = useLocation()
  const navigationType = useNavigationType()
  // The page the notice appeared on, read once it has rendered there: a press
  // that also moved (the `/go` page going home) shows it on the page it lands on.
  const shownOn = useRef<{ seq: number; path: string } | null>(null)
  const seq = useRef(0)
  useEffect(() => {
    if (!notice) return
    if (shownOn.current?.seq !== notice.seq) shownOn.current = { seq: notice.seq, path: pathname }
    else if (shownOn.current.path !== pathname) {
      // A replacing redirect (the `/go` page going home, home going to chat)
      // carries the notice along; the person's own move to another page ends it.
      if (navigationType === 'REPLACE') shownOn.current = { seq: notice.seq, path: pathname }
      else setNotice(null)
    }
  }, [notice, pathname, navigationType])
  // A layout effect, so the listener is in place before any page's own effect
  // (the `/go` page's press) can announce.
  useLayoutEffect(() => {
    const receive = (event: Event) => {
      const detail = (event as CustomEvent).detail
      const r = detail?.reason
      const failure = detail?.failure && typeof detail.failure === 'object' ? detail.failure as { report?: ErrorReport } : undefined
      // One at a time: a new notice replaces the one on screen.
      if (r === 'unknown' || r === 'refused' || r === 'load_failed') setNotice({ reason: r, seq: (seq.current += 1), failure })
    }
    window.addEventListener(GUIDE_LINK_NOTICE_EVENT, receive)
    return () => window.removeEventListener(GUIDE_LINK_NOTICE_EVENT, receive)
  }, [])
  if (!notice) return null
  const { reason, failure } = notice
  const close = () => setNotice(null)
  if (reason === 'load_failed') {
    // The guide engine chunk would not load: no setting fixes it, and in
    // Chromium a failed chunk keeps failing until the page reloads (a tab left
    // open across a dashboard update), so the way forward is Reload page.
    // No hand-off: the press can come from any page, and the hand-off's move to
    // the chat would leave a draft on that page without asking.
    return (
      <div className="pointer-events-auto mt-2" data-testid="guide-link-notice">
        <ErrorNotice message={i18nT('components.guideLayer.engine_load_failed_reload')} report={failure?.report} onDismiss={close}
          actions={<Btn onClick={() => window.location.reload()}>{i18nT('components.errorBoundary.reload_page')}</Btn>}
          testId="guide-link-error" />
      </div>
    )
  }
  const text = i18nT(reason === 'unknown' ? 'components.guideLinkNotice.unknown' : 'components.guideLinkNotice.refused')
  // Where the person goes on from: the About page, whose own button checks
  // for updates (or which offers the update), or the Settings home.
  const to = reason === 'unknown' ? '/settings/about' : '/settings'
  const wayForward = (
    <a href={to} className="mt-1 inline-flex text-accent hover:underline"
      onClick={e => { if (e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return; e.preventDefault(); guardedLeave(() => { close(); navigate(to) }, to) }}>
      {i18nT(reason === 'unknown' ? 'components.guideLinkNotice.check_updates' : 'components.guideLinkNotice.open_settings')}
    </a>
  )
  if (failure) {
    // The gateway refused the press: a failed request, so the shared error
    // surface carries it with its report.
    // No hand-off: the press can come from any page, and the hand-off's move to
    // the chat would leave a draft on that page without asking.
    return (
      <div className="pointer-events-auto mt-2" data-testid="guide-link-notice">
        <ErrorNotice message={text} report={failure.report} onDismiss={close} actions={wayForward} testId="guide-link-error" />
      </div>
    )
  }
  return (
    <Glass variant="panel" radius={16} role="status" aria-live="polite" data-testid="guide-link-notice"
      className="notif-material glass-shadow pointer-events-auto mt-2 block rounded-2xl px-3 py-2.5 text-[13px]">
      <div className="flex items-start gap-2">
        <span className="flex-1 min-w-0 break-words text-text">{text}</span>
        <IconButton aria-label={i18nT('components.notifications.notificationBanner.dismiss_notification')} onClick={close}>
          <X size={14} />
        </IconButton>
      </div>
      {wayForward}
    </Glass>
  )
}
