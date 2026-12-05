/**
 * The workflow runs a chat transcript's run-id chips can open: the chat's own
 * runs, as the shared state and the chat's run listing hold them, each by its
 * name. A run id the chat's text names becomes a chip that opens the run in the
 * side panel's Workflows tab (`RunChip`); every other id stays a copy chip.
 */
import { useCallback, useMemo, type ReactNode } from 'react'

import { WorkflowRunLinkCtx, type WorkflowRunLinks } from '../../markdown/contexts'
import { useAppDispatch } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { runTitle } from './kasModel'
import { setKasSelection } from './kasSelection'
import { mergeRuns, useKasChatRuns, useKasState, useKasWorkflowsEnabled } from './useKasWorkflows'

/** Provides `WorkflowRunLinkCtx` for the transcript of chat `slotKey`; with Kiro
 *  Workflows off, or no chat, it provides nothing and every id stays a copy chip. */
export function KasRunLinkScope({ slotKey, children }: { slotKey: string | null; children: ReactNode }) {
  const { enabled } = useKasWorkflowsEnabled()
  const on = enabled && !!slotKey
  const state = useKasState(on)
  const listed = useKasChatRuns(slotKey, on)
  const dispatch = useAppDispatch()
  // Narrowed to a string of (id, name) pairs, so a state re-read that renames
  // nothing does not re-render every code span in the transcript.
  const namesKey = useMemo(() => {
    if (!on) return '[]'
    const rows = mergeRuns(state.data?.runs ?? [], listed.data?.runs).filter(r => r.slotKey === slotKey)
    return JSON.stringify(rows.map(r => [r.workflowId, runTitle(r)]))
  }, [on, slotKey, state.data, listed.data])
  const onRunOpen = useCallback(
    (workflowId: string) => {
      setKasSelection(slotKey, { workflowId })
      dispatch(openActivityToTab('workflows'))
    },
    [slotKey, dispatch],
  )
  const value = useMemo<WorkflowRunLinks>(() => {
    const pairs = JSON.parse(namesKey) as [string, string][]
    return pairs.length > 0 ? { runs: new Map(pairs), onRunOpen } : {}
  }, [namesKey, onRunOpen])
  return <WorkflowRunLinkCtx.Provider value={value}>{children}</WorkflowRunLinkCtx.Provider>
}
