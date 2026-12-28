/**
 * Switch All Sessions panel: a model-roster fetch failure must be visible.
 *
 * The panel's list comes from the shared `['available-models', 'acp']` query,
 * and the ACP adapter never rejects that query: a failed `/api/models` resolves
 * with the last-good cached list or Auto alone and flips the provider's degraded
 * flag. Without a notice, the panel shows that one-entry list as if it were the
 * whole catalog, and the user can apply Auto to every session — which resets
 * every conversation — while believing their model simply went away.
 *
 * Each failure signature the adapter can produce gets its own case, plus the
 * live-success case that must NOT show the notice. Radix DropdownMenu cannot be
 * opened by mouse in jsdom, so the header ⋮ is activated by keyboard.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { markModelsDegraded } from '../providers/modelListHealth'
import { EFFORT_LEVELS, effortLabel } from '../lib/effort'
import type { RootState } from '../store'

// Render framer-motion elements as plain DOM because jsdom cannot run projection.
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children') continue
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  // One component per tag: a fresh type on every read would remount the subtree.
  const byTag = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!byTag.has(tag)) byTag.set(tag, make(tag))
      return byTag.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
  }
})

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))

vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({
  models: vi.fn(),
  chatSlotsModel: vi.fn(),
  chatFolders: vi.fn(),
  chatTags: vi.fn(),
  tagColumns: vi.fn(),
  kirocrewConfig: vi.fn(),
  sessions: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as unknown as Record<string, unknown>, {
    get: (target, prop: string) => (prop in target ? target[prop] : vi.fn().mockResolvedValue([])),
  }),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import { waitForMenuFocusRestore } from './focusRestore'

const SLOTS = [
  { key: 'k-a', title: 'Idle A', running: false, messages: 1 },
  { key: 'k-b', title: 'Idle B', running: false, messages: 1 },
]

const LIVE_ROSTER = [
  { model_name: 'auto', description: 'Default' },
  { model_name: 'opus-4.8', description: 'Opus' },
  { model_name: 'sonnet-4.7', description: 'Sonnet' },
]

/** The adapter's own cache slot: a good list from an earlier live fetch. */
const MODELS_CACHE_KEY = 'kc.acp.models.v1'

let lastQc: QueryClient

