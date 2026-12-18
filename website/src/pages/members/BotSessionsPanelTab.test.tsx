/**
 * The Bot page side panel's Sessions tab, for a session that is not open: it says
 * so and offers a reopen through the chat page's own resume path, then shows the
 * reopened session in the tab. A failed reopen stays put and says why.
 */
import { useState, type ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../test/helpers'
import { ApiError } from '../../api/apiError'
import { i18nT } from '../../i18n/t'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), crewWorkerRecap: vi.fn(), resumeChatSlot: vi.fn(), decideApproval: vi.fn() }))
// Whether the stub composer's own React keydown takes Escape, as the real
// textarea does when it cancels an optimize.
const composer = vi.hoisted(() => ({ takesEscape: false }))
vi.mock('../../api/client', () => ({ api }))
vi.mock('../../components/ChatPane', async () => {
  const { useContext } = await import('react')
  const { RunInTerminalScope } = await import('../../components/runInTerminalScope')
  return {
    default: function ChatPaneStub({ slotKey, focused, pushToTalk, onFocus }: { slotKey: string; focused?: boolean; pushToTalk?: boolean; onFocus?: () => void }) {
      const scope = useContext(RunInTerminalScope)
      return <>
        <button type="button" data-testid="chat-pane-stub" data-chat-pane={focused ? 'focused' : ''} data-push-to-talk={pushToTalk ? '1' : '0'} data-scope={scope ?? ''} onFocus={onFocus}>{slotKey}</button>
        <textarea aria-label="session composer" onKeyDown={e => { if (e.key === 'Escape' && composer.takesEscape) e.preventDefault() }} />
      </>
    },
  }
})

import BotSessionsPanelTab from './BotSessionsPanelTab'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { RunInTerminalScope } from '../../components/runInTerminalScope'
import { pressMouse } from '../../test/mousePress'

const ROOT = 'dm-ada'

function mount(onOpenKey = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots: [] } } as never)
  const view = render(
    <QueryClientProvider client={qc}><Provider store={store}>
      <BotSessionsPanelTab root={ROOT} mateName="Ada" liveSlots={[]} slotsLoaded openKey="chat-old"
        onOpenKey={onOpenKey} onOpenInChat={vi.fn()} />
    </Provider></QueryClientProvider>,
  )
  return { onOpenKey, store, view }
}

beforeEach(() => {
  api.crewWorkers.mockResolvedValue({ root: ROOT, workers: [{ key: 'chat-old', title: 'Old task', agent: 'kirocrew', status: 'closed', group: 'done', last_activity: '', ledger_item: '', created_by: ROOT }] })
  api.resumeChatSlot.mockReset()
  api.decideApproval.mockReset()
})

describe('BotSessionsPanelTab Escape', () => {
  it('goes Back on Escape, but not when an owner inside took the press', async () => {
    const onOpenKey = vi.fn()
    mount(onOpenKey)
    const reopen = await screen.findByTestId('bot-session-reopen')
    reopen.addEventListener('keydown', e => e.preventDefault(), { once: true })
    fireEvent.keyDown(reopen, { key: 'Escape' })
    expect(onOpenKey).not.toHaveBeenCalled()
    fireEvent.keyDown(reopen, { key: 'Escape' })
    expect(onOpenKey).toHaveBeenCalledWith(null)
  })

  it('leaves an Escape that ends an IME composition alone', async () => {
    const onOpenKey = vi.fn()
    mount(onOpenKey)
    const reopen = await screen.findByTestId('bot-session-reopen')
    fireEvent.keyDown(reopen, { key: 'Escape', isComposing: true })
    fireEvent.keyDown(reopen, { key: 'Escape', keyCode: 229 })
    expect(onOpenKey).not.toHaveBeenCalled()
  })
})

