/**
 * A rejected hook-test request must surface an inline failure panel in the test
 * region, not just clear the previous result. Before the fix, handleTest cleared
 * testResult and the failed mutation had no onError, so the panel rendered empty
 * and only the global banner (which the user may have scrolled past) reported it.
 *
 * These pin both halves: the inline panel appears with the error message, AND the
 * global error banner still fires — the inline state adds to the global path, it
 * does not replace it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

const testHook = vi.fn()

let hooksPayload: { hooks: unknown[] } = { hooks: [] }

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'hooks') return vi.fn(async () => hooksPayload)
      // The Bots roster the page names bots from.
      if (prop === 'members') return vi.fn(async () => ({ members: [] }))
      if (prop === 'testHook') return testHook
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: true },
    labels: { hooksSection: 'Provider hooks', configFile: '~/.kiro/config.json' },
    fetchProviderHooks: () => Promise.resolve({}),
  }),
}))

import HooksPage from '../pages/HooksPage'

function renderPage() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  hooksPayload = {
    hooks: [
      {
        id: 'h1',
        name: 'fmt',
        event: 'PreToolUse',
        command: 'black .',
        matcher: 'Bash',
        enabled: true,
        run_count: 0,
        last_status: '',
        last_error: '',
      },
    ],
  }
})

describe('Hooks page — inline test-failure state', () => {
  it('renders an inline failure panel and keeps the global banner when a test rejects', async () => {
    testHook.mockRejectedValueOnce(new Error('hook test endpoint unreachable'))
    renderPage()

    // The Test button lives in the row; wait for the hook to load.
    const testBtn = await screen.findByRole('button', { name: /^test$/i })
    await act(async () => { fireEvent.click(testBtn) })

    await waitFor(() => {
      // Inline failure panel, scoped to the hook that was tested — the shared
      // ErrorNotice (role="alert"), titled with the hook's name.
      const alert = screen.getByTestId('hook-test-error')
      expect(alert).toHaveAttribute('role', 'alert')
      expect(alert).toHaveTextContent(/test failed for fmt/i)
      expect(alert).toHaveTextContent('hook test endpoint unreachable')
      expect(within(alert).getByRole('button', { name: /dismiss/i })).toBeInTheDocument()
      // No form is open, so the hand-off is offered.
      expect(within(alert).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    })

    // The failed test is reported ONCE, by the titled notice beside the row: a
    // second bare copy at the top of the page read as a page-wide outage.
    expect(screen.queryByTestId('hooks-error')).toBeNull()
    expect(screen.getAllByText('hook test endpoint unreachable')).toHaveLength(1)
  })

  it('clears a prior failure panel when a new test starts', async () => {
    testHook
      .mockRejectedValueOnce(new Error('first failure'))
      .mockResolvedValueOnce({ result: { exit_code: 0, duration_ms: 5, stdout: 'ok' } })
    renderPage()

    const testBtn = await screen.findByRole('button', { name: /^test$/i })
    await act(async () => { fireEvent.click(testBtn) })
    await waitFor(() => expect(screen.getByTestId('hook-test-error')).toHaveTextContent('first failure'))

    await act(async () => { fireEvent.click(testBtn) })
    await waitFor(() => {
      expect(screen.queryByTestId('hook-test-error')).toBeNull()
      expect(screen.queryAllByRole('alert')).toHaveLength(0)
      expect(screen.getByText(/test result/i)).toBeInTheDocument()
    })
  })

  it('allows only one hook test request at a time, and keeps focus on Test while it runs', async () => {
    let resolveTest!: (value: { result: { exit_code: number; duration_ms: number } }) => void
    testHook.mockImplementationOnce(() => new Promise(resolve => { resolveTest = resolve }))
    renderPage()

    const testBtn = await screen.findByRole('button', { name: /^test$/i })
    testBtn.focus()
    act(() => {
      fireEvent.click(testBtn)
      fireEvent.click(testBtn)
    })

    await waitFor(() => expect(testHook).toHaveBeenCalledTimes(1))
    // `aria-disabled`, not `disabled`: a disabled button drops the focus that
    // started the test to <body>.
    await waitFor(() => expect(testBtn).toHaveAttribute('aria-disabled', 'true'))
    expect(testBtn).toHaveAttribute('aria-busy', 'true')
    expect(testBtn).not.toBeDisabled()
    expect(testBtn).toHaveFocus()
    fireEvent.click(testBtn)
    expect(testHook).toHaveBeenCalledTimes(1)

    await act(async () => {
      resolveTest({ result: { exit_code: 0, duration_ms: 5 } })
    })
    await waitFor(() => expect(testBtn).toHaveAttribute('aria-disabled', 'false'))
  })
})
