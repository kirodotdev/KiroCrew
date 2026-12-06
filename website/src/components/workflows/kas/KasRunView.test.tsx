import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { KasRunCard } from './KasRunView'
import { kasApproval, kasControls, kasFailedRow, kasRow } from '../../../test/kasFixtures'

const navigate = vi.fn()
vi.mock('react-router-dom', async importOriginal => ({
  ...(await importOriginal<typeof import('react-router-dom')>()),
  useNavigate: () => navigate,
}))

// A plain action stands in for the switch thunk so the test can read which chat
// was asked for without driving the slot-detail fetch the real thunk makes.
vi.mock('../../../store/chatSlice', async importOriginal => ({
  ...(await importOriginal<typeof import('../../../store/chatSlice')>()),
  switchSlot: (arg: unknown) => ({ type: 'test/switchSlot', payload: arg }),
}))

let control: ReturnType<typeof vi.spyOn>
let answer: ReturnType<typeof vi.spyOn>
let reconnect: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  navigate.mockReset()
  control = vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
  answer = vi.spyOn(api, 'kasAnswerApproval').mockResolvedValue({ answered: true })
  reconnect = vi.spyOn(api, 'kasReconnectSlot').mockResolvedValue({})
})

afterEach(() => {
  vi.restoreAllMocks()
})

const button = (name: RegExp) => screen.getByRole('button', { name })
const noButton = (name: RegExp) => expect(screen.queryByRole('button', { name })).toBeNull()

describe('KasRunCard — controls', () => {
  it('a running run offers Pause and Stop, no Delete, and lists its steps in the shared tree', async () => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[]} />)
    expect(button(/^pause$/i)).toBeEnabled()
    noButton(/^resume$/i)
    fireEvent.pointerDown(button(/more actions/i), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    expect(await screen.findByRole('menuitem', { name: /^stop run$/i })).not.toHaveAttribute('data-disabled')
    expect(screen.queryByRole('menuitem', { name: /^delete$/i })).toBeNull()
    expect(screen.getByTestId('kas-run-progress')).toHaveTextContent('Step 1/3')
    // The shared, openable step tree (gap 23) replaces the old inert list.
    expect(screen.getByTestId('kas-steps-tree')).toBeInTheDocument()
    const steps = screen.getAllByTestId('kas-tree-step').map(el => el.textContent)
    expect(steps.some(t => t?.includes('Review'))).toBe(true)
  })

  it('a failed run shows Retry failed steps beside More actions, which holds the rest', async () => {
    // Given: a failed run that offers Retry, Run again, Open chat and Delete
    renderWithProviders(<KasRunCard row={kasFailedRow()} approvals={[]} />)
    // When: the person reads the header, then opens More actions
    const group = screen.getByTestId('kas-run-controls')
    const buttons = within(group).getAllByRole('button').map(b => b.getAttribute('aria-label') ?? b.textContent?.trim())
    fireEvent.pointerDown(button(/more actions/i), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    // Then: the row holds two controls, Retry and the menu's trigger, and the menu holds the rest
    expect(buttons).toEqual(['Retry failed steps', 'More actions for Nightly review'])
    const items = (await screen.findAllByRole('menuitem')).map(i => i.textContent)
    expect(items).toEqual(['Run again', 'Open chat', 'Delete'])
  })

  it('a running run outside its chat shows Pause beside More actions, which holds Stop run and Open chat', async () => {
    // Given: a running run's card outside its chat, which offers Pause, Stop and Open chat
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[]} />)
    // When: the person reads the header, then opens More actions
    const group = screen.getByTestId('kas-run-controls')
    const buttons = within(group).getAllByRole('button').map(b => b.getAttribute('aria-label') ?? b.textContent?.trim())
    fireEvent.pointerDown(button(/more actions/i), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    // Then: the row holds Pause and the menu's trigger, and the menu holds Stop run and Open chat
    expect(buttons).toEqual(['Pause', 'More actions for Review and fix'])
    const items = (await screen.findAllByRole('menuitem')).map(i => i.textContent)
    expect(items).toEqual(['Stop run', 'Open chat'])
  })

  it('a running run inside its chat keeps Pause and Stop run as its two buttons, with no menu', () => {
    // Given: a running run's card inside its own chat, which offers Pause and Stop
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[]} inChat />)
    // When: the person reads the header
    const group = screen.getByTestId('kas-run-controls')
    const buttons = within(group).getAllByRole('button').map(b => b.getAttribute('aria-label') ?? b.textContent?.trim())
    // Then: both fit the row as buttons
    expect(buttons).toEqual(['Pause', 'Stop run'])
    noButton(/more actions/i)
  })

  it('Pause sends pause for this run', async () => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[]} />)
    fireEvent.click(button(/^pause$/i))
    await waitFor(() => expect(control).toHaveBeenCalledWith('wf-1', 'pause'))
  })

  it('a pausing run shows a disabled Pausing… button and no Pause', () => {
    renderWithProviders(
      <KasRunCard row={kasRow({ pausePending: true, controls: kasControls({ display: 'pausing', primary: null }) })} approvals={[]} />,
    )
    expect(button(/pausing/i)).toBeDisabled()
    noButton(/^pause$/i)
  })

  it('a paused run offers Resume', async () => {
    renderWithProviders(
      <KasRunCard row={kasRow({ status: 'paused', controls: kasControls({ display: 'paused', primary: 'resume' }) })} approvals={[]} />,
    )
    fireEvent.click(button(/^resume$/i))
    await waitFor(() => expect(control).toHaveBeenCalledWith('wf-1', 'resume'))
  })

  it('a terminal run offers only Delete (behind a confirm) and Open chat', async () => {
    renderWithProviders(
      <KasRunCard
        row={kasRow({ status: 'aborted', completedSteps: null, totalSteps: null, controls: kasControls({ display: 'stopped', primary: null, canStop: false, canDelete: true }) })}
        approvals={[]}
      />,
    )
    noButton(/^pause$/i)
    noButton(/^resume$/i)
    noButton(/^stop run$/i)
    expect(screen.getByTestId('kas-run-state')).toHaveTextContent('Stopped')
    fireEvent.click(button(/^delete$/i))
    expect(control).not.toHaveBeenCalled()
    fireEvent.click(await screen.findByRole('button', { name: /delete run/i }))
    await waitFor(() => expect(control).toHaveBeenCalledWith('wf-1', 'delete'))
  })
})

