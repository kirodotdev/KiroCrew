/**
 * PromptsTab — the "Use in chat" button and the "Send to…" menu it opens.
 *
 * A pointer press sends `mousedown` and then `click`. The menu closes on any
 * `mousedown` outside itself, and the button sits outside the menu, so a second
 * press on the button has to close the menu once, not close it on `mousedown`
 * and open it again on `click`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { pressMouse } from './mousePress'

const mockApi = vi.hoisted(() => ({
  prompts: vi.fn(),
  promptDetail: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import PromptsTab from '../pages/overview/PromptsTab'

const USER = { name: 'hello', fullName: 'hello', description: 'Say hello', path: '~/.kiro/prompts/hello.md', package: '', source: 'user' }

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={createTestStore()}>
        <MemoryRouter initialEntries={['/overview']}>
          <PromptsTab />
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>,
  )
}

/** One press of a pointer: `mousedown` and `mouseup`, then `click`. */
function press(el: HTMLElement) {
  pressMouse(el)
  fireEvent.click(el)
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.prompts.mockResolvedValue([USER])
  mockApi.promptDetail.mockResolvedValue({ content: 'PROMPT BODY' })
})

describe('PromptsTab Use in chat toggle', () => {
  it('closes the Send to menu on a second pointer press of the button', async () => {
    renderTab()
    const toggle = await screen.findByRole('button', { name: /Use in chat/i })

    press(toggle)
    expect(await screen.findByText('Send to…')).toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-expanded', 'true')

    press(toggle)
    expect(screen.queryByText('Send to…')).toBeNull()
    expect(toggle).toHaveAttribute('aria-expanded', 'false')

    press(toggle)
    expect(await screen.findByText('Send to…')).toBeInTheDocument()
  })

  it('still closes the menu on a mousedown outside the menu and the button', async () => {
    renderTab()
    const toggle = await screen.findByRole('button', { name: /Use in chat/i })

    press(toggle)
    expect(await screen.findByText('Send to…')).toBeInTheDocument()

    pressMouse(document.body)
    await waitFor(() => expect(screen.queryByText('Send to…')).toBeNull())
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
  })
})