function renderSidebar(slots: Record<string, unknown>[] = SLOTS) {
  const defaults = createTestStore().getState()
  const store = createTestStore({
    dashboard: {
      ...defaults.dashboard,
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      ...defaults.chat,
      activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {},
      automations: {}, workflowRuns: {}, subagentQueued: {}, slotHistory: [],
      revealRequest: null, revealNonce: 0,
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  lastQc = qc
  qc.setQueryData(['chat-folders'], [])
  qc.setQueryData(['tag-columns'], [])
  const tree = (list: Record<string, unknown>[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={list as typeof SLOTS} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false}
              defaultAgent="" installedAgents={[{ name: 'builder', source: 'builtin' }]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const { rerender } = render(tree(slots))
  /** Re-render with a new slot list, as a slots push does. */
  return (list: Record<string, unknown>[]) => rerender(tree(list))
}

async function openSwitchAllPanel() {
  fireEvent.keyDown(screen.getAllByLabelText('More options')[0], { key: 'Enter' })
  const item = await screen.findByText('Switch all to model…')
  // Opening the panel starts the roster fetch. Its failure handling flips the module-level degraded
  // and auth flags a few microtasks after the click, so the click runs in an async act.
  await act(async () => { fireEvent.click(item) })
  expect(screen.getByText('Switch All Sessions')).toBeTruthy()
}

/** The model IDS the listbox offers, in order — read off `data-model-id`, the
 *  value a pick sends, not the row text (Auto's row carries a translated
 *  description and a live roster may carry a credit badge). */
const optionIds = () =>
  within(screen.getByRole('listbox', { name: 'Model list' }))
    .getAllByRole('option')
    .map(o => o.querySelector('[data-model-id]')?.getAttribute('data-model-id'))

beforeEach(() => {
  localStorage.clear()
  // The degraded flag is module-level and survives between tests; every case
  // starts from "never fetched" so the notice it observes is its own fetch's.
  markModelsDegraded('acp', false)
  mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: [] })
  mocks.chatFolders.mockResolvedValue([])
  mocks.chatTags.mockResolvedValue([])
  mocks.tagColumns.mockResolvedValue([])
  mocks.sessions.mockResolvedValue({ sessions: [], has_more: false })
  mocks.kirocrewConfig.mockResolvedValue({ dashboard: { recent_tint_count: 3 } })
})
afterEach(() => {
  vi.clearAllMocks()
})

describe('ChatSidebar — Switch All Sessions roster failure', () => {
  it('shows the notice when /api/models rejects and only Auto is offered', async () => {
    mocks.models.mockRejectedValue(new Error('503'))
    renderSidebar()
    await openSwitchAllPanel()
    const notice = await screen.findByTestId('bulk-model-roster-error')
    expect(notice.getAttribute('role')).toBe('alert')
    expect(notice.textContent).toContain("Couldn't load the model list")
    // The placeholder list is still rendered underneath: the notice explains
    // it, it does not replace it.
    expect(optionIds()).toEqual(['auto'])
  })

  it('shows the notice when /api/models resolves with an empty list', async () => {
    mocks.models.mockResolvedValue([])
    renderSidebar()
    await openSwitchAllPanel()
    expect(await screen.findByTestId('bulk-model-roster-error')).toBeTruthy()
    expect(optionIds()).toEqual(['auto'])
  })

  it('shows the notice when a failed fetch serves the last-good cached list', async () => {
    // The hardest case to notice by eye: the list is populated, just stale.
    localStorage.setItem(MODELS_CACHE_KEY, JSON.stringify({
      ts: Date.now(),
      models: [{ name: 'auto', description: '' }, { name: 'opus-4.8', description: 'Opus' }],
    }))
    mocks.models.mockRejectedValue(new Error('network'))
    renderSidebar()
    await openSwitchAllPanel()
    expect(await screen.findByTestId('bulk-model-roster-error')).toBeTruthy()
    expect(optionIds()).toEqual(['auto', 'opus-4.8'])
  })

  it('shows nothing on a live success', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar()
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    expect(screen.queryByTestId('bulk-model-roster-error')).toBeNull()
  })

  it('Retry refetches the roster and the notice clears on a live success', async () => {
    mocks.models.mockRejectedValueOnce(new Error('503')).mockResolvedValue(LIVE_ROSTER)
    renderSidebar()
    await openSwitchAllPanel()
    await screen.findByTestId('bulk-model-roster-error')
    expect(mocks.models).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(mocks.models).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('bulk-model-roster-error')).toBeNull())
    expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7'])
  })

  it('unpicks a cached model the refreshed roster no longer lists', async () => {
    // The degraded list is the last-good cache, so a model can be picked from
    // it that a successful Retry then drops. The backend accepts any
    // non-registry id, so a Switch with the stale pick would reset every
    // session onto a model kiro-cli refuses. The pick must not survive the
    // roster that dropped it.
    localStorage.setItem(MODELS_CACHE_KEY, JSON.stringify({
      ts: Date.now(),
      models: [{ name: 'auto', description: '' }, { name: 'opus-4.8', description: 'Opus' }, { name: 'retired-1', description: 'Gone' }],
    }))
    mocks.models.mockRejectedValueOnce(new Error('503')).mockResolvedValue(LIVE_ROSTER)
    renderSidebar()
    await openSwitchAllPanel()
    await screen.findByTestId('bulk-model-roster-error')
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'retired-1']))
    fireEvent.click(screen.getByRole('option', { name: /retired-1/ }))
    const switchBtn = () => screen.getByRole('button', { name: /^Switch \d+ sessions?$/ })
    expect(switchBtn()).not.toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    // No option is selected any more, and Switch is inert until a new pick.
    expect(screen.queryByRole('option', { selected: true })).toBeNull()
    expect(switchBtn()).toBeDisabled()
    fireEvent.click(switchBtn())
    expect(mocks.chatSlotsModel).not.toHaveBeenCalled()
    // A pick that IS listed still arms Switch as before.
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    expect(switchBtn()).not.toBeDisabled()
    fireEvent.click(switchBtn())
    await waitFor(() => expect(mocks.chatSlotsModel).toHaveBeenCalledWith('sonnet-4.7', true, undefined))
  })

  it('keeps the notice out of the Cancel/Switch row and above the listbox', async () => {
    // The button row is at the two-button limit and an inline notice inside it
    // wraps one character per line at sidebar width (#10814's finding), so the
    // roster notice owns a row of its own, before the list it explains.
    mocks.models.mockRejectedValue(new Error('503'))
    renderSidebar()
    await openSwitchAllPanel()
    const notice = await screen.findByTestId('bulk-model-roster-error')
    const row = screen.getByText('Cancel').closest('button')!.parentElement!
    expect(row.contains(notice)).toBe(false)
    const listbox = screen.getByRole('listbox', { name: 'Model list' })
    expect(listbox.compareDocumentPosition(notice) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy()
    // Block variant: the boxed banner, not the inline-flex span.
    expect(notice.tagName).toBe('DIV')
    expect(notice.className).not.toMatch(/\binline-flex\b/)
  })
})

