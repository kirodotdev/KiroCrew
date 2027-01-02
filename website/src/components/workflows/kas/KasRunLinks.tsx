/**
 * The workflow runs a chat transcript's run-id chips can open: the chat's own
 * runs, as the shared state and the chat's run listing hold them, each by its
 * name. A run id the chat's text names becomes a chip that opens the run in the
 * side panel's Workflows tab (`RunChip`); every other id stays a copy chip.
 * While either read fails, a transcript that names a run id says so above it,
 * since its ids stay copy chips; a transcript that names none says nothing.
 * Where the chat's title row lies over the column, that notice clears the row,
 * and the transcript below it is told so and leaves out its own header spacer.
 */
import { useCallback, useMemo, type ReactNode } from 'react'

import ErrorNotice from '../../ErrorNotice'
import { WorkflowRunLinkCtx, type WorkflowRunLinks } from '../../markdown/contexts'
import { useAppDispatch } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { i18nT } from '../../../i18n/t'
import type { ChatMessage } from '../../../types'
import { runTitle } from './kasModel'
import { setKasSelection } from './kasSelection'
import { mergeRuns, useKasChatRuns, useKasState, useKasWorkflowsEnabled } from './useKasWorkflows'

/** A run id in backticks, the inline code span a chip replaces (`InlineCode`). */
const RUN_ID_SPAN = /`wf_[^`\s]+`/

/** Provides `WorkflowRunLinkCtx` for the transcript of chat `slotKey`; with Kiro
 *  Workflows off, or no chat, it provides nothing and every id stays a copy chip.
 *  `messages` is the transcript as the chat page holds it, read only while a
 *  read fails; `headerBand` is true where the chat's title row lies over the
 *  top of the column, as the transcript's own header spacer is. A function
 *  child is called with `true` while the notice shows on such a column, the
 *  one case where the notice already holds the title row's space. */
export function KasRunLinkScope({
  slotKey,
  messages,
  headerBand,
  children,
}: {
  slotKey: string | null
  messages: readonly Pick<ChatMessage, 'content'>[]
  headerBand: boolean
  children: ReactNode | ((noticeClearsHeader: boolean) => ReactNode)
}) {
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
  const readError = on ? (state.error ?? listed.error) : null
  // The transcript is searched only while a read fails, so a streaming reply
  // costs nothing here otherwise.
  const namesRun = useMemo(() => !!readError && messages.some(m => RUN_ID_SPAN.test(m.content)), [readError, messages])
  const noticeShown = !!readError && namesRun
  return (
    <WorkflowRunLinkCtx.Provider value={value}>
      {noticeShown ? (
        // Above the transcript, clear of the title row, and over the pinned
        // prompt where both show, so the reason is never hidden.
        <div
          className={`relative z-[45] shrink-0 mx-auto w-full px-4 pb-2 ${headerBand ? 'pt-16' : 'pt-2'}`}
          style={{ maxWidth: 'var(--mc-content-width, 900px)' }}
          data-testid="kas-run-links-error"
        >
          {/* The transcript holds no draft, and the composer keeps its own per chat. */}
          <ErrorNotice
            title={i18nT('apps.workflows.kas.runs_read_failed')}
            message={readError instanceof Error ? readError.message : String(readError)}
            impact="partial"
            askAgent
          />
        </div>
      ) : null}
      {typeof children === 'function' ? children(noticeShown && headerBand) : children}
    </WorkflowRunLinkCtx.Provider>
  )
}
