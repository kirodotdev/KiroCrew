import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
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
  fireEvent.click(screen.getByRole('button', { name: 'Watch a pull request instead' }))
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

  it('refuses the same URL in the browser when no contributed kind is active', async () => {
    resetRuntimeMonitorContract()

    startMonitor(CONTRIBUTED_URL)

    expect(await screen.findByText('Enter a supported pull request URL.')).toBeInTheDocument()
    expect(api.monitorCreate).not.toHaveBeenCalled()
  })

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
})
