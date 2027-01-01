/**
 * Isolated capture entry for the Bot editor's Focus section.
 *
 * Mounts the REAL CrewSoulCard against the real stylesheet, theme tokens and
 * i18n catalog, with the roster and Focus reads replaced by fixtures on the same
 * `api` methods the card calls (no gateway, no host data). The Focus read answers
 * every field either side of the switch change reads, so the same entry renders
 * a base and a head build.
 *
 * Query string:
 *   ?state=empty|on-default|on-text|off-text   no Focus saved (default); the
 *                    switch on with no text; on with the Bot's own text; off
 *                    with the Bot's own text
 *   &theme=dark|light
 *   &lang=<locale>   any shipped locale, e.g. zh-CN
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import CrewSoulCard from '../src/components/crew/CrewSoulCard'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.dataset.theme = theme
document.documentElement.classList.toggle('dark', theme === 'dark')

const DEFAULT_FOCUS = [
  'This is how you work for the owner.',
  "- The owner's outcome is the point, not the letter of the task.",
  "- The owner's attention is the scarcest thing you spend: spend it on facts, never on filler.",
  '- Prefer a better route over the first plan, even when nothing has failed. Better means faster or simpler for the same result.',
  "- The owner's goal and its bar are frozen. Only the owner moves them.",
  '- Simple is elegant: the simplest thing that fully works beats a clever one.',
  '- Hold opinions, backed by evidence. When the owner is wrong, say so once; the owner decides.',
].join('\n')

const stub = api as unknown as Record<string, unknown>
stub.members = async () => ({ members: [{ name: 'pixel', slug: 'pixel' }] })
const state = params.get('state') || 'empty'
const OWN = 'Cares most about open risks. Prefers the simple fix to the clever one.'
stub.memberSoul = async () => ({
  soul: state === 'on-text' || state === 'off-text' ? OWN : '',
  voice: false,
  enabled: state === 'empty' ? null : state !== 'off-text',
  enabled_default: true,
  default_soul: DEFAULT_FOCUS,
  max_chars: 4000,
})
stub.saveMemberSoul = async () => ({ ok: true })

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

await initI18n(params.get('lang') || 'en')

createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <div data-capture-root className="bg-bg text-text min-h-screen px-4 py-5 sm:p-8">
      <CrewSoulCard member="pixel" />
    </div>
  </QueryClientProvider>,
)
