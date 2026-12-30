import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AcceptedBodyUnreadable, ApiError } from '../../../api/apiError'
import { api } from '../../../api/client'
import { setActiveSlot } from '../../../store/chatSlice'
import { addSlotOptimistic } from '../../../store/dashboardSlice'
import { createTestStore } from '../../../test/helpers'
import type { ChatSlot } from '../../../types'
import { kasRow } from '../../../test/kasFixtures'
import { i18nT } from '../../../i18n/t'
import { cleanInputs, kasChatTitle, kasLaunchSteps, launchKasWorkflow, type KasLaunchSteps } from './launchKasWorkflow'

vi.mock('../../../api/client')

// Fresh mocks for every test, so an answer one test sets never reaches the next.
beforeEach(() => {
  vi.mocked(api).kasLaunchRun = vi.fn()
  vi.mocked(api).discardChatSlot = vi.fn()
  vi.mocked(api).deleteChatSlot = vi.fn()
  vi.mocked(api).chatSlots = vi.fn()
  vi.mocked(api).chatFolders = vi.fn()
  vi.mocked(api).createChatFolder = vi.fn()
})

/** Steps that record every call, in order, into one shared log. */
function recordingSteps(overrides: Partial<KasLaunchSteps> = {}) {
  const calls: [string, unknown][] = []
  const steps: KasLaunchSteps = {
    ensureFolder: vi.fn(async () => {
      calls.push(['ensureFolder', null])
      return 'folder-wf'
    }),
    createChat: vi.fn(async opts => {
      calls.push(['createChat', opts])
      return 'chat-new'
    }),
    launch: vi.fn(async body => {
      calls.push(['launch', body])
      return { slot: body.slot, workflowId: 'wf-1' }
    }),
    discardChat: vi.fn(async slot => {
      calls.push(['discardChat', slot])
    }),
    ...overrides,
  }
  return { steps, calls }
}

const RECIPE = { name: 'Review and fix', source: 'opaque:review-fix' }

describe('launchKasWorkflow', () => {
  it('finds the folder, creates the titled chat with its project, then launches in it', async () => {
    const { steps, calls } = recordingSteps()
    const result = await launchKasWorkflow(steps, {
      recipe: RECIPE,
      project: ' /work/proj ',
      inputs: { target: 'src', empty: '  ' },
    })
    expect(result).toEqual({ slot: 'chat-new', workflowId: 'wf-1' })
    expect(calls).toEqual([
      ['ensureFolder', null],
      ['createChat', { title: 'Workflow: Review and fix', folderId: 'folder-wf', project: '/work/proj' }],
      ['launch', { slot: 'chat-new', source: 'opaque:review-fix', inputs: { target: 'src' }, name: 'Review and fix' }],
    ])
    expect(steps.discardChat).not.toHaveBeenCalled()
  })

  it('passes the recipe source back verbatim and omits inputs when none were filled', async () => {
    const { steps } = recordingSteps()
    await launchKasWorkflow(steps, { recipe: RECIPE, project: '/p', inputs: { a: '' } })
    expect(steps.launch).toHaveBeenCalledWith({ slot: 'chat-new', source: 'opaque:review-fix', name: 'Review and fix' })
  })

  it('removes the chat it created when the launch is refused, and surfaces the refusal', async () => {
    const refusal = new ApiError(409, 'engine_not_kas')
    const { steps, calls } = recordingSteps({ launch: vi.fn(async () => { throw refusal }) })
    await expect(launchKasWorkflow(steps, { recipe: RECIPE, project: '/p' })).rejects.toBe(refusal)
    expect(calls.at(-1)).toEqual(['discardChat', 'chat-new'])
  })

  it('keeps the chat when the server accepted the launch but its reply could not be read', async () => {
    const unreadable = new AcceptedBodyUnreadable(new SyntaxError('Unexpected end of JSON input'))
    const { steps } = recordingSteps({ launch: vi.fn(async () => { throw unreadable }) })
    await expect(launchKasWorkflow(steps, { recipe: RECIPE, project: '/p' })).rejects.toBe(unreadable)
    expect(steps.discardChat).not.toHaveBeenCalled()
  })

  it('still surfaces the refusal when cleaning up the chat fails too', async () => {
    const refusal = new ApiError(400, 'bad source')
    const { steps } = recordingSteps({
      launch: vi.fn(async () => { throw refusal }),
      discardChat: vi.fn(async () => { throw new Error('delete failed') }),
    })
    await expect(launchKasWorkflow(steps, { recipe: RECIPE, project: '/p' })).rejects.toBe(refusal)
  })

  it('creates nothing without a project', async () => {
    const { steps } = recordingSteps()
    await expect(launchKasWorkflow(steps, { recipe: RECIPE, project: '   ' })).rejects.toThrow()
    expect(steps.ensureFolder).not.toHaveBeenCalled()
    expect(steps.createChat).not.toHaveBeenCalled()
  })

  it('does not launch when the chat cannot be created', async () => {
    const { steps } = recordingSteps({ createChat: vi.fn(async () => { throw new Error('project refused') }) })
    await expect(launchKasWorkflow(steps, { recipe: RECIPE, project: '/p' })).rejects.toThrow('project refused')
    expect(steps.launch).not.toHaveBeenCalled()
    expect(steps.discardChat).not.toHaveBeenCalled()
  })
})

