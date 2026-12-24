import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

/**
 * The Bot picker shows only on the tabs it filters: List (and its
 * search) and Sources. The Graph and Settings read every source, so a picker
 * there would claim a filter that is not applied (GPT 6.1 on PR #53649).
 * The real page; only the API, the lazy graph and the settings body are stubbed.
 */
const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))
vi.mock('../pages/knowledge/KnowledgeGraph', () => ({ default: () => <div>graph-body</div> }))
vi.mock('../pages/knowledge/SettingsTab', () => ({ SettingsTab: () => <div>settings-body</div> }))

// The Graph tab loads KnowledgeGraph through React.lazy. Load the mocked
// module here first, so the lazy import resolves from the module cache and
// the Graph queries do not race a module load.
await import('../pages/knowledge/KnowledgeGraph')
const { default: KnowledgePage } = await import('../pages/knowledge/index')

function api(path: string): Promise<unknown> {
  const p = String(path)
  if (p.startsWith('/items')) return Promise.resolve({ items: [], total: 0 })
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: {}, total: 0 })
  if (p === '/stats') return Promise.resolve({ items: 0, entities: 0, relations: 0, sources: 0 })
  if (p === '/config') {
    return Promise.resolve({
      enabled: true, supported_formats: ['.md'], accepts_no_extension: false,
      audience_bots: [{ name: 'ada', label: 'Ada' }],
    })
  }
  return Promise.resolve([])
}

let qc: QueryClient

beforeEach(() => {
  vi.clearAllMocks()
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  mockKnowledgeApi.mockImplementation((path: string) => api(path))
})

afterEach(() => {
  qc.clear()
})

async function openTab(name: RegExp) {
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
    </MemoryRouter>,
  )
  await userEvent.click(await screen.findByRole('tab', { name }))
}

const picker = () => screen.queryByRole('combobox', { name: 'Bot' })

describe('KnowledgePage — the audience picker shows where it filters', () => {
  it('shows on List', async () => {
    await openTab(/List View/)
    expect(picker()).toBeInTheDocument()
  })

  it('shows on Sources', async () => {
    await openTab(/Sources/)
    expect(picker()).toBeInTheDocument()
  })

  it('sits under the tab bar, inside the tab panel, so hiding it never moves the tabs', async () => {
    await openTab(/List View/)
    const tablist = screen.getByRole('tablist')
    const panel = screen.getByRole('tabpanel')
    const shown = picker()!
    expect(panel).toContainElement(shown)
    expect(tablist.compareDocumentPosition(shown) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // What renders above the tab bar is the same with and without the picker.
    const above = (el: Element) => {
      const out: string[] = []
      for (let n = el.previousElementSibling; n; n = n.previousElementSibling) out.push(n.outerHTML)
      return out.join('')
    }
    const before = above(tablist.parentElement!)
    await userEvent.click(screen.getByRole('tab', { name: /Graph View/ }))
    expect(await screen.findByText('graph-body')).toBeInTheDocument()
    expect(picker()).not.toBeInTheDocument()
    expect(above(screen.getByRole('tablist').parentElement!)).toBe(before)
  })

  it('is hidden on Graph, which reads every source', async () => {
    await openTab(/Graph View/)
    expect(await screen.findByText('graph-body')).toBeInTheDocument()
    expect(picker()).not.toBeInTheDocument()
  })

  it('is hidden on Settings, which reads every source', async () => {
    await openTab(/Settings/)
    expect(await screen.findByText('settings-body')).toBeInTheDocument()
    expect(picker()).not.toBeInTheDocument()
  })
})
