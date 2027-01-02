/** The artifact action seam with an edition contribution registered, through
 *  the REAL ArtifactsPage and ArtifactDetailPage. The stock build registers
 *  nothing, so this fixture registers what an edition would: one example
 *  contribution (a menu item and a detail line) and, with ?broken=1, one that
 *  throws. The API client is stubbed: every call resolves empty except the
 *  artifact reads below.
 *
 *  WHY ISOLATED: the full SPA shell needs a live gateway and a dashboard
 *  credential; the pages under test mount here against the real stylesheet.
 *
 *  Query string: ?scene=home-row|home-card|table|gallery|viewer&broken=0|1&theme=light|dark
 *  &guide=1 shows the page guide, on the page as the stock build has it. */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { Check, Copy } from 'lucide-react'
import { store } from '../src/store'
import { sseConnected } from '../src/store/dashboardSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import type { Artifact } from '../src/types'
import ArtifactsPage from '../src/pages/ArtifactsPage'
import ArtifactDetailPage from '../src/pages/ArtifactDetailPage'
import { DropdownMenuItem } from '../src/components/ui/dropdown-menu'
import { registerArtifactActions, type ArtifactActionProps } from '../src/components/library/artifactActions'
import { PREVIEW_FIRST_RUN_CARDS } from '../src/utils/previewFlags'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const scene = params.get('scene') || 'home-row'
const mode = params.get('theme') === 'dark' ? 'dark' : 'light'
localStorage.clear()
localStorage.setItem('mc-theme', mode)
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', mode === 'light' ? 'kiro-light' : 'kiro-dark')
localStorage.setItem('mc-artifacts-view', scene === 'home-card' || scene === 'gallery' ? 'grid' : 'table')

function ExampleItems(_: ArtifactActionProps) {
  return (
    <DropdownMenuItem onSelect={() => {}}>
      <Copy size={13} /> Copy to Example Store
    </DropdownMenuItem>
  )
}
function ExampleDetail({ artifact }: ArtifactActionProps) {
  if (artifact.slug !== 'launch-notes') return null
  return (
    <span className="inline-flex items-center gap-1 text-[11px] text-muted">
      <Check size={11} /> Copied to Example Store · <a href="#copy" className="text-accent">Open copy</a>
    </span>
  )
}
function Broken(): never {
  throw new Error('Example contribution failed to render')
}
if (params.get('guide') === '1') localStorage.setItem(PREVIEW_FIRST_RUN_CARDS, '1')
else registerArtifactActions({ id: 'example', menuItems: ExampleItems, detail: ExampleDetail })
if (params.get('broken') === '1') registerArtifactActions({ id: 'broken', menuItems: Broken, detail: Broken })

const at = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString()
const mk = (slug: string, name: string, kind: Artifact['kind'], minutes: number): Artifact => ({
  slug, name, kind, source: 'chat', pinned: false, description: '', content: `# ${name}\n\nWeekly notes.`,
  tags: [], version: 1, created_at: at(minutes + 60), updated_at: at(minutes),
})
const ARTIFACTS = [
  mk('launch-notes', 'Launch Notes', 'markdown', 2),
  mk('design-review-checklist', 'Design review checklist', 'markdown', 30),
  mk('team-dashboard', 'Team dashboard', 'html', 90),
]

// Every client call resolves empty, as an idle gateway would answer; the reads
// the pages need are filled in below.
const stub = api as unknown as Record<string, unknown>
for (const k of Object.keys(stub)) if (typeof stub[k] === 'function') stub[k] = async () => undefined
Object.assign(stub, {
  artifacts: async () => ({ artifacts: ARTIFACTS }),
  artifact: async (slug: string) => ARTIFACTS.find((a) => a.slug === slug) ?? ARTIFACTS[0],
  artifactVersions: async () => ({ versions: [] }),
  artifactComments: async () => ({ comments: [] }),
  artifactFolders: async () => ({ folders: [] }),
  artifactSessionDocs: async () => ({ docs: [] }),
  publishProviders: async () => ({ providers: [] }),
  getArtifactPublishProviders: async () => ({ providers: [], kind: 'markdown' }),
  themes: async () => ({ themes: [] }),
  themeBoot: async () => ({}),
})

// A connected dashboard, so no control is dimmed as offline.
store.dispatch(sseConnected())
await initI18n('en')

const route = scene === 'viewer' ? '/artifacts/launch-notes' : scene === 'table' || scene === 'gallery' ? '/artifacts?scope=all' : '/artifacts'
const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <MemoryRouter initialEntries={[route]}>
          <div data-scene="page" className="bg-bg text-text" style={{ height: '100vh', overflow: 'auto' }}>
            <Routes>
              <Route path="/artifacts" element={<ArtifactsPage />} />
              <Route path="/artifacts/:slug" element={<ArtifactDetailPage />} />
            </Routes>
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
