/**
 * Isolated capture entry for the side panel's batch close (the tab menu's
 * Close all tabs) over a file tab holding an open comment draft.
 *
 * WHAT IS FAITHFUL: the REAL `SidePanel` on the real `usePanelTabs` store, with
 * two real file tabs whose `MarkdownPanel`s mount as they do in a chat. The API
 * is stubbed at the fetch boundary: a file read returns the tab's own text, so
 * the batch's disk preflight finds every file on disk; the chat's environment
 * read places it on this machine; any other read answers an empty payload.
 *
 * The capture script selects a phrase in the first file, types a comment
 * without adding it, then picks Close all tabs from the other tab's menu.
 *
 * Query string: ?theme=dark|light
 */
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store } from '../src/store'
import SidePanel from '../src/pages/chat/SidePanel'
import { usePanelTabs } from '../src/hooks/usePanelTabs'

initI18n()

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const SLOT = 'capture-slot'
const FILES: Record<string, string> = {
  '/srv/plan/rollout.md': '# Rollout\n\nThe rollout starts with two pilot teams in the first week.\n',
  '/srv/plan/notes.md': '# Notes\n\nOpen questions for the review.\n',
}

const realFetch = window.fetch.bind(window)
window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  if (url.includes('/api/file-read')) {
    const path = new URL(url, location.origin).searchParams.get('path') ?? ''
    if (path in FILES) return Promise.resolve(new Response(FILES[path], { status: 200, headers: { 'Content-Type': 'text/plain' } }))
  }
  // The chat runs on this machine, so its file tab bodies mount.
  if (url.includes(`/api/chat/slots/${SLOT}/environment`)) {
    return Promise.resolve(new Response(JSON.stringify({ profile: null, profiles: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  // The panel's library badge: this file is in no library.
  if (url.includes('/api/knowledge/sources')) {
    return Promise.resolve(new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  return Promise.resolve(new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }))
}

function Harness() {
  const tabsCtl = usePanelTabs(SLOT)
  const { openFile, setActive } = tabsCtl
  useEffect(() => {
    for (const [path, text] of Object.entries(FILES)) openFile(path, text, SLOT)
    setActive('file:/srv/plan/rollout.md')
    // eslint-disable-next-line react-hooks/exhaustive-deps -- opened once, on mount
  }, [])
  return (
    <div style={{ width: 640, height: '100vh', marginLeft: 'auto', borderLeft: '1px solid var(--border)', display: 'grid' }} className="bg-bg text-text">
      <SidePanel tabsCtl={tabsCtl} slot={SLOT} onFileSave={async () => {}} onClose={() => {}} onSubmitComments={() => {}} />
    </div>
  )
}

/** The open file tabs, by name, for the driver's assertions. */
;(window as unknown as { __fileTabs: () => string[] }).__fileTabs = () =>
  [...document.querySelectorAll<HTMLElement>('[role="tab"]')].map(c => c.textContent?.trim() ?? '').filter(n => n.endsWith('.md'))

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <Provider store={store}>
      <ThemeProvider>
        <MemoryRouter>
          <Harness />
        </MemoryRouter>
      </ThemeProvider>
    </Provider>
  </QueryClientProvider>,
)