/** Stop run, from the More actions menu of a running run's card outside its chat. */
const pickStop = async () => {
  fireEvent.pointerDown(button(/more actions/i), { button: 0, ctrlKey: false, pointerType: 'mouse' })
  fireEvent.click(await screen.findByRole('menuitem', { name: /^stop run$/i }))
}

describe('KasRunCard — Stop is always confirmed', () => {
  it('cancelling the confirm sends nothing', async () => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[]} />)
    await pickStop()
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /cancel/i }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(control).not.toHaveBeenCalled()
  })

  it('confirming sends cancel for this run', async () => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[]} />)
    await pickStop()
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /stop run/i }))
    await waitFor(() => expect(control).toHaveBeenCalledWith('wf-1', 'cancel'))
  })
})

describe('KasRunCard — approvals', () => {
  it('renders the command, its first allow as the one button and the rest under More answers; rejects answer like any other', async () => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[kasApproval()]} />)
    const card = screen.getByTestId('kas-approval')
    expect(within(card).getByText('npm test -- --run').tagName).toBe('CODE')
    const options = within(card).getAllByRole('button')
    expect(options.map(b => b.textContent)).toEqual(['Allow once', ''])
    fireEvent.pointerDown(within(card).getByRole('button', { name: /more answers/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const reject = await screen.findByRole('menuitem', { name: /^reject$/i })
    expect(reject).toHaveAttribute('data-option-kind', 'reject_once')
    fireEvent.click(reject)
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ap-1', 'o-reject'))
  })

  it('an approval with three options shows one button and answers another from More answers', async () => {
    // Given: an approval offering Allow once, Always allow and Reject
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[kasApproval()]} />)
    const card = screen.getByTestId('kas-approval')
    // When: the person opens More answers and picks Always allow
    fireEvent.pointerDown(within(card).getByRole('button', { name: /more answers/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /always allow/i }))
    // Then: the approval is answered with that option
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ap-1', 'o-always'))
  })

  it('a plan approval lists its plan steps', () => {
    renderWithProviders(
      <KasRunCard
        row={kasRow()}
        approvals={[kasApproval({ command: null, title: 'Approve plan', plan: { kind: 'plan', steps: [{ id: 'a', label: 'Plan' }, { id: 'b', label: 'Build' }] } })]}
      />,
    )
    expect(screen.getByTestId('kas-plan-steps')).toHaveTextContent('PlanBuild')
  })

  it('a plan handoff titles itself and shows the plain-text plan verbatim, keeping the option buttons', () => {
    const planText = 'review\n  find the bug\n  write the fix\nverify'
    renderWithProviders(
      <KasRunCard
        row={kasRow()}
        approvals={[
          kasApproval({
            command: null,
            title: 'Run shell command',
            isPlan: true,
            planText,
            options: [
              { optionId: 'o-allow', kind: 'allow_once', name: 'Approve' },
              { optionId: 'o-reject', kind: 'reject_once', name: 'Reject' },
            ],
          }),
        ]}
      />,
    )
    const card = screen.getByTestId('kas-approval')
    expect(card).toHaveAttribute('data-plan', 'true')
    // The plan title replaces the raw approval title.
    expect(within(card).getByText('Approve the workflow plan')).toBeInTheDocument()
    expect(within(card).queryByText('Run shell command')).toBeNull()
    // The plan text is shown verbatim (whitespace preserved), not parsed into a list.
    const block = screen.getByTestId('kas-plan-text')
    expect(block.textContent).toBe(planText)
    expect(screen.queryByTestId('kas-plan-steps')).toBeNull()
    // The offered buttons stay as KAS sent them.
    expect(within(card).getAllByRole('button').map(b => b.textContent)).toEqual(['Approve', 'Reject'])
  })
})

