import { useCallback, useEffect, useState } from 'react'
import { agentCycleTarget } from '../../lib/crewMode'
import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useAppSelector, useAppDispatch, useAppStore, store } from '../../store'
import { changeApprovalMode, updateSlot } from '../../store/dashboardSlice'
import { requestSlotFolderOpen, selectActiveSlotProject, setAgentSwitchNotice } from '../../store/chatSlice'
import { isStaleProjectDirError } from '../../utils/folderAgent'
import type { ChatFolder } from '../../types'
import { newChatShortcutArgs } from './newChatArgs'
import { createChatForView, reportCreateFailure, showCreatedChat } from '../../lib/createdChatView'
import { useAskingNavigate } from '../../components/NavigationLeaveGuard'
import { pendingSlotSwitch, pendingSlotSwitchTarget, performSlotSwitch } from '../../lib/slotSwitch'
import { performAgentSlotSwitch } from '../../lib/agentSwitch'
import { focusComposerDuringCreate, focusComposerElement, queryComposerOrExpand } from '../../pages/chat/composerFocus'
import { agentSwitchErrorNotice, agentSwitchFailureNotice, modelSwitchDeferredMessage } from '../../utils/agentSwitchFeedback'
import { api } from '../../api/client'
import { pickRefusalNotice, slotApprovalMode } from '../../utils/slotApprovalMode'
import { newTerminalByChord, toggleTerminalByChord } from '../../lib/terminalChordFocus'
import { TERMINAL_TAB_COMMAND_EVENT, TOGGLE_SIDE_TERMINAL_EVENT, type TerminalTabCommand } from '../../lib/panelToggleShortcuts'
import { focusPopout as focusTerminalPopout } from '../../utils/terminalPopout'
import { focusPopout as focusChatPopout, getSnapshot as getChatPopouts, openPopout as openChatPopout } from '../../utils/chatPopout'
import { useKeyboardShortcuts } from '../../hooks/useKeyboardShortcuts'
import { useInstanceShortcuts } from '../../hooks/useInstanceShortcuts'
import { useAutoConnectInstances } from '../../hooks/useAutoConnectInstances'
import { useCommandPalette } from '../../hooks/useCommandPalette'
import { useProvider } from '../../providers/context'
import { modelsQueryKey } from '../../hooks/useAvailableModels'
import { i18nT } from '../../i18n/t'
import { modelSupportsEffort } from '../../lib/effort'
import { useAgents } from '../../hooks/useAgents'
import { PREVIOUS_PROJECT_UNAVAILABLE, SESSION_FOLDER_UNAVAILABLE_EVENT } from '../../lib/sessionFolderNotice'
import { DEFAULT_MODE_REFUSED_EVENT } from '../../lib/defaultModeNotice'
import { readsOfflineNow } from '../../lib/offlineReading'

const REASONING_EFFORT_LEVELS = ['', 'low', 'medium', 'high', 'xhigh', 'max']

/** What an effort cycle steps over on *slot*, which runs *model*: its harness's levels, '' (default)
 *  first, or the notice saying there are none (see the composer's effort control). */
function sessionEffortLevels(queryClient: QueryClient, slot: string, model: string): string[] | string {
  const caps = queryClient.getQueryData<{ effort_supported?: boolean | null; effort_levels?: string[] }>(['slot-selection-capabilities', slot])
  // An unknown effort verdict leaves the selected model to answer.
  const supported = caps?.effort_supported ?? (!model || modelSupportsEffort(model))
  if (!supported) return i18nT('pages.chatPage.effort_cycle_unavailable')
  const levels = caps?.effort_levels?.filter(l => l && l !== 'default')
  return levels?.length ? ['', ...levels] : REASONING_EFFORT_LEVELS
}
// Approval-mode DISCRIMINANTS in escalating order, cycled by keyboard shortcut.
// Sent to the backend and compared, never rendered — the picker has its own copy.
// YOLO is not one: it is turned on in Settings > Security.
const APPROVAL_MODE_LEVELS = ['normal', 'trust_reads', 'trust']

