/** Isolated capture entry for closing a file tab over inline comments that a
 *  full localStorage refused to store.
 *
 * Mounts the REAL `MarkdownPanel` the side panel renders for a markdown file
 * tab, over a fetch stub at the API boundary. With ?storage=full, writes of the
 * pending-comment store (`mc-comment-drafts`) throw QuotaExceededError, as a
 * full localStorage does; every other key is written normally. Closing the tab
 * (the host's close, as the side panel's tab x calls it) then has to ask,
 * because the comments live only in this panel.
 *
 * Query string: ?theme=dark|light&storage=full|ok
 */
import { useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { queryClient } from '../src/api/queryClient'
import { Provider } from 'react-redux'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store } from '../src/store'
import MarkdownPanel, { type MarkdownPanelHandle } from '../src/components/MarkdownPanel'

initI18n()

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
localStorage.clear()
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

if (params.get('storage') === 'full') {
  const setItem = Storage.prototype.setItem
  Storage.prototype.setItem = function (this: Storage, key: string, value: string) {
    if (key === 'mc-comment-drafts') throw new DOMException('The quota has been exceeded.', 'QuotaExceededError')
    return setItem.call(this, key, value)
  }
}

const realFetch = window.fetch.bind(window)
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  const body = url.includes('/api/knowledge/sources') ? [] : {}
  return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

const DOC = '# Release notes\n\nThe rollout starts with the two pilot teams next week, then widens to every team once the error budget holds.\n'

function Harness() {
  const [open, setOpen] = useState(true)
  const panel = useRef<MarkdownPanelHandle>(null)
  return (
    <div data-capture-root style={{ display: 'flex', height: '100vh', background: 'var(--bg)', color: 'var(--text)', font: '13px system-ui, sans-serif' }}>
      <div style={{ width: 720, display: 'flex', flexDirection: 'column' }}>
        {open ? (
          <MarkdownPanel
            ref={panel}
            embedded
            active
            onContentChange={() => {}}
            onSave={async () => {}}
            onClose={() => setOpen(false)}
            onSubmitComments={() => true}
            filePath="/home/dev/project/docs/release-notes.md"
            content={DOC}
            savedBaseline={DOC}
          />
        ) : (
          <div data-testid="tab-closed" style={{ padding: 24 }}>Tab closed.</div>
        )}
      </div>
      {open && <button type="button" data-testid="close-tab" onClick={() => panel.current?.requestClose()} style={{ position: 'fixed', right: 8, top: 8, opacity: 0 }}>Close tab</button>}
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={queryClient}>
    <Provider store={store}>
      <ThemeProvider>
        <MemoryRouter>
          <Harness />
        </MemoryRouter>
      </ThemeProvider>
    </Provider>
  </QueryClientProvider>,
)
