/**
 * The route elements the shell's route table mounts: the lazy-page wrapper (a
 * route-scoped error card with a retry that re-imports, and a reload) and the
 * redirects that keep an old bookmark's query string.
 */
import { describe, it, expect, vi, afterEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom'
import { api } from '../api/client'
import { lazyPage, ConnectionsRedirect, McpRedirect, TasksRedirect, ChatRedirect, OnboardingRoute, OrchestratedRedirect } from '../shell/routes'
import { requestOnboardingReplay } from '../shell/boot/firstRun'

vi.mock('../shell/boot/firstRun', () => ({ requestOnboardingReplay: vi.fn() }))

function Where() {
  const { pathname, search } = useLocation()
  return <div data-testid="where">{pathname + search}</div>
}

function at(entry: string, path: string, element: React.ReactElement) {
  render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path={path} element={element} />
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  )
  return screen.findByTestId('where')
}

describe('shell route redirects', () => {
  it('/connections lands on Settings → Connections with its query', async () => {
    expect(await at('/connections?provider=github', '/connections', <ConnectionsRedirect />)).toHaveTextContent(/^\/settings\/connections\/connections\?provider=github$/)
  })

  it('/connections with no query lands on Settings → Connections alone', async () => {
    expect(await at('/connections', '/connections', <ConnectionsRedirect />)).toHaveTextContent(/^\/settings\/connections\/connections$/)
  })

  it('/connections?view=mcp-servers lands on Customize → MCP Servers', async () => {
    expect(await at('/connections?view=mcp-servers', '/connections', <ConnectionsRedirect />)).toHaveTextContent(/^\/capabilities\?tab=mcp-servers$/)
  })

  it('/mcp lands on Customize → MCP Servers', async () => {
    expect(await at('/mcp', '/mcp', <McpRedirect />)).toHaveTextContent(/^\/capabilities\?tab=mcp-servers$/)
  })

  it('/mcp?view=sharing keeps its view on Customize → MCP Servers', async () => {
    expect(await at('/mcp?view=sharing', '/mcp', <McpRedirect />)).toHaveTextContent(/^\/capabilities\?tab=mcp-servers&view=sharing$/)
  })

  it('/tasks lands on /projects with its query', async () => {
    expect(await at('/tasks?x=1', '/tasks', <TasksRedirect />)).toHaveTextContent(/^\/projects\?x=1$/)
  })

  it('an unmatched path lands on /chat with its query', async () => {
    expect(await at('/nowhere?sid=a', '/nowhere', <ChatRedirect />)).toHaveTextContent(/^\/chat\?sid=a$/)
  })

  it.each([
    ['replays first run over the chat for the owner', () => Promise.resolve(true), 1],
    ['lands a teammate on the chat with no replay', () => Promise.resolve(false), 0],
    ['lands on the chat with no replay when the gateway does not say who owns it', () => Promise.resolve(null), 0],
    ['asks for the replay when the owner check failed, for its retry to serve', () => Promise.reject(new Error('down')), 1],
  ])('/onboarding %s', async (_name, ownerOk, asked) => {
    vi.mocked(requestOnboardingReplay).mockClear()
    const check = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(ownerOk)
    onTestFinished(() => { check.mockRestore() })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const route = <QueryClientProvider client={client}><OnboardingRoute /></QueryClientProvider>
    expect(await at('/onboarding?sid=a', '/onboarding', route)).toHaveTextContent(/^\/chat\?sid=a$/)
    expect(requestOnboardingReplay).toHaveBeenCalledTimes(asked)
  })

  it('/orchestrated keeps its slug and query, and drops the segment without one', async () => {
    expect(await at('/orchestrated/s1?q=2', '/orchestrated/:slug?', <OrchestratedRedirect />)).toHaveTextContent(/^\/chat\/s1\?q=2$/)
  })

  it('/orchestrated with no slug lands on the chat root', async () => {
    expect(await at('/orchestrated', '/orchestrated/:slug?', <OrchestratedRedirect />)).toHaveTextContent(/^\/chat$/)
  })
})

describe('lazyPage', () => {
  const reload = vi.fn()
  afterEach(() => { vi.restoreAllMocks(); reload.mockReset() })

  it('shows the route-scoped error card when the chunk fails, retries with a fresh import, and reloads on request', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    let attempts = 0
    const Page = lazyPage(() => {
      attempts += 1
      return attempts === 1
        ? Promise.reject(new Error('Failed to fetch dynamically imported module'))
        : Promise.resolve({ default: () => <div data-testid="page">loaded</div> })
    })
    render(<Page />)
    expect(await screen.findByText('Failed to fetch dynamically imported module')).toBeInTheDocument()
    const original = window.location
    Object.defineProperty(window, 'location', { configurable: true, value: { ...original, reload } })
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Reload page' }))
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: original })
    }
    expect(reload).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Try Again' }))
    expect(await screen.findByTestId('page')).toHaveTextContent('loaded')
    expect(attempts).toBe(2)
    error.mockRestore()
  })
})
