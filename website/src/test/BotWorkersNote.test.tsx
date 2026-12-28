// A server reaches a Bot's workers only when it is added to that Bot. A connection
// says so among its own facts, in the panel that opens beside it. (MCP Servers says
// it in each server's details: McpPage.test.tsx.)
import type { ReactElement } from 'react'
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: {
    mcpServers: vi.fn(async () => [{ name: 'notion', url: 'https://mcp.notion.com/mcp', enabled: true, status: 'connected', tools: [] }]),
    mcpProbe: vi.fn(async () => []),
    connectionsStatus: vi.fn(async () => ({ schema_version: 1, connections: [] })),
    connectionsOAuthClients: vi.fn(async () => ({ schema_version: 1, clients: [] })),
    connectionsAppManifests: vi.fn(async () => ({ schema_version: 1, apps: {} })),
    connectionsPremint: vi.fn(async () => ({ ok: true, preminting: [] })),
    connectionsMintState: vi.fn(async () => ({ state: 'idle' })),
  },
}))

// The panes under the note have their own specs; this one pins the note.
vi.mock('../components/RestartButton', () => ({ default: () => <div /> }))
vi.mock('../pages/connections/OAuthAppPanel', async () => ({
  OAuthDraftsContext: (await vi.importActual<typeof import('react')>('react')).createContext<(slug: string, dirty: boolean) => void>(() => {}),
  OAuthClientWrittenContext: (await vi.importActual<typeof import('react')>('react')).createContext<(slugs: string[]) => void>(() => {}),
  OAuthDraftValuesContext: (await vi.importActual<typeof import('react')>('react')).createContext({ get: () => undefined, set: () => {} }),
  OAuthAppPanel: () => <div />,
}))

import ConnectionsPage from '../pages/connections/ConnectionsPage'
import { ThemeProvider } from '../hooks/useTheme'
import { createTestStore } from './helpers'

const NOTE = "A server added here does not reach Bots' workers. A Bot's workers get a server only when it is added to that Bot."

function mount(page: ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={createTestStore()}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/capabilities?tab=mcp']}>{page}</MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

describe('the Bot workers note', () => {
  it('is one of the facts about a connection on the Connections page, and not above the cards', async () => {
    mount(<ConnectionsPage servicesEnabled />)
    fireEvent.click(await screen.findByRole('button', { name: 'Manage Notion' }))
    const fact = within(document.getElementById('connections-panel')!).getByText('Bots').parentElement
    expect(fact).toHaveTextContent("Add it on each Bot's page")
    expect(screen.queryByText(NOTE)).not.toBeInTheDocument()
  })
})
