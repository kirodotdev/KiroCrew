/**
 * Isolated capture entry for the Files rail on a WINDOWS gateway (#47630).
 *
 * The endpoints answer what a Windows gateway sends: the tree's `root` is the
 * native `realpath` (`D:\Équipe partagée\acme-api`) and the git status
 * `repoRoot` is `git rev-parse --show-toplevel`'s forward-slash spelling
 * (`D:/Équipe partagée/acme-api`). Only the fetch boundary is stubbed; the
 * REAL `FileBrowserRail`, theme provider and i18n catalogs render.
 *
 * Query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store } from '../src/store'
import FileBrowserRail from '../src/pages/chat/FileBrowserRail'

initI18n()

const theme = new URLSearchParams(location.search).get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const TREE_ROOT = 'D:\\Équipe partagée\\acme-api'
const REPO_ROOT = 'D:/Équipe partagée/acme-api'

const TREE_PATHS = [
  'README.md',
  'package.json',
  'src/index.ts',
  'src/routes/orders.ts',
  'src/routes/users.ts',
  'src/db/schema.ts',
  'test/orders.test.ts',
]

const STATUS = {
  repo: true,
  repoRoot: REPO_ROOT,
  branch: 'main',
  ahead: 0,
  behind: 0,
  files: [
    { path: 'src/routes/orders.ts', status: 'M', staged: false, additions: 12, deletions: 3 },
    { path: 'src/db/schema.ts', status: 'M', staged: true, additions: 4, deletions: 1 },
    { path: 'test/orders.test.ts', status: 'A', staged: true, additions: 30, deletions: 0 },
  ],
}

const realFetch = window.fetch.bind(window)
window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  const body = url.includes('/api/project/git/status')
    ? STATUS
    : url.includes('/api/project/tree')
      ? { root: TREE_ROOT, paths: TREE_PATHS, repo: true }
      : {}
  return Promise.resolve(new Response(JSON.stringify(body), {
    status: 200, headers: { 'Content-Type': 'application/json' },
  }))
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <Provider store={store}>
      <ThemeProvider>
        <MemoryRouter>
          <div style={{ height: '100vh', display: 'flex', justifyContent: 'flex-end' }} className="bg-bg text-text">
            <FileBrowserRail projectDir={TREE_ROOT} onFileOpen={() => {}} />
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </Provider>
  </QueryClientProvider>,
)