describe('launchKasWorkflow into a given chat', () => {
  it('launches into the chat it is given and creates nothing', async () => {
    // Given: the chat the person is in
    const { steps, calls } = recordingSteps()

    // When: the run is launched into it
    await launchKasWorkflow(steps, { recipe: RECIPE, project: '/p', slot: 'chat-open' })

    // Then: the launch alone is posted, naming that chat, with no folder, chat or discard
    expect(calls).toEqual([['launch', { slot: 'chat-open', source: 'opaque:review-fix', name: 'Review and fix' }]])
    expect(steps.ensureFolder).not.toHaveBeenCalled()
    expect(steps.createChat).not.toHaveBeenCalled()
    expect(steps.discardChat).not.toHaveBeenCalled()
  })

  it('a refused launch into a given chat discards nothing and surfaces the refusal', async () => {
    // Given: a chat whose launch the route refuses
    const refusal = new ApiError(409, 'This crew is paused. Resume it from the Board.', JSON.stringify({ code: 'crew_paused' }))
    const { steps } = recordingSteps({ launch: vi.fn(async () => { throw refusal }) })

    // When / Then: the refusal reaches the caller as it was thrown, and the chat is left alone
    await expect(launchKasWorkflow(steps, { recipe: RECIPE, project: '/p', slot: 'chat-open' })).rejects.toBe(refusal)
    expect(steps.discardChat).not.toHaveBeenCalled()
  })

  it('answers the run id the route gave', async () => {
    // Given: a route that started run wf-77 in the chat and answered its row
    const run = kasRow({ workflowId: 'wf-77' })
    const { steps } = recordingSteps({ launch: vi.fn(async body => ({ slot: body.slot, workflowId: 'wf-77', run })) })

    // When: the run is launched into the chat
    const result = await launchKasWorkflow(steps, { recipe: RECIPE, project: '/p', slot: 'chat-open' })

    // Then: the caller gets the chat, the run id and the row
    expect(result).toEqual({ slot: 'chat-open', workflowId: 'wf-77', run })
  })
})

