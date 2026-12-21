import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import type { BackgroundTask } from '../api/client/backgroundTasks'
import RunBackgroundJobs from './RunBackgroundJobs'
import { PREVIEW_KAS_BACKGROUND_JOBS } from '../utils/previewFlags'
import type { ErrorReport } from '../utils/errorReport'

// The notice's props as the list hands them, so a test can read the report it carries.
const seen: Array<{ testId?: string; report?: ErrorReport }> = []
vi.mock('./ErrorNotice', () => ({
  default: (props: { testId?: string; report?: ErrorReport }) => {
    seen.push(props)
    return <div data-testid={props.testId} />
  },
}))
vi.mock('../api/client', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { runBackgroundJobs: vi.fn(), runBackgroundJobStop: vi.fn() } }
})
vi.mock('../utils/errorReport', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../utils/errorReport')>()
  return { ...mod, reportForError: (e: unknown) => (e as { report?: ErrorReport }).report }
})

const job: BackgroundTask = {
  id: 'j1', slot: '', backend: 'kas', kind: 'shell', description: 'npm test', status: 'running', stop_reason: null,
  started_at: null, ended_at: null, duration_ms: null, exit_code: null, tool_call_id: null,
  can_cancel: true, can_read_output: false, updated_at: '2026-12-20T00:00:00Z',
}
const failure = (code: string) => Object.assign(new Error(code), { report: { code } as unknown as ErrorReport })

describe('RunBackgroundJobs failure reports', () => {
  beforeEach(() => {
    seen.length = 0
    vi.mocked(api.runBackgroundJobs).mockReset()
    vi.mocked(api.runBackgroundJobStop).mockReset()
    localStorage.setItem(PREVIEW_KAS_BACKGROUND_JOBS, '1')
  })
  afterEach(() => { localStorage.removeItem(PREVIEW_KAS_BACKGROUND_JOBS) })

  it('hands a failed read its own request report', async () => {
    vi.mocked(api.runBackgroundJobs).mockRejectedValue(failure('upstream'))
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    await screen.findByTestId('run-background-jobs-read-error')
    expect(seen.at(-1)?.report).toEqual({ code: 'upstream' })
  })

  it('hands a failed Stop its own request report', async () => {
    vi.mocked(api.runBackgroundJobs).mockResolvedValue({ enabled: true, jobs: [job] })
    vi.mocked(api.runBackgroundJobStop).mockRejectedValue(failure('task_not_running'))
    render(<RunBackgroundJobs source="spawn" id="ab12" askAgent />)
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    await screen.findByTestId('run-background-jobs-stop-error')
    await waitFor(() => expect(seen.filter(p => p.testId === 'run-background-jobs-stop-error').at(-1)?.report).toEqual({ code: 'task_not_running' }))
  })
})