describe('KasRunCard — reconnect and chat', () => {
  it('shows Reconnect for an undriven unfinished run and calls the slot route', async () => {
    renderWithProviders(<KasRunCard row={kasRow({ driven: false })} approvals={[]} />)
    fireEvent.click(button(/reconnect/i))
    await waitFor(() => expect(reconnect).toHaveBeenCalledWith('chat-abc'))
  })

  it("a Reconnect refused because Pause all holds the chat shows the route's sentence under the controls", async () => {
    // Given: the reconnect route answers 409 crew_paused, as it does for a chat Pause all holds
    const paused = 'This crew is paused. Resume it from the Board.'
    reconnect.mockRejectedValue(new ApiError(409, paused, JSON.stringify({ error: paused, code: 'crew_paused' })))
    renderWithProviders(<KasRunCard row={kasRow({ driven: false })} approvals={[]} />)
    // When: the person presses Reconnect
    fireEvent.click(button(/reconnect/i))
    // Then: the card's failure notice, titled as a failed workflow request, says why
    expect(await screen.findByText(paused)).toBeInTheDocument()
    expect(screen.getByText('Workflow request failed')).toBeInTheDocument()
  })

  it('hides Reconnect while a live process drives the run', () => {
    renderWithProviders(<KasRunCard row={kasRow({ driven: true })} approvals={[]} />)
    noButton(/reconnect/i)
  })

  it('Open chat switches to the run chat and navigates to /chat', async () => {
    // Given: a running run's card, whose two buttons are Pause and Stop
    const store = createTestStore()
    const dispatch = vi.spyOn(store, 'dispatch')
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[]} />, { store })
    // When: the person picks Open chat under More actions
    fireEvent.pointerDown(button(/more actions/i), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /open chat/i }))
    // Then: the run's chat opens
    expect(dispatch).toHaveBeenCalledWith({ type: 'test/switchSlot', payload: { key: 'chat-abc', announceOnMissing: true, gesture: true } })
    expect(navigate).toHaveBeenCalledWith('/chat')
  })

  it('a run waiting on a person offers Respond in chat as its primary', () => {
    renderWithProviders(
      <KasRunCard
        row={kasRow({ blocking: { nodeId: 'review', label: 'Review', kind: 'question', sessionId: 's', toolCallId: null }, controls: kasControls({ primary: 'open', needsAttention: true }) })}
        approvals={[]}
      />,
    )
    expect(button(/respond in chat/i)).toBeEnabled()
    noButton(/open chat/i)
    expect(screen.getByText(/needs you: review/i)).toBeInTheDocument()
  })
})

describe('KasRunCard: each failure under the notice, titled', () => {
  it('a refused control says a workflow request failed, then why', async () => {
    // Given: a running run's card whose Pause comes back refused
    control.mockRejectedValue(new Error('The run is not running.'))
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[]} />)
    // When: the person presses Pause
    fireEvent.click(button(/^pause$/i))
    // Then: the card's notice carries the title and the refusal
    const card = screen.getByTestId('kas-run-card')
    expect(await within(card).findByText('Workflow request failed')).toBeInTheDocument()
    expect(within(card).getByText('The run is not running.')).toBeInTheDocument()
  })

  it('a refused approval answer is titled Could not send that decision., then why', async () => {
    // Given: a blocked run's card whose approval answer comes back refused
    answer.mockRejectedValue(new Error('That approval was already answered.'))
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[kasApproval()]} />)
    // When: the person answers the approval
    const approval = screen.getByTestId('kas-approval')
    fireEvent.click(within(approval).getByRole('button', { name: /allow once/i }))
    // Then: the approval's notice carries the title and the refusal
    expect(await within(approval).findByText('Could not send that decision.')).toBeInTheDocument()
    expect(within(approval).getByText('That approval was already answered.')).toBeInTheDocument()
  })
})