/** The mode *slot* is in, as its picker reads it: its own YOLO, Trust or Reads, not the dashboard-wide value. */
function activeSlotMode(state: ReturnType<typeof store.getState>, slot: string): string {
  return slotApprovalMode(state.dashboard.approvalMode, state.dashboard.slots?.find(s => s.key === slot))
}

/** A cycle shortcut's pick the gateway refused with the mode unchanged: say so,
 *  as the picker does (`pickRefusalNotice`). */
function reportPickRefusal(r: { meta: { requestStatus: string }; payload?: unknown }): void {
  if (r.meta.requestStatus !== 'rejected') return
  const notice = pickRefusalNotice(r.payload)
  if (notice) store.dispatch(setAgentSwitchNotice(notice))
}

/**
 * The shell's global keyboard entry points: the shortcuts modal, the command
 * palette, the new-chat chord, the agent / model / effort / approval-mode cycles
 * on the active session (and the notice a failed switch leaves), the panel
 * toggles, and the instance-pane and auto-connect hooks registered once here.
 * With `chordsOff` (the desktop agent's panel window) none of them answers.
 */
export function useShellKeyboard({ toggleFocusMode, toggleNav, terminalEnabled, isPopout, isEmbed, terminalPoppedOut, chordsOff = false }: {
  toggleFocusMode: () => void
  toggleNav: () => void
  terminalEnabled: boolean
  isPopout: boolean
  isEmbed: boolean
  terminalPoppedOut: boolean
  /** This window answers no shell chord and opens no palette. */
  chordsOff?: boolean
}) {
  // The new-chat create can take seconds, so its navigate asks when it runs.
  const navigate = useAskingNavigate()
  const dispatch = useAppDispatch()
  // The Provider's store, so the create is judged against the store it was
  // dispatched to; the module singleton would bypass a test-injected store.
  const appStore = useAppStore()
  const queryClient = useQueryClient()
  const [shortcutsOpen, setShortcutsOpen] = useState(false)
  const toggleShortcutsModal = useCallback(() => setShortcutsOpen(p => !p), [])
  // Search Everywhere command palette — global double-Shift / ⌘K
  // trigger + open state. Mounted once at the app shell (`shell/appShell.tsx`).
  const commandPalette = useCommandPalette({ enabled: !chordsOff })
  const newChatMutation = useMutation({
    // The active chat's folder wins over the default folder (#16041).
    mutationFn: (args: ReturnType<typeof newChatShortcutArgs>) => {
      const created = createChatForView(dispatch, appStore.getState, args)
      focusComposerDuringCreate()
      return created
    },
    onError: (err, args) => {
      // The one failure a folder create adds: the folder's project directory
      // is gone. The folder "+" says so under the folder header; the shortcut
      // has no header, so it uses the shell's transient notice, as an error
      // like the folder's own. Any other failure goes there too.
      if ('project' in args && args.project && isStaleProjectDirError(err)) {
        dispatch(setAgentSwitchNotice({ message: i18nT('pages.chatSidebar.folder_project_dir_missing', { path: args.project }), error: true }))
      } else {
        reportCreateFailure(dispatch, err)
      }
    },
    onSuccess: (view) => {
      // A create the user moved away from (another session, another page)
      // leaves the user there: no navigate and no composer focus. So does a
      // page that refused to be left.
      if (!showCreatedChat(view, navigate)) return
      // A chat filed into the active chat's folder: open that folder's path in
      // the sidebar so its row is not hidden (a default-folder create already
      // asks from createSlot; this is a no-op for an unfiled chat).
      if (view.slot.folder_id) dispatch(requestSlotFolderOpen({ key: view.slot.key, folder_id: view.slot.folder_id }))
      // Unguarded on purpose: this mutation only fires from the new-chat
      // keyboard shortcut, and a pressed shortcut proves a keyboard exists —
      // focusComposer()'s touch-device skip would wrongly suppress focus on a
      // tablet with a physical keyboard. Next frame, so the new slot's
      // composer has been committed to the DOM.
      //
      // Through the resolver rather than a bare lookup, so a composer the user
      // left collapsed is asked back instead of swallowing the caret: creating a
      // session IS a typing intent, and the alternative is a new chat whose
      // first keystroke goes nowhere.
      requestAnimationFrame(() => queryComposerOrExpand(focusComposerElement))
    },
  })
  const catalogRefreshTrigger = useAppSelector(s => s.dashboard.catalogRefreshTrigger)
  const { agents: installedAgents, defaultAgent } = useAgents(catalogRefreshTrigger)
  const provider = useProvider()
  // The model a slot runs before it reports: its own pick, else what the composer resolved its crew
  // to -- the composer's own key (composerChips), app and stamped kind included, so the cache
  // entry it wrote is read.
  const slotModel = (slot: { model?: string; agent?: string; app?: string | null; agent_kind?: string } | undefined) => slot?.model
    || queryClient.getQueryData<string>(['resolved-model', slot?.agent || defaultAgent || 'default', provider.id, slot?.app || '', slot?.agent_kind || '']) || ''
  const agentSwitchNotice = useAppSelector(s => s.chat.agentSwitchNotice)
  useEffect(() => {
    // A notice that offers a new chat stays until the user dismisses it or uses
    // the offer: expiring it would unmount the banner while its create runs and
    // hide a failed create. A notice that offers to open a session started in
    // the background stays too: it is the one place that names that session,
    // and the banner drops a plain one once the user is on it. An Undo for a
    // closed session runs on the banner's own held undo clock. A popout or embed
    // frame shows neither offer, so there both expire like plain status.
    const offersInDashboard = !!(agentSwitchNotice?.openSlot || agentSwitchNotice?.undoClose) && !isPopout && !isEmbed
    if (!agentSwitchNotice || agentSwitchNotice.newChatAgent || offersInDashboard) return
    const timer = window.setTimeout(() => dispatch(setAgentSwitchNotice(null)), 6000)
    return () => window.clearTimeout(timer)
  }, [agentSwitchNotice, dispatch, isPopout, isEmbed])
  // A new chat that could not get its own session folder, or could not use the
  // previous chat's working directory, opened where new chats start; the API client
  // announces it for every create path with the notice's value (see
  // lib/sessionFolderNotice), and it shares this transient notice. Each value keeps
  // its own sentence. The gateway could not use the directory, so it is an error.
  useEffect(() => {
    const onFolderUnavailable = (event: Event) => dispatch(setAgentSwitchNotice({
      message: (event as CustomEvent<unknown>).detail === PREVIOUS_PROJECT_UNAVAILABLE
        ? i18nT('store.chatSlice.previous_project_unavailable')
        : i18nT('store.chatSlice.session_folder_unavailable'),
      error: true,
    }))
    window.addEventListener(SESSION_FOLDER_UNAVAILABLE_EVENT, onFolderUnavailable)
    return () => window.removeEventListener(SESSION_FOLDER_UNAVAILABLE_EVENT, onFolderUnavailable)
  }, [dispatch])
  // The owner's stored Reads or Trust start mode did not apply to a new chat: the
  // policy keeps it on Normal (lib/defaultModeNotice). Nothing failed, so it is status.
  useEffect(() => {
    const onDefaultModeRefused = () => dispatch(setAgentSwitchNotice({ message: i18nT('store.chatSlice.default_start_mode_refused') }))
    window.addEventListener(DEFAULT_MODE_REFUSED_EVENT, onDefaultModeRefused)
    return () => window.removeEventListener(DEFAULT_MODE_REFUSED_EVENT, onDefaultModeRefused)
  }, [dispatch])
  const switchActiveSlotAgent = useCallback(async (slot: string, agent: string) => {
    dispatch(setAgentSwitchNotice(null))
    try {
      // Same protocol as onCycleModel below (#4523): without the store write
      // the acting tab depends on the coalesced slots rebroadcast to see its
      // own pick. performAgentSlotSwitch mirrors exactly what the response
      // names ({agent, workspace} as one adjudicated pair; project is left
      // to the rebroadcast).
      await performAgentSlotSwitch(slot, agent, store.dispatch)
      void queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities', slot] })
    } catch (error) {
      dispatch(setAgentSwitchNotice(agentSwitchFailureNotice(error, agent)))
    }
  }, [dispatch, queryClient])
  // Close / previous / next terminal tab: the docked panel's tab strip answers
  // while it is showing. Same gating as new-terminal below, and a popped-out
  // panel is focused instead.
  const terminalTabChord = (command: TerminalTabCommand) => terminalEnabled && !isPopout && !isEmbed
    ? () => {
      if (terminalPoppedOut) focusTerminalPopout()
      else window.dispatchEvent(new CustomEvent<TerminalTabCommand>(TERMINAL_TAB_COMMAND_EVENT, { detail: command }))
    }
    : undefined
  // Offline the pickers and New Chat a shortcut stands for are refused, so the
  // shortcuts that write to the gateway are too: a create started now would
  // pause and run on reconnect, and a switch would fail. Local ones stay live.
  const offlineNow = () => readsOfflineNow(appStore.getState().dashboard)
  useKeyboardShortcuts({ onToggleShortcutsModal: toggleShortcutsModal, onNewChat: () => {
    if (offlineNow()) return
    const s = appStore.getState()
    newChatMutation.mutate(newChatShortcutArgs(s.dashboard.slots, s.chat.activeSlot, queryClient.getQueryData<ChatFolder[]>(['chat-folders'])))
  }, disabled: shortcutsOpen, off: chordsOff,
    onToggleFocusMode: toggleFocusMode,
    onCycleAgent: () => {
      if (offlineNow()) return
      const slots = store.getState().dashboard.slots
      const activeSlot = store.getState().chat.activeSlot
      if (!activeSlot || installedAgents.length === 0) return
      const currentSlot = slots.find((s: { key: string }) => s.key === activeSlot)
      // Step from the newest in-flight target when one exists — see
      // onCycleModel below. Agent names are never '', so the ''-falsy
      // accessor is safe here.
      const currentAgent = pendingSlotSwitch('agent', activeSlot) || currentSlot?.agent || defaultAgent
      // The picker's own conductor-free list (lib/crewMode): a chord never moves a
      // normal chat onto a conductor, and a conductor chat does not cycle at all.
      const target = agentCycleTarget(installedAgents, currentAgent, currentSlot?.agent_kind, 1, currentSlot?.crew_mode_agent, !!currentSlot?.crew_mode_root)
      if (target) void switchActiveSlotAgent(activeSlot, target)
    },
    onCyclePrevAgent: () => {
      if (offlineNow()) return
      const slots = store.getState().dashboard.slots
      const activeSlot = store.getState().chat.activeSlot
      if (!activeSlot || installedAgents.length === 0) return
      const currentSlot = slots.find((s: { key: string }) => s.key === activeSlot)
      // See onCycleAgent above.
      const currentAgent = pendingSlotSwitch('agent', activeSlot) || currentSlot?.agent || defaultAgent
      const target = agentCycleTarget(installedAgents, currentAgent, currentSlot?.agent_kind, -1, currentSlot?.crew_mode_agent, !!currentSlot?.crew_mode_root)
      if (target) void switchActiveSlotAgent(activeSlot, target)
    },
    onCycleReasoningEffort: async () => {
      if (offlineNow()) return
      const activeSlot = store.getState().chat.activeSlot
      if (!activeSlot) return
      const slots = store.getState().dashboard.slots
      const currentSlot = slots.find((s: { key: string }) => s.key === activeSlot)
      // Step from the newest in-flight target (see onCycleModel below). ''
      // is a REAL effort target (provider default), so this base uses the
      // null-aware accessor — the ''-falsy one would misread an in-flight
      // "back to default" as "nothing pending" and mis-step the burst.
      const levels = sessionEffortLevels(queryClient, activeSlot, slotModel(currentSlot))
      // A shortcut that silently does nothing reads as broken, so say why instead.
      if (typeof levels === 'string') { store.dispatch(setAgentSwitchNotice(levels)); return }
      const base = pendingSlotSwitchTarget('reasoning_effort', activeSlot)
        ?? (currentSlot?.reasoning_effort || '')
      const idx = levels.indexOf(base)
      const nextIdx = (idx + 1) % levels.length
      const level = levels[nextIdx]
      try {
        await performSlotSwitch('reasoning_effort', activeSlot, level,
          async () => {
            const r = await api.chatSlotReasoningEffort(activeSlot, level)
            return r?.reasoning_effort ?? level
          },
          (value) => store.dispatch(updateSlot({ key: activeSlot, reasoning_effort: value })))
        // The chip names the level that runs from this answer; ask again for the new pick.
        void queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities', activeSlot] })
      } catch (e) {
        store.dispatch(setAgentSwitchNotice(agentSwitchErrorNotice(e)))
        // eslint-disable-next-line no-console -- failure diagnostic; the notice above already told the user
        console.error('onCycleReasoningEffort failed', e)
      }
    },
    onCyclePrevReasoningEffort: async () => {
      if (offlineNow()) return
      const activeSlot = store.getState().chat.activeSlot
      if (!activeSlot) return
      const slots = store.getState().dashboard.slots
      const currentSlot = slots.find((s: { key: string }) => s.key === activeSlot)
      // See onCycleReasoningEffort above.
      const levels = sessionEffortLevels(queryClient, activeSlot, slotModel(currentSlot))
      // A shortcut that silently does nothing reads as broken, so say why instead.
      if (typeof levels === 'string') { store.dispatch(setAgentSwitchNotice(levels)); return }
      const base = pendingSlotSwitchTarget('reasoning_effort', activeSlot)
        ?? (currentSlot?.reasoning_effort || '')
      const idx = levels.indexOf(base)
      const prevIdx = (idx - 1 + levels.length) % levels.length
      const level = levels[prevIdx]
      try {
        await performSlotSwitch('reasoning_effort', activeSlot, level,
          async () => {
            const r = await api.chatSlotReasoningEffort(activeSlot, level)
            return r?.reasoning_effort ?? level
          },
          (value) => store.dispatch(updateSlot({ key: activeSlot, reasoning_effort: value })))
        // The chip names the level that runs from this answer; ask again for the new pick.
        void queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities', activeSlot] })
      } catch (e) {
        store.dispatch(setAgentSwitchNotice(agentSwitchErrorNotice(e)))
        // eslint-disable-next-line no-console -- failure diagnostic; the notice above already told the user
        console.error('onCyclePrevReasoningEffort failed', e)
      }
    },
    onCycleApprovalMode: () => {
      if (offlineNow()) return
      const state = store.getState()
      const activeSlot = state.chat.activeSlot
      // While YOLO is on for the whole gateway the picker is locked; so is the cycle,
      // since any step from YOLO would turn it off for every chat.
      if (!activeSlot || state.dashboard.status?.yolo_scope === 'gateway') return
      const current = activeSlotMode(state, activeSlot)
      // YOLO sits above the cycle, so one step on from it wraps to its bottom, Normal.
      const idx = current === 'yolo' ? -1 : APPROVAL_MODE_LEVELS.indexOf(current)
      const next = APPROVAL_MODE_LEVELS[(idx + 1) % APPROVAL_MODE_LEVELS.length]
      void store.dispatch(changeApprovalMode({ mode: next, slot: activeSlot })).then(reportPickRefusal)
    },
    onCyclePrevApprovalMode: () => {
      if (offlineNow()) return
      const state = store.getState()
      const activeSlot = state.chat.activeSlot
      if (!activeSlot || state.dashboard.status?.yolo_scope === 'gateway') return
      const current = activeSlotMode(state, activeSlot)
      // YOLO sits above the cycle, so one step back from it is its top, Trust.
      const idx = current === 'yolo' ? APPROVAL_MODE_LEVELS.length : APPROVAL_MODE_LEVELS.indexOf(current)
      const prev = APPROVAL_MODE_LEVELS[(idx - 1 + APPROVAL_MODE_LEVELS.length) % APPROVAL_MODE_LEVELS.length]
      void store.dispatch(changeApprovalMode({ mode: prev, slot: activeSlot })).then(reportPickRefusal)
    },
    onCycleModel: async () => {
      if (offlineNow()) return
      const activeSlot = store.getState().chat.activeSlot
      if (!activeSlot) return
      // The active session's own list when its harness is not the configured one (see ChatPage).
      const caps = queryClient.getQueryData<{ models_backend?: string }>(['slot-selection-capabilities', activeSlot])
      const models = queryClient.getQueryData<{ name: string }[]>(modelsQueryKey(provider.id, caps?.models_backend))
      if (!models || models.length === 0) return
      const slots = store.getState().dashboard.slots
      const currentSlot = slots.find((s: { key: string }) => s.key === activeSlot)
      // Step from the newest IN-FLIGHT target when one exists: each press of a
      // burst must advance one step even though the store base has not
      // settled yet — recomputing from the store made a rapid triple-press
      // send the same "next" three times and land one step ahead (#4523).
      const base = pendingSlotSwitch('model', activeSlot) || currentSlot?.model || ''
      const idx = base ? models.findIndex(m => m.name === base) : -1
      const nextIdx = (idx + 1) % models.length
      const name = models[nextIdx].name
      // Same protocol as ChatPage.switchModel (#4523): without the store
      // write a dead websocket wedges the cycle on one step; the shared
      // per-slot registry means neither the other cycle direction, the
      // dropdown, nor another slot's press can interleave stale.
      try {
        await performSlotSwitch('model', activeSlot, name,
          async () => {
            const r = await api.chatSlotModel(activeSlot, name)
            // Taken during a response: committed now, applies from the next message.
            if (r?.deferred) store.dispatch(setAgentSwitchNotice(modelSwitchDeferredMessage(r.model ?? name)))
            return r?.model ?? name
          },
          (value) => store.dispatch(updateSlot({ key: activeSlot, model: value })))
        // A cold slot's effort answer was judged on its old model; ask again, as the picker does.
        void queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities', activeSlot] })
      } catch (e) {
        store.dispatch(setAgentSwitchNotice(agentSwitchErrorNotice(e)))
        // eslint-disable-next-line no-console -- failure diagnostic; the notice above already told the user
        console.error('onCycleModel failed', e)
      }
    },
    onCyclePrevModel: async () => {
      if (offlineNow()) return
      const activeSlot = store.getState().chat.activeSlot
      if (!activeSlot) return
      // The active session's own list when its harness is not the configured one (see ChatPage).
      const caps = queryClient.getQueryData<{ models_backend?: string }>(['slot-selection-capabilities', activeSlot])
      const models = queryClient.getQueryData<{ name: string }[]>(modelsQueryKey(provider.id, caps?.models_backend))
      if (!models || models.length === 0) return
      const slots = store.getState().dashboard.slots
      const currentSlot = slots.find((s: { key: string }) => s.key === activeSlot)
      // See onCycleModel above.
      const base = pendingSlotSwitch('model', activeSlot) || currentSlot?.model || ''
      const idx = base ? models.findIndex(m => m.name === base) : -1
      const prevIdx = idx <= 0 ? models.length - 1 : idx - 1
      const name = models[prevIdx].name
      try {
        await performSlotSwitch('model', activeSlot, name,
          async () => {
            const r = await api.chatSlotModel(activeSlot, name)
            // Taken during a response: committed now, applies from the next message.
            if (r?.deferred) store.dispatch(setAgentSwitchNotice(modelSwitchDeferredMessage(r.model ?? name)))
            return r?.model ?? name
          },
          (value) => store.dispatch(updateSlot({ key: activeSlot, model: value })))
        void queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities', activeSlot] })
      } catch (e) {
        store.dispatch(setAgentSwitchNotice(agentSwitchErrorNotice(e)))
        // eslint-disable-next-line no-console -- failure diagnostic; the notice above already told the user
        console.error('onCyclePrevModel failed', e)
      }
    },
    // Panel toggles. The sidebar lives here in App; the session list and the
    // activity panel live on the chat page and already listen for these window
    // events (their in-header buttons dispatch the same ones).
    onToggleLeftSidebar: () => toggleNav(),
    onToggleSessionPanel: () => window.dispatchEvent(new Event('toggle-pin-chat-sidebar')),
    onToggleSidePanel: () => window.dispatchEvent(new Event('toggle-activity-panel')),
    // Same command as the nav rail's Terminal row: focus the popped-out window
    // when the panel lives there, otherwise toggle the docked panel with the
    // active session's project as the shell's cwd. Left undefined when the
    // terminal is disabled, which the hook reads as UNBOUND: the chord is not
    // claimed at all, so it falls through to the browser rather than being
    // swallowed on behalf of a panel the rest of the UI hides.
    //
    // Also unbound in a popout or embedded pane, which render no docked terminal
    // of their own. `useBottomTerminal`'s tab list is localStorage-backed AND
    // cross-window synced, while its `open` flag is per window and no surface
    // in a popout reads it: a chord there would flip a flag nothing renders,
    // and with an empty tab list would mint a shell into the shared list.
    onToggleTerminal: terminalEnabled && !isPopout && !isEmbed
      ? () => { if (terminalPoppedOut) focusTerminalPopout(); else toggleTerminalByChord(selectActiveSlotProject(appStore.getState())) }
      : undefined,
    // VS Code's Create New Terminal: open the docked panel if needed and add a
    // tab in the active session's project. Same gating as the toggle above, and
    // a popped-out panel is focused rather than grown from out of sight.
    onNewTerminal: terminalEnabled && !isPopout && !isEmbed
      ? () => { if (terminalPoppedOut) focusTerminalPopout(); else newTerminalByChord(selectActiveSlotProject(appStore.getState())) }
      : undefined,
    onCloseTerminalTab: terminalTabChord('close'),
    onPrevTerminalTab: terminalTabChord('prev'),
    onNextTerminalTab: terminalTabChord('next'),
    // Same command as the chat header's pop-out button: focus the session's
    // window when it is already out, otherwise open one. A popout or embedded
    // pane shows no such button, so the chord is unbound there.
    onPopOutSession: !isPopout && !isEmbed
      ? () => {
        const s = appStore.getState()
        const slot = s.chat.activeSlot
        if (!slot) return
        if (getChatPopouts().has(slot)) focusChatPopout(slot)
        // A new window could not load its chat while offline; focusing one stays.
        else if (offlineNow()) return
        else openChatPopout(slot, s.dashboard.slots.find(x => x.key === slot)?.title)
      }
      : undefined,
    // The side panel's terminal for this session: the chat page answers. Same
    // gating as the dock toggle: a popout or embed hosts no side panel.
    onToggleSideTerminal: terminalEnabled && !isPopout && !isEmbed
      ? () => window.dispatchEvent(new Event(TOGGLE_SIDE_TERMINAL_EVENT))
      : undefined,
  })
  // Cmd+1..9 (⌘ mac / Ctrl win-linux) switches instance panes: 1=Local,
  // 2=first remote, … — matching the InstanceTabBar left-to-right tab order.
  // Registered here (once) rather than in InstanceTabBar, which can mount more
  // than once (strip + inline header copies).
  useInstanceShortcuts(!chordsOff)

  // Proactively bring remote-crew tunnels up on web-app load and on tab focus
  // (behind the default-on mc-auto-connect setting), so a crew is live without
  // a manual switcher click. Registered here once, like useInstanceShortcuts.
  useAutoConnectInstances()
  return { shortcutsOpen, setShortcutsOpen, toggleShortcutsModal, commandPalette, agentSwitchNotice }
}
