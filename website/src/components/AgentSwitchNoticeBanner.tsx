import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { X } from 'lucide-react'
import { useAppDispatch, useAppSelector, useAppStore } from '../store'
import { setAgentSwitchNotice, switchSlot } from '../store/chatSlice'
import { createChatForView, showCreatedChat } from '../lib/createdChatView'
import { isChatPath } from '../hooks/notificationBanner'
import { appPathname } from '../lib/basePath'
import { isFramedOrEmbeddedPath } from '../lib/framedWindow'
import type { AgentSwitchNotice } from '../utils/agentSwitchFeedback'
import { errMessage } from '../utils/thunkError'
import ErrorNotice from './ErrorNotice'
import { useGuardedLeave, useIsCurrentUrl, useMayLeaveForNavigation, useNavigationStakeNow } from './NavigationLeaveGuard'
import { i18nT } from '../i18n/t'
import { undoClosedSession } from '../lib/closedSessionUndo'
import { isClosedSessionOpenIn } from '../lib/recentlyClosedSessions'
import type { ClosedSessionRef } from '../lib/recentlyClosedSessions'
import { useKeyboardLayout, useShortcutsEnabled } from '../hooks/useNavShortcutHint'
import useHeldWindow from '../hooks/useHeldWindow'
import { MOVE_UNDO_MS } from './MoveUndoBar'
import { primaryChordText } from './ShortcutsModal'

/**
 * The shared agent-switch notice. When the refused pick was a crewmate that can
 * only start a new chat, the notice offers that new chat: a session created on
 * the crewmate, filed like the New button's, and opened through the shared
 * create-and-show helpers, so a user who moved elsewhere while the create ran
 * stays where they went. The chat the pick was made in keeps its agent and
 * history either way. A failed create stays in the banner as an ErrorNotice
 * and the button stays for a retry. A notice marked `error` (a refused switch,
 * including the new-chat offer, or a failed setting write) renders its message
 * as an ErrorNotice with the agent hand-off; any other notice is plain status
 * text.
 *
 * A notice about a session that was started without being opened (a follow-up
 * run, `openSlot`) offers an Open session button in the dashboard window. It
 * switches to that session the way a notification's Go to chat does, leaves
 * Split View, and moves to the chat page only when the user is on another page:
 * a chat page already shows the active session. It is disabled while the
 * gateway is offline. The offer is spent once that session is on screen,
 * however the user got there: a plain notice then closes, and an error keeps
 * its message without the button.
 *
 * A notice about a session the user just closed (`undoClose`) offers Undo in
 * the dashboard window, which reopens that close through the same path as
 * ⌘⇧T (`undoClosedSession`), and names the chord while shortcuts are on. It
 * runs on the product's undo clock (`useHeldWindow`, `MOVE_UNDO_MS`), held
 * while the pointer is over the notice, focus is inside it, or its reopen is
 * waiting for the close to settle. The notice goes once the reopen is under
 * way, or once that session is open again by any other path.
 */