describe('kasLaunchSteps', () => {
  it('keeps the chat of a launch the gateway gave no answer to', async () => {
    // Given: a gateway that restarted under the launch, whose new process knows of no run in the chat
    const lost = new TypeError('Failed to fetch')
    vi.mocked(api).kasLaunchRun = vi.fn().mockRejectedValue(lost)
    vi.mocked(api).discardChatSlot = vi.fn().mockResolvedValue({ ok: true })
    const store = createTestStore()
    const steps = { ...kasLaunchSteps(store.dispatch), ensureFolder: async () => 'folder-wf', createChat: async () => 'chat-new' }

    // When / Then: the launch fails as it did, and nothing asks to discard the chat
    await expect(launchKasWorkflow(steps, { recipe: RECIPE, project: '/p' })).rejects.toBe(lost)
    expect(vi.mocked(api).discardChatSlot).not.toHaveBeenCalled()
  })

  it('leaves the chat of a launch that may have left a run to the server, which keeps it', async () => {
    // Given: the real rollback, and a launch the server answered without knowing its outcome
    const lost = new ApiError(409, 'Kiro Agent refused new: timed out')
    vi.mocked(api).kasLaunchRun = vi.fn().mockRejectedValue(lost)
    vi.mocked(api).discardChatSlot = vi.fn().mockRejectedValue(
      new ApiError(409, 'the session is not empty', JSON.stringify({ error: 'the session is not empty', code: 'slot_not_empty' })),
    )
    vi.mocked(api).deleteChatSlot = vi.fn().mockResolvedValue({ ok: true })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([])
    const store = createTestStore()
    const steps = { ...kasLaunchSteps(store.dispatch), ensureFolder: async () => 'folder-wf', createChat: async () => 'chat-new' }

    // When: the launch runs
    await expect(launchKasWorkflow(steps, { recipe: RECIPE, project: '/p' })).rejects.toBe(lost)

    // Then: only the empty-only discard was asked for, so the chat and its run were never closed
    expect(vi.mocked(api).discardChatSlot).toHaveBeenCalledWith('chat-new')
    expect(vi.mocked(api).deleteChatSlot).not.toHaveBeenCalled()
  })
})

describe('kasLaunchSteps rollback', () => {
  /** A store whose sidebar lists the new empty chat beside another one, with the person in `active`. */
  function storeIn(active: string) {
    const store = createTestStore()
    store.dispatch(addSlotOptimistic({ key: 'chat-other', title: 'Other' } as ChatSlot))
    store.dispatch(addSlotOptimistic({ key: 'chat-new', title: 'Workflow: Review and fix' } as ChatSlot))
    store.dispatch(setActiveSlot(active))
    const rows = () => store.getState().dashboard.slots.map(slot => slot.key).sort()
    return { store, rows, active: () => store.getState().chat.activeSlot }
  }

  it('a refused discard leaves the person in the chat they opened', async () => {
    // Given: the person in the new chat, which the gateway keeps for a run
    const held = new ApiError(409, 'workflow_run_held')
    vi.mocked(api).discardChatSlot = vi.fn().mockRejectedValue(held)
    const { store, rows, active } = storeIn('chat-new')

    // When: the rollback asks for the discard
    await expect(kasLaunchSteps(store.dispatch).discardChat('chat-new')).rejects.toBe(held)

    // Then: the chat is still open and still listed
    expect(active()).toBe('chat-new')
    expect(rows()).toEqual(['chat-new', 'chat-other'])
  })

  it('the chat and its row stay until the gateway has discarded it', async () => {
    // Given: the person in the new chat, and a discard on its way
    let discarded: (body: { ok: boolean }) => void = () => {}
    vi.mocked(api).discardChatSlot = vi.fn(() => new Promise(resolve => { discarded = resolve }))
    const { store, rows, active } = storeIn('chat-new')
    const rollback = kasLaunchSteps(store.dispatch).discardChat('chat-new')
    expect(active()).toBe('chat-new')
    expect(rows()).toEqual(['chat-new', 'chat-other'])

    // When: the gateway discards it
    discarded({ ok: true })
    await rollback

    // Then: the row is gone, and no chat is open
    expect(active()).toBeNull()
    expect(rows()).toEqual(['chat-other'])
  })

  it('a discard leaves the person in another chat they moved to', async () => {
    // Given: the person in another chat
    vi.mocked(api).discardChatSlot = vi.fn().mockResolvedValue({ ok: true })
    const { store, rows, active } = storeIn('chat-other')

    // When: the rollback discards the new chat
    await kasLaunchSteps(store.dispatch).discardChat('chat-new')

    // Then: only the row of the new chat goes
    expect(active()).toBe('chat-other')
    expect(rows()).toEqual(['chat-other'])
  })
})

