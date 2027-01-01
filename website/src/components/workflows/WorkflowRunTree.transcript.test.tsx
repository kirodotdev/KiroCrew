/**
 * Given a run id (the Runs list), a script step's row opens its kept transcript
 * read-only beneath it; a task-plan step's row, and every row of a tree with no
 * run id, stay plain rows.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import WorkflowRunTree from './WorkflowRunTree'
import type { WfEvent } from './runModel'
import { i18next, initI18n } from '../../i18n/all'
import { renderWithProviders } from '../../test/helpers'

const mocks = vi.hoisted(() => ({ workflowStepTranscript: vi.fn() }))

vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return {
    ...real,
    api: new Proxy(real.api, {
      get(target, prop, receiver) {
        if (prop === 'workflowStepTranscript') return mocks.workflowStepTranscript
        return Reflect.get(target, prop, receiver)
      },
    }),
  }
})

afterEach(async () => {
  mocks.workflowStepTranscript.mockReset()
  await i18next.changeLanguage('en')
})

function ev(type: string, data: Record<string, unknown>, seq: number): WfEvent {
  return { run_id: 'wf_t', seq, ts: '2026-11-29T00:00:00.000Z', type, data }
}

const events = [
  ev('phase_started', { title: 'P' }, 0),
  ev('agent_started', { agent_id: 'a0', label: 'script step', phase: 'P' }, 1),
  ev('agent_started', { agent_id: 'taskrunner:0', label: 'plan step', phase: 'P' }, 2),
]

// The wait for the WorkflowStepTranscript lazy chunk to load and commit (docs/testing.md).
const LAZY_TRANSCRIPT = { timeout: 5000 }

describe('WorkflowRunTree step transcript', () => {
  it("opens a script step's kept transcript read-only beneath its row", async () => {
    await initI18n()
    mocks.workflowStepTranscript.mockResolvedValue({
      dropped: false,
      entries: [
        { kind: 'tool', text: 'Read a.txt', status: 'completed' },
        { kind: 'text', text: 'Read it.' },
      ],
    })
    const { container } = renderWithProviders(<WorkflowRunTree runId="wf_t" events={events} status="running" />)
    const row = screen.getByRole('button', { name: /script step/ })
    expect(row.getAttribute('aria-expanded')).toBe('false')

    fireEvent.click(row)

    await waitFor(() => expect(screen.getByText('Read a.txt')).toBeTruthy(), LAZY_TRANSCRIPT)
    expect(screen.getByText('Read it.')).toBeTruthy()
    expect(mocks.workflowStepTranscript).toHaveBeenCalledWith('wf_t', 'a0')
    expect(row.getAttribute('aria-expanded')).toBe('true')
    const view = container.querySelector('[data-testid="workflow-step-transcript"]')
    expect(view?.querySelector('textarea, input, [contenteditable="true"]')).toBeNull()
    expect(screen.queryByRole('button', { name: /plan step/ })).toBeNull()
  })

  it('says none is kept for a finished step the gateway holds nothing for', async () => {
    await initI18n()
    mocks.workflowStepTranscript.mockRejectedValue(Object.assign(new Error('missing'), { status: 404 }))
    const finished = [...events, ev('agent_finished', { agent_id: 'a0', result_summary: 'ok', ok: true }, 3)]
    renderWithProviders(<WorkflowRunTree runId="wf_t" events={finished} status="running" />)

    fireEvent.click(screen.getByRole('button', { name: /script step/ }))

    await waitFor(() => expect(screen.getByText('No transcript is kept for this step.')).toBeTruthy(), LAZY_TRANSCRIPT)
  })

  it('reads the transcript once more when the step finishes', async () => {
    await initI18n()
    mocks.workflowStepTranscript
      .mockResolvedValueOnce({ dropped: false, entries: [{ kind: 'text', text: 'Reading\n\n[STEERING steer-1a: I' }] })
      .mockResolvedValue({ dropped: false, entries: [{ kind: 'text', text: 'Reading done.\n\n[STEERING steer-1a: I left it.]' }] })
    const { rerender } = renderWithProviders(<WorkflowRunTree runId="wf_t" events={events} status="running" />)
    fireEvent.click(screen.getByRole('button', { name: /script step/ }))
    await waitFor(() => expect(screen.getByText('Reading')).toBeTruthy(), LAZY_TRANSCRIPT)
    // The note on a message the step took mid-run is left out, whole or still arriving.
    expect(screen.getByTestId('workflow-step-transcript')).not.toHaveTextContent('STEERING')

    const finished = [...events, ev('agent_finished', { agent_id: 'a0', result_summary: 'ok', ok: true }, 3)]
    rerender(<WorkflowRunTree runId="wf_t" events={finished} status="running" />)

    // Well inside the 3 s re-read interval: only the finish can have read it again.
    await waitFor(() => expect(screen.getByText('Reading done.')).toBeTruthy(), { timeout: 2000 })
    expect(screen.getByTestId('workflow-step-transcript')).not.toHaveTextContent('STEERING')
  })

  it('holds a last bracket back only in the entry that still grows', async () => {
    await initI18n()
    mocks.workflowStepTranscript.mockResolvedValue({
      dropped: false,
      entries: [{ kind: 'text', text: 'first items[' }, { kind: 'text', text: 'second items[' }],
    })
    renderWithProviders(<WorkflowRunTree runId="wf_t" events={events} status="running" />)
    fireEvent.click(screen.getByRole('button', { name: /script step/ }))
    await waitFor(() => expect(screen.getByText('second items')).toBeTruthy(), LAZY_TRANSCRIPT)
    expect(screen.getByText('first items[')).toBeTruthy()
  })

  it('masks a credential that a steering note stood inside', async () => {
    await initI18n()
    const [head, tail] = ['AKIAIOSF', 'ODNN7EXAMPLE']
    const text = `The key: ${head}[STEERING steer-1a: ok]${tail}`
    mocks.workflowStepTranscript.mockResolvedValue({ dropped: false, entries: [{ kind: 'text', text }] })
    renderWithProviders(<WorkflowRunTree runId="wf_t" events={events} status="running" />)
    fireEvent.click(screen.getByRole('button', { name: /script step/ }))
    await waitFor(() => expect(screen.getByText(/The key/)).toBeTruthy(), LAZY_TRANSCRIPT)
    expect(screen.getByTestId('workflow-step-transcript')).not.toHaveTextContent(head + tail)
  })

  it('reads the transcript again when the step finishes during its first read', async () => {
    await initI18n()
    let answerFirst!: (value: unknown) => void
    mocks.workflowStepTranscript
      .mockReturnValueOnce(
        new Promise((resolve) => {
          answerFirst = resolve
        }),
      )
      .mockResolvedValue({ dropped: false, entries: [{ kind: 'text', text: 'Reading done.' }] })
    const { rerender } = renderWithProviders(<WorkflowRunTree runId="wf_t" events={events} status="running" />)
    fireEvent.click(screen.getByRole('button', { name: /script step/ }))
    await waitFor(() => expect(mocks.workflowStepTranscript).toHaveBeenCalledTimes(1), LAZY_TRANSCRIPT)

    const finished = [...events, ev('agent_finished', { agent_id: 'a0', result_summary: 'ok', ok: true }, 3)]
    rerender(<WorkflowRunTree runId="wf_t" events={finished} status="running" />)
    answerFirst({ dropped: false, entries: [{ kind: 'text', text: 'Reading' }] })

    // The finish landed while the first read was out, so that read began before the step's last words.
    await waitFor(() => expect(screen.getByText('Reading done.')).toBeTruthy(), { timeout: 2000 })
    expect(mocks.workflowStepTranscript).toHaveBeenCalledTimes(2)
  })

  it('keeps every row a plain row without a run id', async () => {
    await initI18n()
    renderWithProviders(<WorkflowRunTree events={events} status="running" />)
    expect(screen.queryByRole('button', { name: /script step|plan step/ })).toBeNull()
  })
})
