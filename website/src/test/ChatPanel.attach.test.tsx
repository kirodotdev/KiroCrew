/**
 * The app SDK ChatPanel's `attachRef` (App Kit seam level 122): filled while the panel's
 * chat is on screen, it hands files to the intake of the chat page this panel mounts;
 * it is empty while the session opens, when it is gone and
 * after the panel left. ChatPage is stubbed; `ChatPanel.hide.test.tsx` checks the real
 * page's composer.
 */
import { createRef } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { addSlotOptimistic } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import ChatPanel from '../app-sdk/ChatPanel'

const taken = vi.hoisted(() => ({ calls: [] as string[][] }))
vi.mock('../pages/ChatPage', async () => {
  const { useCallback } = await import('react')
  const { usePanelFileIntake } = await import('../app-sdk/chatPanelAttachContext')
  function ChatPageStub() {
    usePanelFileIntake(useCallback((files: File[]) => { taken.calls.push(files.map(f => f.name)) }, []))
    return <div data-testid="chat-page">ChatPage</div>
  }
  return { default: ChatPageStub }
})

const goneSlots = vi.hoisted(() => new Set<string>())
const held = vi.hoisted(() => ({ release: null as null | (() => void), key: '' }))
const switchSlot = vi.hoisted(() => vi.fn((key: string) => (dispatch: (a: unknown) => void) => {
  if (goneSlots.has(key)) return { unwrap: () => Promise.reject({ status: 404, message: 'not found' }) }
  if (held.key === key) {
    return { unwrap: () => new Promise<void>(resolve => { held.release = () => { dispatch({ type: 'chat/setActiveSlot', payload: key }); resolve() } }) }
  }
  dispatch({ type: 'chat/setActiveSlot', payload: key })
  return { unwrap: () => Promise.resolve() }
}))
vi.mock('../store/chatSlice', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  switchSlot,
}))

type Attach = (files: readonly File[]) => void
const file = (name: string) => new File(['x'], name, { type: 'image/png' })

function storeWith(...keys: string[]) {
  const store = createTestStore()
  act(() => {
    for (const key of ['zzq-other', ...keys]) store.dispatch(addSlotOptimistic({ key, title: key, messages: 0, running: false } as ChatSlot))
    store.dispatch({ type: 'chat/setActiveSlot', payload: 'zzq-other' })
  })
  return store
}

beforeEach(() => {
  taken.calls = []
  goneSlots.clear()
  held.key = ''
  held.release = null
  switchSlot.mockClear()
})

describe('ChatPanel attachRef', () => {
  it('hands files to the chat page it mounts, and only files', async () => {
    const ref = createRef<Attach>() as { current: Attach | null }
    const { unmount } = renderWithProviders(<ChatPanel slotKey="app-one" attachRef={ref} />, { store: storeWith('app-one') })
    await screen.findByTestId('chat-page')
    await waitFor(() => expect(ref.current).not.toBeNull())
    ref.current!([file('capture.png'), 'not a file' as unknown as File])
    ref.current!([])
    expect(taken.calls).toEqual([['capture.png']])
    unmount()
    expect(ref.current).toBeNull()
  })

  it('is empty until the session is on screen', async () => {
    held.key = 'app-one'
    const ref = createRef<Attach>() as { current: Attach | null }
    renderWithProviders(<ChatPanel slotKey="app-one" attachRef={ref} />, { store: storeWith('app-one') })
    await waitFor(() => expect(held.release).not.toBeNull())
    expect(ref.current).toBeNull()
    await act(async () => { held.release!() })
    await waitFor(() => expect(ref.current).not.toBeNull())
  })

  it('stays empty for a session that is gone', async () => {
    goneSlots.add('app-one')
    const ref = createRef<Attach>() as { current: Attach | null }
    renderWithProviders(<ChatPanel slotKey="app-one" attachRef={ref} />, { store: storeWith('app-one') })
    await waitFor(() => expect(switchSlot).toHaveBeenCalled())
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    expect(ref.current).toBeNull()
  })
})
