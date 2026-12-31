import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SessionAutomationPopover from '../components/SessionAutomationPopover'
import { resetRuntimeMonitorContract, setRuntimeMonitorContract } from '../monitoring/automation'
import { api, ApiError } from '../api/client'

vi.mock('../api/client', async importOriginal => ({
  ...await importOriginal<typeof import('../api/client')>(),
  api: {
    monitorForSlot: vi.fn(),
    monitorCreate: vi.fn(),
    monitorUpdate: vi.fn(),
    monitorStop: vi.fn(),
    monitorClear: vi.fn(),
    monitorRestart: vi.fn(),
    chatSchedules: vi.fn().mockResolvedValue({ enabled: true, schedules: [] }),
  },
}))

// A URL no built-in pull-request parser accepts, which only the contributed
// kind's own backend parser can claim.
const CONTRIBUTED_URL = 'https://review.example.test/reviews/7'

function startMonitor(target: string) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <SessionAutomationPopover
        slotKey="chat-1"
        automation={null}
        open
        onOpenChange={vi.fn()}
        onChange={vi.fn()}
        creationReady
      />
    </QueryClientProvider>,
  )
  act(() => {
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Add a wake-up' }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
  })
  fireEvent.click(screen.getByRole('menuitem', { name: 'Pull request watch' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'Pull request URL' }), {
    target: { value: target },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Start monitor' }))
}

describe('SessionAutomationPopover: creating a contributed-kind monitor', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(api.monitorForSlot).mockResolvedValue({
      enabled: true, monitor: null, max_runtime_ceiling_secs: 2_592_000,
    })
    setRuntimeMonitorContract({ pullRequestMonitorKinds: ['salesforce_pull_request'] })
  })

  afterEach(() => {
    resetRuntimeMonitorContract()
  })

  it('sends a URL only a contributed kind parses with no kind, for the backend to infer', async () => {
    vi.mocked(api.monitorCreate).mockResolvedValue({ ok: true, monitor: {} })

    startMonitor(`  ${CONTRIBUTED_URL}  `)

    await waitFor(() => expect(api.monitorCreate).toHaveBeenCalledTimes(1))
    const body = vi.mocked(api.monitorCreate).mock.calls[0][0]
    expect(body).not.toHaveProperty('kind')
    expect(body).toMatchObject({ slot_key: 'chat-1', target: CONTRIBUTED_URL })
    expect(screen.queryByText('Enter a supported pull request URL.')).not.toBeInTheDocument()
  })

  it('sends the same URL for the backend to infer before the runtime kind list arrives', async () => {
    // The runtime contract is fetched once and can fail or land late; the
    // backend tries every registered parser, so the form must not wait for it.
    resetRuntimeMonitorContract()
    vi.mocked(api.monitorCreate).mockResolvedValue({ ok: true, monitor: {} })

    startMonitor(CONTRIBUTED_URL)

    await waitFor(() => expect(api.monitorCreate).toHaveBeenCalledTimes(1))
    const body = vi.mocked(api.monitorCreate).mock.calls[0][0]
    expect(body).not.toHaveProperty('kind')
    expect(body).toMatchObject({ slot_key: 'chat-1', target: CONTRIBUTED_URL })
  })

  it.each(['not a url', 'http://review.example.test/reviews/7', 'https://user:pw@review.example.test/reviews/7'])(
    'still refuses %s in the browser, since no kind can claim it',
    async target => {
      startMonitor(target)

      expect(await screen.findByText('Enter a supported pull request URL.')).toBeInTheDocument()
      expect(api.monitorCreate).not.toHaveBeenCalled()
    },
  )

  it('shows the backend refusal of a URL no kind accepts', async () => {
    vi.mocked(api.monitorCreate).mockRejectedValue(new ApiError(
      400,
      'Bad Request',
      JSON.stringify({ code: 'invalid_pull_request_url', error: 'target is not allowed' }),
    ))

    startMonitor('https://review.example.test/not-a-review')

    await waitFor(() => expect(api.monitorCreate).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('Enter a supported pull request URL.')).toBeInTheDocument()
  })

  it('shows a refused link once as a blocking notice under the link field', async () => {
    vi.mocked(api.monitorCreate).mockRejectedValue(new ApiError(
      400,
      'Bad Request',
      JSON.stringify({ code: 'invalid_pull_request_url', error: 'target is not allowed' }),
    ))

    startMonitor('https://github.com/o/r/issues/1')

    await waitFor(() => expect(api.monitorCreate).toHaveBeenCalledTimes(1))
    const notice = await screen.findByTestId('monitor-target-request-error')
    // A failed submission blocks: ErrorNotice's alert, not a polite field hint.
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent('Enter a supported pull request URL.')
    const field = screen.getByRole('textbox', { name: 'Pull request URL' })
    expect(field).toHaveAttribute('aria-invalid', 'true')
    expect(field.getAttribute('aria-describedby')?.split(' ')).toContain(notice.id)
    expect(field.parentElement).toContainElement(notice)
    expect(screen.getAllByText('Enter a supported pull request URL.')).toHaveLength(1)
    expect(screen.queryByTestId('monitor-request-error')).not.toBeInTheDocument()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()

    fireEvent.change(field, { target: { value: 'https://github.com/o/r/pull/1' } })

    expect(screen.queryByTestId('monitor-target-request-error')).not.toBeInTheDocument()
    expect(field).toHaveAttribute('aria-invalid', 'false')
    expect(field.getAttribute('aria-describedby')?.split(' ')).not.toContain(notice.id)
  })

  it('keeps a refused GitLab host in the request notice at the bottom of the form', async () => {
    vi.mocked(api.monitorCreate).mockRejectedValue(new ApiError(
      400,
      'Bad Request',
      JSON.stringify({ code: 'gitlab_host_not_allowed', error: 'target is not allowed' }),
    ))

    startMonitor('https://git.example/acme/widgets/-/merge_requests/2')

    const notice = await screen.findByTestId('monitor-request-error')
    expect(notice).toHaveTextContent("This GitLab host isn't allowed yet.")
    expect(screen.queryByTestId('monitor-target-request-error')).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Pull request URL' })).toHaveAttribute('aria-invalid', 'false')
  })
})
