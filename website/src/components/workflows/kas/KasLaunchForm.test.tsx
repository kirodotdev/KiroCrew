import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'

import { setActiveSlot } from '../../../store/chatSlice'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import type { KasRecipe } from '../../../api/client'
import { NavigationLeaveGuardProvider } from '../../../components/NavigationLeaveGuard'
import { KasLaunchForm } from './KasLaunchForm'
import type { KasLaunchArgs, KasLaunchResult } from './launchKasWorkflow'

const navigate = vi.fn()
vi.mock('react-router-dom', async importOriginal => ({
  ...(await importOriginal<typeof import('react-router-dom')>()),
  useNavigate: () => navigate,
}))

// A plain action stands in for the switch thunk so a test can read which chat
// was opened without driving the slot-detail fetch the real thunk makes.
vi.mock('../../../store/chatSlice', async importOriginal => ({
  ...(await importOriginal<typeof import('../../../store/chatSlice')>()),
  switchSlot: (arg: unknown) => ({ type: 'test/switchSlot', payload: arg }),
}))

// A test that sets `stub.launch` answers the launch itself; otherwise the form
// runs the real launch helper.
const stub = vi.hoisted(() => ({ launch: null as ((args: KasLaunchArgs) => Promise<KasLaunchResult>) | null }))
vi.mock('./launchKasWorkflow', async importOriginal => {
  const actual = await importOriginal<typeof import('./launchKasWorkflow')>()
  return {
    ...actual,
    useKasLaunch: () => {
      const real = actual.useKasLaunch()
      return stub.launch ?? real
    },
  }
})

function recipe(over: Partial<KasRecipe> = {}): KasRecipe {
  return {
    name: 'R',
    source: '/p/.kiro/workflows/r.workflow.json',
    description: null,
    builtIn: false,
    readOnly: false,
    tier: null,
    inputs: [{ name: 'task', type: 'prompt' }],
    plan: [],
    stepCount: 1,
    loop: null,
    validationError: null,
    scope: 'workspace',
    group: 'workspace',
    launchable: true,
    ...over,
  }
}

const launchBtn = () =>
  within(screen.getByTestId('kas-launch-form'))
    .getAllByRole('button')
    .find(b => (b as HTMLButtonElement).type === 'submit') as HTMLButtonElement

describe('KasLaunchForm — required inputs', () => {
  it('blocks Launch until every declared input is filled', async () => {
    renderWithProviders(<KasLaunchForm recipe={recipe()} project="/p" idPrefix="t" />)
    await screen.findByTestId('kas-launch-form')
    expect(launchBtn()).toBeDisabled()
    expect(screen.getByTestId('kas-input-required-task')).toBeTruthy()
    expect(screen.getByTestId('kas-inputs-required-hint')).toBeTruthy()

    fireEvent.change(screen.getByLabelText(/task/i), { target: { value: 'do the thing' } })
    expect(launchBtn()).not.toBeDisabled()
    expect(screen.queryByTestId('kas-input-required-task')).toBeNull()
  })

  it('blocks Launch for a recipe KAS listed without a source', async () => {
    renderWithProviders(
      <KasLaunchForm recipe={recipe({ source: null, launchable: false, inputs: [] })} project="/p" idPrefix="t" />,
    )
    await screen.findByTestId('kas-launch-form')
    expect(launchBtn()).toBeDisabled()
    expect(screen.getByTestId('kas-not-launchable')).toBeTruthy()
  })
})

describe('KasLaunchForm — humanized input labels (CX r8)', () => {
  it('shows a readable label with the raw name and type as a muted hint', async () => {
    renderWithProviders(
      <KasLaunchForm recipe={recipe({ inputs: [{ name: 'pr_url', type: 'string' }] })} project="/p" idPrefix="t" />,
    )
    await screen.findByTestId('kas-launch-form')
    // Raw name and type are kept, but as a muted mono hint after the label.
    expect(screen.getByTestId('kas-input-hint-pr_url')).toHaveTextContent('pr_url · string')
    // The humanized name ("PR URL") is what labels the field.
    expect(screen.getByLabelText(/PR URL/)).toBeTruthy()
  })
})

