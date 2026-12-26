/**
 * Isolated capture entry for the session tab strip's all-tabs menu, which
 * closes every tab but the active and pinned ones.
 *
 * Mounts the REAL SessionTabStrip over dummy sessions against the real
 * stylesheet. The capture script opens the chevron menu, picks the close row,
 * and shoots the strip before and after.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer, { sseConnected } from '../src/store/dashboardSlice'
import { initI18n } from '../src/i18n/all'
import SessionTabStrip from '../src/components/SessionTabStrip'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

await initI18n()

const SLOTS = [
  { key: 'chat-1', title: 'Release checklist' },
  { key: 'chat-2', title: 'Design review notes' },
  { key: 'chat-3', title: 'Flaky test triage' },
  { key: 'chat-4', title: 'Onboarding doc draft' },
  { key: 'chat-5', title: 'Perf budget follow-up' },
  { key: 'chat-6', title: 'Weekly status summary' },
  { key: 'chat-7', title: 'Sidebar filter bug' },
]

const base = dashboardReducer(undefined, { type: '@@capture/init' })
const store = configureStore({
  reducer: { dashboard: dashboardReducer },
  preloadedState: { dashboard: { ...base, slots: SLOTS as unknown as typeof base.slots, unreadSlots: ['chat-5'] } },
})
store.dispatch(sseConnected())

function Strip() {
  const [tabs, setTabs] = useState(SLOTS.map(s => s.key))
  const [pinned, setPinned] = useState(['chat-1'])
  const [active, setActive] = useState('chat-3')
  return (
    <div className="bg-bg text-text border-b border-border" style={{ width: 760 }} data-capture-root>
      <SessionTabStrip
        tabs={tabs}
        pinned={pinned}
        activeKey={active}
        onSelect={setActive}
        onClose={key => setTabs(t => t.filter(k => k !== key))}
        onCloseOthers={() => setTabs(t => t.filter(k => k === active || pinned.includes(k)))}
        onReorder={setTabs}
        onTogglePin={key => setPinned(p => (p.includes(key) ? p.filter(k => k !== key) : [...p, key]))}
      />
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <div className="bg-bg p-4" style={{ minHeight: 460 }}>
      <Strip />
    </div>
  </Provider>,
)