export default function AgentSwitchNoticeBanner({ notice }: { notice: AgentSwitchNotice }) {
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const navigate = useNavigate()
  const guardedLeave = useGuardedLeave()
  const mayLeave = useMayLeaveForNavigation()
  const stakeNow = useNavigationStakeNow()
  const isCurrentUrl = useIsCurrentUrl()
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)
  const agent = notice.newChatAgent
  // A popout or embed frame has its own session model (one bound session, or
  // the embed tab strip), which a bare switch would bypass, so the offer is
  // made only in the dashboard window.
  const path = appPathname()
  const framed = isFramedOrEmbeddedPath(path)
  const openSlot = framed ? undefined : notice.openSlot
  const undoClose = framed ? undefined : notice.undoClose
  const shortcutsOn = useShortcutsEnabled()
  // Re-renders the chord text when the keyboard layout changes.
  useKeyboardLayout()
  const reopenChord = undoClose && shortcutsOn ? primaryChordText('reopen-chat') : ''
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  // Offline, a switch would activate the session before its history read
  // fails and leave an empty pane, so the button waits for the gateway.
  const connected = useAppSelector(s => s.dashboard.connected)
  // The banner element survives a notice swap, so a create error from the
  // replaced offer would otherwise stay under the new notice.
  useEffect(() => { setCreateError(null) }, [notice])
  // The session is on screen, so the offer to open it is spent. A plain
  // notice goes with it; an error (a delivery that could not be confirmed)
  // stays, because it is the only word that the prompt may not have arrived.
  const onTarget = !!openSlot && activeSlot === openSlot
  useEffect(() => {
    if (onTarget && !notice.error && store.getState().chat.agentSwitchNotice === notice) dispatch(setAgentSwitchNotice(null))
  }, [onTarget, notice, store, dispatch])
  // The session is open again (⌘⇧T, History, the sidebar), so the offer to
  // reopen it is spent.
  const undoSpent = useAppSelector(s => !!undoClose && isClosedSessionOpenIn(s.dashboard.slots)(undoClose))
  useEffect(() => {
    if (undoSpent && store.getState().chat.agentSwitchNotice === notice) dispatch(setAgentSwitchNotice(null))
  }, [undoSpent, notice, store, dispatch])
  // Pointer and focus hold the window apart, as on the other undo offers: one
  // flag for both would let a pointer leaving release a hold focus still owns.
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  // Keyed by the close being reopened: a newer close's notice reuses this
  // banner, and its own Undo must not wait on the older reopen.
  const [reopeningFor, setReopeningFor] = useState<ClosedSessionRef | null>(null)
  const reopening = !!undoClose && reopeningFor === undoClose
  useHeldWindow(undoClose ? notice : null, MOVE_UNDO_MS, hovered || focused || reopening, () => {
    if (store.getState().chat.agentSwitchNotice === notice) dispatch(setAgentSwitchNotice(null))
  })
  // The reopen asks the leave guard only after the close settles, by which
  // time the user may be on another page: it reads this ref then, so the
  // guard judges the page on screen. Unmounted, the banner no longer follows
  // the route, so the guard asks whatever the address.
  const latestGuardedLeave = useRef(guardedLeave)
  latestGuardedLeave.current = guardedLeave
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const guardedLeaveNow = (perform: () => void, to: string) => {
    if (mounted.current) latestGuardedLeave.current(perform, to)
    else if (mayLeave(perform)) perform()
  }
  const dismissButton = useRef<HTMLButtonElement>(null)
  const openSession = () => {
    if (!openSlot || !store.getState().dashboard.connected) return
    dispatch(setAgentSwitchNotice(null))
    dispatch(switchSlot({ key: openSlot, announceOnMissing: true, gesture: true, leaveSplit: true }))
    if (!isChatPath(appPathname())) navigate('/chat')
  }
  const undo = async () => {
    if (!undoClose || reopening) return
    const target = undoClose
    setReopeningFor(target)
    const outcome = await undoClosedSession({
      dispatch, getState: store.getState, navigate, guardedLeave: guardedLeaveNow,
    }, target)
    setReopeningFor(current => (current === target ? null : current))
    if (outcome !== 'nothing') return
    // That close is gone (refused, or reopened another way): say so in place
    // of the offer while it is still the notice on screen, and keep focus in
    // the banner rather than losing it with the Undo button. A newer notice,
    // or one dismissed, is not this offer's to overwrite.
    if (store.getState().chat.agentSwitchNotice !== notice) return
    dispatch(setAgentSwitchNotice(i18nT('hooks.useKeyboardShortcuts.no_recently_closed_session')))
    dismissButton.current?.focus()
  }
  const openNewChat = async (leaveGranted: boolean) => {
    if (!agent || creating) return
    // `setAgentSwitchNotice` stores a fresh object every time, so identity
    // tells this offer apart from a later notice for the same crewmate (the
    // same pick refused again in another chat while this create ran).
    const offered = notice
    const offerStillShown = () => store.getState().chat.agentSwitchNotice === offered
    setCreating(true)
    setCreateError(null)
    try {
      const view = await createChatForView(dispatch, store.getState, { agent, agent_kind: 'member', defaultFolder: true })
      // The chat exists now, so the offer is spent even when the user moved
      // away and the new chat is not the one on screen. A notice posted while
      // the create ran (the create's own "session folder unavailable" line,
      // another refused switch) replaced the offer and is left for the user.
      // That holds when the page below refuses the navigate too.
      if (offerStillShown()) dispatch(setAgentSwitchNotice(null))
      // A click that found work at stake already asked, and the user agreed to
      // discard it: asking again repeats the same question on a page whose
      // guard does not clear its draft on accept, and a "stay" then would hide
      // the chat that was just made. `leaveGranted` tells a landing page that
      // acts on the mark not to ask either. A click that found nothing at
      // stake asked nobody, but the user can start editing while the create
      // runs, so ask the live guard; a refusal keeps the new chat and leaves
      // the user where they are.
      showCreatedChat(view, route => {
        if (leaveGranted) navigate(route, { state: { leaveGranted: true } })
        else if (mayLeave()) navigate(route)
      })
    } catch (err) {
      // `unwrap()` rejects with a serialized plain object; errMessage reads it.
      // A failure that settles after the offer was replaced has no offer to
      // attach to, so it does not overlay the newer notice.
      if (offerStillShown()) setCreateError(errMessage(err) || i18nT('components.errorBoundary.something_went_wrong'))
    } finally {
      setCreating(false)
    }
  }
  return (
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- hover and focus only hold the Undo clock; the buttons inside are the controls
    <div
      role={notice.error ? undefined : 'status'}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocusCapture={() => setFocused(true)}
      onBlurCapture={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setFocused(false) }}
      data-testid="agent-switch-notice" className="fixed z-[70] top-safe-offset-14 left-safe-offset-4 right-safe-offset-4 sm:left-auto sm:w-[440px] bg-bg-elevated border rounded-lg p-3 flex items-start gap-3 shadow-xl animate-rise" style={{ borderColor: 'color-mix(in srgb, var(--warn) 45%, transparent)' }}>
      {/* Wraps so the new-chat button moves under the text on a narrow screen
          instead of crushing it; the dismiss X keeps its own column. */}
      <div className="flex-1 min-w-0 flex flex-wrap items-center gap-x-3 gap-y-2">
        {notice.error ? (
          <ErrorNotice
            askAgent
            testId="agent-switch-notice-error"
            className="basis-full"
            title={notice.title}
            message={notice.message}
          />
        ) : (
          <span className="text-sm text-text flex-1 min-w-[10rem]">{notice.message}</span>
        )}
        {agent && (
          <button
            type="button"
            // The banner is shell-mounted, so this click can come from a page
            // holding a draft. Ask before the create, not just the navigate:
            // a kept draft must not leave a new chat behind. `/chat` is the
            // only route the action navigates to, so a click already there
            // skips the ask. The stake is read before the ask so the delayed
            // navigate knows whether this click asked the user (see above).
            onClick={() => {
              const atStake = !isCurrentUrl('/chat') && stakeNow()
              guardedLeave(() => openNewChat(atStake), '/chat')
            }}
            disabled={creating}
            data-testid="agent-switch-notice-new-chat"
            className="max-w-full break-words text-left text-[12px] font-medium px-2 py-1 rounded-md border border-border text-text hover:bg-bg-hover disabled:opacity-60 cursor-pointer"
          >
            {i18nT('utils.agentSwitchFeedback.new_chat_with', { name: agent })}
          </button>
        )}
        {openSlot && !onTarget && (
          <button
            type="button"
            // Shell-mounted like the new-chat button: from a page holding a
            // draft, ask before leaving it. On a chat page the switch keeps
            // the draft with its own session, so nothing is asked there.
            onClick={() => guardedLeave(openSession, '/chat')}
            disabled={!connected}
            data-testid="agent-switch-notice-open-session"
            className="max-w-full break-words text-left text-[12px] font-medium px-2 py-1 rounded-md border border-border text-text hover:bg-bg-hover disabled:opacity-60 cursor-pointer"
          >
            {i18nT('utils.agentSwitchFeedback.open_session')}
          </button>
        )}
        {undoClose && (
          <span className="flex items-center gap-2">
            <button
              type="button"
              // Shell-mounted: from a page holding a draft, the reopen asks
              // before it leaves for /chat.
              onClick={() => { void undo() }}
              disabled={!connected}
              // Not `disabled` while the reopen waits: that would drop focus.
              aria-disabled={reopening || undefined}
              data-testid="agent-switch-notice-undo-close"
              className="max-w-full break-words text-left text-[12px] font-medium px-2 py-1 rounded-md border border-border text-text hover:bg-bg-hover disabled:opacity-60 aria-disabled:opacity-60 aria-disabled:cursor-wait cursor-pointer"
            >
              {i18nT('utils.agentSwitchFeedback.undo_close')}
            </button>
            {reopenChord && <span data-testid="agent-switch-notice-undo-chord" className="text-[11px] text-muted whitespace-nowrap">{reopenChord}</span>}
          </span>
        )}
        <ErrorNotice
          askAgent
          testId="agent-switch-notice-create-error"
          className="basis-full"
          message={createError}
        />
      </div>
      <button ref={dismissButton} onClick={() => dispatch(setAgentSwitchNotice(null))} aria-label={i18nT('app.dismiss')} className="shrink-0 text-muted hover:text-text leading-none p-0.5"><X className="lucide-inline w-4 h-4" /></button>
    </div>
  )
}
