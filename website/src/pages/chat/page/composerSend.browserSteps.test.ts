import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'

const captureBrowserStepsAtSend = vi.hoisted(() => vi.fn(() => 0))
vi.mock('../../../lib/resolveAskAfterSend', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/resolveAskAfterSend')>()),
  captureBrowserStepsAtSend,
}))

import { useComposerSend } from './composerSend'
import { useComposerDraftStores } from './composerDrafts'

/**
 * Which composer sends may end a browser step waiting on the chat's live view.
 *
 * An app's text launched into the chat does not end one: it is not the person's
 * answer, as it does not answer a pending question card. An isolated send that
 * reports its own failure is a person's press, so it does.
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
      inputRef: ref(''), pendingSessionsRef: ref([]), messageQuote: { recoverInto: (text: string) => text },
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

  it('leaves them alone for an app\'s text launched into the chat', () => {
    start(mountSend(), 'from an app', SLOT, undefined, true, false)
    expect(captureBrowserStepsAtSend).not.toHaveBeenCalled()
  })

  it('reads them for an isolated press that reports its own failure', () => {
    start(mountSend(), 'start', SLOT, undefined, true, false, vi.fn())
    expect(captureBrowserStepsAtSend).toHaveBeenCalledWith(SLOT)
  })
})