// The open session answers Escape through the Escape stack (issue #25202).
describe('BotSessionsPanelTab Escape order', () => {
  function Layer({ name, priority, log }: { name: string; priority: number; log: string[] }) {
    const [open, setOpen] = useState(true)
    useEscapeLayer(open, () => { log.push(name); setOpen(false) }, priority)
    return null
  }

  function mountOpen(extra?: ReactNode, before?: ReactNode) {
    const onOpenKey = vi.fn()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ dashboard: { slots: [{ key: 'chat-live', title: 'Live task', mate_root: ROOT, project: '/w/live', messages: 1, running: false }] } } as never)
    render(
      <QueryClientProvider client={qc}><Provider store={store}>
        {before}
        <BotSessionsPanelTab root={ROOT} mateName="Ada" liveSlots={[]} slotsLoaded openKey="chat-live"
          onOpenKey={onOpenKey} onOpenInChat={vi.fn()} />
        {extra}
      </Provider></QueryClientProvider>,
    )
    return onOpenKey
  }

  beforeEach(() => { composer.takesEscape = false })

  it('closes a menu opened over the session first, then goes Back, and never closes a surface below it', async () => {
    const log: string[] = []
    const onOpenKey = mountOpen(<>
      <Layer name="docked panel" priority={ESCAPE_PRIORITY.composer - 10} log={log} />
      <Layer name="menu" priority={ESCAPE_PRIORITY.menu} log={log} />
    </>)
    const box = await screen.findByLabelText('session composer')
    fireEvent.keyDown(box, { key: 'Escape' })
    expect(log).toEqual(['menu'])
    expect(onOpenKey).not.toHaveBeenCalled()
    fireEvent.keyDown(box, { key: 'Escape' })
    expect(onOpenKey).toHaveBeenCalledWith(null)
    // The docked panel below the session never saw a press aimed inside it.
    expect(log).toEqual(['menu'])
  })

  it('asks the composer\'s layer first even when it registered before the session\'s', async () => {
    // The stack re-registers every layer when a hidden local Crew comes back,
    // children first, so the composer's optimize-cancel layer can end up older
    // than the session's. At equal priority the newer one would answer first.
    const log: string[] = []
    const onOpenKey = mountOpen(undefined, <Layer name="optimize cancel" priority={ESCAPE_PRIORITY.composer} log={log} />)
    const box = await screen.findByLabelText('session composer')
    fireEvent.keyDown(box, { key: 'Escape' })
    expect(log).toEqual(['optimize cancel'])
    expect(onOpenKey).not.toHaveBeenCalled()
    fireEvent.keyDown(box, { key: 'Escape' })
    expect(onOpenKey).toHaveBeenCalledWith(null)
  })

  it('goes Back on an Escape from the chat box only after the composer\'s own key handlers pass on it', async () => {
    const onOpenKey = mountOpen()
    const box = await screen.findByLabelText('session composer')
    // The composer's React keydown takes the press (an optimize is cancelled).
    composer.takesEscape = true
    fireEvent.keyDown(box, { key: 'Escape' })
    expect(onOpenKey).not.toHaveBeenCalled()
    // A dictation that starts after the session opened listens on document
    // bubble and takes the press: it is discarded, and the session stays.
    composer.takesEscape = false
    const discard = vi.fn((e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented) e.preventDefault() })
    document.addEventListener('keydown', discard)
    try {
      fireEvent.keyDown(box, { key: 'Escape' })
      expect(discard).toHaveBeenCalledTimes(1)
      expect(onOpenKey).not.toHaveBeenCalled()
    } finally {
      document.removeEventListener('keydown', discard)
    }
    // Nobody in the composer wants it: Back, and the press is spent.
    const later = vi.fn((e: KeyboardEvent) => e.defaultPrevented)
    window.addEventListener('keydown', later)
    try {
      fireEvent.keyDown(box, { key: 'Escape' })
      expect(onOpenKey).toHaveBeenCalledWith(null)
      expect(later).toHaveReturnedWith(true)
    } finally {
      window.removeEventListener('keydown', later)
    }
  })
})

