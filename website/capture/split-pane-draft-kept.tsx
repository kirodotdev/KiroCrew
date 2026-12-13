/**
 * Isolated capture entry for Split View's draft hand-off: a chat whose page
 * composer holds an unsent draft opens into a split pane, and the pane's
 * composer shows that draft.
 *
 * Mounts the REAL ChatPane behind the page's `useSplitDraftHandoff`, against
 * the real stylesheet, theme tokens and live i18n catalog. API responses come
 * from the capture script's route interception (gateway-free).
 *
 * Scenes via query string: ?theme=dark|light.
 */
import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import ChatPane from '../src/components/ChatPane'
import { createComposerDraftStore } from '../src/chat-core/composer/draftStore'
import { initI18n } from '../src/i18n/all'
import { useComposerDraftStores } from '../src/pages/chat/page/composerDrafts'
import { useSplitDraftHandoff } from '../src/pages/chat/page/splitDraftHandoff'
import { store } from '../src/store'
import { sseSlots } from '../src/store/dashboardSlice'
import { hydrateSlotMessages } from '../src/store/chatSlice'
import type { PasteBlock } from '../src/utils/pasteTokens'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const SLOT = 'chat-1-split-draft'

store.dispatch(sseSlots([{ key: SLOT, title: 'first test message', messages: 1, running: false }] as never))
store.dispatch(
  hydrateSlotMessages({
    slot: SLOT,
    messages: [{ role: 'user', content: 'first test message', ts: '2026-11-30T00:00:00Z' }],
    hasMore: false,
    total: 1,
    running: false,
  } as never),
)

/** The page's side of the hand-off: its composer holds the unsent draft, then split view opens. */
function SplitHost() {
  const stores = useComposerDraftStores()
  const composerDraft = useRef(createComposerDraftStore('teh recieve')).current
  const composerSlotRef = useRef<string | null>(SLOT)
  const stagedNowRef = useRef({ files: [] as string[], pastes: [] as PasteBlock[] })
  const [splitOn, setSplitOn] = useState(false)
  useEffect(() => { setSplitOn(true) }, [])
  useSplitDraftHandoff({
    splitOn, ownsSplit: true, composerSlotRef, composerDraft, stores, stagedNowRef,
    setPendingFiles: () => {}, setPasteBlocks: () => {},
  })
  return splitOn ? <ChatPane slotKey={SLOT} frameless /> : null
}

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

async function main() {
  await initI18n()
  createRoot(document.getElementById('root')!).render(
    <Provider store={store}>
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <div className="h-screen bg-bg text-text" data-capture-root>
            <SplitHost />
          </div>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

main()
