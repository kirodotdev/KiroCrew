/**
 * The live worker rows are read off the slot store without costing the chat page
 * an extra render when another session's row is written. ChatPage reads the slot
 * list, reconciles the open chat's running state in a passive effect
 * (`composerSend`) and then calls `useCrewRoot`, which reads these rows. A store
 * dispatch from that earlier effect lands before this hook's selector has
 * recorded the new list, so a selector over the whole list reads as changed and
 * React renders the page once more for nothing.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render } from '@testing-library/react'
import { useEffect } from 'react'
import { Provider } from 'react-redux'
import { createTestStore } from '../../../test/helpers'
import { useAppDispatch, useAppSelector } from '../../../store'
import { syncSlotRunningFromServer } from '../../../store/chatSlice'
import { sseSlotPatch } from '../../../store/dashboardSlice'
import type { ChatSlot } from '../../../types'

vi.mock('../../../api/client', () => ({ api: { crewWorkers: vi.fn().mockResolvedValue({ root: 'root', workers: [] }) } }))

import { useLiveCrewWorkers } from './CrewWorkerList'

const WRITES = 20

function slotsOf(n: number, openRoot: string): ChatSlot[] {
  return [
    { key: 'open', title: 'Open chat', running: false, ...(openRoot ? { crew_root: openRoot } : {}) },
    { key: 'root', title: 'Lead', crew_mode_root: true, running: false },
    ...Array.from({ length: n - 2 }, (_, i) => ({ key: `s${i}`, title: `Session ${i}`, running: false })),
  ] as unknown as ChatSlot[]
}

let renders = 0
let workers: string[] = []

/** ChatPage's order: the list read, the running-state reconcile, the crew rows. */
function Page({ root }: { root: string }) {
  renders++
  const slots = useAppSelector(s => s.dashboard.slots)
  const dispatch = useAppDispatch()
  useEffect(() => {
    const s = slots.find(r => r.key === 'open')
    if (s) dispatch(syncSlotRunningFromServer({ slot: s.key, running: s.running, stopping: false }))
  }, [slots, dispatch])
  workers = useLiveCrewWorkers(root).map(w => w.key)
  return null
}

afterEach(() => { cleanup(); renders = 0; workers = [] })

describe('useLiveCrewWorkers and other sessions\' row writes', () => {
  it.each([
    ['a plain chat', 20, ''],
    ['a plain chat', 60, ''],
    ['a crew worker\'s chat', 60, 'root'],
  ])('%s renders once per write to another session (%i sessions)', async (_label, n, root) => {
    const store = createTestStore({ dashboard: { slots: slotsOf(n, root) }, chat: { activeSlot: 'open' } } as never)
    render(<Provider store={store}><Page root={root} /></Provider>)
    const before = renders
    for (let i = 0; i < WRITES; i++) {
      await act(async () => { store.dispatch(sseSlotPatch({ slots: [{ key: 's0', running: i % 2 === 0, last_message: `m${i}` } as never] })) })
    }
    expect(renders - before).toBe(WRITES)
    expect(workers).toEqual(root ? ['open'] : [])
  })

  it('still renders when one of the root\'s own rows changes', async () => {
    const store = createTestStore({ dashboard: { slots: slotsOf(20, 'root') }, chat: { activeSlot: 'open' } } as never)
    render(<Provider store={store}><Page root="root" /></Provider>)
    await act(async () => { store.dispatch(sseSlotPatch({ slots: [{ key: 's1', crew_root: 'root' } as never] })) })
    expect(workers).toEqual(['open', 's1'])
  })
})
