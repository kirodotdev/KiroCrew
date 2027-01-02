/**
 * The KAS runs a chat parents, for that chat's side-panel Workflows tab:
 * compact rows grouped by status with Show more and a pinned Show less
 * (`KasRunSections.tsx`). Clicking a row opens the run's detail (STEPS tree +
 * the selected step's own chat) in the panel; the in-chat run card opens the
 * same detail through `kasSelection`.
 *
 * With no KAS runs it renders only the Crew content it wraps, so a chat
 * without them reads exactly as before.
 */
import type { ReactNode } from 'react'

import type { KasRunRow } from '../../../api/client'
import ErrorNotice from '../../../components/ErrorNotice'
import { i18nT } from '../../../i18n/t'
import { approvalsFor, isTerminalRun } from './kasModel'
import { KasEngineGate } from './KasEngineGate'
import { KasRunDetail } from './KasRunDetail'
import { KasRunRowCompact, KasRunSections } from './KasRunSections'
import { useKasSelection } from './kasSelection'
import { mergeRuns, useKasChatRuns, useKasState } from './useKasWorkflows'

export function runsOfChat(runs: readonly KasRunRow[], slotKey: string): KasRunRow[] {
  return runs.filter(r => !!slotKey && r.slotKey === slotKey)
}

function KasChatRunsInner({ slotKey, coversChat, children }: KasChatRunsProps) {
  const state = useKasState(true)
  const listed = useKasChatRuns(slotKey, true)
  const [selection, setSelection] = useKasSelection(slotKey)
  const runs = runsOfChat(mergeRuns(state.data?.runs ?? [], listed.data?.runs), slotKey)
  const approvals = state.data?.approvals ?? []
  const selected = selection ? runs.find(r => r.workflowId === selection.workflowId) : undefined

  if (selected && selection) {
    return (
      <KasRunDetail
        key={selected.workflowId}
        row={selected}
        approvals={approvalsFor(approvals, selected.workflowId)}
        questions={state.data?.questions ?? []}
        slotKey={slotKey}
        coversChat={coversChat}
        selectedNodeId={selection.nodeId}
        selectedPath={selection.path}
        onSelectStep={(nodeId, path) => setSelection({ workflowId: selected.workflowId, nodeId, path })}
        onBack={() => setSelection(null)}
      />
    )
  }

  // The live state, or the chat's run history that holds its earlier runs: a
  // failed read of either leaves the list short, so it is named, not shown as none.
  const readError = state.isError ? state.error : listed.isError ? listed.error : null
  const readFailure = readError ? (
    <ErrorNotice
      title={i18nT('apps.workflows.kas.runs_read_failed')}
      message={readError instanceof Error ? readError.message : String(readError)}
      variant="inline"
      impact="partial"
      askAgent
      className="mb-2"
    />
  ) : null
  if (runs.length === 0) return <>{readFailure}{children(false)}</>
  const soleLive = runs.filter(r => !isTerminalRun(r)).length === 1
  return (
    <>
      {readFailure}
      <KasRunSections
        runs={runs}
        renderRow={(row, mark) => (
          <KasRunRowCompact
            row={row}
            mark={mark}
            // Like the IDE's Workflows rail: only the sole unfinished run starts open.
            defaultExpanded={soleLive && !isTerminalRun(row)}
            onOpen={() => setSelection({ workflowId: row.workflowId })}
            onOpenStep={(nodeId, path) => setSelection({ workflowId: row.workflowId, nodeId, path })}
          />
        )}
        // The Workflows tab pads its bottom by 8 px.
        pinnedBottomClass="-bottom-2"
      />
      {children(true)}
    </>
  )
}

interface KasChatRunsProps {
  slotKey: string
  /** The panel covers the chat's composer (`KasRunDetail`). */
  coversChat?: boolean
  /** The Crew runs below, told whether KAS runs were shown (so an empty state can stand down). */
  children: (hasKasRuns: boolean) => ReactNode
}

export function KasChatRuns({ slotKey, coversChat, children }: KasChatRunsProps) {
  return (
    <KasEngineGate fallback={children(false)}>
      <KasChatRunsInner slotKey={slotKey} coversChat={coversChat}>{children}</KasChatRunsInner>
    </KasEngineGate>
  )
}
