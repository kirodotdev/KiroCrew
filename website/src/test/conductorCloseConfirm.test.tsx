/**
 * Closing a conductor that still has open workers asks once.
 *
 * The person closing a conductor (a conductor mode root or a Bot thread) closes
 * the open sessions in its tree too, server-side. Pinned here:
 * - the prompt names the number of workers the server's own close selection
 *   answers (`GET .../close-preview`), on every close path, whatever the
 *   "Confirm Before Closing Session" setting says; when that read fails it still
 *   asks, without a number;
 * - Close all runs the one close that already cascades; Cancel closes nothing;
 * - a conductor whose close takes no workers closes as before, with no prompt,
 *   and one with no stamped session is not even asked about; a worker that
 *   already closed (now a History row) is not stamped.
 */
import { describe, expect, it, vi, beforeEach, onTestFinished } from 'vitest'
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const chatConfig = vi.hoisted(() => ({ confirmCloseSession: false }))
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => chatConfig }))

// Thunk-shaped like the real `deleteSlot`, so `close` can read its outcome.
const deleteSlot = vi.hoisted(() => vi.fn((key: string) => async () => ({ type: 'cc31629/deleteSlot/fulfilled', payload: key })))
vi.mock('../store/chatSlice', async (importOriginal) => {
  const real = await importOriginal<Record<string, unknown> & { deleteSlot: { fulfilled: unknown; rejected: unknown } }>()
  return {
    ...real,
    deleteSlot: Object.assign(deleteSlot, { fulfilled: real.deleteSlot.fulfilled, rejected: real.deleteSlot.rejected }),
  }
})

import AppConfirmHost from '../components/AppConfirmHost'
import { api } from '../api/client'
import { store } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import { openWorkerCount } from '../lib/closeBusyGate'
import { closeConfirmPrompt, decideClosePrompt, workersLine } from '../lib/closeConfirmPrompt'
import { useSessionActions } from '../hooks/useSessionActions'
import { confirmText, stubAppConfirm } from './appConfirmStub'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

const COND = 'cc31629-cond'

const row = (key: string, patch: Partial<ChatSlot> = {}) => ({ key, messages: 1, running: false, ...patch }) as ChatSlot

/** A conductor mode root, two workers it dispatched (one nested under the
 *  other, both stamped with the root), and an unrelated chat. */
const CREW: ChatSlot[] = [
  row(COND, { crew_mode_root: true }),
  row('cc31629-w1', { crew_root: COND, running: true }),
  row('cc31629-w1-sub', { crew_root: COND }),
  row('cc31629-other'),
]

function stateWith(slots: ChatSlot[], chat: Record<string, unknown> = {}): RootState {
  return createTestStore({
    dashboard: { slots } as unknown as RootState['dashboard'],
    chat: { activeSlot: COND, slotHistory: [], ...chat } as unknown as RootState['chat'],
  }).getState()
}

describe('openWorkerCount', () => {
  it('counts every open session stamped with the conductor, at any depth', () => {
    expect(openWorkerCount(stateWith(CREW), COND)).toBe(2)
  })

  it('counts a Bot thread\'s sessions by their mate_root stamp', () => {
    const slots = [row(COND, { mode: 'member' }), row('m1', { mate_root: COND }), row('m2', { mate_root: COND })]
    expect(openWorkerCount(stateWith(slots), COND)).toBe(2)
  })

  it('does not count a worker that already closed: it is a History row, not a live slot', () => {
    const history = [{ key: 'cc31629-gone', title: 'Done worker', crew_root: COND }]
    const slots = CREW.filter(s => s.key !== 'cc31629-w1-sub')
    expect(openWorkerCount(stateWith(slots, { history }), COND)).toBe(1)
    expect(openWorkerCount(stateWith([row(COND, { crew_mode_root: true })], { history }), COND)).toBe(0)
  })

  it('is zero for a plain chat, for a worker, and for another conductor\'s workers', () => {
    const state = stateWith([...CREW, row('cond-2', { crew_mode_root: true }), row('w-of-2', { crew_root: 'cond-2' })])
    expect(openWorkerCount(state, 'cc31629-other')).toBe(0)
    expect(openWorkerCount(state, 'cc31629-w1')).toBe(0)
    expect(openWorkerCount(state, 'cond-2')).toBe(1)
  })
})

