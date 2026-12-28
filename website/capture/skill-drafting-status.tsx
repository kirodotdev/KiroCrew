/** Capture: one surface while finished sessions are checked for skills. `?scene=` bell, bell-failed, page, page-failed, tab, tab-loading, tab-checked (after a check, setting on), tab-names (two skills) or tab-failed (as on a phone). */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import NotificationFeed from '../src/components/notifications/NotificationFeed'
import SkillDraftingStatus from '../src/components/SkillDraftingStatus'
import SkillsTab from '../src/pages/overview/SkillsTab'
import '../src/index.css'

const [surface, state] = (new URLSearchParams(location.search).get('scene') ?? 'bell').split('-')
initI18n('en')
window.fetch = async input => /\/api\/skills$/.test(String(input)) ? (state === 'loading' ? new Promise<Response>(() => {}) : Response.json(state === 'names' ? ['über-uns', 'naïve_bayes'].map(name => ({ key: name, name, description: '', source: 'kirocrew', loaded_by_agents: [] })) : [])) : state === 'failed' && /\/pending$/.test(String(input)) ? Response.json({ error: 'The gateway did not answer' }, { status: 503 }) : Response.json({ pending: [], drafting: state !== 'checked', last_check: { at: 1798259640, found: false }, clusters: [], notifications: [] })
createRoot(document.getElementById('root')!).render(<Provider store={store}><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter>
  <div data-capture-root style={{ background: 'var(--bg)', padding: 16 }}>{surface === 'tab' ? <><SkillDraftingStatus reportsFailure={state === 'failed'} className="mb-2" showsLast={state === 'checked'} /><SkillsTab checkHours={state === 'checked' ? 3 : undefined} /></> : <NotificationFeed variant={surface === 'page' ? 'panel' : 'mac'} selectedTs={null} onSelect={() => {}} />}</div>
</MemoryRouter></QueryClientProvider></Provider>)