describe('KasLaunchForm: an input named like something every object inherits', () => {
  it.each(['constructor', 'toString', '__proto__'])('%s starts empty, is required, and is sent as typed', async name => {
    // Given: a workflow whose only input has that name, and a gateway that takes the launch
    vi.spyOn(api, 'chatFolders').mockResolvedValue([{ id: 'f-wf', name: 'Workflows' }])
    vi.spyOn(api, 'createChatSlot').mockResolvedValue({ key: 'chat-new' } as never)
    vi.spyOn(api, 'chatSlotProject').mockResolvedValue({} as never)
    const launch = vi.spyOn(api, 'kasLaunchRun').mockResolvedValue({ slot: 'chat-new', workflowId: 'wf-9' })
    renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [{ name, type: 'string' }] })} project="/p" idPrefix="t" />)
    // Then: the field is empty and Run waits for it
    const field = document.getElementById(`t-input-${name}`) as HTMLInputElement
    expect(field.value).toBe('')
    expect(launchBtn()).toBeDisabled()
    // When: the person fills it and runs the workflow
    fireEvent.change(field, { target: { value: 'typed' } })
    expect(field.value).toBe('typed')
    fireEvent.click(launchBtn())
    // Then: the launch carries it under its own name
    await waitFor(() => expect(launch).toHaveBeenCalledTimes(1))
    expect(JSON.stringify(launch.mock.calls[0][0].inputs)).toBe(`{"${name}":"typed"}`)
  })
})

