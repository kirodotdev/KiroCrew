/** Capture: the line on a guide whose press the gateway refused, because the guide had moved on. */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NavigationLeaveGuardProvider } from '../src/components/NavigationLeaveGuard'
import { GuideProvider } from '../src/guide/GuideContext'
import GuideLayer from '../src/guide/GuideLayer'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { setActiveSlot } from '../src/store/chatSlice'
import '../src/api/client'
import '../src/index.css'

const GUIDE = {
  guide_id: 'g1', slot_key: 'slot-A', status: 'active', revision: 5, owner_tab: 'other', action_index: 0, step_index: 0, expires_at: null, lease_expires_at: null,
  actions: [{ id: 'crewmate.create', params: { name: 'Helper', goal: 'Keep my notes in order' } }], reason: 'You asked for a Bot.',
}
window.fetch = async input => (String(input).includes('/api/guide/claim')
  ? Response.json({ error: 'the guide changed; reload it', code: 'stale_revision' }, { status: 409 })
  : Response.json(String(input).includes('/api/guide/pending') ? { guides: [GUIDE] } : {}))
const press = () => { const button = document.querySelector<HTMLElement>('[data-testid=guide-take-over]'); if (button) button.click(); else setTimeout(press, 50) }
press()
initI18n('en')
store.dispatch(setActiveSlot('slot-A'))
createRoot(document.getElementById('root')!).render(
  <Provider store={store}><QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/chat/slot-A']}><NavigationLeaveGuardProvider>
    <GuideProvider><div data-capture-root className="min-h-screen bg-bg text-text" /><GuideLayer /></GuideProvider>
  </NavigationLeaveGuardProvider></MemoryRouter></QueryClientProvider></Provider>,
)
