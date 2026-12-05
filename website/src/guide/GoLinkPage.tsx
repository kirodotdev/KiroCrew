/**
 * `/go/<kind>/<id>` opened as an address: start that guide link's guide.
 *
 * The gateway serves this page only for the person's own navigation
 * (`Sec-Fetch-User: ?1`, `guide_link.go_page`); any other load was already
 * redirected to the plain route there. The press is `openLink`'s, as a press
 * inside the dashboard is, once this tab's socket is up (the gateway opens the
 * guide only in a tab whose socket it knows). Every navigation from here
 * replaces this entry, so Back never lands on `/go` and starts it again.
 */
import { useEffect, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import { useAppSelector } from '../store'
import { useGuide } from './GuideContext'

export default function GoLinkPage() {
  const guide = useGuide()
  const location = useLocation()
  const connected = useAppSelector(s => s.dashboard.connected)
  const done = useRef(false)
  useEffect(() => {
    if (done.current || !guide || !connected) return
    done.current = true
    guide.openLink(location.pathname, { replace: true })
  }, [guide, connected, location.pathname])
  return null
}
