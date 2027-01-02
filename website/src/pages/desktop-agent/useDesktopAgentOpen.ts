/**
 * The panel's side of `open_in_app`: it asks the app to show the session or
 * place the gateway named (`desktopAgentAPI.openInApp`) and answers the gateway whether it showed.
 * It draws nothing; the agent says what it opened in its reply.
 */
import { useEffect } from 'react'
import { api } from '../../api/client'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { listenDesktopAgentOpen, type DesktopAgentOpenRequest } from '../../hooks/useWebSocket'
import { shellTookLive } from './useDesktopAgentPanel'

/** Show *request* in the app: whether it showed, or null where this page is not the
 *  panel (a browser tab, or another window of the app) or the request is over, so there
 *  is no answer to give. */
async function openRequested(request: DesktopAgentOpenRequest): Promise<boolean | null> {
  const bridge = desktopAgentBridge()
  const { id, route, expiresAt } = request
  if (!bridge || Date.now() >= expiresAt) return null
  try {
    if (request.run) {
      const { enabled, offered } = await bridge.getConfig()
      if (Date.now() >= expiresAt) return null
      // The app holds the run from this report on, as before a request of the person's. It
      // refuses the report of a page that is not the panel, which then gives no answer.
      return enabled && offered && bridge.bringsUpRuns === true ? (await shellTookLive(bridge, false, true)) || null : false
    }
    const shown = await bridge.openInApp?.({ id, route, expiresAt })
    return shown === null ? null : shown === true
  } catch {
    return false
  }
}

/** By then a run that was asked about has started, or never will. */
const RUN_STARTED_MS = 10_000

/** While the panel is mounted, take each open request and answer it. The first answer
 *  settles the open, so only the panel gives one. A failed answer is dropped: the
 *  gateway reads its silence as no answer. *reportAgain*: the app took the report of a run that
 *  the gateway may still skip, so the panel then tells it once more how things are. */
export function useDesktopAgentOpen(reportAgain?: () => void): void {
  useEffect(() => listenDesktopAgentOpen((request) => {
    void openRequested(request)
      .then((opened) => (opened === null ? undefined : api.desktopAgentOpened(request.id, opened)))
      .catch(() => {})
  }), [])
  useEffect(() => {
    if (!reportAgain) return
    const timers = new Set<ReturnType<typeof setTimeout>>()
    const off = listenDesktopAgentOpen((request) => {
      if (!request.run) return
      const timer = setTimeout(() => { timers.delete(timer); reportAgain() }, RUN_STARTED_MS)
      timers.add(timer)
    })
    return () => { off(); timers.forEach(clearTimeout) }
  }, [reportAgain])
}
