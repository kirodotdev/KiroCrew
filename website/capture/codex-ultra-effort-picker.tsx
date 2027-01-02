/**
 * Evidence for #63765: Codex model rows with an effort level Crew does not name.
 *
 * codex-acp advertises one `<model>[<effort>]` id per level Codex reports for a
 * model. This page feeds that list through the REAL pair-id grouping
 * (`shouldSeparateModelEffort` + `filterInteractiveModels`) into the REAL
 * ModelEffortDropdown, with the effort slider offering the levels the session
 * advertises for gpt-6.3-astra, `ultra` included.
 *
 *   ?theme=dark|light
 */
import { useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import ModelEffortDropdown from '../src/components/ModelEffortDropdown'
import { filterInteractiveModels, shouldSeparateModelEffort } from '../src/hooks/useInteractiveModels'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
initI18n(params.get('lang') || 'en')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const ASTRA_LEVELS = ['low', 'medium', 'high', 'xhigh', 'max', 'ultra']
const ADVERTISED = [
  ...ASTRA_LEVELS.map(level => ({ name: `us.openai.gpt-6.3-astra[${level}]` })),
  ...['low', 'medium', 'high'].map(level => ({ name: `us.openai.gpt-6.3-sol[${level}]` })),
]
const MODELS = filterInteractiveModels(ADVERTISED, [], [], shouldSeparateModelEffort(true, ADVERTISED))

function Scene() {
  const [filter, setFilter] = useState('')
  const dropdownRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  return (
    <div data-capture-root className="bg-bg text-text" style={{ width: 420, height: 640 }}>
      <ModelEffortDropdown
        anchorRect={new DOMRect(280, 600, 120, 24)}
        dropdownRef={dropdownRef}
        inputRef={inputRef}
        models={MODELS}
        activeModel="us.openai.gpt-6.3-astra"
        onSelectModel={() => {}}
        filter={filter}
        setFilter={setFilter}
        onClose={() => {}}
        hasEffort
        slot="capture-slot"
        currentEffort="ultra"
        effortLevelsOverride={ASTRA_LEVELS}
        onListKeyDown={() => {}}
      />
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <Scene />
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
