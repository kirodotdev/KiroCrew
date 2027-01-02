/**
 * Crew Mode on the composer (CrewModeChip): whether the switch is offered for
 * this chat, whether it is on, the toggle, and the side panel task board it
 * opens.
 *
 * A UI over the existing conductor. A chat is in Crew Mode exactly when it runs
 * a conductor template (lib/crewMode: `runsConductor`), so flipping it is the ordinary agent switch
 * and there is no other Crew Mode state. The composer exists only for an open
 * session, so this reads the session itself, never a pending pick.
 *
 * The task board is the side panel's Board tab (`workers`, the conductor mode crew
 * view). It is opened the way
 * every other caller outside the panel opens a view (open the panel, then
 * `openView`), for a root session or a server-stamped conductor mode root. A
 * released conductor keeps its `created_by` birth stamp but owns a Board; the
 * separate dashboard package gate (`isRootSession`) still excludes that stamp.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ChatSlot } from '../../../types'
import { dropPanelViews, panelStripOf, type ViewKind } from '../../../hooks/usePanelTabs'
import { useAppDispatch, useAppSelector } from '../../../store'
import { closeActivityPanel, hasSavedActivityOpen, openActivityPanel } from '../../../store/chatSlice'
import { BOARD_VIEWS, conductorDefaultPicker, crewModeAgent, crewModeRoot, gatewayRunsCrewMode, isDefaultAgentName, memoryModeAllowsCrewMode, runsConductor, showsAsCrewMode } from '../../../lib/crewMode'
import { isRootSession } from '../command-center/model'
import { useIsMobile } from '../../../hooks/useIsMobile'
import { confirmCrewModeMidChat } from './crewModeMidChatConfirm'
import { useViewHold } from '../ViewHold'
import { searchScopeIsLimited } from '../pagination'

const EMPTY: ReadonlySet<string> = new Set()
const withKey = (set: ReadonlySet<string>, key: string): ReadonlySet<string> => (set.has(key) ? set : new Set(set).add(key))
const withoutKey = (set: ReadonlySet<string>, key: string): ReadonlySet<string> => {
  if (!set.has(key)) return set
  const next = new Set(set)
  next.delete(key)
  return next
}

export function useCrewModeSwitch({ currentSlot, defaultAgent, hasUserMessage, switchAgent, openView, autoOpenBoard }: {
  currentSlot: ChatSlot | undefined
  /** The catalog's default template: the agent a plain chat runs on. */
  defaultAgent: string
  /** The chat's transcript has a user message: Crew Mode can no longer be turned off. */
  hasUserMessage: boolean
  /** Resolves `false` when the switch was refused (it shows its own notice). */
  switchAgent: (agentName: string, kind?: 'member' | 'template') => Promise<boolean>
  /** The side panel's view opener (`usePanelTabs().openView`). Absent in a
   *  Split View pane: the side panel shows the main chat's session, so the
   *  pane's switch opens no Board and offers no Board button. */
  openView?: (kind: ViewKind) => void
  /** Auto-Open Board in Side Panel (`dashboard.auto_open_conductor_board`), or
   *  `undefined` while the dashboard config read is in flight. */
  autoOpenBoard: boolean | undefined
}) {
  const dispatch = useAppDispatch()
  // While a clicked chat is read, the page still shows the chat before it and the side panel's
  // open or closed state is the clicked chat's: this chat leaves the panel alone then.
  const pageHold = useViewHold()
  // Offered on a plain local, non-app, Persistent chat that runs on the default
  // template (a plain session is never a crewmate) or already on the conductor.
  // Incognito and Temporary chats are left out: such a session may not open
  // sessions, so a conductor there could not conduct. With the conductor itself
  // configured as the default agent there is nothing to switch back to, so the
  // switch is not offered; a new root keeps its agent picker instead
  // (`leaveCrewModeTo`). A gateway whose agent catalog carries no Crew
  // Mode fields (one that predates it) runs no conductor: nothing is offered
  // there, so a press can never switch a chat onto a template the gateway does
  // not treat as Crew Mode.
  const plainChat = !!currentSlot && gatewayRunsCrewMode() && !currentSlot.mode && !currentSlot.instance_id && currentSlot.origin !== 'app'
    && memoryModeAllowsCrewMode(currentSlot.memory_mode)
  // Every conductor TEMPLATE is Crew Mode: `runsCrewMode` reads a crewmate that
  // carries a conductor's name as that crewmate, not as a conductor. Whether the
  // chat IS in Crew Mode does not depend on the switch being offered: a chat
  // opened on a conductor that is itself the default agent still has the Crew
  // Mode welcome, its task board, and no memory-mode chip. The same predicate
  // that hides the agent picker (`showsAsCrewMode`): a chat another session
  // opened on a conductor outside any crew is a plain chat to the gateway, so
  // it shows no pressed chip or welcome beside the picker it keeps (#39260).
  const crewModeOn = plainChat && showsAsCrewMode(currentSlot)
  const crewModeEligible = plainChat && !runsConductor(defaultAgent, 'template')
    && (crewModeOn || (currentSlot?.agent_kind !== 'member' && isDefaultAgentName(currentSlot?.agent ?? '', defaultAgent)))
  const boardRoot = crewModeRoot(currentSlot) || isRootSession(currentSlot)
  const taskBoardOffered = !!openView && (crewModeEligible || crewModeOn) && boardRoot
  // The welcome page's Board button: the panel on the Board tab (`workers`), in
  // front. On a phone too, as the panel sheet: the person pressed it.
  const openTaskBoard = useCallback(() => {
    dispatch(openActivityPanel())
    openView?.('workers')
  }, [dispatch, openView])
  // The chats whose switch to the conductor is in flight, by slot key: a press in
  // another chat while one is in flight must not drop the first chat's hold. The
  // composer's chips go the moment the chip is pressed, not when the switch
  // lands: `switchAgent` writes the slot from the server's answer before it
  // settles, so on success the slot is already on the conductor when its entry
  // clears, and on a refused switch (which `switchAgent` reports as its own
  // notice) the chat never turned on and its chips come back.
  const [turningOn, setTurningOn] = useState<ReadonlySet<string>>(EMPTY)
  const activityOpen = useAppSelector(s => s.chat.activityOpen)
  // The chats whose turn-on found the panel closed, by slot key: a switch that
  // lands for one chat must not clear another chat's flag.
  const panelWasClosed = useRef<Set<string>>(new Set())
  // The chat on screen now, read when a switch settles after the person may have moved on.
  const shownKey = useRef<string | undefined>(currentSlot?.key)
  // Cleared on unmount: a switch that lands after the page has gone shows no chat.
  useEffect(() => {
    shownKey.current = currentSlot?.key
    return () => { shownKey.current = undefined }
  }, [currentSlot?.key])
  // The first entry to a conductor mode root opens the side panel on the Board
  // tab, unless Auto-Open Board in Side Panel is off. The entry waits until that
  // setting is read and is decided once, so a change during the visit opens
  // nothing. After the first entry the chat keeps its own saved panel state and
  // tab: a panel the person closed stays closed, and the tab they picked stays
  // in front. Not on a phone: there the panel is a sheet over the chat, and a
  // phone always lands on the chat.
  const isMobile = useIsMobile()
  const enteredKey = useRef<string | null>(null)
  const rootKey = openView && crewModeOn && boardRoot ? currentSlot!.key : null
  useEffect(() => {
    if (!rootKey || enteredKey.current === rootKey) { if (!rootKey) enteredKey.current = null; return }
    if (autoOpenBoard === undefined || pageHold.held()) return
    enteredKey.current = rootKey
    if (!autoOpenBoard || isMobile || hasSavedActivityOpen(rootKey)) return
    // A chat created already in conductor mode (`dashboard.new_chat_crew_mode`) is
    // entered, not turned on: remember a closed panel the same way, so turning
    // it off before the first message closes the panel again.
    if (!activityOpen) panelWasClosed.current.add(rootKey)
    dispatch(openActivityPanel())
    openView?.('workers')
  }, [rootKey, dispatch, openView, isMobile, activityOpen, autoOpenBoard, pageHold])
  // The chats whose switch back to the default agent is in flight: their chips
  // come back the moment the mark is pressed, the same way they leave on turning on.
  const [turningOff, setTurningOff] = useState<ReadonlySet<string>>(EMPTY)
  // The template namespace is named, since a bare name would be read as a crewmate
  // whenever the slot's kind is unset. Turning it on also opens the task board.
  const startTurnOn = useCallback(() => {
    if (crewModeOn || !currentSlot) return
    const key = currentSlot.key
    setTurningOn(set => withKey(set, key))
    // What the strip held before, so a refused switch (shown as its own notice)
    // can put it back: it removes only the tabs this press added, closes the
    // panel only if this press opened it and this chat is still on screen, and
    // brings back the tab that was in front.
    const opensBoard = taskBoardOffered && !isMobile
    const before = opensBoard ? panelStripOf(key) : null
    const added = before ? BOARD_VIEWS.filter(kind => !before.ids.includes(kind)) : []
    void switchAgent(crewModeAgent(), 'template').then(ok => {
      if (ok || !before) return
      if (panelWasClosed.current.delete(key) && shownKey.current === key && !pageHold.held()) dispatch(closeActivityPanel())
      // Crew is the tab the press put in front: the tab that was in front before
      // comes back unless the person picked another one meanwhile.
      dropPanelViews(key, added, { focus: before.activeId, over: ['workers'] })
    }).finally(() => setTurningOn(set => withoutKey(set, key)))
    // the side panel opens on its own with the Crew tab in front
    // (SidePanel pins it first). Remember whether it was closed, so turning
    // conductor mode off again before the first message puts it back. Not on a
    // phone: there the panel is a sheet over the chat, so the chat stays in
    // front and the Board is one press away on the panel button.
    if (opensBoard) {
      if (activityOpen) panelWasClosed.current.delete(key)
      else panelWasClosed.current.add(key)
      dispatch(openActivityPanel())
      openView?.('workers')
    }
  }, [crewModeOn, currentSlot, switchAgent, taskBoardOffered, dispatch, openView, activityOpen, isMobile, pageHold])
  // Once the chat has a user message the gateway locks it on the conductor
  // (`crew_mode_locked`), so turning it on then cannot be undone: ask first.
  // Before the first message it can still be turned off, so it switches at once.
  const turnOnCrewMode = useCallback((): void | Promise<boolean> => {
    if (crewModeOn || !currentSlot) return
    if (!hasUserMessage) { startTurnOn(); return }
    const key = currentSlot.key
    return confirmCrewModeMidChat().then(ok => {
      // The person may have moved to another chat while the dialog was open.
      const go = ok && shownKey.current === key
      if (go) startTurnOn()
      return go
    })
  }, [crewModeOn, currentSlot, hasUserMessage, startTurnOn])
  const crewModeLeaving = !!currentSlot && turningOff.has(currentSlot.key)
  const crewModeArriving = !!currentSlot && turningOn.has(currentSlot.key)
  /** Crew Mode is on, or being turned on, for this chat: the composer then shows
   *  neither the memory-mode chip nor the Crew Mode chip. */
  const crewModeChosen = (crewModeOn || crewModeArriving) && !crewModeLeaving
  /** The switch either way is in flight for this chat. The composer is held
   *  meanwhile, the way it is during a memory-mode switch: a send that reached
   *  the server first would start the turn on the agent the chat is leaving, and
   *  the switch would then be refused (the server switches no chat mid-turn). The
   *  draft stays in the box; `null` when nothing is in flight. */
  const crewModeSwitching: 'on' | 'off' | null = crewModeLeaving ? 'off' : crewModeArriving ? 'on' : null
  // Until the first user message Crew Mode can be turned off again (the server
  // allows it only then): back to the default agent this chat had before, which
  // is the only agent the switch is offered on. After that it is locked.
  // Never when the default agent is itself a conductor: the agent picker,
  // onto another template, is the way out then (`leaveCrewModeTo`).
  const crewModeCancellable = crewModeEligible && crewModeOn && !crewModeLeaving && !hasUserMessage && !currentSlot?.running
  // Older rows, or a cursor for another chat, stand in for the gateway's scan for a user message.
  const olderRows = useAppSelector(s => searchScopeIsLimited({ slotHasMore: s.chat.slotHasMore, cursorIsForActiveSlot: s.chat.slotCursorKey === s.chat.activeSlot }))
  const crewModeLeavable = conductorDefaultPicker(currentSlot, defaultAgent) && !crewModeLeaving && !hasUserMessage && !olderRows && !currentSlot?.running
  const leaveCrewMode = useCallback((agentName: string) => {
    if (!currentSlot) return Promise.resolve(false)
    const key = currentSlot.key
    setTurningOff(set => withKey(set, key))
    // The Board tab goes only once the switch has landed: a refused
    // switch (shown as its own notice) leaves the chat in conductor mode, and it
    // keeps its tab. The panel closes only if this chat is still the one on
    // screen, since the panel is shared by every chat.
    return switchAgent(agentName, 'template').then(ok => {
      if (!ok) return ok
      if (panelWasClosed.current.delete(key) && shownKey.current === key && !pageHold.held()) dispatch(closeActivityPanel())
      dropPanelViews(key, BOARD_VIEWS)
      return ok
    }).finally(() => setTurningOff(set => withoutKey(set, key)))
  }, [currentSlot, switchAgent, dispatch, pageHold])
  const turnOffCrewMode = useCallback(() => {
    if (crewModeCancellable) void leaveCrewMode(defaultAgent || 'kirocrew')
  }, [crewModeCancellable, leaveCrewMode, defaultAgent])
  // A plain ROOT chat that already has a message can still be turned into a
  // conductor mode chat (one way: the gateway then locks it on the conductor). A
  // crew member's chat is not a root, so it never offers this.
  const crewModeMidChat = crewModeEligible && !crewModeChosen && hasUserMessage && isRootSession(currentSlot)
  return {
    crewModeEligible, crewModeOn, crewModeChosen, crewModeLeaving, crewModeSwitching, turnOnCrewMode, crewModeMidChat,
    turnOffCrewMode: crewModeCancellable ? turnOffCrewMode : undefined,
    /** Set while the chat may move off its conductor onto another agent template
     *  from the agent picker (`conductorDefaultPicker`). */
    leaveCrewModeTo: crewModeLeavable ? leaveCrewMode : undefined,
    openTaskBoard: taskBoardOffered ? openTaskBoard : undefined,
  }
}
