/**
 * Capture entry: the empty chat's WelcomeView heading at a pinned local hour.
 *
 * The heading draws one greeting at random from `welcomeGreetingKeys(hour)`.
 * Here the random pick is pinned to the LAST entry, which is the time-of-day
 * greeting whenever the hour has one, so at 02:00 the frame shows the neutral
 * greeting that now replaces "good morning", and at 08:00 it still shows
 * "good morning". Only the fetch boundary is stubbed; the REAL WelcomeView,
 * theme provider and i18n catalogs render.
 *
 * Query string: ?hour=0-23 (default 2) &lang=de|ja|en|... (default de) &theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store } from '../src/store'
import WelcomeView from '../src/components/WelcomeView'

const params = new URLSearchParams(location.search)
const hour = Number(params.get('hour') ?? '2')
initI18n(params.get('lang') ?? 'de')

const theme = params.get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

Date.prototype.getHours = () => hour
Math.random = () => 0.99

const realFetch = window.fetch.bind(window)
window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  return Promise.resolve(new Response(JSON.stringify({ suggestions: [] }), {
    status: 200, headers: { 'Content-Type': 'application/json' },
  }))
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <Provider store={store}>
      <ThemeProvider>
        <MemoryRouter>
          <div style={{ height: '100vh' }} className="bg-bg text-text" data-capture-root>
            <WelcomeView setInput={() => {}} />
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </Provider>
  </QueryClientProvider>,
)
