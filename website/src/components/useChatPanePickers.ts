import { useState, useCallback, useEffect, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { modelHealthKey, useModelsAuthRequired, useModelsUnconfirmed } from '../providers/modelListHealth'
import { defaultWriteFailureOf, type DefaultWriteFailure } from './AgentDropdownList'
import { agentRowLabel } from './AgentSelector'
import { agentSwitchErrorNotice, agentSwitchFailureNotice, modelSwitchDeferredMessage } from '../utils/agentSwitchFeedback'
import { selectProjectChipLocked, setAgentSwitchNotice } from '../store/chatSlice'
import { clearSlotWriteFailure, reportSlotWriteFailure } from './slotWriteFailure'
import { useProvider } from '../providers'
import { useAgents } from '../hooks/useAgents'
import { useFilteredDropdown } from '../hooks/useFilteredDropdown'
import { useAnchoredTriggerRect } from '../hooks/useAnchoredTriggerRect'
import { useAvailableModelsQuery } from '../hooks/useAvailableModels'
import { effortToCarry, filterInteractiveModels, legacyCodexEffort, modelIdToSend, modelWithoutEffort, shouldSeparateModelEffort, switchGroupedModel, useModelPickerConfigured, useModelPickerHiddenModelsQuery } from '../hooks/useInteractiveModels'
import { effortInForce, effortOffOnAuto, modelSupportsEffort, selectionCapabilitiesFailed } from '../lib/effort'
import { JEV_ROUTE_MODEL, jevRouteOffered, withJevRoute } from '../lib/jevRoute'
import { useListboxKeyboard } from '../hooks/useListboxKeyboard'
import { useDefaultEffort } from '../hooks/useDefaultEffort'
import { useRereadCapabilitiesWhenServed } from '../hooks/useRereadCapabilitiesWhenServed'
import { useImeGuard } from '../hooks/useImeGuard'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { useAppSelector, type AppDispatch, type RootState } from '../store'
import { triggerRefresh, updateSlot } from '../store/dashboardSlice'
import { inFlightSlotSwitchOutcome, performSlotSwitch, stagedSlotSwitchTarget } from '../lib/slotSwitch'
import { performAgentSlotSwitch } from '../lib/agentSwitch'
import { api } from '../api/client'
import { usePaneOnline } from '../lib/offlineReading'
import { retryThroughRestart } from '../api/queryClient'
import { displayModel, modelChipMarker } from '../lib/model'
import { useSettingsDefaultModel } from '../hooks/useSettingsDefaultModel'
import { useSlotInheritedModel } from '../hooks/useSlotInheritedModel'
import { i18nT } from '../i18n/t'
import { slotRowByKey } from '../store/slotIndex'
import { useSlotRunsHere } from './sessionEnvironmentHooks'
import { BOARD_VIEWS, conductorDefaultPicker } from '../lib/crewMode'
import { dropPanelViews } from '../hooks/usePanelTabs'

/**
 * `ChatPane`'s agent, model and project pickers, bound to the pane's own slot
 * through the same hooks and data sources ChatPage uses. `useChatPanePickerModels` is
 * what the pickers and the composer chips show: the agent roster and default,
 * the model list (hidden models, the `Auto (decision model)` row, codex pair models), the
 * model that will actually run, effort support and level, the chip
 * markers, and the project chip's lock. `useChatPanePickerActions` is
 * what a pick does: the agent, model and project switch protocols, their in-pane
 * failure notice, and the menus' roving-focus keys. `ChatPanePickerMenus` draws
 * the menus from both results.
 */

type PaneSlot = RootState['dashboard']['slots'][number] | undefined

export function useChatPanePickerModels({ slotKey, paneSlot, provider, dispatch, dashCfg }: {
  slotKey: string
  paneSlot: PaneSlot
  provider: ReturnType<typeof useProvider>
  dispatch: AppDispatch
  dashCfg: { decisions_enabled?: boolean } | undefined
}) {
  // Pickers — same hooks/data sources ChatPage uses, but selection targets THIS slot.
  // Subscribes to the store's global refresh so a default-agent write in ANY pane (or
  // in single chat) lands here too; a per-hook refresh would leave sibling pickers stale.
  const agentsRefreshTrigger = useAppSelector((s) => s.dashboard.catalogRefreshTrigger ?? 0)
  // This pane takes no project prop, so read THIS slot's project from the store:
  // it scopes which project-local agents exist, so a project change must refetch.
  const paneProject = useAppSelector((s) => slotRowByKey(s.dashboard.slots, slotKey)?.project || undefined)
  const { agents: installedAgents, displayAgents: loadedAgents, choices: catalogChoices, defaultAgent } = useAgents(agentsRefreshTrigger, slotKey, paneProject)
  // Display-only roster (the header's agent colour): the last LOADED list, so a
  // scope switch does not blank it. Falls back for sources exposing only `agents`.
  const displayAgents = loadedAgents ?? installedAgents
  // The picker lists every catalog row (a member and a template of one name
  // are two rows). A roster source that exposes only the folded list -- one
  // row per name -- is still a complete, if namespace-blind, catalog.
  const agentChoices = catalogChoices ?? installedAgents
  // One source for every same-meaning marker: the composer chip, the row's
  // check, and the default-agent row's label. An agent-less slot resolves to
  // the configured default (matching what dispatch runs) before the literal
  // 'default' placeholder.
  const paneAgentName = paneSlot?.agent || defaultAgent || 'default'
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [defaultAgentFailed, setDefaultAgentFailed] = useState<DefaultWriteFailure | false>(false)
  // Same contract as ChatPage: set-only, clearing lives on the Templates page.
  const toggleDefaultAgent = useCallback((name: string, kind?: 'member' | 'template') => {
    setDefaultAgentFailed(false)
    Promise.resolve(api.setDefaultAgent?.(name, kind))
      .then(() => dispatch(triggerRefresh()))
      .catch((err: unknown) => setDefaultAgentFailed(defaultWriteFailureOf(err, name)))
  }, [dispatch])
  // The pop-up lists the full catalog (a same-name member and template are
  // two rows); every other reader of the roster keeps the name-folded list. A
  // conductor mode root that may still leave its conductor lists the templates
  // only: the gateway refuses a Bot there.
  const templatesOnly = conductorDefaultPicker(paneSlot, defaultAgent)
  const pickerChoices = useMemo(
    () => (templatesOnly ? agentChoices.filter(a => a.selection_kind !== 'member') : agentChoices),
    [templatesOnly, agentChoices],
  )
  const agentDD = useFilteredDropdown(pickerChoices, agentRowLabel)
  useRereadCapabilitiesWhenServed(slotKey, paneSlot?.served_model, paneSlot?.incarnation)
  const selectionCapabilitiesQ = useQuery({
    queryKey: ['slot-selection-capabilities', slotKey],
    queryFn: ({ signal }) => api.chatSlotSelectionCapabilities(slotKey, signal),
    enabled: !!paneSlot && typeof api.chatSlotSelectionCapabilities === 'function',
    // A failure is a standing "could not verify" notice, so a gateway restart or a
    // dropped link is ridden out first (see `retryThroughRestart`).
    retry: retryThroughRestart,
    refetchInterval: query => query.state.data?.known || query.state.dataUpdateCount + query.state.errorUpdateCount >= 5 ? 30_000 : 2_000,
  })
  const ownModelsQuery = useAvailableModelsQuery({ backend: selectionCapabilitiesQ.data?.models_backend })
  const ownModelsFailed = selectionCapabilitiesQ.data?.models_backend !== undefined
    && (ownModelsQuery.isError || ownModelsQuery.isDegraded)
  const effectiveModels = ownModelsQuery.data
  const selectionCapabilities = selectionCapabilitiesQ.data?.known ? selectionCapabilitiesQ.data : undefined
  const codexPairModels = shouldSeparateModelEffort(
    selectionCapabilitiesQ.data?.model_effort_pair_ids, effectiveModels,
  )
  const hiddenModelsQ = useModelPickerHiddenModelsQuery()
  const hiddenModelIds = hiddenModelsQ.data
  const modelPickerConfigured = useModelPickerConfigured()
  const availableModels = effectiveModels
  // Same two reads and the same fail-closed rule as ChatPage: a split pane is
  // another view of the same sessions, so it offers the same row or the picker
  // would disagree with itself about whether routing is available. The dashboard
  // config comes from ChatPane.tsx's EXISTING observer (widened there) rather
  // than a second one on the same key.
  const jevConsentQ = useQuery({
    queryKey: ['decisionsConsent'],
    queryFn: () => api.getDecisionsConsent(),
    retry: false,
  })
  const jevRouteOn = jevRouteOffered(dashCfg, jevConsentQ.data, !!paneSlot)
  const jevRouteLabel = i18nT('pages.chatPage.model_auto_jev_description')
  const modelPickerModels = useMemo(
    () => withJevRoute(
      filterInteractiveModels(effectiveModels, hiddenModelIds, [
        paneSlot?.model || '',
        paneSlot?.served_model || '',
      ], codexPairModels),
      jevRouteOn,
      jevRouteLabel,
    ),
    [effectiveModels, hiddenModelIds, paneSlot?.model, paneSlot?.served_model, jevRouteOn, jevRouteLabel, codexPairModels],
  )
  const modelDD = useFilteredDropdown(modelPickerModels)
  const [attachModelList, modelListEdges, remeasureModelList] = useScrollEdgesY<HTMLDivElement>()
  // The filter box narrows `modelDD.filtered` without a scroll or a box
  // resize once the list sits at its max height, so re-measure on every
  // render as well.
  useEffect(remeasureModelList)
  // Picker anchors: keep each portaled menu glued to the ChatInput chip that
  // opened it while the menu is open (#10616, same class as #10580).
  const { rect: agentBtnRect, anchorTo: anchorAgentBtn } = useAnchoredTriggerRect(agentDD.open)
  const { rect: modelBtnRect, anchorTo: anchorModelBtn } = useAnchoredTriggerRect(modelDD.open)
  // The project chip, as ComposerDockView draws it: the folder, locked while
  // attached sub-agents run, and the picker it opens.
  const projectLocked = useAppSelector(s => selectProjectChipLocked(s, slotKey))
  const [projectPickerOpen, setProjectPickerOpen] = useState(false)
  const { rect: projectBtnRect, anchorTo: anchorProjectBtn } = useAnchoredTriggerRect(projectPickerOpen)
  // A pick needs the gateway, so a pane gone offline closes its open pickers,
  // as the main composer does, instead of closing on a refused pick.
  const paneOnline = usePaneOnline()
  const { setOpen: setAgentOpen } = agentDD
  const { setOpen: setModelOpen } = modelDD
  useEffect(() => {
    if (paneOnline) return
    setAgentOpen(false); setModelOpen(false); setProjectPickerOpen(false)
  }, [paneOnline, setAgentOpen, setModelOpen])
  // See ChatPage: display what will actually run, not a pin the account lost
  // access to. The slot's own `model_withheld` verdict answers that when the
  // backend has one; the unconfirmed flag gates only the list-membership
  // fallback — a cached list served while /api/models fails or answers cold is
  // stale and cannot disprove entitlement — and is subscribed to, since it can
  // flip while the served list stays identical.
  const _modelsUnconfirmed = useModelsUnconfirmed(modelHealthKey(provider.id, selectionCapabilitiesQ.data?.models_backend))
  // The configured list is short because kiro-cli's own login is missing (see
  // ComposerDockView); a harness's own list (`models_backend`) never sets it.
  const kiroCliSignedOut = useModelsAuthRequired(provider.id) && selectionCapabilitiesQ.data?.models_backend === undefined
  // A chat on another machine refuses a local run, so its sign-in row copies.
  const paneRunsHere = useSlotRunsHere(paneSlot && paneSlot.executor !== 'remote' ? paneSlot.key : null)
  // The terminal receiver uses the page's active chat, even for a split pane.
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const activeSlotRunsHere = useSlotRunsHere(activeSlot)
  const displayModels = codexPairModels
    ? filterInteractiveModels(availableModels, [], [], true)
    : availableModels
  const _pinAnswer = selectionCapabilitiesQ.data?.pin_row
  const _pinRowRaw = _pinAnswer && paneSlot?.model && _pinAnswer.pin === paneSlot.model ? _pinAnswer.row : ''
  const pinRow = codexPairModels ? modelWithoutEffort(_pinRowRaw) : _pinRowRaw
  // A chat with no model of its own names the model it inherits, as the
  // composer chip does, unless an engine promotion moved its session
  // onto another model it still serves.
  const inheritedModel = useSlotInheritedModel(paneSlot, defaultAgent, provider)
  const _modelPin = paneSlot?.model || inheritedModel
  const displayPin = codexPairModels ? modelWithoutEffort(_modelPin) : _modelPin
  const servedModel = codexPairModels ? modelWithoutEffort(paneSlot?.served_model || '') : paneSlot?.served_model || ''
  const promoted = !!paneSlot?.served_model && paneSlot.served_model === paneSlot.engine_promoted_model
  const shownModel = displayModel(
    (!paneSlot?.model && promoted && servedModel) || displayPin,
    displayModels,
    _modelsUnconfirmed,
    paneSlot?.model_withheld,
    servedModel,
    pinRow,
  )
  // An unknown effort verdict leaves the currently shown model to answer.
  const effortCaps = selectionCapabilities ?? selectionCapabilitiesQ.data
  const effortSupported = provider.capabilities.reasoningEffort && !selectionCapabilitiesFailed(selectionCapabilitiesQ) && (
    effortCaps?.effort_supported != null
      ? effortCaps.effort_supported
      : modelSupportsEffort(shownModel === 'auto' ? '' : shownModel)
  )
  const effortLevelsOverride = effortCaps?.effort_levels?.length ? effortCaps.effort_levels : undefined
  // No effort control on `auto`: the picker says why instead (#11546).
  const effortAutoNote = effortOffOnAuto(
    provider.capabilities.reasoningEffort,
    effortSupported,
    selectionCapabilitiesFailed(selectionCapabilitiesQ),
    shownModel,
  )
  // With none configured, a level the harness chose itself is the default (see ChatPage).
  const defaultEffort = useDefaultEffort(provider.capabilities.reasoningEffort) || effortCaps?.effort_harness_default || ''
  // What runs, when the model does not offer the slot's level (see ChatPage).
  const ownEffort = paneSlot?.reasoning_effort || legacyCodexEffort(
    paneSlot?.model || '', '', codexPairModels,
  )
  const { level: effectiveEffort, notOffered: effortNotOffered } = effortInForce(
    ownEffort || defaultEffort,
    effortCaps,
    !!ownEffort,
  )
  // What the pin alone would say; differing from `shownModel` means the chip
  // is naming the served default an inheriting slot runs on (see ChatPage).
  const _pinShownModel = displayModel(
    displayPin,
    displayModels,
    _modelsUnconfirmed,
    paneSlot?.model_withheld,
    '',
    pinRow,
  )
  // `default` only for the Settings default (see ChatPage).
  const chipDefault = useSettingsDefaultModel(
    paneSlot && !paneSlot.model ? paneAgentName : '',
    codexPairModels,
    paneSlot?.agent_kind,
  )
  const modelMarker = modelChipMarker(
    paneSlot?.model || '',
    shownModel,
    _pinShownModel,
    chipDefault.settingsDefault,
    chipDefault.agentPinned,
    chipDefault.agentModel,
  )

  return {
    installedAgents, displayAgents, agentChoices, defaultAgent, paneAgentName, queryClient, navigate, defaultAgentFailed, toggleDefaultAgent, agentDD, templatesOnly,
    selectionCapabilitiesQ, ownModelsQuery, ownModelsFailed, codexPairModels, hiddenModelsQ, modelPickerConfigured, jevRouteOn, modelDD,
    attachModelList, modelListEdges, agentBtnRect, anchorAgentBtn, modelBtnRect, anchorModelBtn, shownModel,
    effortSupported, effortLevelsOverride, effortAutoNote, defaultEffort, effectiveEffort, effortNotOffered, chipDefault, modelMarker, kiroCliSignedOut, paneRunsHere, activeSlotRunsHere,
    projectLocked, projectPickerOpen, setProjectPickerOpen, projectBtnRect, anchorProjectBtn,
  }
}

type PickerModels = ReturnType<typeof useChatPanePickerModels>

export function useChatPanePickerActions({ slotKey, paneSlot, dispatch, queryClient, codexPairModels, advertisedModels, agentDD, modelDD, templatesOnly }: {
  slotKey: string
  paneSlot: PaneSlot
  dispatch: AppDispatch
  queryClient: QueryClient
  codexPairModels: PickerModels['codexPairModels']
  advertisedModels: PickerModels['ownModelsQuery']['data']
  agentDD: PickerModels['agentDD']
  modelDD: PickerModels['modelDD']
  /** The pane's chat is a conductor mode root while a conductor is the default agent (`conductorDefaultPicker`); ChatPane gates the opener. */
  templatesOnly: boolean
}) {
  const paneOnline = usePaneOnline()
  // In-pane report of a per-slot setting write (agent / model / project switch) that did
  // not persist — the shared toast is transient feedback, not the error surface.
  // Held per chat, as the upload notice is (useChatPaneUploads): a host that rebinds
  // the pane to another slot must not show A's refusal under B, and a refusal that
  // settles after the rebind belongs to the slot the pick was made in. Each action
  // closes over the setter built for its own slot, so it writes there.
  const [switchErrors, setSwitchErrors] = useState<Record<string, string>>({})
  const switchError = switchErrors[slotKey] ?? ''
  const setSwitchError = useCallback((message: string) => {
    setSwitchErrors(prev => {
      if (!message) { if (!(slotKey in prev)) return prev; const next = { ...prev }; delete next[slotKey]; return next }
      return { ...prev, [slotKey]: message }
    })
  }, [slotKey])
  // Leaving a conductor that is the default agent: a template pick (a bare name
  // could resolve to a Bot), and the chat's Board tab goes once it lands.
  // Resolves `false` on a refused switch, which it reports itself (crewModeSwitch).
  const switchAgent = useCallback(async (name: string, kind?: 'member' | 'template'): Promise<boolean> => {
    if (!paneOnline) return false // an open picker in a pane gone offline: refuse the write
    clearSlotWriteFailure(dispatch, setSwitchError)
    try {
      // Same protocol as switchModel below (#4523): the pane must not depend
      // on the coalesced slots rebroadcast to see its own pick.
      // performAgentSlotSwitch mirrors exactly what the response names.
      await performAgentSlotSwitch(slotKey, name, dispatch, templatesOnly ? 'template' : kind)
      if (templatesOnly) dropPanelViews(slotKey, BOARD_VIEWS)
      // The cold effort answer was judged on the previous crew's model.
      void queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities', slotKey] })
      return true
    } catch (e) {
      reportSlotWriteFailure(agentSwitchFailureNotice(e, name), dispatch, setSwitchError)
      return false
    }
  }, [dispatch, queryClient, setSwitchError, slotKey, templatesOnly, paneOnline])
  // Counted per slot, as the main chat's are, so overlapping picks clear the
  // spinner only when the last one ends, and a host that rebinds the pane to
  // another slot does not carry it along.
  const [projectSwitches, setProjectSwitches] = useState<Record<string, number>>({})
  const switchProject = useCallback(async (path: string) => {
    if (!paneOnline) return // an open picker in a pane gone offline: refuse the write
    const slot = slotKey
    clearSlotWriteFailure(dispatch, setSwitchError)
    setProjectSwitches(prev => ({ ...prev, [slot]: (prev[slot] ?? 0) + 1 }))
    try {
      // The server realpath-normalizes the directory, so the response's
      // spelling is what gets written.
      await performSlotSwitch('project', slot, path,
        async () => {
          const r = await api.chatSlotProject(slot, path)
          return r?.project ?? path
        },
        (value) => dispatch(updateSlot({ key: slot, project: value })))
    } catch (e) {
      reportSlotWriteFailure(agentSwitchErrorNotice(e), dispatch, setSwitchError)
    } finally {
      setProjectSwitches(prev => {
        const { [slot]: n = 1, ...rest } = prev
        return n > 1 ? { ...rest, [slot]: n - 1 } : rest
      })
    }
  }, [dispatch, setSwitchError, slotKey, paneOnline])
  const projectSwitching = (projectSwitches[slotKey] ?? 0) > 0
  const switchModel = useCallback(async (name: string) => {
    if (!paneOnline) return // an open picker in a pane gone offline: refuse the write
    clearSlotWriteFailure(dispatch, setSwitchError)
    try {
      // A staged slider pick or a legacy pair level is carried; an effort
      // write already on the wire is waited for, not re-sent, and its
      // presence blocks the legacy migration -- see effortToCarry.
      const inFlightEffort = inFlightSlotSwitchOutcome('reasoning_effort', slotKey)
      const carriedEffort = effortToCarry(
        paneSlot?.model || '', paneSlot?.reasoning_effort || '',
        stagedSlotSwitchTarget('reasoning_effort', slotKey),
        inFlightEffort !== null,
        codexPairModels,
      )
      const sentModel = modelIdToSend(paneSlot?.model || '', paneSlot?.reasoning_effort || '', name, carriedEffort, inFlightEffort !== null, codexPairModels, advertisedModels)
      await switchGroupedModel(carriedEffort, async level => {
        let normalizedModel: string | undefined
        await performSlotSwitch('reasoning_effort', slotKey, level,
          async () => {
            const response = await api.chatSlotReasoningEffort(slotKey, level)
            normalizedModel = response?.model
            return response?.reasoning_effort ?? level
          },
          value => dispatch(updateSlot({
            key: slotKey,
            reasoning_effort: value,
            ...(normalizedModel ? { model: normalizedModel } : {}),
          })))
      }, async afterEffort => {
        // performSlotSwitch owns the whole protocol: serialized dispatch,
        // latest-request-wins adjudication, hung-request timeout, and exactly
        // one store write on the authoritative value (#4523) — the pane must
        // not depend on the coalesced slots rebroadcast to see its own pick.
        await performSlotSwitch('model', slotKey, sentModel,
          async () => {
            // Effort first on the wire (see switchGroupedModel); a refused
            // effort aborts this pick before anything is sent.
            await afterEffort
            const r = await api.chatSlotModel(slotKey, sentModel)
            // A pick taken during a response is committed now and applies
            // from the next message; the store write below shows it at once,
            // so this line is what tells the user the running reply keeps its model.
            if (r?.deferred) dispatch(setAgentSwitchNotice(modelSwitchDeferredMessage(r.model ?? sentModel)))
            return r?.model ?? sentModel
          },
          // The routing flag is written from the REQUEST, not from the response's
          // `model`: the gateway resolves the sentinel to `auto`, so the stored
          // model cannot tell a routed pick from a plain Auto one. Written on
          // every pick, because picking a concrete model is what clears it.
          (value) => dispatch(updateSlot({
            key: slotKey,
            model: value,
            jev_route: name === JEV_ROUTE_MODEL,
          })))
      }, () => inFlightSlotSwitchOutcome('reasoning_effort', slotKey))
      queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities', slotKey] })
    } catch (e) {
      // Same failure surface as switchAgent above: the shared notice toast,
      // plus the in-pane notice (the toast alone would be the only report of
      // a write that did not persist).
      reportSlotWriteFailure(agentSwitchErrorNotice(e), dispatch, setSwitchError)
      // Keep the rejected backend value available in developer diagnostics.
      // eslint-disable-next-line no-console
      console.error('[ChatPane] switchModel failed', e)
    }
  }, [advertisedModels, codexPairModels, dispatch, paneSlot?.model, paneSlot?.reasoning_effort, queryClient, setSwitchError, slotKey, paneOnline])

  // Roving-focus keyboard nav for the pickers (mirrors ChatPage / StyledSelect):
  // ArrowUp/Down across options, Enter/Space select, Escape/Tab close + return
  // focus. AgentDropdownList / ModelDropdownList options already carry
  // role="option" + tabIndex={-1}.
  const { onListKeyDown: onAgentListKeyDown } = useListboxKeyboard({
    open: agentDD.open,
    dropdownRef: agentDD.dropdownRef,
    inputRef: agentDD.inputRef,
    hasFilterInput: true,
    filteredCount: agentDD.filtered.length,
    onEnterSingleMatch: () => { switchAgent(agentDD.filtered[0].name, agentDD.filtered[0].selection_kind); agentDD.setOpen(false) },
    closeToTrigger: () => agentDD.setOpen(false),
  })
  const { onListKeyDown: onModelListKeyDown } = useListboxKeyboard({
    open: modelDD.open,
    dropdownRef: modelDD.dropdownRef,
    inputRef: modelDD.inputRef,
    hasFilterInput: true,
    filteredCount: modelDD.filtered.length,
    onEnterSingleMatch: () => { switchModel(modelDD.filtered[0].name); modelDD.setOpen(false) },
    closeToTrigger: () => modelDD.setOpen(false),
  })
  // The pane's model picker embeds the reasoning-effort slider below the list
  // (one control, see ModelEffortDropdown and
  // docs/decisions/2026-06-14-chat-composer-model-and-effort-are-one-control.md).
  // Keys route through the same helper as ModelEffortDropdown; the IME guard
  // claims a Tab before the helper re-aims it into the embedded controls.
  const modelDialogIme = useImeGuard()

  return { switchError, setSwitchError, switchAgent, switchModel, switchProject, projectSwitching, onAgentListKeyDown, onModelListKeyDown, modelDialogIme }
}