describe('closeConfirmPrompt for a conductor', () => {
  it('asks with the worker count and a Close all button, even with the setting off', () => {
    const opts = closeConfirmPrompt(stateWith(CREW), COND, { settingOn: false }, 2)
    expect(opts?.title).toBe('Close this session and its 2 workers?')
    expect(opts?.confirmLabel).toBe('Close all')
    expect(confirmText(opts!)).toContain('Its open workers close with it')
  })

  it('uses the singular for one worker', () => {
    const opts = closeConfirmPrompt(stateWith(CREW.slice(0, 2)), COND, { settingOn: false }, 1)
    expect(opts?.title).toBe('Close this session and its 1 worker?')
  })

  it('still asks on the ⌥⇧W alias, which otherwise skips the busy check', () => {
    expect(closeConfirmPrompt(stateWith(CREW), COND, { settingOn: false, checkBusy: false }, 2)?.title)
      .toBe('Close this session and its 2 workers?')
  })

  it('names live work in the conductor itself, without the setting line', () => {
    const slots = [row(COND, { crew_mode_root: true, running: true }), ...CREW.slice(1)]
    const text = confirmText(closeConfirmPrompt(stateWith(slots), COND, { settingOn: true }, 2)!)
    expect(text).toContain('It is still working on a reply.')
    expect(text).not.toContain('Settings')
  })

  it('names another person in a shared Crew who started the conductor, before its live work', () => {
    const creator = { id: 'relay:sam', kind: 'human', display: { name: 'Sam', login: '' } }
    const slots = [row(COND, { crew_mode_root: true, running: true, attribution: { creator, availability: 'recorded', created_at: 1 } } as unknown as Partial<ChatSlot>), ...CREW.slice(1)]
    const text = confirmText(closeConfirmPrompt(stateWith(slots), COND, { settingOn: false, viewerIds: ['relay:ana'] }, 2)!)
    const starter = 'Sam started this chat. Closing it closes it for everyone in this Crew.'
    expect(text).toContain(starter)
    expect(text.indexOf(starter)).toBeLessThan(text.indexOf('It is still working on a reply.'))
  })

  it('asks nothing when the server says the close takes no workers and the setting is off', () => {
    expect(closeConfirmPrompt(stateWith(CREW), COND, { settingOn: false }, 0)).toBeNull()
  })

  it('asks without a number when the server count could not be read', () => {
    const opts = closeConfirmPrompt(stateWith(CREW), COND, { settingOn: false }, null)
    expect(opts?.title).toBe('Close this session and its open workers?')
    expect(opts?.confirmLabel).toBe('Close all')
  })

  it('leaves a worker\'s own close on the ordinary prompt', () => {
    expect(closeConfirmPrompt(stateWith(CREW), 'cc31629-w1', { settingOn: false })?.title).toBe('Close this session?')
  })

  it('words the folder-cleanup row line with the count', () => {
    expect(workersLine(2)).toBe('It has 2 open workers, which close with it.')
    expect(workersLine(1)).toBe('It has 1 open worker, which closes with it.')
    expect(workersLine(null)).toBe('It has open workers, which close with it.')
  })
})