describe('ChatSidebar — Switch All Sessions already-on-target line (#11103)', () => {
  const switchBtn = () => screen.getByRole('button', { name: /^Switch \d+ sessions?$/ })

  it('names the sessions the count leaves out because they already use the pick', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar([
      { key: 'k-a', title: 'A', running: false, messages: 1, model: 'opus-4.8' },
      { key: 'k-b', title: 'B', running: false, messages: 1, model: 'sonnet-4.7' },
      { key: 'k-c', title: 'C', running: false, messages: 1, model: 'opus-4.8' },
    ])
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    // No pick yet: nothing to account for.
    expect(screen.queryByTestId('bulk-model-on-target')).toBeNull()
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    expect(switchBtn().textContent).toBe('Switch 1 session')
    expect(screen.getByTestId('bulk-model-on-target').textContent).toBe('2 sessions already use this model: A and C')
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    expect(switchBtn().textContent).toBe('Switch 2 sessions')
    expect(screen.getByTestId('bulk-model-on-target').textContent).toBe('1 session already uses this model: B')
  })

  it('explains a disabled Switch 0 when every session is already on the pick', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar([
      { key: 'k-a', title: 'A', running: false, messages: 1, model: 'sonnet-4.7' },
      { key: 'k-b', title: 'B', running: true, messages: 1, model: 'sonnet-4.7' },
    ])
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    expect(switchBtn().textContent).toBe('Switch 0 sessions')
    expect(switchBtn()).toBeDisabled()
    expect(screen.getByTestId('bulk-model-on-target').textContent).toBe('2 sessions already use this model: A and B')
    // The running session is already on the pick, so it is not ALSO counted
    // by the skip checkbox: the panel's numbers add up to the 2 rows.
    expect(screen.queryByRole('checkbox', { name: /running session/ })).toBeNull()
  })

  it('counts a running session once, in the skip line or the on-target line', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar([
      { key: 'k-a', title: 'A', running: true, messages: 1, model: 'sonnet-4.7' },
      { key: 'k-b', title: 'B', running: true, messages: 1, model: 'opus-4.8' },
      { key: 'k-c', title: 'C', running: false, messages: 1, model: 'opus-4.8' },
    ])
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    // Before a pick, every running session is skippable.
    expect(screen.getByRole('checkbox', { name: 'Skip 2 running sessions' })).toBeTruthy()
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    // 1 already on sonnet (running) + 1 running skipped + 1 to switch = 3 rows.
    expect(screen.getByTestId('bulk-model-on-target').textContent).toBe('1 session already uses this model: A')
    expect(screen.getByRole('checkbox', { name: 'Skip 1 running session' })).toBeTruthy()
    expect(switchBtn().textContent).toBe('Switch 1 session')
  })

  it('shows no line when no session is on the pick', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar()
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    expect(switchBtn().textContent).toBe('Switch 2 sessions')
    expect(screen.queryByTestId('bulk-model-on-target')).toBeNull()
  })
})

