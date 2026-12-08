/**
 * PromptsTab — what the pane shows when a filter hides the selected prompt and
 * the tab picks another one by itself.
 *
 * A failed Delete leaves its message in the pane's one error line, and "Use in
 * chat" may have the "Send to…" menu open. Picking a row by hand clears both;
 * the tab's own pick has to do the same, or the first prompt's error shows
 * under the second prompt's name and the open menu then sends the second one.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'

const mockApi = vi.hoisted(() => ({
  prompts: vi.fn(),
  promptDetail: vi.fn(),
  deletePrompt: vi.fn(),
}))
const StubApiError = vi.hoisted(() => class ApiError extends Error {
  status: number
  body: string
  constructor(status: number, message: string, body = '') {
    super(message)
    this.status = status
    this.body = body
  }
})
vi.mock('../api/client', () => ({ api: mockApi, ApiError: StubApiError }))

import PromptsTab from '../pages/overview/PromptsTab'
import { confirmAction } from './confirmAction'

const BASE = { description: 'mine', package: '', source: 'global' }
const AAA = { ...BASE, name: 'aaa', fullName: 'aaa', path: '/prompts/aaa.md' }
const BBB = { ...BASE, name: 'bbb', fullName: 'bbb', path: '/prompts/bbb.md' }
const REFUSAL = 'cannot delete aaa: permission denied'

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

/** Select aaa, fail its delete, and leave the "Send to…" menu open. */
async function failDeleteWithMenuOpen() {
  fireEvent.click(await screen.findByRole('option', { name: /aaa/ }))
  await waitFor(() => expect(screen.queryByText('Loading prompt…')).toBeNull())
  fireEvent.click(screen.getByRole('button', { name: /^Delete/ }))
  await confirmAction('Delete')
  await screen.findByText(REFUSAL)
  fireEvent.click(screen.getByRole('button', { name: /Use in chat/i }))
  expect(await screen.findByText('Send to…')).toBeInTheDocument()
}

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.prompts.mockResolvedValue([AAA, BBB])
  mockApi.promptDetail.mockResolvedValue({ content: 'PROMPT BODY', redacted: false, hash: 'a'.repeat(64) })
  mockApi.deletePrompt.mockRejectedValue(new Error(REFUSAL))
})

describe('PromptsTab auto-pick after a filter hides the selected prompt', () => {
  it('drops the failed delete error under the next prompt', async () => {
    renderTab()
    await failDeleteWithMenuOpen()

    fireEvent.change(screen.getByPlaceholderText(/Filter/i), { target: { value: 'bbb' } })

    await waitFor(() => expect(screen.getByText('@bbb', { selector: 'span.text-sm' })).toBeInTheDocument())
    await waitFor(() => expect(screen.queryByText('Loading prompt…')).toBeNull())
    expect(screen.queryByText(REFUSAL)).toBeNull()
  })

  it('closes the Send to menu when the tab picks the next prompt', async () => {
    renderTab()
    await failDeleteWithMenuOpen()

    fireEvent.change(screen.getByPlaceholderText(/Filter/i), { target: { value: 'bbb' } })

    await waitFor(() => expect(screen.getByText('@bbb', { selector: 'span.text-sm' })).toBeInTheDocument())
    await waitFor(() => expect(screen.queryByText('Loading prompt…')).toBeNull())
    expect(screen.queryByText('Send to…')).toBeNull()
    expect(screen.getByRole('button', { name: /Use in chat/i })).toHaveAttribute('aria-expanded', 'false')
  })

  it('keeps the error and the menu while the same prompt stays selected', async () => {
    renderTab()
    await failDeleteWithMenuOpen()

    fireEvent.change(screen.getByPlaceholderText(/Filter/i), { target: { value: 'aaa' } })

    await waitFor(() => expect(screen.getByPlaceholderText(/Filter/i)).toHaveValue('aaa'))
    expect(screen.getByText('@aaa', { selector: 'span.text-sm' })).toBeInTheDocument()
    expect(screen.getByText(REFUSAL)).toBeInTheDocument()
    expect(screen.getByText('Send to…')).toBeInTheDocument()
  })
})
