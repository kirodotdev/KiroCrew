/** Isolated capture entry for a valid .json file longer than the read cap (#47403).
 *
 * Mounts the REAL `MarkdownPanel` the side panel renders for a file tab whose
 * read was cut at the gateway's cap (`partial: 'truncated'`), over a fetch stub
 * at the API boundary. The buffer is the first 512,000 characters of a valid
 * pretty-printed JSON document, as `/api/file-read` hands it over.
 *
 * Query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { queryClient } from '../src/api/queryClient'
import { Provider } from 'react-redux'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store } from '../src/store'
import MarkdownPanel from '../src/components/MarkdownPanel'

initI18n()

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

// `_FILE_READ_CAP` in the gateway's file handlers, in characters.
const READ_CAP = 512_000
const WHOLE = JSON.stringify({ rows: Array.from({ length: 6000 }, (_, i) => ({ id: i, name: `row-${i}`, note: 'n'.repeat(60) })) }, null, 2)

const realFetch = window.fetch.bind(window)
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  const body = url.includes('/api/knowledge/sources') ? [] : {}
  return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={queryClient}>
    <Provider store={store}>
      <ThemeProvider>
        <MemoryRouter>
          <div data-capture-root style={{ display: 'flex', height: '100vh', background: 'var(--bg)', color: 'var(--text)', font: '13px system-ui, sans-serif' }}>
            <div style={{ width: 720, display: 'flex', flexDirection: 'column' }}>
              <MarkdownPanel
                embedded
                active
                onContentChange={() => {}}
                onSave={async () => {}}
                onClose={() => {}}
                filePath="/home/dev/project/output/export.json"
                content={WHOLE.slice(0, READ_CAP)}
                partial="truncated"
              />
            </div>
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </Provider>
  </QueryClientProvider>,
)
