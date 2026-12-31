/**
 * "Draft a new session from this prompt" (#25977) makes ONE create that names
 * the source session's agent, its namespace and its project together, so the
 * draft is born on that agent and never moves: a session born on a default
 * agent that is a conductor is a conductor mode root, and the lock refuses to
 * move it (`crew_mode_locked`, #45816). The create reducer's own `forkMayOpen`
 * guard leaves the user where they are when they open another session while
 * it runs. Both are pinned here with the real `createSlot` thunk against a
 * mocked API.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import type { ChatSlot } from '../../types'

const mocks = vi.hoisted(() => ({
  createChatSlot: vi.fn(),
  chatSlotAgent: vi.fn(),
  chatSlotProject: vi.fn(),
  deleteChatSlot: vi.fn(),
  chatSlotDetail: vi.fn(),
}))
vi.mock('../../api/client', async () => {
  const { ApiError } = await import('../../api/apiError')
  return {
    SEARCH_MIN_CHARS: 2,
    ApiError,
    api: new Proxy(mocks as Record<string, unknown>, {
      get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
    }),
  }
})

import { store } from '../../store'
import { sseSlots } from '../../store/dashboardSlice'
import { setActiveSlot, stageToMainComposer } from '../../store/chatSlice'
import { PREFILL_STORAGE_KEY } from '../../utils/navIntent'
import { startFromInitialPrompt } from './startFromInitialPrompt'

const ORIGIN = 'chat-prompt-origin'
const OTHER = 'chat-prompt-other'
const NEW_KEY = 'chat-prompt-new'
const PROMPT = 'Summarise the open review comments'

function deferred() {
  let resolve!: (v: unknown) => void
  const promise = new Promise(r => { resolve = r })
  return { promise, resolve }
}

const activeSlot = () => store.getState().chat.activeSlot
const listed = (key: string) => store.getState().dashboard.slots.some(s => s.key === key)
const created = { key: NEW_KEY, title: NEW_KEY, messages: 0, running: false }
const start = (source: Parameters<typeof startFromInitialPrompt>[2]['source']) =>
  startFromInitialPrompt(store.dispatch, store.getState, { prompt: PROMPT, source })

/** What the one create named, by the positions `api.createChatSlot` takes.
 *  The thunk passes `project` as its 15th argument only when it has one, so
 *  the argument count pins that the positions read below are the right ones. */
function createdWith(project: string | undefined) {
  expect(mocks.createChatSlot).toHaveBeenCalledTimes(1)
  const call = mocks.createChatSlot.mock.calls[0]
  expect(call).toHaveLength(project ? 15 : 14)
  const [, agent, , , , , , , agentKind, noSessionFolder] = call
  return { agent, agentKind, noSessionFolder, project: call[14] }
}

beforeEach(() => {
  const slot = (key: string): ChatSlot => ({ key, title: key, messages: 2, running: false, folder_id: '' })
  store.dispatch(sseSlots([slot(ORIGIN), slot(OTHER)]))
  store.dispatch(setActiveSlot(ORIGIN))
  store.dispatch(stageToMainComposer(null))
  sessionStorage.removeItem(PREFILL_STORAGE_KEY)
  // A fresh object per create: the store freezes what it was handed.
  mocks.createChatSlot.mockImplementation(() => Promise.resolve({ ...created }))
  mocks.chatSlotProject.mockResolvedValue({ ok: true })
  mocks.chatSlotAgent.mockResolvedValue({ ok: true })
  mocks.deleteChatSlot.mockResolvedValue({ ok: true })
  mocks.chatSlotDetail.mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] })
})
afterEach(() => {
  vi.clearAllMocks()
  store.dispatch(setActiveSlot(null))
  store.dispatch(stageToMainComposer(null))
  store.dispatch(sseSlots([]))
})

