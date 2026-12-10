import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import MarkdownRenderer from '../../MarkdownRenderer'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { kasRow } from '../../../test/kasFixtures'
import { KasRunLinkScope } from './KasRunLinks'
import { getKasSelection, resetKasSelections } from './kasSelection'
import { KAS_STATE_KEY } from './useKasWorkflows'

/** Time for a test's first wait on what the reads draw: the engine probe answers first, and only then do the live state and chat run reads start. */
const CHAINED_READS_TIMEOUT_MS = 5000

/** Kiro Workflows on, the shared live state read failing, and an empty run listing for the chat. */
function failingStateRead() {
  vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
  vi.spyOn(api, 'kasState').mockRejectedValue(new Error('The gateway did not answer.'))
  vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [] })
}

/** A transcript of one assistant message with `text`, as the chat page holds it. */
const transcript = (text: string) => [{ role: 'assistant', content: text, cls: 'assistant' }]

afterEach(() => {
  vi.restoreAllMocks()
  resetKasSelections()
})

describe('KasRunLinkScope', () => {
  it("turns the ids of the chat's own runs into chips that open the run in its side panel", async () => {
    // Given: Kiro Workflows on, one run of chat-1 and one of another chat
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [
        kasRow({ workflowId: 'wf_80c2030b6116f322', name: 'build-run-12', slotKey: 'chat-1' }),
        kasRow({ workflowId: 'wf_1111111111111111', name: 'elsewhere', slotKey: 'chat-2' }),
      ],
      approvals: [],
      questions: [],
      revision: 1,
    })
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [] })
    const store = createTestStore()
    // When: chat-1's text names both runs
    const text = 'Mine `wf_80c2030b6116f322`, theirs `wf_1111111111111111`.'
    renderWithProviders(
      <KasRunLinkScope slotKey="chat-1" messages={transcript(text)} headerBand={false}>
        <MarkdownRenderer content={text} />
      </KasRunLinkScope>,
      { store },
    )
    // Then: its own run is a chip named by the run, the other chat's stays a copy chip
    const chip = await screen.findByRole('button', { name: 'Open build-run-12 in the Workflows panel' }, { timeout: CHAINED_READS_TIMEOUT_MS })
    expect(screen.getByText('wf_1111111111111111')).toHaveAttribute('data-chip-action', 'copy')
    // and a click selects that run in chat-1's Workflows tab
    fireEvent.click(chip)
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'wf_80c2030b6116f322' })
    expect(store.getState().chat.activityTab).toBe('workflows')
  })

  it('says above the transcript why its run ids stay copy chips while the run reads fail', async () => {
    // Given: a chat whose text names a run, and a live state read that fails
    failingStateRead()
    const text = 'Started `wf_80c2030b6116f322`.'
    // When: the transcript renders
    renderWithProviders(
      <KasRunLinkScope slotKey="chat-1" messages={transcript(text)} headerBand={false}>
        <MarkdownRenderer content={text} />
      </KasRunLinkScope>,
    )
    // Then: the notice titled "Couldn't load the workflow runs" gives the read's reason, before the transcript
    const notice = await screen.findByTestId('kas-run-links-error', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    expect(within(notice).getByText("Couldn't load the workflow runs")).toBeInTheDocument()
    expect(notice).toHaveTextContent('The gateway did not answer.')
    expect(notice.compareDocumentPosition(screen.getByText('wf_80c2030b6116f322')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // and the id stays a copy chip
    expect(screen.getByText('wf_80c2030b6116f322')).toHaveAttribute('data-chip-action', 'copy')
  })

  it('tells the transcript below that its notice holds the title row, so the row is cleared once', async () => {
    // Given: the chat's title row over the column, a chat whose text names a run, and a live state read that fails
    failingStateRead()
    const text = 'Started `wf_80c2030b6116f322`.'
    // When: the transcript renders under the scope
    renderWithProviders(
      <KasRunLinkScope slotKey="chat-1" messages={transcript(text)} headerBand>
        {noticeClearsHeader => <div data-testid="transcript" data-header-spacer={String(!noticeClearsHeader)} />}
      </KasRunLinkScope>,
    )
    // Then: the notice pads for the title row and the transcript is told to leave out its own spacer
    const notice = await screen.findByTestId('kas-run-links-error', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    expect(notice).toHaveClass('pt-16')
    expect(screen.getByTestId('transcript')).toHaveAttribute('data-header-spacer', 'false')
  })

  it('leaves the transcript its header spacer while no notice shows', async () => {
    // Given: the chat's title row over the column, and a chat whose text names no run while the read fails
    failingStateRead()
    const text = 'Nothing to run here.'
    // When: the transcript renders under the scope and the read has failed
    const { queryClient } = renderWithProviders(
      <KasRunLinkScope slotKey="chat-1" messages={transcript(text)} headerBand>
        {noticeClearsHeader => <div data-testid="transcript" data-header-spacer={String(!noticeClearsHeader)} />}
      </KasRunLinkScope>,
    )
    await waitFor(() => expect(queryClient.getQueryState(KAS_STATE_KEY)?.status).toBe('error'), { timeout: CHAINED_READS_TIMEOUT_MS })
    // Then: no notice shows and the transcript keeps its spacer
    expect(screen.queryByTestId('kas-run-links-error')).toBeNull()
    expect(screen.getByTestId('transcript')).toHaveAttribute('data-header-spacer', 'true')
  })

  it('says nothing about a failed run read in a chat whose transcript names no run', async () => {
    // Given: a chat whose text names no run, and a live state read that fails
    failingStateRead()
    const text = 'Nothing to run here.'
    // When: the transcript renders and the read has failed
    const { queryClient } = renderWithProviders(
      <KasRunLinkScope slotKey="chat-1" messages={transcript(text)} headerBand={false}>
        <MarkdownRenderer content={text} />
      </KasRunLinkScope>,
    )
    await waitFor(() => expect(queryClient.getQueryState(KAS_STATE_KEY)?.status).toBe('error'), { timeout: CHAINED_READS_TIMEOUT_MS })
    // Then: no notice shows
    expect(screen.queryByTestId('kas-run-links-error')).toBeNull()
    expect(screen.queryByText("Couldn't load the workflow runs")).toBeNull()
  })
})
