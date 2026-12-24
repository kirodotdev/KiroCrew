import { useCallback, useRef } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useAppDispatch, useAppStore } from '../../store'
import { localCovered, prefillCrewAddForm, setActiveId } from '../../store/instancesSlice'
import { useCrewDeepLink } from '../../lib/crewDeepLink'
import { REMOTE_CREW_SETTINGS_PATH, remoteCrewAddFromPath } from '../../lib/remoteCrewAddLink'
import { api } from '../../api/client'
import { setAgentSwitchNotice, switchSlot } from '../../store/chatSlice'
import { noLaterPick, openClosedSession } from '../../lib/openClosedSession'
import { i18nT } from '../../i18n/t'
import { sessionKeyFrom } from '../../utils/sessionKeys'
import { isMissingSlotError } from '../../utils/thunkError'
import { applyNavIntentInMain, chatDeepLinkSlot } from '../../utils/navIntent'
import { useGuardedLeave, useMayLeaveForNavigation } from '../../components/NavigationLeaveGuard'

/**
 * Open an in-app path in this window: the native app menu's entries, the Crew
 * Companion's "Open session", and in-app links (`utils/internalNav`) all land
 * here, so each lands the same way.
 *
 * A session deep link takes the same route a popout's nav intent does — select
 * the session, then navigate — rather than a bare navigate. `?sid=` is read by
 * ChatPage only while it MOUNTS, so from an already-open /chat a bare navigate
 * would surface the dashboard with the previous session still on screen.
 *
 * A session link with `live=<identity>` (the desktop agent's `open_in_app`) only opens that
 * very conversation while it is open. That is asked before anything moves: once the person
 * closed it, or its key holds another one, it is said to be closed, never brought back, and
 * the view stays as it is. So does a check that failed, and one a newer navigation overtook.
 *
 * Every other path asks the page on screen first, like a sidebar click. A path
 * that is the address already on screen (pathname AND query, `useIsCurrentUrl`)
 * unmounts nothing, so it is not asked about, as the sidebar does not ask.
 */
export function useOpenInAppPath(): (path: string) => void {
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  const appStore = useAppStore()
  const mayLeaveForNavigation = useMayLeaveForNavigation()
  const leave = useGuardedLeave()
  // A crew link (`kirocrew://chat?crew=`) switches panes and connects only from
  // HERE; the same route on the dashboard's own address only opens the crew window.
  const openCrewLink = useCrewDeepLink()
  /** The router's entry on screen: every navigation gives another one, one of the query alone too. */
  const entry = useRef('')
  entry.current = useLocation().key
  /** How many paths were opened here: a second link's check moves no entry until it answers. */
  const opened = useRef(0)
  return useCallback((path: string) => {
    const nth = ++opened.current
    if (openCrewLink(path)) return
    // A fragment moves within the page and unmounts nothing, so it is not part
    // of the address compared.
    const address = path.split('#')[0]
    const slotKey = chatDeepLinkSlot(path)
    if (slotKey) {
      const live = new URLSearchParams(path.split('?')[1]).get('live') ?? ''
      const showActionError = (message: string) => {
        // The notice is drawn in the local Crew, which a Remote Crew pane covers.
        if (localCovered(appStore.getState())) dispatch(setActiveId(null))
        dispatch(setAgentSwitchNotice({ message, error: true }))
      }
      const sayClosed = () => showActionError(i18nT('store.chatSlice.session_closed_find_in_older_sessions'))
      // Switch first: the roster can lag a session that was just opened (the
      // Crew Companion's "Open session"), so only the server's 404 says the
      // slot is not open. A full key that 404s may still be a closed session on
      // disk, so it is resumed as a closed-session chip does: probe the one key
      // and tell a failed lookup from a confirmed deletion.
      const switchOrResume = (key: string) => {
        const closedKey = sessionKeyFrom(key)
        const switching = dispatch(switchSlot({ key, announceOnMissing: true, quietOnMissing: closedKey !== null || live !== '', leaveSplit: true, pick: true, ...(live ? { identity: live } : {}) }))
        // Taken once the link's own switch has started, so that pick is the baseline.
        const noLater = noLaterPick(appStore.getState)
        void switching.then(action => {
          if ((!closedKey && !live) || !switchSlot.rejected.match(action) || !action.payload || !isMissingSlotError(action.payload)) return
          // A later pick supersedes the link. The chat page's own moves do not.
          if (!noLater()) return
          if (live || !closedKey) { sayClosed(); return }
          void openClosedSession({ key: closedKey, title: closedKey, leaveSplit: true }, dispatch, showActionError, noLater).then(outcome => {
            if (outcome === 'failed' && noLater()) {
              showActionError(i18nT('components.markdownRenderer.closed_session_open_failed', { name: closedKey }))
            }
          })
        })
      }
      const go = () => {
        // The session lives in the local Crew. Over a Remote Crew pane, bring
        // the local Crew forward first (as the notification banner does), so
        // the leave prompt and the switched session are both on screen.
        if (localCovered(appStore.getState())) dispatch(setActiveId(null))
        // The switch and the route go together, once the page may be left.
        leave(() => applyNavIntentInMain(
          // `path` is deliberately dropped in favour of the bare route: a
          // NavIntent carries no query string, and ChatPage writes `?sid=` back
          // into the URL itself once the session is active.
          { path: '/chat', slotKey },
          { navigate, switchSlot: switchOrResume, mayLeave: () => true },
        ), address)
      }
      if (!live) { go(); return }
      const [at, noLater] = [entry.current, noLaterPick(appStore.getState)]
      const newest = () => opened.current === nth && entry.current === at && noLater()
      void api.chatSlotPage(slotKey, 1, undefined, live).then(
        () => { if (newest()) go() },
        (error: unknown) => {
          if (!newest()) return
          if (isMissingSlotError(error)) sayClosed()
          else showActionError(i18nT('store.chatSlice.session_open_error'))
        },
      )
      return
    }
    // A Remote Crew add link (`kirocrew://remote-crew/add`) only fills in the
    // local Crew's add form; the user still presses Add. Like an app link it
    // brings the local Crew forward first. The values travel in the store and
    // the route is the bare page, so the dashboard's own URL never carries them.
    const addCrew = remoteCrewAddFromPath(path)
    if (addCrew) {
      if (localCovered(appStore.getState())) dispatch(setActiveId(null))
      if (!mayLeaveForNavigation()) return
      dispatch(prefillCrewAddForm(addCrew))
      navigate(REMOTE_CREW_SETTINGS_PATH)
      return
    }
    // Every other path is a page of the local Crew (the app menu's Settings… and
    // About, an app detail or Bots page link). Over a Remote Crew pane a bare
    // navigate would route the hidden local pane, so bring the local Crew forward
    // first, as a session link does: the leave prompt then sits over the draft
    // it is asking about.
    if (localCovered(appStore.getState())) dispatch(setActiveId(null))
    leave(() => navigate(path), address)
  }, [navigate, dispatch, leave, mayLeaveForNavigation, appStore, openCrewLink])
}
