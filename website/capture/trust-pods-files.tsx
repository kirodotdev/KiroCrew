/** The REAL trust prompt and held-back line for an app that declares `permissions.pods`,
 *  with the sentence that says what the pod's code can reach. `?lang=` picks the language. */
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import TrustAppModal from '../src/components/appstore/TrustAppModal'
import { trustGrants } from '../src/components/appstore/trustGrants'
import { PodsStaged } from '../src/pages/AppDetailGrantBoxes'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', 'kiro-dark')
await initI18n(params.get('lang') || 'en')

const app = {
  name: 'pod-app', displayName: 'Pod App', origin: 'registry' as const,
  trustRepository: 'https://git.example.test/org/pod-app', retryInstalls: true,
  ...trustGrants({ pods: true }),
}
createRoot(document.getElementById('root')!).render(
  <MemoryRouter>
    <div data-capture-root className="min-h-screen bg-bg text-text p-8">
      {params.get('view') === 'staged'
        ? <div className="max-w-[720px] rounded-lg border border-border bg-card p-4"><PodsStaged /></div>
        : <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />}
    </div>
  </MemoryRouter>,
)