describe('BotSessionsPanelTab open session pane', () => {
  function mountLive(onPaneFocusChange = vi.fn()) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ dashboard: { slots: [{ key: 'chat-live', title: 'Live task', mate_root: ROOT, project: '/w/live', messages: 1, running: false }] } } as never)
    const tree = (panelHidden: boolean) => (
      <QueryClientProvider client={qc}><Provider store={store}>
        <RunInTerminalScope.Provider value="page-scope">
          <BotSessionsPanelTab root={ROOT} mateName="Ada" liveSlots={[]} slotsLoaded openKey="chat-live"
            onOpenKey={vi.fn()} onOpenInChat={vi.fn()} onPaneFocusChange={onPaneFocusChange} panelHidden={panelHidden} />
          <div data-chat-pane=""><input aria-label="bot composer" /></div>
          <p>Bot reply text</p>
        </RunInTerminalScope.Provider>
      </Provider></QueryClientProvider>
    )
    const { rerender } = render(tree(false))
    return { hide: (hidden: boolean) => rerender(tree(hidden)) }
  }

  it('gives the dictation key back while the side panel is hidden with focus still inside', async () => {
    const onPaneFocusChange = vi.fn()
    const { hide } = mountLive(onPaneFocusChange)
    const pane = await screen.findByTestId('chat-pane-stub')
    act(() => { pane.focus() })
    expect(pane).toHaveAttribute('data-push-to-talk', '1')
    hide(true)
    expect(pane).toHaveAttribute('data-push-to-talk', '0')
    expect(pane).toHaveAttribute('data-chat-pane', '')
    expect(onPaneFocusChange).toHaveBeenLastCalledWith(false)
    hide(false)
    expect(pane).toHaveAttribute('data-push-to-talk', '1')
    expect(onPaneFocusChange).toHaveBeenLastCalledWith(true)
  })

  it('answers Run in terminal with its own bridge, not the page\'s', async () => {
    mountLive()
    const pane = await screen.findByTestId('chat-pane-stub')
    expect(pane.getAttribute('data-scope')).toBeTruthy()
    expect(pane.getAttribute('data-scope')).not.toBe('page-scope')
  })

  it('is the focused pane, with the dictation key, while focus is in it, and not after focus or a press elsewhere', async () => {
    const onPaneFocusChange = vi.fn()
    mountLive(onPaneFocusChange)
    const pane = await screen.findByTestId('chat-pane-stub')
    expect(pane).toHaveAttribute('data-chat-pane', '')
    expect(pane).toHaveAttribute('data-push-to-talk', '0')
    act(() => { pane.focus() })
    expect(pane).toHaveAttribute('data-chat-pane', 'focused')
    expect(pane).toHaveAttribute('data-push-to-talk', '1')
    expect(onPaneFocusChange).toHaveBeenLastCalledWith(true)
    act(() => { screen.getByLabelText('bot composer').focus() })
    expect(pane).toHaveAttribute('data-chat-pane', '')
    expect(onPaneFocusChange).toHaveBeenLastCalledWith(false)
    act(() => { pane.focus() })
    // A press on text that takes no focus releases it too.
    pressMouse(screen.getByText('Bot reply text'))
    expect(pane).toHaveAttribute('data-chat-pane', '')
  })
})

describe('BotSessionsPanelTab header and reads', () => {
  it('says so when the session list cannot be read', async () => {
    api.crewWorkers.mockRejectedValue(Object.assign(new Error('boom'), { status: 500 }))
    mount()
    expect(await screen.findByText('Could not load the full session list. Showing the open sessions.')).toBeInTheDocument()
  })

  it('opens the chat page through the host on a plain click of Open in chat', async () => {
    const onOpenInChat = vi.fn()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}><Provider store={createTestStore({ dashboard: { slots: [] } } as never)}>
        <BotSessionsPanelTab root={ROOT} mateName="Ada" liveSlots={[]} slotsLoaded openKey="chat-old"
          onOpenKey={vi.fn()} onOpenInChat={onOpenInChat} />
      </Provider></QueryClientProvider>,
    )
    const link = await screen.findByTestId('bot-session-open-in-chat')
    expect(link).toHaveAttribute('href', '/chat?sid=chat-old')
    fireEvent.click(link)
    expect(onOpenInChat).toHaveBeenCalledWith('chat-old')
  })
})