describe('startFromInitialPrompt with a project to carry', () => {
  const source = { agent: 'reviewer', agent_kind: 'member' as const, project: '/work/repo', folder_id: '' }

  // #45816: a Bot's chat with a project. Born on the Bot, in the project, in
  // one request; no agent switch for the conductor mode lock to refuse.
  it('creates once, naming the agent, its namespace and the project together', async () => {
    await expect(start(source)).resolves.toBe(true)
    expect(createdWith('/work/repo')).toEqual({ agent: 'reviewer', agentKind: 'member', noSessionFolder: true, project: '/work/repo' })
    expect(mocks.chatSlotAgent).not.toHaveBeenCalled()
    expect(mocks.chatSlotProject).not.toHaveBeenCalled()
    expect(activeSlot()).toBe(NEW_KEY)
  })

  // #45816: a chat on the conductor template whose slot row carries no
  // `agent_kind`. The name alone rides the create, as the no-project path
  // always sent it; no bare-name re-pick reaches the lock.
  it('names a conductor template by name alone when the source has no namespace', async () => {
    await expect(start({ ...source, agent: 'kirocrew-conductor', agent_kind: '' })).resolves.toBe(true)
    expect(createdWith('/work/repo')).toEqual({ agent: 'kirocrew-conductor', agentKind: undefined, noSessionFolder: true, project: '/work/repo' })
    expect(mocks.chatSlotAgent).not.toHaveBeenCalled()
  })

  it('leaves the user on the session they opened while the create ran', async () => {
    const create = deferred()
    mocks.createChatSlot.mockReturnValue(create.promise)
    const run = start(source)
    await vi.waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    store.dispatch(setActiveSlot(OTHER))
    create.resolve({ ...created })

    await expect(run).resolves.toBe(false)
    expect(activeSlot()).toBe(OTHER)
    expect(listed(NEW_KEY)).toBe(true)
    // By key alone: a read can carry a limit, a signal and more after it.
    expect(mocks.chatSlotDetail.mock.calls.map(call => call[0])).not.toContain(NEW_KEY)
    expect(store.getState().chat.mainComposerAppend).toBeNull()
  })

  it('leaves the user on the origin when they went away and came back meanwhile', async () => {
    const create = deferred()
    mocks.createChatSlot.mockReturnValue(create.promise)
    const run = start(source)
    await vi.waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    store.dispatch(setActiveSlot(OTHER))
    store.dispatch(setActiveSlot(ORIGIN))
    create.resolve({ ...created })

    await expect(run).resolves.toBe(false)
    expect(activeSlot()).toBe(ORIGIN)
    expect(listed(NEW_KEY)).toBe(true)
  })

  // One request makes the session: a refused create leaves nothing to remove
  // and seeds no composer.
  it('leaves nothing behind when the create is refused', async () => {
    mocks.createChatSlot.mockRejectedValue(new Error('project refused'))
    await expect(start(source)).rejects.toThrow('project refused')
    expect(mocks.deleteChatSlot).not.toHaveBeenCalled()
    expect(activeSlot()).toBe(ORIGIN)
    expect(sessionStorage.getItem(PREFILL_STORAGE_KEY)).toBeNull()
    expect(store.getState().chat.mainComposerAppend).toBeNull()
  })

  it('stages the prompt for the new session', async () => {
    await expect(start(source)).resolves.toBe(true)
    const staged = JSON.parse(sessionStorage.getItem(PREFILL_STORAGE_KEY) || 'null')
    expect(staged).toMatchObject({ slotKey: NEW_KEY, prompt: PROMPT })
  })
})

describe('startFromInitialPrompt with no project', () => {
  const source = { agent: 'reviewer', agent_kind: undefined, project: undefined, folder_id: '' }

  it('creates once, naming the agent and no project', async () => {
    await expect(start(source)).resolves.toBe(true)
    expect(createdWith(undefined)).toEqual({ agent: 'reviewer', agentKind: undefined, noSessionFolder: false, project: undefined })
    expect(mocks.chatSlotAgent).not.toHaveBeenCalled()
    expect(mocks.chatSlotProject).not.toHaveBeenCalled()
  })

  it('leaves the user on the session they opened while the create ran', async () => {
    const create = deferred()
    mocks.createChatSlot.mockReturnValue(create.promise)
    const run = start(source)
    await vi.waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    store.dispatch(setActiveSlot(OTHER))
    create.resolve({ ...created })

    await expect(run).resolves.toBe(false)
    expect(activeSlot()).toBe(OTHER)
    expect(store.getState().chat.mainComposerAppend).toBeNull()
  })
})
