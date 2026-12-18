import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { createElement, type MutableRefObject, type ReactNode } from 'react'
import { Provider } from 'react-redux'

import { store } from '../store'
import { useBusyTurnControls } from '../pages/chat/page/busyTurnControls'
import { __resetForTests, loadDrafts } from '../utils/chatDrafts'
import type { ComposerDraftStores } from '../pages/chat/page/composerDrafts'
import type { ComposerStaging } from '../pages/chat/page/composerStaging'

// A question card's answer that the server rejects with a 404 is handed back
// through `keepQuestionAnswer`, which PendingQuestionCard calls when the POST
// settles. The press happened in one chat; the rejection can land after the
// user has opened another one. The text belongs in the chat it was typed in.

const ref = <T,>(current: T) => ({ current }) as MutableRefObject<T>

function setup() {
  const setInput = vi.fn()
  const saveDrafts = vi.fn()
  const dispatch = vi.fn()
  const drafts = ref<Record<string, string>>({})
  const activeSlotRef = ref<string | null>('chat-a')
  const composerSlotRef = ref<string | null>('chat-a')
  const { result } = renderHook(() => useBusyTurnControls({
    activeSlot: 'chat-a',
    currentSlot: undefined,
    connected: true,
    activeSlotRef,
    slotRunning: true,
    messages: [],
    transcriptAuthoritative: true,
    send: vi.fn(async () => true),
    steerMutation: { mutate: vi.fn(), mutateAsync: vi.fn() },
    messageQuote: { consume: () => ({ quote: null }), recoverInto: (t: string) => t } as never,
    composerRef: ref(null),
    composerSlotRef,
    composerMountedRef: ref(true),
    forkUnavailable: false,
    inputRef: ref(''),
    setInput,
    stores: { drafts, fileDrafts: ref({}), pasteDrafts: ref({}), sessionRefDrafts: ref({}), saveDrafts } as unknown as ComposerDraftStores,
    staging: { pendingFilesRef: ref([]), pasteBlocksRef: ref([]), pendingSessionsRef: ref([]), pickedFileTokens: ref({}) } as unknown as ComposerStaging,
    pendingQuestion: undefined as never,
    softStopAtMapRef: ref(new Map<string, number>()),
    dispatch: dispatch as never,
  }), { wrapper: ({ children }: { children: ReactNode }) => createElement(Provider, { store }, children) })
  return { result, setInput, saveDrafts, dispatch, drafts, activeSlotRef, composerSlotRef }
}

describe('a rejected question answer handed back after the chat changed', () => {
  beforeEach(() => { localStorage.clear(); __resetForTests() })

  it('does not write the answer into the composer of the chat now on screen', () => {
    const h = setup()
    // The keepQuestionAnswer of the render the card was answered in.
    const keep = h.result.current.keepQuestionAnswer
    h.activeSlotRef.current = 'chat-b'
    h.composerSlotRef.current = 'chat-b'
    keep('use the blue one', [{ question: 'Which colour?' }])
    expect(h.setInput).not.toHaveBeenCalled()
  })

  it('keeps the answer in the draft of the chat it was given in', () => {
    const h = setup()
    const keep = h.result.current.keepQuestionAnswer
    h.activeSlotRef.current = 'chat-b'
    h.composerSlotRef.current = 'chat-b'
    keep('use the blue one', [{ question: 'Which colour?' }])
    expect(loadDrafts()['chat-a']).toBe('use the blue one')
    expect(loadDrafts()['chat-b']).toBeUndefined()
  })

  it('still puts the answer in the composer while its chat is on screen', () => {
    const h = setup()
    h.result.current.keepQuestionAnswer('use the blue one', [{ question: 'Which colour?' }])
    expect(h.setInput).toHaveBeenCalledTimes(1)
    const update = h.setInput.mock.calls[0][0] as (prev: string) => string
    expect(update('')).toBe('use the blue one')
    expect(update('typed')).toBe('typed\nuse the blue one')
    expect(loadDrafts()['chat-a']).toBeUndefined()
  })
})