describe('closing a conductor through the session close path', () => {
  function harness() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>
        <Provider store={store}>{children}</Provider>
      </QueryClientProvider>
    )
    return renderHook(() => useSessionActions(), { wrapper })
  }

  const preview = () => vi.spyOn(api, 'chatSlotClosePreview')

  beforeEach(() => {
    vi.restoreAllMocks()
    deleteSlot.mockClear()
    chatConfig.confirmCloseSession = false
    store.dispatch(sseSlots([]))
  })

  it('shows the server\'s worker count; Close all sends the one close #30877 cascades', async () => {
    // Two rows are stamped, but the server's close takes one (the other is an
    // adopted tab it does not manage): the prompt says what the close does.
    const read = preview().mockResolvedValue({ workers: 1 })
    store.dispatch(sseSlots(CREW))
    render(<AppConfirmHost />)
    const { result } = harness()
    act(() => result.current.close(COND))
    const dialog = await screen.findByRole('dialog', { name: 'Close this session and its 1 worker?' })
    expect(read).toHaveBeenCalledWith(COND)
    expect(deleteSlot).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close all' }))
    await waitFor(() => expect(deleteSlot).toHaveBeenCalledTimes(1))
    // The server closes the workers with it; the client still sends one close.
    expect(deleteSlot).toHaveBeenCalledWith(COND)
  })

  it('Cancel closes nothing', async () => {
    preview().mockResolvedValue({ workers: 2 })
    store.dispatch(sseSlots(CREW))
    render(<AppConfirmHost />)
    const { result } = harness()
    act(() => result.current.close(COND))
    const dialog = await screen.findByRole('dialog', { name: 'Close this session and its 2 workers?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(deleteSlot).not.toHaveBeenCalled()
  })

  it('asks without a number when the preview cannot be read, rather than skipping the confirm', async () => {
    preview().mockRejectedValue(new Error('offline'))
    store.dispatch(sseSlots(CREW))
    render(<AppConfirmHost />)
    const { result } = harness()
    act(() => result.current.close(COND))
    const dialog = await screen.findByRole('dialog', { name: 'Close this session and its open workers?' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(deleteSlot).not.toHaveBeenCalled()
  })

  it('closes with no prompt when the server says the close takes no workers', async () => {
    preview().mockResolvedValue({ workers: 0 })
    store.dispatch(sseSlots(CREW))
    const ask = stubAppConfirm(true)
    const { result } = harness()
    act(() => result.current.close(COND))
    await waitFor(() => expect(deleteSlot).toHaveBeenCalledWith(COND))
    expect(ask).not.toHaveBeenCalled()
  })

  it('a conductor with no stamped sessions closes with no prompt and no preview read', () => {
    const read = preview()
    store.dispatch(sseSlots([row(COND, { crew_mode_root: true }), row('cc31629-other')]))
    const ask = stubAppConfirm(true)
    const { result } = harness()
    act(() => result.current.close(COND))
    expect(ask).not.toHaveBeenCalled()
    expect(read).not.toHaveBeenCalled()
    expect(deleteSlot).toHaveBeenCalledWith(COND)
  })
})

describe('what the conductor prompt says its workers lose (#57253)', () => {
  const STOP = 'stop what they are doing'
  /** A conductor and three open workers, all finished: nothing runs in any of them. */
  const DONE: ChatSlot[] = [
    row(COND, { crew_mode_root: true }),
    row('w1', { crew_root: COND }),
    row('w1-a', { crew_root: COND }),
    row('w1-b', { crew_root: COND }),
  ]
  const KEYS = ['w1', 'w1-a', 'w1-b']
  /** `serverBusy` is the preview's `workers_busy`: the server's own read of the workers. */
  const text = (
    slots: ChatSlot[], keys: readonly string[] | null, chat: Record<string, unknown> = {},
    serverBusy: boolean | null = false,
  ) => confirmText(closeConfirmPrompt(stateWith(slots, chat), COND, { settingOn: false }, 3, keys, serverBusy)!)
  const busy = (key: string, patch: Partial<ChatSlot>) => DONE.map(s => (s.key === key ? { ...s, ...patch } : s))

  it('does not say finished workers stop what they are doing', () => {
    const body = text(DONE, KEYS)
    expect(body).toContain('Close this session and its 3 workers?')
    expect(body).not.toContain(STOP)
    expect(body).toContain("Its open workers close with it. Each one's conversation is kept in History.")
  })

  it('says they stop what they are doing when one of three is running a turn', () => {
    expect(text(busy('w1-a', { running: true }), KEYS)).toContain(STOP)
  })

  it('counts a worker waiting on a tool approval as live work', () => {
    // A pending approval alone, with `running` false, so only the approval reads as live.
    expect(text(busy('w1-b', { pending_approval: { id: 'a1' } } as unknown as Partial<ChatSlot>), KEYS)).toContain(STOP)
  })

  it('counts a worker\'s running workflow and its armed goal loop as live work', () => {
    const workflowRuns = { 'run-1': { run_id: 'run-1', status: 'running', sessionKey: 'w1', name: 'wf' } }
    expect(text(DONE, KEYS, { workflowRuns })).toContain(STOP)
    const automations = { 'loop-1': {
      kind: 'legacy_goal_loop', id: 'loop-1', slotKey: 'w1-a', message: '', idleSecs: 60, maxCycles: 0,
      cycleCount: 1, active: true, lastFireAt: 0, stoppedReason: '',
    } }
    expect(text(DONE, KEYS, { automations })).toContain(STOP)
  })

  it('names the conductor\'s own live work, and still does not say its finished workers stop', () => {
    const body = text(DONE.map(s => (s.key === COND ? { ...s, running: true } : s)), KEYS)
    expect(body).toContain('It is still working on a reply.')
    expect(body).not.toContain(STOP)
  })

  it('reads only the sessions the close takes: a busy stamped session it leaves open does not count', () => {
    const slots = [...DONE, row('kept', { crew_root: COND, running: true })]
    expect(text(slots, KEYS)).not.toContain(STOP)
  })

  it('keeps the cautious wording when live work cannot be told', () => {
    // An older gateway sends no keys.
    expect(text(DONE, null)).toContain(STOP)
    // A session the close takes that this dashboard does not list (a shared-Crew
    // viewer who did not start the chat may not see every worker).
    expect(text(DONE.filter(s => s.key !== 'w1-b'), KEYS)).toContain(STOP)
    // Keys that do not match the count.
    expect(text(DONE, KEYS.slice(0, 2))).toContain(STOP)
  })

  it('says they stop what they are doing when the server reads work this dashboard does not show', () => {
    // A worker's background job, which no row carries; or a reloaded page, or a reconnect
    // whose catch-up read failed, whose rows and loops do not show what runs now.
    expect(text(DONE, KEYS, {}, true)).toContain(STOP)
  })

  it('keeps the cautious wording when the server could not read the workers', () => {
    // An older gateway, or a probe of a worker's activity that failed.
    expect(text(DONE, KEYS, {}, null)).toContain(STOP)
  })

  it('keeps the cautious wording and no number when the preview fails', () => {
    const opts = closeConfirmPrompt(stateWith(DONE), COND, { settingOn: false }, null, null)!
    expect(opts.title).toBe('Close this session and its open workers?')
    expect(confirmText(opts)).toContain(STOP)
  })

  it('reads the keys from the close preview on the session close path', async () => {
    onTestFinished(() => { store.dispatch(sseSlots([])); vi.restoreAllMocks() })
    store.dispatch(sseSlots(DONE))
    const read = vi.spyOn(api, 'chatSlotClosePreview')
    const ask = stubAppConfirm(false)
    const body = async () => {
      ask.mockClear()
      decideClosePrompt(store.getState, COND, { settingOn: false }, opts => { if (opts) void ask(opts) })
      await waitFor(() => expect(ask).toHaveBeenCalledTimes(1))
      return confirmText(ask.mock.calls[0][0])
    }
    read.mockResolvedValue({ workers: 3, worker_keys: KEYS, workers_busy: false })
    const idle = await body()
    expect(idle).toContain('Close this session and its 3 workers?')
    expect(idle).not.toContain(STOP)
    read.mockResolvedValue({ workers: 3, worker_keys: KEYS, workers_busy: true })
    expect(await body()).toContain(STOP)
    // An older gateway sends no answer.
    read.mockResolvedValue({ workers: 3, worker_keys: KEYS })
    expect(await body()).toContain(STOP)
  })
})
