/** The composer's lazy stack mounts only while its slot has something to show:
 *  a pinned ask, a gone ask's unsent note, or a gone ask's refused answer. A slot
 *  with none of them renders nothing and loads no chunk. */
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders } from '../../test/helpers'
import { api } from '../../api/client'
import { sendTurn, type SendReceipt } from '../../chat-core/transport/sendTurn'
import type { WaitingOnYouAsk } from '../../types'
import LazyWaitingOnYouStack from './LazyWaitingOnYouStack'
import { __resetWaitingDraftsForTests, setWaitingDraft } from './drafts'
import { __resetWaitingOnYouActionsForTests } from './useWaitingOnYouActions'
import { sharedCrewKeys } from '../../hooks/sharedCrew/sharedCrewSocket'

vi.mock('../../api/client', () => ({
  api: { dismissWaitingOnYou: vi.fn(), viewerOwnerOk: vi.fn() },
}))
vi.mock('../../chat-core/transport/sendTurn', async importOriginal => ({
  ...(await importOriginal<typeof import('../../chat-core/transport/sendTurn')>()),
  sendTurn: vi.fn(),
}))

// The real stack, counted: what the gate saves is the stack's render and its
// store reads, and an empty stack renders no DOM, so the DOM cannot show it.
const stackRenders = vi.hoisted(() => ({ count: 0 }))
vi.mock('./WaitingOnYouStack', async importOriginal => {
  const real = await importOriginal<typeof import('./WaitingOnYouStack')>()
  const Counted: typeof real.default = props => { stackRenders.count += 1; return real.default(props) }
  return { ...real, default: Counted }
})

const SLOT = 'chat-1'
// Chain: lazyRetry -> React.lazy -> the dynamic import -> the commit. A loaded
// coverage run can pass the 1000 ms default, so the wait allows 5000 ms.
const LAZY_CHAIN = { timeout: 5000 }

const ASK: WaitingOnYouAsk = {
  key: 'run-migration', ask_id: 'wy-00000000000000a1', title: 'Run the migration', detail: '', options: [], ts: 1795550000,
}

const receipt = (status: SendReceipt['status'], reason?: string, code?: string): SendReceipt =>
  ({ status, body: code ? { error: reason, code } : {}, ...(reason ? { reason } : {}) })

const INCARNATION = 'incarnation-1'

async function mount(asks: readonly WaitingOnYouAsk[], incarnation = INCARNATION) {
  const ui = (next: readonly WaitingOnYouAsk[], nextIncarnation = incarnation) => (
    <div data-testid="dock"><LazyWaitingOnYouStack slotKey={SLOT} incarnation={nextIncarnation} asks={next} agent="kirocrew" /></div>
  )
  const view = renderWithProviders(ui(asks))
  const push = (next: readonly WaitingOnYouAsk[], nextIncarnation = incarnation) => act(() => { view.rerender(ui(next, nextIncarnation)) })
  return { ...view, push }
}

async function cardShown(view: Awaited<ReturnType<typeof mount>>) {
  await screen.findByTestId('waiting-on-you-card', {}, LAZY_CHAIN)
  await waitFor(() => expect(view.queryClient.getQueryState([...sharedCrewKeys.viewer, 'owner-ok'])?.status).not.toBe('pending'))
}

beforeEach(() => {
  vi.mocked(api.dismissWaitingOnYou).mockReset()
  vi.mocked(api.viewerOwnerOk).mockReset()
  vi.mocked(sendTurn).mockReset()
  stackRenders.count = 0
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true as never)
  vi.mocked(sendTurn).mockResolvedValue(receipt('dispatched'))
})

afterEach(() => {
  vi.clearAllMocks()
  __resetWaitingDraftsForTests()
  __resetWaitingOnYouActionsForTests()
})

