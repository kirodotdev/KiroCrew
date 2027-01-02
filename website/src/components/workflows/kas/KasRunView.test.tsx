import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api, type KasOptionGrant } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { stepName } from './kasModel'
import { KasRunCard } from './KasRunView'
import { kasApproval, kasControls, kasFailedRow, kasLoopExhaustedRow, kasRow, mapKasNodes } from '../../../test/kasFixtures'

const pane = vi.hoisted(() => ({ relayed: false }))
vi.mock('../../../lib/basePath', async importOriginal => ({
  ...(await importOriginal<typeof import('../../../lib/basePath')>()),
  isRelayedPane: () => pane.relayed,
}))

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
  pane.relayed = false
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
    // The shared, openable step tree replaces the old inert list.
    expect(screen.getByTestId('kas-steps-tree')).toBeInTheDocument()
    const steps = screen.getAllByTestId('kas-tree-step').map(el => el.textContent)
    expect(steps.some(t => t?.includes('Review'))).toBe(true)
  })

  it('counts a loop against its budget after a grant, not the one the recipe declares', () => {
    const row = kasLoopExhaustedRow()
    const nodes = mapKasNodes(row.nodes, n => (n.type === 'repeat' ? { ...n, maxIterations: 2, loop: { done: 3, max: 3 } } : n))
    renderWithProviders(<KasRunCard row={{ ...row, nodes }} approvals={[]} />)
    expect(screen.getByTestId('kas-loop-passes').textContent).toMatch(/\/3$/)
  })

  it('a stopped run offers to retry its stopped steps, not failed ones', () => {
    renderWithProviders(<KasRunCard row={{ ...kasFailedRow(), status: 'aborted' }} approvals={[]} />)
    expect(button(/^retry stopped steps$/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /failed steps/i })).toBeNull()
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
  it('renders the command, Allow once beside Reject and the rest under More answers; rejects answer like any other', async () => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[kasApproval()]} />)
    const card = screen.getByTestId('kas-approval')
    expect(within(card).getByText('npm test -- --run').tagName).toBe('CODE')
    const options = within(card).getAllByRole('button')
    expect(options.map(b => b.textContent)).toEqual(['', 'Allow once', 'Reject'])
    const reject = within(card).getByRole('button', { name: /^reject$/i })
    expect(reject).toHaveAttribute('data-option-kind', 'reject_once')
    fireEvent.click(reject)
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ap-1', 'o-reject'))
  })

  it('an approval with three options answers the third from More answers', async () => {
    // Given: an approval offering Allow once, Always allow and Reject
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[kasApproval()]} />)
    const card = screen.getByTestId('kas-approval')
    // When: the person opens More answers and picks Always allow
    fireEvent.pointerDown(within(card).getByRole('button', { name: /more answers/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /always allow/i }))
    // Then: the approval is answered with that option
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ap-1', 'o-always'))
  })

  it('names the file a Read File request asks for, and the command of a shell one', () => {
    // Given: two requests, one whose title does not name its file
    const read = kasApproval({ key: 'ap-2', title: 'Read File', command: null, path: 'docs/note.txt' })
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[read, kasApproval()]} />)
    // Then: each card says what its Allow would let the step do
    expect(screen.getAllByTestId('kas-approval-subject').map(e => e.textContent)).toEqual(['docs/note.txt', 'npm test -- --run'])
  })

  it('says which step asks and what kind of request it is, and says it once', () => {
    // Given: a run waiting on two requests of its Review step, one titled with its own command
    const row = kasRow({ blocking: { nodeId: 'review', label: 'Review', kind: 'permission', sessionId: null, toolCallId: null } as never })
    const shell = kasApproval({ title: 'npm test -- --run' })
    const read = kasApproval({ key: 'ap-2', title: 'Read File', command: null, path: 'docs/note.txt' })
    renderWithProviders(<KasRunCard row={row} approvals={[shell, read]} />)
    // Then: each title names the step, and the line under it the kind of request, not the command again
    const step = stepName(row.nodes, 'review')
    const shellCard = screen.getByRole('region', { name: `Needs your approval: ${step} · npm test -- --run` })
    expect(within(shellCard).getByTestId('kas-approval-detail')).toHaveTextContent('Shell command')
    const readCard = screen.getByRole('region', { name: `Needs your approval: ${step} · Read File · docs/note.txt` })
    expect(within(readCard).getByTestId('kas-approval-detail')).toHaveTextContent('Read File')
    expect(screen.getAllByText('npm test -- --run')).toHaveLength(1)
    // And: the run's own line does not say it a third time
    expect(screen.getAllByText(`Needs your approval: ${step}`)).toHaveLength(2)
  })

  it('gives two shell requests of one step a name each for a screen reader', () => {
    // Given: two runs whose Review steps ask to run different commands
    const ask = (key: string, command: string) => [kasApproval({ key, title: command, command })]
    renderWithProviders(<><KasRunCard row={kasRow()} approvals={ask('ap-1', 'npm test')} /><KasRunCard row={kasRow({ workflowId: 'wf-2' })} approvals={ask('ap-2', 'npm publish')} /></>)
    // Then: each region is named with its own command
    expect(screen.getByRole('region', { name: /Needs your approval: .+ · npm test$/ })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: /Needs your approval: .+ · npm publish$/ })).toBeInTheDocument()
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
        row={kasRow({ blocking: { nodeId: 'review', label: 'wf-coder', kind: 'question', sessionId: 's', toolCallId: null }, controls: kasControls({ primary: 'open', needsAttention: true }) })}
        approvals={[]}
      />,
    )
    expect(button(/respond in chat/i)).toBeEnabled()
    noButton(/open chat/i)
    expect(screen.getByText(/needs you: review/i)).toBeInTheDocument()
  })

  it('a run parked on its question says once that the step needs the person', () => {
    const blocking = { nodeId: 'review', label: 'wf-coder', kind: 'question' as const, sessionId: 's', toolCallId: null }
    const pause = { reason: 'awaiting_input', nodeId: 'review', message: null }
    renderWithProviders(<KasRunCard row={kasRow({ status: 'paused', blocking, pause, controls: kasControls({ primary: 'open', needsAttention: true }) })} approvals={[]} />)
    expect(screen.getByText(/review needs you\./i)).toBeInTheDocument()
    expect(screen.queryByText(/needs you: review/i)).toBeNull()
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

  it("an earlier control's failure goes once the next one is sent", async () => {
    // Given: a failed run whose Retry comes back refused
    vi.spyOn(api, 'kasRetryRun').mockRejectedValue(new Error('Nothing to retry.'))
    const again = vi.spyOn(api, 'kasRestartRun').mockResolvedValue({} as never)
    renderWithProviders(<KasRunCard row={kasFailedRow()} approvals={[]} />)
    const press = async (name: RegExp) => {
      const shown = screen.queryByRole('button', { name })
      if (shown) return fireEvent.click(shown)
      fireEvent.pointerDown(button(/more actions/i), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      fireEvent.click(await screen.findByRole('menuitem', { name }))
    }
    await press(/^retry failed steps$/i)
    expect(await screen.findByText('Nothing to retry.')).toBeInTheDocument()
    // When: the device's clock is set back, and the person runs it again, which is taken
    vi.spyOn(Date, 'now').mockReturnValue(Date.UTC(2020, 0, 1))
    await press(/^run again$/i)
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /run again/i }))
    await waitFor(() => expect(again).toHaveBeenCalledTimes(1))
    // Then: the card no longer shows the retry's failure
    await waitFor(() => expect(screen.queryByText('Nothing to retry.')).toBeNull())
  })

  it('a rejected plan change says so, and why', () => {
    renderWithProviders(<KasRunCard row={kasRow({ lastPlanUpdate: { outcome: 'rejected', reason: 'The step is already running.' } as never })} approvals={[]} />)
    expect(screen.getByTestId('kas-plan-update')).toHaveTextContent('The step is already running.')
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

describe('KasRunCard: two permission requests of one run, each with its own answer', () => {
  const A = kasApproval({ key: 'ap-a', title: 'Request A' })
  const B = kasApproval({ key: 'ap-b', title: 'Request B' })
  const card = (approvals = [A, B]) => <KasRunCard row={kasRow()} approvals={approvals} />
  const request = (title: string) => within(screen.getByRole('region', { name: new RegExp(title) }))
  const allow = (title: string) => request(title).getByRole('button', { name: 'Allow once' })
  const FAILED = 'Could not send that decision.'

  /** Draws both requests, answers A, and returns what settles each answer. */
  function answerA() {
    const settle: Record<string, { ok: () => Promise<void>; fail: (why: string) => Promise<void> }> = {}
    answer.mockImplementation(((key: string) => new Promise((resolve, reject) => {
      settle[key] = {
        ok: () => act(async () => { resolve({ answered: true }) }),
        fail: why => act(async () => { reject(new Error(why)) }),
      }
    })) as never)
    const { rerender } = renderWithProviders(card())
    fireEvent.click(allow('Request A'))
    return { settle, rerender }
  }

  it("keeps A's buttons inactive until A's own answer is in, also while B is answered", async () => {
    const { settle } = answerA()
    await waitFor(() => expect(allow('Request A')).toBeDisabled())
    expect(allow('Request B')).toBeEnabled()
    fireEvent.click(allow('Request B'))
    await waitFor(() => expect(allow('Request B')).toBeDisabled())
    expect(allow('Request A')).toBeDisabled()
    await settle['ap-b'].ok()
    await waitFor(() => expect(allow('Request B')).toBeEnabled())
    expect(allow('Request A')).toBeDisabled()
    expect(answer.mock.calls).toEqual([['ap-a', 'o-allow'], ['ap-b', 'o-allow']])
  })

  it('says on A that its answer failed after B was answered', async () => {
    const { settle } = answerA()
    await waitFor(() => expect(settle['ap-a']).toBeDefined())
    fireEvent.click(allow('Request B'))
    await waitFor(() => expect(settle['ap-b']).toBeDefined())
    await settle['ap-b'].ok()
    await settle['ap-a'].fail('The answer could not be logged, so it was not sent.')
    expect(await request('Request A').findByText('The answer could not be logged, so it was not sent.')).toBeInTheDocument()
    expect(request('Request A').getByText(FAILED)).toBeInTheDocument()
    expect(request('Request B').queryByText(FAILED)).toBeNull()
    expect(allow('Request A')).toBeEnabled()
  })

  it('says on each request why its own answer failed', async () => {
    const { settle } = answerA()
    await waitFor(() => expect(settle['ap-a']).toBeDefined())
    fireEvent.click(allow('Request B'))
    await waitFor(() => expect(settle['ap-b']).toBeDefined())
    await settle['ap-a'].fail('A was refused.')
    await settle['ap-b'].fail('B was refused.')
    expect(await request('Request A').findByText('A was refused.')).toBeInTheDocument()
    expect(await request('Request B').findByText('B was refused.')).toBeInTheDocument()
  })

  it('leaves B as it was when A goes away while its answer is on its way', async () => {
    const { settle, rerender } = answerA()
    await waitFor(() => expect(settle['ap-a']).toBeDefined())
    rerender(card([B]))
    await settle['ap-a'].fail('That approval is no longer waiting.')
    expect(screen.queryByRole('region', { name: 'Request A' })).toBeNull()
    expect(allow('Request B')).toBeEnabled()
    expect(screen.queryByText(FAILED)).toBeNull()
  })

  it('says so on a request another tab answered first, until that request goes away', async () => {
    const { settle, rerender } = answerA()
    await waitFor(() => expect(settle['ap-a']).toBeDefined())
    await settle['ap-a'].fail('That approval is no longer waiting.')
    expect(await request('Request A').findByText('That approval is no longer waiting.')).toBeInTheDocument()
    expect(request('Request B').queryByText(FAILED)).toBeNull()
    rerender(card([B]))
    expect(screen.queryByText(FAILED)).toBeNull()
  })
})

describe('KasRunCard: an allow names what it covers past the call', () => {
  const allowOnce = (grant?: KasOptionGrant | null) =>
    kasApproval({
      options: [
        { optionId: 'o-allow', kind: 'allow_once', name: 'Allow', grant },
        { optionId: 'o-reject', kind: 'reject_once', name: 'Deny', grant: { scope: 'once', match: null } },
      ],
    })
  const labels = () => within(screen.getByTestId('kas-approval')).getAllByRole('button').map(b => b.textContent).filter(Boolean)
  const EC2 = 'all aws ec2 commands'
  const RISK = 'High risk: this cloud command cannot be undone.'
  const SESSION: KasOptionGrant = { scope: 'session', match: null, sessionLimits: ['ask before a write'] }

  it.each<[string, KasOptionGrant | null | undefined, string]>([
    ['the Bot limit it covers for the session', SESSION, 'Allow for this session: ask before a write'],
    ['every limit it covers', { ...SESSION, sessionLimits: ['ask before a write', 'ask before a push'] }, 'Allow for this session: ask before a write and ask before a push'],
    ['the session alone when the gateway names no limit', { scope: 'session', match: null }, 'Allow for this session'],
    ['the cloud service it covers for the session', { scope: 'session', match: null, sessionServices: ['aws ec2'] }, `Allow for this session: ${EC2}`],
    ['that service beside a Bot limit', { ...SESSION, sessionServices: ['aws ec2'] }, `Allow for this session: ${EC2} and ask before a write`],
    ['the cloud service it covers for this run alone', { scope: 'run', match: null, runServices: ['aws ec2'] }, `Allow ${EC2} until this workflow ends`],
    ['the session limit beside what an always allow covers', { scope: 'step', match: 'command', sessionLimits: ['ask before a write'] }, 'Allow · Allow for this session: ask before a write'],
    ['nothing more for an always allow that covers the step alone', { scope: 'step', match: 'command' }, 'Allow'],
    ['nothing more for a yes to one call', { scope: 'once', match: null }, 'Allow'],
    ['nothing more from a gateway that sends no grant', undefined, 'Allow'],
  ])('says %s', (_what, grant, label) => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[allowOnce(grant)]} />)
    expect(labels()).toEqual([label, 'Deny'])
  })

  it('keeps Allow in a relayed pane, whose yes covers one call', () => {
    pane.relayed = true
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[allowOnce(SESSION)]} />)
    expect(labels()).toEqual(['Allow', 'Deny'])
  })

  it('answers with the option it was offered, whatever its words', async () => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[allowOnce(SESSION)]} />)
    fireEvent.click(button(/^allow for this session: ask before a write$/i))
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ap-1', 'o-allow'))
  })

  it('offers no always beside an allow that ends the limit for the session, and keeps Deny in sight', () => {
    const approval = allowOnce(SESSION)
    approval.options.splice(1, 0, { optionId: 'o-always', kind: 'allow_always', name: 'Always allow', grant: { ...SESSION, scope: 'step', match: 'command' } })
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[approval]} />)
    expect(labels()).toEqual(['Allow for this session: ask before a write', 'Deny'])
  })

  const CLOUD: [string, KasOptionGrant, string][] = [
    ['the session', { scope: 'session', match: null, sessionServices: ['aws ec2'] }, `Allow for this session: ${EC2}`],
    ['this run', { scope: 'run', match: null, runServices: ['aws ec2'] }, `Allow ${EC2} until this workflow ends`],
    ['this call alone, as in Normal', { scope: 'once', match: null }, 'Allow once'],
  ]
  const cloudCard = (grant: KasOptionGrant) => {
    const approval = { ...allowOnce(grant), irreversible: true }
    approval.options.splice(1, 0, { optionId: 'o-always', kind: 'allow_always', name: 'Always allow', grant: { ...grant, scope: 'step', match: 'command' } })
    approval.options.push({ optionId: 'o-never', kind: 'reject_always', name: 'Always deny', grant: { scope: 'step', match: null } })
    return approval
  }

  it.each(CLOUD)('warns before a cloud command that cannot be undone, allowed for %s', async (_what, grant, allow) => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[cloudCard(grant)]} />)
    // The warning, an allow that is not the filled button, and a Deny in sight.
    expect(screen.getByTestId('high-risk-line')).toHaveTextContent(RISK)
    expect(labels()).toEqual([allow, 'Deny'])
    expect(button(/^allow/i).className).not.toMatch(/\bbg-accent\b/)

    // The other refusal, and no second allow.
    fireEvent.pointerDown(button(/more answers/i), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    expect((await screen.findAllByRole('menuitem')).map(item => item.textContent)).toEqual(['Always deny'])
    fireEvent.click(screen.getByRole('menuitem', { name: 'Always deny' }))
    await waitFor(() => expect(answer).toHaveBeenCalledWith('ap-1', 'o-never'))
  })

  it('shows no such warning, and a filled allow, on any other request', () => {
    renderWithProviders(<KasRunCard row={kasRow()} approvals={[allowOnce(SESSION)]} />)
    expect(screen.queryByTestId('high-risk-line')).toBeNull()
    expect(button(/^allow for/i).className).toMatch(/\bbg-accent\b/)
  })
})
