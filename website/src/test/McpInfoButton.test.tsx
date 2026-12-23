import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render as rtlRender, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactElement } from 'react'
import McpInfoButton from '../pages/chat/McpInfoButton'
import { SESSION_DOT_CLASS } from '../pages/chat/McpToolsPanel'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    mcpActive: vi.fn().mockResolvedValue([
      { name: 'builder-mcp', enabled: true },
      { name: 'slack-mcp', enabled: false },
    ]),
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: { tool_search: true } }),
  },
}))

// The popover's two reads are react-query queries (per website/AGENTS.md), so
// the component needs a provider; a fresh client per render keeps one test's
// cached answer out of the next.
function render(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return rtlRender(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

describe('McpInfoButton', () => {
  beforeEach(() => { vi.clearAllMocks() })

  it('renders info button', () => {
    render(<McpInfoButton />)
    expect(screen.getByTitle('Session MCP servers')).toBeInTheDocument()
  })

  it('says whether its popover is open and hides its icon from the name', async () => {
    render(<McpInfoButton />)
    const btn = screen.getByRole('button', { name: 'Session MCP servers' })

    expect(btn).toHaveAttribute('aria-expanded', 'false')
    for (const svg of btn.querySelectorAll('svg')) expect(svg).toHaveAttribute('aria-hidden', 'true')
    fireEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'true')
    await waitFor(() => expect(screen.getByText('builder-mcp')).toBeInTheDocument())
  })

  // At Zoom Level 200% a phone's page is about 420px tall: the popover opens on
  // the side with room and is capped to it, so none of it lands off screen.
  it.each([
    { top: 100, side: 'below', css: { top: '128px', maxHeight: '286px' } },
    { top: 300, side: 'above', css: { bottom: '126px', maxHeight: '288px' } },
  ])('stays on a 422px-tall screen when opened $side its button', async ({ top, css }) => {
    const height = Object.getOwnPropertyDescriptor(window, 'innerHeight')
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 422 })
    try {
      render(<McpInfoButton />)
      const btn = screen.getByTitle('Session MCP servers')
      vi.spyOn(btn, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ x: 20, y: top, width: 24, height: 24 }))
      fireEvent.click(btn)
      const pop = await screen.findByRole('tooltip')
      for (const [k, v] of Object.entries(css)) expect(pop.style[k as 'top' | 'bottom' | 'maxHeight']).toBe(v)
    } finally {
      if (height) Object.defineProperty(window, 'innerHeight', height)
    }
  })

  it('shows server list on click', async () => {
    render(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => {
      expect(screen.getByText('builder-mcp')).toBeInTheDocument()
      expect(screen.getByText('slack-mcp')).toBeInTheDocument()
    })
  })

  // The marks below the header claim nothing about connection, so the count
  // has to name what it counts.
  it('labels the header count as enabled servers', async () => {
    vi.mocked(api.mcpActive).mockResolvedValueOnce([
      { name: 'builder-mcp', enabled: true },
      { name: 'github-mcp', enabled: true },
      { name: 'slack-mcp', enabled: false },
    ])
    render(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => expect(screen.getByText('MCP Servers (2/3 enabled)')).toBeInTheDocument())
  })

  it('shows disabled label for disabled servers', async () => {
    render(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => {
      expect(screen.getByText('disabled')).toBeInTheDocument()
    })
  })

  // #10320: `enabled` is config only, so the mark must not wear the `ok` hue.
  it('marks a configured server no-report, not the ok status hue', async () => {
    render(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => expect(screen.getByText('builder-mcp')).toBeInTheDocument())
    const dot = (name: string) =>
      screen.getByText(name).parentElement!.querySelector('span.rounded-full')!
    expect(dot('builder-mcp').className).not.toContain('bg-ok')
    expect(dot('builder-mcp').className).toContain(SESSION_DOT_CLASS.no_report)
    expect(dot('slack-mcp').className).toContain('bg-muted')
  })

  it('closes on outside click', async () => {
    render(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => expect(screen.getByText('builder-mcp')).toBeInTheDocument())
    fireEvent.pointerDown(document.body)
    expect(screen.queryByText('builder-mcp')).not.toBeInTheDocument()
  })

  it('shows the "Deferred" Tool Search status when tool_search is on', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { tool_search: true } })
    render(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => expect(screen.getByText('Tool Search · Deferred')).toBeInTheDocument())
    expect(screen.queryByText('Tool Search · Fully loaded')).not.toBeInTheDocument()
  })

  it('shows the "Fully loaded" Tool Search status when tool_search is off', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { tool_search: false } })
    render(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => expect(screen.getByText('Tool Search · Fully loaded')).toBeInTheDocument())
    expect(screen.queryByText('Tool Search · Deferred')).not.toBeInTheDocument()
  })
})

describe('McpInfoButton — footer', () => {
  beforeEach(() => { vi.clearAllMocks() })

  // The default agent's footer comes from the catalog, like the per-agent one.
  it('says the default agent loads every configured server', async () => {
    render(<McpInfoButton />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => expect(
      screen.getByText('kirocrew loads all configured MCP servers — manage them in Overview → MCP.'),
    ).toBeInTheDocument())
  })

  it('says a named agent loads only its own servers', async () => {
    render(<McpInfoButton agent="reviewer" />)
    fireEvent.click(screen.getByTitle('Session MCP servers'))
    await waitFor(() => expect(
      screen.getByText('Agent "reviewer" loads only its own MCP servers.'),
    ).toBeInTheDocument())
  })
})
