import { useCallback, useEffect, useRef, useState } from 'react'
import { desktopAgentBridge, useDesktopAgentState } from '../../hooks/useDesktopAgent'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { PREVIEW_ASK_KIRO_CREW } from '../../utils/previewFlags'
import type { DesktopAgentState } from '../../api/client/browserAndComputerUse'
import DesktopAgentPage from './DesktopAgentPage'

const going = (state: DesktopAgentState | null) => state?.run.state === 'running' || state?.run.state === 'paused'

/**
 * `/desktop-agent`: the panel, while its feature preview is on or a run is going.
 * The gateway's State says whether it is on, which is what the desktop app shows the
 * panel by, so the two never differ and leave an empty window. The dashboard's own
 * copy of the switch decides while the State is being read the first time, so the first
 * key finds its field, and once it could not be read, and the panel then says so. The State is read again each time the app shows or hides the panel, since
 * the app also hears of changes that no frame told this page of. A panel the app shows
 * while there is nothing to draw is hidden again, so no empty window keeps the keys.
 * Without the app's bridge, as in a browser, there is no panel: a State a frame left in
 * the cache is never read again there.
 * Otherwise nothing of the panel is mounted, so a page opened by hand takes no
 * key and sends nothing. A panel that is live stays until it has reported to the
 * desktop app that its run is over, which only the panel does.
 */
export default function DesktopAgentRoute() {
  const copy = usePreviewFlag(PREVIEW_ASK_KIRO_CREW)
  const { state, failed, refetch } = useDesktopAgentState()
  const preview = state && !failed ? state.preview : copy
  const [live, setLive] = useState(false)
  const bridge = desktopAgentBridge()
  const draws = preview || live || going(state)
  const copyRef = useRef(copy)
  copyRef.current = copy
  const drawsRef = useRef(draws)
  drawsRef.current = draws
  const empty = Boolean(state || failed) && !draws
  useEffect(() => { if (empty) bridge?.hidePanel() }, [bridge, empty])
  /** Whether the app shows the panel, for a panel that mounts while its window is hidden. */
  const inView = useRef(true)
  /** The app shows the panel: read again, and with nothing to draw it is hidden. */
  const shown = useCallback(async () => {
    const { data, isError } = await refetch()
    const on = data && !isError ? data.preview : copyRef.current
    if (!on && !going(data ?? null) && !drawsRef.current) bridge?.hidePanel()
  }, [bridge, refetch])
  useEffect(() => {
    const offs = [
      bridge?.onPanelShown?.(() => { inView.current = true; void shown() }),
      bridge?.onPanelHidden?.(() => { inView.current = false; void refetch() }),
    ]
    return () => offs.forEach(off => off?.())
  }, [bridge, refetch, shown])
  // An app from before `onPanelShown`: its panel takes the keys as it shows. Its press or
  // summon is not listened for here, since the panel's own page has yet to hear it.
  useEffect(() => {
    if (!bridge || bridge.onPanelShown) return
    const focused = () => { void shown() }
    window.addEventListener('focus', focused)
    return () => window.removeEventListener('focus', focused)
  }, [bridge, shown])
  if (!bridge) return null
  return draws ? <DesktopAgentPage onLive={setLive} shown={inView.current || !bridge.onPanelShown} /> : null
}