describe('ChatSidebar — Switch All Sessions buttons keep focus while busy', () => {
  // A native `disabled` on the button the reader just pressed blurs it to
  // <body>. Both requests can fail with the panel still open, so the reader
  // must still be on the button to retry. Each stays focusable, says it is busy,
  // and ignores a second press.
  const switchBtn = () => screen.getByRole('button', { name: /^(Switch \d+ sessions?|Switching…)$/ })

  it('keeps focus on Switch while the switch is out, and after it fails', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    let fail: (e: unknown) => void = () => {}
    mocks.chatSlotsModel.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject }))
    renderSidebar()
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))

    const button = switchBtn()
    button.focus()
    await act(async () => { fireEvent.click(button) })
    expect(mocks.chatSlotsModel).toHaveBeenCalledTimes(1)
    expect(button.textContent).toBe('Switching…')
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).toHaveAttribute('aria-busy', 'true')
    expect(button).not.toBeDisabled()
    expect(document.activeElement).toBe(button)

    await act(async () => { fireEvent.click(button) })
    expect(mocks.chatSlotsModel).toHaveBeenCalledTimes(1)

    await act(async () => { fail(new Error('gateway restarting')) })
    expect(await screen.findByText('Could not switch the sessions. Check the connection to the gateway, then try again.')).toBeTruthy()
    expect(button.textContent).toBe('Switch 2 sessions')
    expect(button).not.toHaveAttribute('aria-disabled')
    expect(document.activeElement).toBe(button)
  })

  it('keeps Switch focusable when a slots push lands before the response', async () => {
    // The gateway publishes the switched slots before it answers, so the count
    // can reach 0 mid-request; the button must not go natively disabled then.
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    mocks.chatSlotsModel.mockImplementation(() => new Promise(() => {}))
    const pushSlots = renderSidebar()
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    const button = switchBtn()
    button.focus()
    await act(async () => { fireEvent.click(button) })
    await act(async () => { pushSlots(SLOTS.map(s => ({ ...s, model: 'opus-4.8' }))) })
    expect(screen.getByTestId('bulk-model-on-target').textContent).toBe('2 sessions already use this model: Idle A and Idle B')
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(document.activeElement).toBe(button)
  })

  it('keeps focus on the roster Retry while it refetches', async () => {
    mocks.models.mockRejectedValue(new Error('503'))
    renderSidebar()
    await openSwitchAllPanel()
    await screen.findByTestId('bulk-model-roster-error')

    let answer: (v: unknown) => void = () => {}
    mocks.models.mockImplementation(() => new Promise((_resolve, reject) => { answer = reject }))
    const retry = screen.getByRole('button', { name: 'Retry' })
    retry.focus()
    const calls = mocks.models.mock.calls.length
    await act(async () => { fireEvent.click(retry) })
    expect(mocks.models.mock.calls.length).toBe(calls + 1)
    // The query's fetching flag reaches the render on its own notify tick.
    await waitFor(() => expect(retry).toHaveAttribute('aria-disabled', 'true'))
    expect(retry).not.toBeDisabled()
    expect(document.activeElement).toBe(retry)

    await act(async () => { fireEvent.click(retry) })
    expect(mocks.models.mock.calls.length).toBe(calls + 1)

    await act(async () => { answer(new Error('503')) })
    await waitFor(() => expect(retry).not.toHaveAttribute('aria-disabled'))
    expect(screen.getByTestId('bulk-model-roster-error')).toBeTruthy()
    expect(document.activeElement).toBe(retry)
  })

  it('keeps Switch natively disabled while nothing is picked', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar()
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    expect(switchBtn()).toBeDisabled()
  })
})