describe('BotSessionsPanelTab closed session', () => {
  it('reopens it and shows the reopened key in the tab', async () => {
    api.resumeChatSlot.mockResolvedValue({ ok: true, key: 'chat-old-2', mode: 'default', messages: [] })
    const { onOpenKey, store } = mount()
    const activeBefore = store.getState().chat.activeSlot
    await waitFor(() => expect(screen.getByTestId('bot-session-title')).toHaveTextContent('Old task'))
    expect(screen.queryByTestId('chat-pane-stub')).toBeNull()
    fireEvent.click(screen.getByTestId('bot-session-reopen'))
    await waitFor(() => expect(onOpenKey).toHaveBeenCalledWith('chat-old-2'))
    expect(api.resumeChatSlot).toHaveBeenCalledWith('dashboard_chat-old', 'Old task')
    // Listed for the panel, but the chat page's active session stays where it was.
    expect(store.getState().dashboard.slots.map((r: { key: string }) => r.key)).toContain('chat-old-2')
    expect(store.getState().chat.activeSlot).toBe(activeBefore)
    // The button is usable again, not left busy.
    expect(screen.getByTestId('bot-session-reopen')).not.toHaveAttribute('aria-busy')
  })

  it('drops a reopen that answers after the person left the session', async () => {
    let answer: (v: unknown) => void = () => {}
    api.resumeChatSlot.mockReturnValue(new Promise(r => { answer = r }))
    const { onOpenKey, view } = mount()
    fireEvent.click(await screen.findByTestId('bot-session-reopen'))
    view.unmount()
    answer({ ok: true, key: 'chat-old-2', mode: 'default', messages: [] })
    await new Promise(r => setTimeout(r, 0))
    expect(onOpenKey).not.toHaveBeenCalled()
  })

  it('stays on the closed session and says the reopen failed', async () => {
    api.resumeChatSlot.mockResolvedValue({ ok: false, key: 'chat-old', messages: [] })
    const { onOpenKey } = mount()
    fireEvent.click(await screen.findByTestId('bot-session-reopen'))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(onOpenKey).not.toHaveBeenCalled()
  })
})