describe('kasLaunchSteps folder step', () => {
  it('files a launch under the Workflows folder that already exists', async () => {
    // Given: the person's folders hold a Workflows folder
    vi.mocked(api).chatFolders = vi.fn().mockResolvedValue([{ id: 'f-other', name: 'Notes' }, { id: 'f-wf', name: 'Workflows' }])
    vi.mocked(api).createChatFolder = vi.fn()
    const steps = kasLaunchSteps(createTestStore().dispatch)

    // When: the launch looks for its folder
    const folderId = await steps.ensureFolder()

    // Then: it is that folder, and none is created
    expect(folderId).toBe('f-wf')
    expect(vi.mocked(api).createChatFolder).not.toHaveBeenCalled()
  })

  it('stops the launch with a reason when the Workflows folder cannot be made', async () => {
    // Given: no Workflows folder, and a create that answers without an id
    vi.mocked(api).chatFolders = vi.fn().mockResolvedValue([])
    vi.mocked(api).createChatFolder = vi.fn().mockResolvedValue({})
    const steps = kasLaunchSteps(createTestStore().dispatch)

    // When / Then: the folder step fails with the folder message, after one create
    await expect(steps.ensureFolder()).rejects.toThrow(i18nT('apps.workflows.kas.folder_failed'))
    expect(vi.mocked(api).createChatFolder).toHaveBeenCalledWith('Workflows')
  })
})

describe('launch helpers', () => {
  it('titles the chat after the recipe', () => {
    expect(kasChatTitle('Ship it')).toBe('Workflow: Ship it')
  })

  it('drops blank inputs', () => {
    expect(cleanInputs({ a: 'x', b: ' ' })).toEqual({ a: 'x' })
    expect(cleanInputs({ b: '' })).toBeUndefined()
    expect(cleanInputs(undefined)).toBeUndefined()
  })

  it.each(['constructor', '__proto__', 'toString'])('sends an input named %s', name => {
    // Given / When: the inputs of a launch that filled it, as the request body carries them
    const body = JSON.stringify(cleanInputs(Object.fromEntries([[name, 'x']])))
    // Then: it is there under its own name
    expect(body).toBe(`{"${name}":"x"}`)
  })

  it('creates nothing for a recipe KAS listed without a source (gap 18)', async () => {
    const { steps } = recordingSteps()
    await expect(
      launchKasWorkflow(steps, { recipe: { name: 'broken', source: null }, project: '/p' }),
    ).rejects.toThrow()
    expect(steps.ensureFolder).not.toHaveBeenCalled()
    expect(steps.createChat).not.toHaveBeenCalled()
  })
})

describe('launchKasWorkflow — launch options', () => {
  it('sends the display name, model and effort', async () => {
    const { steps, calls } = recordingSteps()
    await launchKasWorkflow(steps, { recipe: RECIPE, project: '/p', name: ' Nightly fix ', model: 'claude-sonnet-4.5', effort: 'high' })
    expect(calls[1]).toEqual(['createChat', { title: 'Workflow: Nightly fix', folderId: 'folder-wf', project: '/p' }])
    const body = calls[2][1] as Record<string, unknown>
    expect(body).toMatchObject({ name: 'Nightly fix', runLabel: 'Nightly fix', model: 'claude-sonnet-4.5', effort: 'high' })
  })

  it('blank options fall back to the recipe name and each step’s own model and effort', async () => {
    const { steps, calls } = recordingSteps()
    await launchKasWorkflow(steps, { recipe: RECIPE, project: '/p', name: '  ', model: '', effort: '' })
    const body = calls[2][1] as Record<string, unknown>
    expect(body.name).toBe('Review and fix')
    // No typed name: Kiro Agent keeps the recipe's own name for the run.
    expect(body).not.toHaveProperty('runLabel')
    expect(body).not.toHaveProperty('model')
    expect(body).not.toHaveProperty('effort')
  })
})