describe('ChatSidebar — Switch All Sessions effort', () => {
  const effortSelect = () => screen.getByRole('combobox', { name: 'Effort' })
  const switchBtn = () => screen.getByRole('button', { name: /^Switch \d+ sessions?$/ })
  async function pickEffort(label: string) {
    fireEvent.click(effortSelect())
    fireEvent.click(await screen.findByRole('option', { name: label }))
  }
  const ON_OPUS = [
    { key: 'k-a', title: 'A', running: false, messages: 1, model: 'opus-4.8', reasoning_effort: 'low' },
    { key: 'k-b', title: 'B', running: false, messages: 1, model: 'opus-4.8', reasoning_effort: 'high' },
  ]

  it('stays disabled, and says why, until a model that uses effort is picked', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar(ON_OPUS)
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    expect(effortSelect()).toBeDisabled()
    expect(screen.getByTestId('bulk-effort-unsupported').textContent).toBe('Pick a model that uses effort levels to set effort too.')
    fireEvent.click(screen.getByRole('option', { name: /^auto/ }))
    expect(effortSelect()).toBeDisabled()
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    expect(effortSelect()).not.toBeDisabled()
    expect(screen.queryByTestId('bulk-effort-unsupported')).toBeNull()
  })

  it('counts an effort-only change and sends the level with the model', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar(ON_OPUS)
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    expect(switchBtn().textContent).toBe('Switch 0 sessions')
    expect(screen.getByTestId('bulk-model-on-target').textContent).toBe('2 sessions already use this model: A and B')
    await pickEffort('High')
    // B already runs High on opus; only A changes, and keeps its conversation.
    // A is on the model too, so the line says it counts the effort as well.
    expect(switchBtn().textContent).toBe('Switch 1 session')
    expect(screen.getByTestId('bulk-model-on-target').textContent).toBe('1 session already uses this model and effort: B')
    fireEvent.click(switchBtn())
    await waitFor(() => expect(mocks.chatSlotsModel).toHaveBeenCalledWith('opus-4.8', true, 'high'))
  })

  it('asks every session for its effort answer again after a switch lands', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar(ON_OPUS)
    lastQc.setQueryData(['slot-selection-capabilities', 'k-a'], { known: true, effort_supported: true })
    lastQc.setQueryData(['slot-selection-capabilities', 'k-b'], { known: true, effort_supported: true })
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    await pickEffort('High')
    fireEvent.click(switchBtn())
    await waitFor(() => expect(lastQc.getQueryState(['slot-selection-capabilities', 'k-a'])?.isInvalidated).toBe(true))
    expect(lastQc.getQueryState(['slot-selection-capabilities', 'k-b'])?.isInvalidated).toBe(true)
  })

  it('offers no Default row: a session goes back to its default from its own dropdown', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar(ON_OPUS)
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    fireEvent.click(effortSelect())
    const keep = await screen.findByRole('option', { name: 'Keep current effort' })
    const rows = within(keep.closest('[role="listbox"]') as HTMLElement).getAllByRole('option').map(r => r.textContent)
    // Built from the catalog, so a level added to it needs no edit here.
    const levels = EFFORT_LEVELS.filter(level => level !== '').map(level => effortLabel(level))
    expect(levels.length).toBeGreaterThan(0)
    expect(rows).toEqual(['Keep current effort', ...levels])
    expect(rows.some(text => /default/i.test(text ?? ''))).toBe(false)
  })

  it('keeps the panel open and names the sessions whose effort waits for a restart', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    // The backend lists a deferred session in `switched` too.
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: [], switched: ['k-a', 'k-c'], effort_deferred: ['k-a'] })
    renderSidebar([...ON_OPUS, { key: 'k-c', title: 'C', running: false, messages: 1, model: 'sonnet-4.7', reasoning_effort: 'high' }])
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    await pickEffort('High')
    await act(async () => { fireEvent.click(switchBtn()) })
    const outcome = await screen.findByTestId('bulk-model-outcome')
    // Each session in one line: A is deferred, so it is not also "Switched".
    expect(Array.from(outcome.children).map(c => c.textContent)).toEqual([
      'Switched 1 session: C',
      '1 session switches to the new effort at its next restart: A',
    ])
    expect(screen.getByText('Switch All Sessions')).toBeTruthy()
    // Nothing is undone by leaving the panel now, so its exit says Close.
    expect(screen.getByRole('button', { name: 'Close' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
  })

  it('names the busy sessions a switch left alone and keeps the panel open', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: [], switched: ['k-a'], skipped_running: ['k-b'], effort_deferred: [] })
    renderSidebar([ON_OPUS[0], { ...ON_OPUS[1], running: true }])
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    await act(async () => { fireEvent.click(switchBtn()) })
    const outcome = await screen.findByTestId('bulk-model-outcome')
    expect(Array.from(outcome.children).map(c => c.textContent)).toEqual([
      'Switched 1 session: A',
      '1 session was busy and was not switched: B',
    ])
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByText('Switch All Sessions')).toBeNull()
  })

  it('says a busy session that went idle is what Switch moves now, with no reply stopped', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: [], switched: ['k-a'], skipped_running: ['k-b'], effort_deferred: [] })
    const slots = [ON_OPUS[0], { ...ON_OPUS[1], title: 'Debug the flaky e2e suite', running: true }]
    const pushSlots = renderSidebar(slots)
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    await act(async () => { fireEvent.click(switchBtn()) })
    await screen.findByTestId('bulk-model-outcome')
    const lines = () => Array.from(screen.getByTestId('bulk-model-outcome').children).map(c => c.textContent)
    // Still replying: Skip is ticked, so Switch leaves it alone and no line says otherwise.
    await act(async () => { pushSlots([{ ...slots[0], model: 'sonnet-4.7' }, slots[1]]) })
    expect(lines()).toEqual([
      'Switched 1 session: A',
      '1 session was busy and was not switched: Debug the flaky e2e suite',
    ])
    expect(switchBtn().textContent).toBe('Switch 0 sessions')
    // Its reply ends: Switch now counts it, and the line under the busy one says so.
    await act(async () => { pushSlots([{ ...slots[0], model: 'sonnet-4.7' }, { ...slots[1], running: false }]) })
    expect(lines()).toEqual([
      'Switched 1 session: A',
      '1 session was busy and was not switched: Debug the flaky e2e suite',
      '1 of them is idle now, so Switch moves it without stopping a reply: Debug the flaky e2e suite',
    ])
    expect(switchBtn().textContent).toBe('Switch 1 session')
  })

  it('does not call a busy session idle now while its sub-agents run or wait in the queue', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: [], switched: ['k-a'], skipped_running: ['k-b'], effort_deferred: [] })
    const slots = [ON_OPUS[0], { ...ON_OPUS[1], title: 'Debug the flaky e2e suite', running: false, subagents_running: true }]
    const pushSlots = renderSidebar(slots)
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    await act(async () => { fireEvent.click(switchBtn()) })
    await screen.findByTestId('bulk-model-outcome')
    const lines = () => Array.from(screen.getByTestId('bulk-model-outcome').children).map(c => c.textContent)
    const busyOnly = [
      'Switched 1 session: A',
      '1 session was busy and was not switched: Debug the flaky e2e suite',
    ]
    // Its own turn is idle, but the switch skips it again while a sub-agent runs.
    await act(async () => { pushSlots([{ ...slots[0], model: 'sonnet-4.7' }, slots[1]]) })
    expect(lines()).toEqual(busyOnly)
    // The same while a sub-agent waits in the queue.
    await act(async () => { pushSlots([{ ...slots[0], model: 'sonnet-4.7' }, { ...slots[1], subagents_running: false, subagents_queued: 1 }]) })
    expect(lines()).toEqual(busyOnly)
  })

  it('hides the already-on-target line while an outcome is shown', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: [], switched: ['k-a'], skipped_running: ['k-b'], effort_deferred: [] })
    const slots = [
      { key: 'k-a', title: 'A', running: false, messages: 1, model: 'opus-4.8' },
      { key: 'k-b', title: 'B', running: true, messages: 1, model: 'opus-4.8' },
    ]
    const pushSlots = renderSidebar(slots)
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    expect(screen.queryByTestId('bulk-model-on-target')).toBeNull()
    await act(async () => { fireEvent.click(switchBtn()) })
    await screen.findByTestId('bulk-model-outcome')
    // The slots push moves A onto the pick. A is in the Switched line, so it
    // is not also named as already on the model.
    await act(async () => { pushSlots([{ ...slots[0], model: 'sonnet-4.7' }, slots[1]]) })
    expect(Array.from(screen.getByTestId('bulk-model-outcome').children).map(c => c.textContent)).toEqual([
      'Switched 1 session: A',
      '1 session was busy and was not switched: B',
    ])
    expect(screen.queryByTestId('bulk-model-on-target')).toBeNull()
    // A new pick retires the outcome, which reported the previous pick, and
    // the on-target line again names the session already on the new one.
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    expect(screen.queryByTestId('bulk-model-outcome')).toBeNull()
    expect(screen.getByTestId('bulk-model-on-target').textContent).toBe('1 session already uses this model: B')
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeTruthy()
  })

  it('closes on a switch with nothing left to report', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: [], switched: ['k-a', 'k-b'], skipped_running: [], effort_deferred: [] })
    renderSidebar(ON_OPUS)
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    await act(async () => { fireEvent.click(switchBtn()) })
    await waitFor(() => expect(screen.queryByText('Switch All Sessions')).toBeNull())
  })

  it('warns that a reply stops only for a running session whose model changes', async () => {
    mocks.models.mockResolvedValue(LIVE_ROSTER)
    renderSidebar([{ key: 'k-a', title: 'A', running: true, messages: 1, model: 'opus-4.8', reasoning_effort: 'low' }])
    await openSwitchAllPanel()
    await waitFor(() => expect(optionIds()).toEqual(['auto', 'opus-4.8', 'sonnet-4.7']))
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    await pickEffort('High')
    fireEvent.click(screen.getByRole('checkbox', { name: 'Skip 1 running session' }))
    expect(switchBtn().textContent).toBe('Switch 1 session')
    expect(screen.queryByTestId('bulk-model-running-caveat')).toBeNull()
    fireEvent.click(screen.getByRole('option', { name: /sonnet-4\.7/ }))
    expect(screen.getByTestId('bulk-model-running-caveat')).toBeTruthy()
    await waitForMenuFocusRestore()
  })
})
