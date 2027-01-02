/** The REAL Customize step 2 of 2 as a reload draws it: first run had reached
 *  the step with "Developer" and "I write code" picked, and nothing is saved in
 *  config yet. `?theme=light` for light, `?config=fail` for a failed config read
 *  with only the role picked before the reload. `?scene=tip` for the tour's first
 *  popover instead, after the page opened /artifacts from under it. */
import { useEffect, useRef } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom'
import { store } from '../src/store'
import { ThemeProvider } from '../src/hooks/useTheme'
import { api } from '../src/api/client'
import OnboardingFlow from '../src/components/OnboardingFlow'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const mode = new URLSearchParams(location.search).get('theme') === 'light' ? 'light' : 'dark'
const configFails = location.search.includes('config=fail')
const tipScene = location.search.includes('scene=tip')
// The page's own in-memory store, so opening it leaves this browser's theme and
// onboarding state alone.
const kept = new Map<string, string>()
const pageStore: Storage = {
  get length() { return kept.size },
  key: i => [...kept.keys()][i] ?? null,
  getItem: k => kept.get(k) ?? null,
  setItem: (k, v) => { kept.set(k, String(v)) },
  removeItem: k => { kept.delete(k) },
  clear: () => { kept.clear() },
}
Object.defineProperty(window, 'localStorage', { configurable: true, value: pageStore })
Object.defineProperty(window, 'sessionStorage', { configurable: true, value: pageStore })
localStorage.setItem('mc-theme', mode)
localStorage.setItem('mc-color-theme', 'kiro')
localStorage.setItem('mc-onboarding-step', tipScene ? '3' : '2')
sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'developer', tech: configFails ? undefined : 'codes' }))
document.documentElement.setAttribute('data-theme', mode === 'light' ? 'kiro-light' : 'kiro-dark')
initI18n('en')

api.kirocrewConfig = async () => (configFails ? await Promise.reject(new Error('unreadable')) : { dashboard: { user_role: '', user_technical_level: '' } }) as Awaited<ReturnType<typeof api.kirocrewConfig>>
api.themeBoot = async () => ({ mode, color: 'kiro', onboarded: false }) as Awaited<ReturnType<typeof api.themeBoot>>
api.themes = async () => ({ themes: [] })
// The buttons work here, so the two writes they reach stay off a live gateway.
api.patchConfig = async () => ({}) as Awaited<ReturnType<typeof api.patchConfig>>
api.updateThemeConfig = async () => ({}) as Awaited<ReturnType<typeof api.updateThemeConfig>>

/** Names the open page, and opens /artifacts once when the popover opens its own. */
function PageBesideTip() {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const pressed = useRef(false)
  useEffect(() => {
    if (pathname !== '/schedule' || pressed.current) return
    pressed.current = true
    navigate('/artifacts')
  }, [pathname, navigate])
  return <p className="p-4">{`Open page: ${pathname}`}</p>
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <MemoryRouter initialEntries={['/']}>
          <div data-capture-root className="h-screen bg-bg text-text">
            {tipScene && <PageBesideTip />}
            <OnboardingFlow initialOpen onComplete={() => {}} />
          </div>
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