describe('KasLaunchForm: a launch that starts', () => {
  afterEach(() => {
    stub.launch = null
    navigate.mockReset()
  })

  it('opens the chat the run started in, with no "Started in a new chat." line', async () => {
    // Given: a form whose launch starts the run in a new chat, chat-new
    stub.launch = vi.fn(async () => ({ slot: 'chat-new', workflowId: 'wf_1' }))
    const store = createTestStore()
    const dispatch = vi.spyOn(store, 'dispatch')
    renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [] })} project="/p" idPrefix="t" />, { store })
    await screen.findByTestId('kas-launch-form')
    // When: the person launches it
    fireEvent.click(launchBtn())
    // Then: the dashboard switches to chat-new on the chat page, and the form adds no line of its own
    await waitFor(() => expect(navigate).toHaveBeenCalledWith('/chat'))
    expect(dispatch).toHaveBeenCalledWith({ type: 'test/switchSlot', payload: { key: 'chat-new', announceOnMissing: true, gesture: true } })
    expect(screen.queryByText('Started in a new chat.')).toBeNull()
  })

  it('leaves the person in the chat they opened while the launch ran', async () => {
    // Given: a form whose launch answers only when the test lets it
    let answer: (result: KasLaunchResult) => void = () => {}
    stub.launch = vi.fn(() => new Promise<KasLaunchResult>(resolve => { answer = resolve }))
    const store = createTestStore()
    const dispatch = vi.spyOn(store, 'dispatch')
    renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [] })} project="/p" idPrefix="t" />, { store })
    await screen.findByTestId('kas-launch-form')
    // When: the person launches it, opens another chat, and then the launch answers
    fireEvent.click(launchBtn())
    await waitFor(() => expect(stub.launch).toHaveBeenCalled())
    store.dispatch(setActiveSlot('chat-other'))
    answer({ slot: 'chat-new', workflowId: 'wf_1' })
    // Then: the new chat does not open over the one they chose
    await waitFor(() => expect(launchBtn()).not.toBeDisabled())
    expect(navigate).not.toHaveBeenCalled()
    expect(dispatch).not.toHaveBeenCalledWith(expect.objectContaining({ type: 'test/switchSlot' }))
    expect(store.getState().chat.activeSlot).toBe('chat-other')
  })

  it('opens the chat without asking about the inputs the run has taken', async () => {
    // Given: a page that asks before it leaves unsaved text, and a form with its input typed
    stub.launch = vi.fn(async () => ({ slot: 'chat-new', workflowId: 'wf_1' }))
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <KasLaunchForm recipe={recipe()} project="/p" idPrefix="t" />
      </NavigationLeaveGuardProvider>,
    )
    fireEvent.change(await screen.findByLabelText(/task/i), { target: { value: 'do the thing' } })
    // When: the person launches it
    fireEvent.click(launchBtn())
    // Then: the new chat opens, and no question about unsaved text was asked
    await waitFor(() => expect(navigate).toHaveBeenCalledWith('/chat'))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('leaves the person in the form when they typed on while the launch ran', async () => {
    // Given: the same page, and a launch that answers only when the test lets it
    let answer: (result: KasLaunchResult) => void = () => {}
    stub.launch = vi.fn(() => new Promise<KasLaunchResult>(resolve => { answer = resolve }))
    const { queryClient } = renderWithProviders(
      <NavigationLeaveGuardProvider>
        <KasLaunchForm recipe={recipe()} project="/p" idPrefix="t" />
      </NavigationLeaveGuardProvider>,
    )
    const field = await screen.findByLabelText(/task/i)
    fireEvent.change(field, { target: { value: 'do the thing' } })
    fireEvent.click(launchBtn())
    await waitFor(() => expect(stub.launch).toHaveBeenCalled())
    // When: they type the next run's input, and then the launch answers
    fireEvent.change(field, { target: { value: 'do the next thing' } })
    answer({ slot: 'chat-new', workflowId: 'wf_1' })
    await waitFor(() => expect(queryClient.getMutationCache().getAll()[0]?.state.status).toBe('success'))
    await waitFor(() => expect(launchBtn()).not.toBeDisabled())
    // Then: the form stays with their text, no chat opens and nothing asks to discard it
    expect(field).toHaveValue('do the next thing')
    expect(navigate).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('leaves the person on the page they went to when the form is gone before the launch answers', async () => {
    // Given: a form whose launch answers only when the test lets it
    let answer: (result: KasLaunchResult) => void = () => {}
    stub.launch = vi.fn(() => new Promise<KasLaunchResult>(resolve => { answer = resolve }))
    const store = createTestStore()
    const dispatch = vi.spyOn(store, 'dispatch')
    const view = renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [] })} project="/p" idPrefix="t" />, { store })
    await screen.findByTestId('kas-launch-form')
    // When: the person launches it, leaves the page, and then the launch answers
    fireEvent.click(launchBtn())
    await waitFor(() => expect(stub.launch).toHaveBeenCalled())
    view.unmount()
    answer({ slot: 'chat-new', workflowId: 'wf_1' })
    // Then: once the launch has answered, nothing navigates to the chat page or opens the new chat
    await waitFor(() => expect(view.queryClient.getMutationCache().getAll()[0]?.state.status).toBe('success'))
    expect(navigate).not.toHaveBeenCalled()
    expect(dispatch).not.toHaveBeenCalledWith(expect.objectContaining({ type: 'test/switchSlot' }))
  })

  it('stays on the form with the reason when the launch is refused', async () => {
    // Given: a form whose launch is refused because Pause all holds the crew
    stub.launch = vi.fn(async () => {
      throw new Error('This crew is paused. Resume it from the Board.')
    })
    const store = createTestStore()
    const dispatch = vi.spyOn(store, 'dispatch')
    renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [] })} project="/p" idPrefix="t" />, { store })
    await screen.findByTestId('kas-launch-form')
    // When: the person launches it
    fireEvent.click(launchBtn())
    // Then: the notice says the run did not start and why, and no chat opens
    const reason = await screen.findByText('This crew is paused. Resume it from the Board.')
    expect(reason.closest('[role="alert"]')).toHaveTextContent("Couldn't start the run")
    expect(navigate).not.toHaveBeenCalled()
    expect(dispatch).not.toHaveBeenCalledWith(expect.objectContaining({ type: 'test/switchSlot' }))
  })
})

describe('KasLaunchForm: a failed launch', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it("is titled Couldn't start the run, with the reason", async () => {
    // Given: a launch whose chat folder cannot be read
    vi.spyOn(api, 'chatFolders').mockRejectedValue(new Error('folders unavailable'))
    renderWithProviders(<KasLaunchForm recipe={recipe({ inputs: [] })} project="/p" idPrefix="t" />)
    await screen.findByTestId('kas-launch-form')
    // When: the person launches it
    fireEvent.click(launchBtn())
    // Then: the notice's title says the run did not start, and its message says why
    const reason = await screen.findByText('folders unavailable')
    expect(reason.closest('[role="alert"]')).toHaveTextContent("Couldn't start the run")
  })
})
