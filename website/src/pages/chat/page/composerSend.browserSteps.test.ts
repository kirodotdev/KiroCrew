import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'

const captureBrowserStepsAtSend = vi.hoisted(() => vi.fn((_slot: string, _send: string) => 0))
vi.mock('../../../lib/resolveAskAfterSend', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/resolveAskAfterSend')>()),
  captureBrowserStepsAtSend,
}))

import { useComposerSend } from './composerSend'
import { useComposerDraftStores } from './composerDrafts'

/**
 * Which composer sends may end a browser step waiting on the chat's live view.
 *
 * Each kind of composer send names itself to the one table
 * (`lib/stepEndingSends`): a typed send, an app's text, a card's Start and an
 * armed auto-send. The table's own test holds each kind's answer.
 */

const SLOT = 'chat-1'
const ref = <T,>(current: T) => ({ current })

const mountSend = () => {
  let send: ReturnType<typeof useComposerSend>['send'] = null!
  renderHook(() => {
    const stores = useComposerDraftStores()
    send = useComposerSend({
      connected: true, activeSlot: SLOT, slots: [], dispatch: vi.fn(), slotRunning: false, autoFollowAllowed: () => false, scrollBottom: vi.fn(),
      drafts: stores.drafts, fileDrafts: stores.fileDrafts, pasteDrafts: stores.pasteDrafts, sessionRefDrafts: stores.sessionRefDrafts,
      saveDrafts: stores.saveDrafts,
      composerSlotRef: ref<string | null>(SLOT), composerMountedRef: ref(true), activeSlotRef: ref<string | null>(SLOT),
      inputRef: ref(''), pendingSessionsRef: ref([]), pendingFilesRef: ref([]), composerRef: ref(null), widgetPrefillRef: ref(null),
      messageQuote: { recoverInto: (text: string) => text, consume: () => ({ quote: null }), restage: vi.fn() },
      setInput: vi.fn(), installPasteBlocks: vi.fn(), setPendingSessions: vi.fn(), readPasteBlocks: () => [],
      mergeSlotTokens: vi.fn(), knowledgeFetchRef: ref({ clearResults: vi.fn(), inject: vi.fn(), pendingKnowledge: null }),
    } as never).send
  })
  return send
}

/** Start a send and stop watching it once it has read what it may answer. */
const start = (send: ReturnType<typeof mountSend>, ...args: Parameters<ReturnType<typeof mountSend>>) => {
  void send(...args).catch(() => undefined)
}

describe('a composer send and the browser steps waiting on its chat', () => {
  afterEach(() => { captureBrowserStepsAtSend.mockClear() })

  it('names each kind of composer send to the one table', () => {
    const send = mountSend()
    start(send, 'typed', SLOT)
    start(send, 'from an app', SLOT, undefined, true, false)
    start(send, 'start', SLOT, undefined, true, false, vi.fn())
    start(send, 'from a link', SLOT, undefined, false, false, undefined, undefined, undefined, undefined, true)
    expect(captureBrowserStepsAtSend.mock.calls).toEqual([
      [SLOT, 'composer'], [SLOT, 'app_text'], [SLOT, 'card_start'], [SLOT, 'armed_auto_send'],
    ])
  })
})
