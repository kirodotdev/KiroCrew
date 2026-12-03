import { useCallback, useState } from 'react'

import { api } from '../../../api/client'
import { defaultWriteFailureOf } from '../../../components/AgentDropdownList'
import { agentRowLabel } from '../../../components/AgentSelector'
import type { DefaultWriteFailure } from '../../../components/AgentDropdownList'
import { useAgents } from '../../../hooks/useAgents'
import { useAvailableModelsQuery } from '../../../hooks/useAvailableModels'
import { useFilteredDropdown } from '../../../hooks/useFilteredDropdown'
import type { AppDispatch } from '../../../store'
import { triggerRefresh } from '../../../store/dashboardSlice'

interface SessionRostersOptions {
  activeSlot: string | null
  activeSlotProject: string | undefined
  catalogRefreshTrigger: number
  dispatch: AppDispatch
  /** The active session's `models_backend`: its harness lists other models than the configured one. */
  modelsBackend?: string
}

/**
 * The agent and model rosters the composer's pickers offer for the active
 * session: this machine's catalog. Also the agent picker's filter state and its
 * "set as default" write.
 */
export function useSessionRosters({ activeSlot, activeSlotProject, catalogRefreshTrigger, dispatch, modelsBackend }: SessionRostersOptions) {
  const { agents: installedAgents, displayAgents, choices: catalogChoices, displayChoices, defaultAgent } = useAgents(catalogRefreshTrigger, activeSlot ?? undefined, activeSlotProject)
  // The picker's rows, unfolded, as the sidebar last loaded them: the session
  // list marks a same-name pair's sessions from these (#19472).
  const sidebarChoices = displayChoices
  // What the chat sidebar tints its rows from: the last LOADED roster, so a
  // session switch (which empties `installedAgents` until the new slot's fetch
  // lands) does not flash every agent label to muted and back. Falls back to
  // the scoped list for roster sources that expose only `agents`.
  const sidebarAgents = displayAgents ?? installedAgents
  // The picker lists every catalog row (a member and a template of one name
  // are two rows). A roster source that exposes only the folded list -- one
  // row per name -- is still a complete, if namespace-blind, catalog.
  const effectiveAgents = catalogChoices ?? installedAgents
  const [defaultAgentFailed, setDefaultAgentFailed] = useState<DefaultWriteFailure | false>(false)
  // Promotes an agent to the global default. Set-only: clearing the default lives on
  // the Agent Templates page, where the control is labelled and the outcome is visible.
  // Refresh goes through the store's global trigger rather than local state, because
  // every open picker (this one, each split pane, the Templates page) reads the same
  // setting — a per-hook refresh would leave sibling pickers showing the old default.
  // api.setDefaultAgent is called defensively: component tests mock the api module
  // partially, so the method can be absent under test.
  const toggleDefaultAgent = useCallback((name: string, kind?: 'member' | 'template') => {
    setDefaultAgentFailed(false)
    Promise.resolve(api.setDefaultAgent?.(name, kind))
      .then(() => dispatch(triggerRefresh()))
      .catch((err: unknown) => setDefaultAgentFailed(defaultWriteFailureOf(err, name)))
  }, [dispatch])
  const { open: agentDropdown, setOpen: setAgentDropdown, filter: agentFilter, setFilter: setAgentFilter, dropdownRef: agentDropdownRef, inputRef: agentInputRef, filtered: filteredAgentsByName } = useFilteredDropdown(effectiveAgents, agentRowLabel)
  const filteredAgents = filteredAgentsByName
  const ownModelsQuery = useAvailableModelsQuery({ backend: modelsBackend })
  const ownModelsFailed = modelsBackend !== undefined
    && (ownModelsQuery.isError || ownModelsQuery.isDegraded)
  const effectiveModels = ownModelsQuery.data
  return {
    installedAgents, sidebarAgents, sidebarChoices, defaultAgent, effectiveAgents,
    defaultAgentFailed, toggleDefaultAgent,
    agentDropdown, setAgentDropdown, agentFilter, setAgentFilter, agentDropdownRef, agentInputRef, filteredAgents,
    effectiveModels, ownModelsQuery, ownModelsFailed,
  }
}
