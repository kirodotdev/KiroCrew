/**
 * A side-panel file tab nobody can see does not build its view.
 *
 * A chat switch mounts every file tab of the chat it lands on, hidden ones
 * included: a tab behind another tab, and every tab of a panel that is closed
 * but kept mounted. Building the view parses and renders the whole file, which
 * for a file of a few MB is seconds of work on the click that switched chats.
 * So the panel mounts (its close guard still answers), and its view is built the
 * first time the panel is shown, then kept while it is hidden again.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { createTestStore } from './helpers'
import MarkdownPanel from '../components/MarkdownPanel'

const FILE = '/repo/notes/big.md'
const BODY = '# Hidden heading\n\nSome text.\n'

function renderPanel(active: boolean) {
  const store = createTestStore()
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const panel = (a: boolean) => (
    <Provider store={store}>
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <MarkdownPanel embedded active={a} filePath={FILE} content={BODY} onContentChange={vi.fn()} onSave={vi.fn()} onClose={vi.fn()} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  const view = render(panel(active))
  return { ...view, setActive: (a: boolean) => view.rerender(panel(a)) }
}

describe('MarkdownPanel view of a hidden tab', () => {
  beforeEach(() => {
    localStorage.clear()
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('', { status: 200 }))) as typeof fetch
  })

  it('is not built while the tab is hidden, is built when it is shown, and is kept when hidden again', async () => {
    const view = renderPanel(false)
    // The panel itself is mounted: its header names the file.
    expect(screen.getAllByText('big.md').length).toBeGreaterThan(0)
    expect(screen.queryByRole('heading', { name: 'Hidden heading' })).toBeNull()

    view.setActive(true)
    const heading = await screen.findByRole('heading', { name: 'Hidden heading' })

    view.setActive(false)
    expect(screen.getByRole('heading', { name: 'Hidden heading' })).toBe(heading)
  })

  it('is built at once for a panel that mounts shown', async () => {
    renderPanel(true)
    expect(await screen.findByRole('heading', { name: 'Hidden heading' })).toBeInTheDocument()
  })
})