// A turn an app woke the Bot in runs on the app's own session: the tab reads it,
// never types to it, reopens it or sends it to the chat page.
describe('BotSessionsPanelTab app wake', () => {
  function mountWake(slots: object[], workers: object[]) {
    api.crewWorkers.mockResolvedValue({ root: ROOT, workers })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ dashboard: { slots } } as never)
    render(
      <QueryClientProvider client={qc}><Provider store={store}>
        <BotSessionsPanelTab root={ROOT} mateName="Ada" liveSlots={slots as never} slotsLoaded openKey="resp-g-wabc"
          onOpenKey={vi.fn()} onOpenInChat={vi.fn()} />
      </Provider></QueryClientProvider>,
    )
  }

  // The owner-only list names the app; the shared slot row never carries it.
  const RUNNING = [{
    key: 'resp-g-wabc', title: 'Kiro Software Factory', agent: 'ada', status: 'working', group: 'working',
    last_activity: '', ledger_item: '', created_by: ROOT, woken_by: 'Kiro Software Factory',
  }]

  it('reads "app" for a running wake until the owner list names it', async () => {
    api.crewWorkers.mockReturnValue(new Promise(() => {}))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const slots = [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true }]
    const store = createTestStore({ dashboard: { slots } } as never)
    render(
      <QueryClientProvider client={qc}><Provider store={store}>
        <BotSessionsPanelTab root={ROOT} mateName="Ada" liveSlots={slots as never} slotsLoaded openKey="resp-g-wabc"
          onOpenKey={vi.fn()} onOpenInChat={vi.fn()} />
      </Provider></QueryClientProvider>,
    )
    expect(await screen.findByTestId('bot-session-wake-now')).toHaveTextContent('Working for app')
    expect(screen.queryByTestId('chat-pane-stub')).toBeNull()
    expect(screen.queryByTestId('bot-session-reopen')).toBeNull()
  })

  // shortcut: a wake waiting on a question (`needs_input`) reads as working; say it waits for an answer once the view carries that state.
  it('shows a wake waiting on a question as working, read-only', async () => {
    mountWake(
      [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true, needs_input: true }],
      RUNNING,
    )
    await waitFor(() => expect(screen.getByTestId('bot-session-wake-now')).toHaveTextContent('Working for Kiro Software Factory'))
    expect(screen.queryByTestId('chat-pane-stub')).toBeNull()
    expect(screen.queryByTestId('bot-session-wake-approval')).toBeNull()
  })

  it('shows a running wake read-only, naming the app', async () => {
    mountWake(
      [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true }],
      RUNNING,
    )
    await waitFor(() => expect(screen.getByTestId('bot-session-wake-now')).toHaveTextContent('Working for Kiro Software Factory'))
    expect(screen.getByTestId('bot-session-wake')).toHaveTextContent("Kiro Software Factory woke Ada. You can't type to this session.")
    expect(screen.queryByTestId('chat-pane-stub')).toBeNull()
    expect(screen.queryByTestId('bot-session-open-in-chat')).toBeNull()
    expect(screen.queryByTestId('bot-session-recap-toggle')).toBeNull()
  })

  it('answers a running wake\'s tool approval in place', async () => {
    api.decideApproval.mockResolvedValue({ ok: true })
    mountWake(
      [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true, pending_approval: true,
        pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'Read the build log', tool_input: '{"path":"build.log"}', tool_kind: 'read' } }],
      RUNNING,
    )
    expect(await screen.findByTestId('bot-session-wake-approval')).toHaveTextContent('Read the build log')
    const input = screen.getByTestId('approval-input')
    expect(input).toHaveAttribute('data-cued-scroll')
    expect(input).toHaveTextContent('{"path":"build.log"}')
    expect(input).toHaveAccessibleName(i18nT('components.crewMode.approval_input_label'))
    expect(input).toHaveAttribute('tabindex', '0')
    expect(screen.queryByTestId('bot-session-wake-note')).toBeNull()
    expect(screen.getByTestId('bot-session-wake-approve')).toHaveClass('bg-accent')
    fireEvent.click(screen.getByTestId('bot-session-wake-approve'))
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith({ origin: 'native', id: 'r1', slot: 'resp-g-wabc', mid: 'm1' }, 'approve'))
  })

  it('rejects only the call it shows, not the rest of a native batch', async () => {
    api.decideApproval.mockResolvedValue({ ok: true })
    mountWake(
      [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true, pending_approval: true,
        pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'rm', tool_input: 'x', tool_kind: 'execute' } }],
      RUNNING,
    )
    fireEvent.click(await screen.findByTestId('bot-session-wake-reject'))
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith({ origin: 'native', id: 'r1', slot: 'resp-g-wabc', mid: 'm1' }, 'reject_once'))
  })

  it.each(['approve', 'reject'])('shows an expired approval as settled after %s', async (action) => {
    api.decideApproval.mockRejectedValue(new ApiError(404, 'no pending approval', JSON.stringify({
      error: 'no pending approval', code: 'approval_not_pending',
    })))
    mountWake(
      [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true, pending_approval: true,
        pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'Read the build log', tool_input: '{"path":"build.log"}', tool_kind: 'read' } }],
      RUNNING,
    )
    fireEvent.click(await screen.findByTestId(`bot-session-wake-${action}`))
    expect(await screen.findByRole('status')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
    expect(screen.queryByTestId('bot-session-wake-approve')).toBeNull()
    expect(screen.queryByTestId('bot-session-wake-reject')).toBeNull()
    expect(screen.queryByText(i18nT('components.approvalCard.decision_failed'))).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('keeps a failed decision retryable for a plain failure', async () => {
    api.decideApproval.mockRejectedValue(new Error('Failed to fetch'))
    mountWake(
      [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true, pending_approval: true,
        pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'Read the build log', tool_input: '{"path":"build.log"}', tool_kind: 'read' } }],
      RUNNING,
    )
    fireEvent.click(await screen.findByTestId('bot-session-wake-approve'))
    expect(await screen.findByRole('alert')).toHaveTextContent(i18nT('components.approvalCard.decision_failed'))
    expect(screen.getByTestId('bot-session-wake-approve')).toBeEnabled()
    expect(screen.getByTestId('bot-session-wake-reject')).toBeEnabled()
    expect(screen.queryByText(i18nT('components.approvalCard.approval_no_longer_pending'))).toBeNull()
  })

  it('warns before an irreversible cloud command and offers Allow once', async () => {
    mountWake(
      [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true, pending_approval: true,
        pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'aws s3 rb', tool_input: 's3://b', tool_kind: 'execute', soft_confirm: 'aws-s3-rb', soft_confirm_why: 'Deletes the bucket.' } }],
      RUNNING,
    )
    expect(await screen.findByTestId('soft-confirm-warning')).toHaveTextContent('Deletes the bucket.')
    expect(screen.getByTestId('bot-session-wake-approve')).toHaveTextContent('Allow once')
    expect(screen.getByTestId('bot-session-wake-approve')).not.toHaveClass('bg-accent')
  })

  it('offers Reject alone for a deny-rule override', async () => {
    mountWake(
      [{ key: 'resp-g-wabc', title: '', agent: 'ada', messages: 1, running: true, pending_approval: true,
        pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'rm', tool_input: '-rf x', tool_kind: 'execute', deny_override: '1' } }],
      RUNNING,
    )
    expect(await screen.findByTestId('bot-session-wake-reject')).toBeInTheDocument()
    expect(screen.queryByTestId('bot-session-wake-approve')).toBeNull()
    await waitFor(() => expect(screen.getByTestId('bot-session-wake-blocked').textContent).toBe("A Kiro Crew rule blocks this command. A turn Kiro Software Factory started can't override it."))
  })

  it('shows an ended wake with its reply and no reopen', async () => {
    mountWake([], [{
      key: 'resp-g-wabc', title: 'Kiro Software Factory', agent: 'ada', status: 'closed', group: 'done',
      last_activity: '', ledger_item: '', created_by: ROOT, summary: 'Filed the bug as #12.',
      woken_by: 'Kiro Software Factory', wake_result: 'completed',
    }])
    expect(await screen.findByTestId('bot-session-wake-reply')).toHaveTextContent('Filed the bug as #12.')
    const wake = screen.getByTestId('bot-session-wake')
    expect(wake).toHaveAttribute('data-cued-scroll')
    expect(wake).toHaveAttribute('tabindex', '0')
    expect(wake).toHaveAttribute('role', 'region')
    expect(wake).toHaveAccessibleName(i18nT('pages.membersPage.sessions_panel_wake_reply'))
    expect(screen.queryByTestId('bot-session-reopen')).toBeNull()
    expect(screen.getByTestId('bot-session-title')).toHaveTextContent('Kiro Software Factory')
    expect(screen.queryByTestId('bot-session-wake-result')).toBeNull()
  })

  it('does not claim an evicted wake ended with no reply', async () => {
    await act(async () => { mountWake([], []) })
    expect(screen.getByTestId('bot-session-wake-note')).toBeInTheDocument()
    expect(screen.queryByTestId('bot-session-wake-reply')).toBeNull()
    expect(screen.queryByTestId('bot-session-wake-no-reply')).toBeNull()
  })

  it('says a retained completed wake ended with no reply', async () => {
    mountWake([], [{
      key: 'resp-g-wabc', title: 'Kiro Software Factory', agent: 'ada', status: 'closed', group: 'done',
      last_activity: '', ledger_item: '', created_by: ROOT, summary: '',
      woken_by: 'Kiro Software Factory', wake_result: 'completed',
    }])
    expect(await screen.findByTestId('bot-session-wake-no-reply')).toHaveTextContent('The turn ended with no reply.')
    expect(screen.queryByTestId('bot-session-wake-reply')).toBeNull()
  })

  it('says an ended wake failed', async () => {
    mountWake([], [{
      key: 'resp-g-wabc', title: 'Kiro Software Factory', agent: 'ada', status: 'closed', group: 'done',
      last_activity: '', ledger_item: '', created_by: ROOT, summary: '',
      woken_by: 'Kiro Software Factory', wake_result: 'failed',
    }])
    const result = await screen.findByTestId('bot-session-wake-result')
    expect(result).toHaveTextContent('The turn failed.')
    expect(screen.getByTestId('bot-session-title').previousElementSibling).toHaveClass('text-danger')
    expect(result.querySelector('[role="alert"]')).not.toBeNull()
    expect(screen.queryByTestId('bot-session-wake-no-reply')).toBeNull()
  })
})
