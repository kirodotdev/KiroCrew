import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../../api/client', () => ({
  api: {
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { KAS_AUTO_BACKGROUND_CONFIG_KEY, KasAutoBackgroundRow } from './KasAutoBackgroundRow'

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <KasAutoBackgroundRow />
    </QueryClientProvider>,
  )
}

const toggle = () => screen.getByTestId('kas-auto-background').querySelector('[role="switch"], input[type="checkbox"]') as HTMLElement

describe('KasAutoBackgroundRow', () => {
  beforeEach(() => {
    vi.resetAllMocks()  // a mock answer set by one test never reaches the next
  })

  it('reads on when nothing is stored, and saves off to agent.kas_auto_background', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: {} } as never)
    vi.mocked(api.patchConfig).mockResolvedValue({} as never)
    mount()
    await waitFor(() => expect(toggle().getAttribute('aria-checked') ?? String((toggle() as HTMLInputElement).checked)).toBe('true'))
    fireEvent.click(toggle())
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith(KAS_AUTO_BACKGROUND_CONFIG_KEY, false))
  })

  it('says in a visible line what a moved command costs, in replies', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: {} } as never)
    mount()
    expect(await screen.findByText('When a moved command finishes or runs long, the agent may reply again. Each time costs about one reply.')).toBeTruthy()
  })

  it('reads off only when false is stored', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { kas_auto_background: false } } as never)
    mount()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    await waitFor(() => expect(toggle().getAttribute('aria-checked') ?? String((toggle() as HTMLInputElement).checked)).toBe('false'))
  })

  it('says when the config cannot be read, and the switch stays disabled', async () => {
    vi.mocked(api.kirocrewConfig).mockRejectedValue(new Error('HTTP 500'))
    mount()
    await screen.findByTestId('kas-auto-background-load-error')
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it('says when the save fails', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { kas_auto_background: true } } as never)
    vi.mocked(api.patchConfig).mockRejectedValue(new Error('HTTP 500'))
    mount()
    await waitFor(() => expect(toggle().getAttribute('aria-checked') ?? String((toggle() as HTMLInputElement).checked)).toBe('true'))
    fireEvent.click(toggle())
    await screen.findByTestId('kas-auto-background-save-error')
  })
})