describe('the lazy composer stack', () => {
  it('unmounts the loaded stack once the slot has nothing to show', async () => {
    const view = await mount([ASK])
    await cardShown(view)
    stackRenders.count = 0
    view.push([])
    expect(stackRenders.count).toBe(0)
    expect(screen.getByTestId('dock')).toBeEmptyDOMElement()
  })

  it("keeps a gone ask's unsent note on its closed card", async () => {
    const view = await mount([ASK])
    await cardShown(view)
    fireEvent.change(screen.getByTestId('waiting-on-you-note'), { target: { value: 'half typed' } })
    view.push([])
    expect(screen.getByTestId('waiting-on-you-closed-note')).toHaveTextContent('half typed')
  })

  it('mounts for a note kept on this slot alone, with no ask pinned', async () => {
    // Loaded first, so a render that the gate let through would happen at once.
    const loaded = await mount([ASK])
    await cardShown(loaded)
    loaded.unmount()
    setWaitingDraft('chat-2', ASK, 'other slot', INCARNATION)
    stackRenders.count = 0
    const other = await mount([])
    expect(stackRenders.count).toBe(0)
    other.unmount()
    setWaitingDraft(SLOT, ASK, 'kept note', INCARNATION)
    await mount([])
    expect(await screen.findByTestId('waiting-on-you-closed-note', {}, LAZY_CHAIN)).toHaveTextContent('kept note')
  })

  it('does not mount a previous conversation draft when the slot key is reused', async () => {
    const view = await mount([ASK])
    await cardShown(view)
    fireEvent.change(screen.getByTestId('waiting-on-you-note'), { target: { value: 'private note' } })
    stackRenders.count = 0

    view.push([], 'incarnation-2')

    expect(stackRenders.count).toBe(0)
    expect(screen.getByTestId('dock')).toBeEmptyDOMElement()
    expect(screen.queryByTestId('waiting-on-you-card')).toBeNull()
    expect(screen.queryByTestId('waiting-on-you-stack')).toBeNull()
  })

  it('does not mount a previous conversation refusal when the slot key is reused', async () => {
    let refuse: (r: SendReceipt) => void = () => {}
    vi.mocked(sendTurn).mockReturnValue(new Promise<SendReceipt>(resolve => { refuse = resolve }))
    const view = await mount([ASK])
    await cardShown(view)
    fireEvent.click(screen.getByTestId('waiting-on-you-done'))
    view.push([])
    await act(async () => { refuse(receipt('refused', 'this ask is no longer pinned', 'waiting_on_you_stale')) })
    expect(await screen.findByTestId('waiting-on-you-orphan-error', {}, LAZY_CHAIN)).toBeInTheDocument()
    stackRenders.count = 0

    view.push([], 'incarnation-2')

    expect(stackRenders.count).toBe(0)
    expect(screen.getByTestId('dock')).toBeEmptyDOMElement()
    expect(screen.queryByTestId('waiting-on-you-stack')).toBeNull()
  })

  it('keeps a draft when returning to the same conversation', async () => {
    const first = await mount([ASK])
    await cardShown(first)
    fireEvent.change(screen.getByTestId('waiting-on-you-note'), { target: { value: 'still here' } })
    first.unmount()

    const second = await mount([ASK])
    await cardShown(second)
    expect(screen.getByTestId('waiting-on-you-note')).toHaveValue('still here')
  })

  it('mounts again to say an answer was refused after its ask went', async () => {
    let refuse: (r: SendReceipt) => void = () => {}
    vi.mocked(sendTurn).mockReturnValue(new Promise<SendReceipt>(resolve => { refuse = resolve }))
    const view = await mount([ASK])
    await cardShown(view)
    fireEvent.click(screen.getByTestId('waiting-on-you-done'))
    view.push([])
    expect(screen.getByTestId('dock')).toBeEmptyDOMElement()
    await act(async () => { refuse(receipt('refused', 'this ask is no longer pinned', 'waiting_on_you_stale')) })
    expect(await screen.findByTestId('waiting-on-you-orphan-error', {}, LAZY_CHAIN)).toHaveTextContent("Wait for the agent's reply before you answer again.")
  })
})
