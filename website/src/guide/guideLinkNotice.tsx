/**
 * The notice a guide link shows when it opens nothing: the id is not in this
 * build, or the link may not open that place (rules B1-B4 of
 * `docs/request-for-change/rfc-guide-links.md`). It can be closed, and it
 * always carries the way forward: check for updates, or open Settings.
 *
 * Rendered in the notification region beside the other result toasts
 * (`notificationSheet.tsx`); a press anywhere announces it through one window
 * event, so the press and the notice need no shared state.
 */
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { X } from 'lucide-react'
import Glass from '../components/Glass'
import { IconButton } from '../components/ui'
import { i18nT } from '../i18n/t'
import GoLink from './GoLink'
import type { GuideLinkRefusal } from './guideLinks'
import { GUIDE_LINK_NOTICE_EVENT } from './guideLinkEvents'

export default function GuideLinkNotice() {
  const [reason, setReason] = useState<GuideLinkRefusal | null>(null)
  const navigate = useNavigate()
  useEffect(() => {
    const receive = (event: Event) => {
      const r = (event as CustomEvent).detail?.reason
      if (r === 'unknown' || r === 'refused') setReason(r)
    }
    window.addEventListener(GUIDE_LINK_NOTICE_EVENT, receive)
    return () => window.removeEventListener(GUIDE_LINK_NOTICE_EVENT, receive)
  }, [])
  if (!reason) return null
  const close = () => setReason(null)
  return (
    <Glass variant="panel" radius={16} role="status" aria-live="polite" data-testid="guide-link-notice"
      className="notif-material glass-shadow pointer-events-auto mt-2 block rounded-2xl px-3 py-2.5 text-[13px]">
      <div className="flex items-start gap-2">
        <span className="flex-1 min-w-0 break-words text-text">
          {i18nT(reason === 'unknown' ? 'components.guideLinkNotice.unknown' : 'components.guideLinkNotice.refused')}
        </span>
        <IconButton aria-label={i18nT('components.notifications.notificationBanner.dismiss_notification')} onClick={close}>
          <X size={14} />
        </IconButton>
      </div>
      {reason === 'unknown'
        ? <GoLink kind="setting" id="about.version" className="mt-1 inline-flex text-accent hover:underline" onOpen={close}>
            {i18nT('components.guideLinkNotice.check_updates')}
          </GoLink>
        : <a href="/settings" className="mt-1 inline-flex text-accent hover:underline"
            onClick={e => { if (e.button !== 0 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return; e.preventDefault(); close(); navigate('/settings') }}>
            {i18nT('components.guideLinkNotice.open_settings')}
          </a>}
    </Glass>
  )
}
