import { describe, it, expect, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { renderHook, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ALL_UNAVAILABLE } from '../api/sharedCrewUi'
import { useDraftReport, useEmbedDraftPresence } from './draftReport'
import { keepDraft, onSharedCrewSocketOpen, releaseKeptDrafts, setSharedCrewSender, sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'

let frames: Array<Record<string, unknown>> = []
const listen = () => { frames = []; setSharedCrewSender(p => frames.push(p as Record<string, unknown>)) }
const kept = (session_key: string, draft: 'open' | 'empty') => ({ type: 'shared_crew.kept_draft', session_key, draft })

afterEach(() => setSharedCrewSender(null))

describe('kept drafts on the socket', () => {
  it('sends only the first hold and the last release of a session', () => {
    listen()
    const a = {}
    const b = {}
    keepDraft(a, 's1', true)
    keepDraft(b, 's1', true)
    keepDraft(a, 's1', true)
    keepDraft(a, 's1', false)
    expect(frames).toEqual([kept('s1', 'open')])
    keepDraft(b, 's1', false)
    keepDraft(b, 's1', false)
    expect(frames).toEqual([kept('s1', 'open'), kept('s1', 'empty')])
  })

  it('sends every held session again when the socket reopens', () => {
    listen()
    const holder = {}
    keepDraft(holder, 's1', true)
    keepDraft(holder, 's2', true)
    frames = []
    onSharedCrewSocketOpen(new QueryClient())
    expect(frames).toEqual([kept('s1', 'open'), kept('s2', 'open')])
    releaseKeptDrafts(holder)
  })

  it('a hold made with no socket is sent once one opens', () => {
    const holder = {}
    keepDraft(holder, 's1', true)
    listen()
    onSharedCrewSocketOpen(new QueryClient())
    expect(frames).toEqual([kept('s1', 'open')])
    releaseKeptDrafts(holder)
  })

  it('releasing a holder leaves another holder\'s sessions held', () => {
    listen()
    const a = {}
    const b = {}
    keepDraft(a, 's1', true)
    keepDraft(a, 's2', true)
    keepDraft(b, 's2', true)
    releaseKeptDrafts(a)
    expect(frames.at(-1)).toEqual(kept('s1', 'empty'))
    expect(frames.filter(f => f.session_key === 's2')).toEqual([kept('s2', 'open')])
    releaseKeptDrafts(b)
    expect(frames.at(-1)).toEqual(kept('s2', 'empty'))
  })
})

describe('useEmbedDraftPresence', () => {
  it('a slot switch releases the old slot and does not hold the restored draft', () => {
    listen()
    const client = new QueryClient()
    client.setQueryData(sharedCrewKeys.capabilities, { ...ALL_UNAVAILABLE, presence: 'available' })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const { result, rerender, unmount } = renderHook(
      ({ slot, draft }) => useEmbedDraftPresence(slot, true, draft),
      { wrapper, initialProps: { slot: 'a', draft: 'typed' } },
    )
    act(() => result.current())
    expect(frames).toEqual([kept('a', 'open')])
    rerender({ slot: 'b', draft: 'restored' })
    expect(frames).toEqual([kept('a', 'open'), kept('a', 'empty')])
    unmount()
  })
})

describe('useDraftReport', () => {
  it('holds and clears sessions, and clears what it held on unmount', () => {
    listen()
    const { result, unmount } = renderHook(() => useDraftReport())
    act(() => {
      result.current('s1', true)
      result.current('s2', true)
      result.current('s1', false)
    })
    expect(frames).toEqual([kept('s1', 'open'), kept('s2', 'open'), kept('s1', 'empty')])
    unmount()
    expect(frames.at(-1)).toEqual(kept('s2', 'empty'))
  })
})
