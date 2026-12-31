/**
 * Tests for the reasoning effort level shown on the ChatInput model chip.
 * Model + effort are ONE control (docs/decisions/2026-06-14): the chip names the
 * level; the slider that changes it lives inside the model picker.
 * Tests the ChatInput component directly to avoid ChatPage's complex dependencies.
 */
import { useLayoutEffect } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { RootState } from '../store'

vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))

import ChatInput, { REASONING_EFFORT_PROVIDERS, EFFORT_LABEL_KEY, modelSupportsEffort } from '../components/ChatInput'
import ReasoningEffortDropdown from '../components/ReasoningEffortDropdown'
import { supportsEffort } from '../providers/modelRegistry'
import { pendingSlotSwitchTarget, performSlotSwitch, SWITCH_CONFIRM_TIMEOUT_MS } from '../lib/slotSwitch'

beforeEach(() => { vi.clearAllMocks() })

function renderInput(props: Partial<Parameters<typeof ChatInput>[0]> = {}) {
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: { dashboard: { slots: [], unreadSlots: [], refreshTrigger: 0, subagentRunning: {}, subagentDetails: {}, subagentText: {} } as RootState['dashboard'], chat: { activeSlot: null, messages: [], slotRunning: false, toolLog: [], activityOpen: false } as RootState['chat'], notifications: { items: [] } as RootState['notifications'] },
  })
  const defaults = {
    value: '',
    onChange: vi.fn(),
    onSend: vi.fn(),
    providerId: 'acp',
    reasoningEffort: 'high',
    hasEffort: true,
    modelName: 'claude-opus-4.7',
    onModelClick: vi.fn(),
  }
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><Provider store={store}><ChatInput {...defaults} {...props} /></Provider></QueryClientProvider>)
}

describe('ChatInput reasoning effort on the model chip', () => {
  it('names the current level on the model chip when the capability is on', () => {
    renderInput()
    expect(screen.getByText('High')).toBeInTheDocument()
  })

  it('shows no effort level when the capability is off (hasEffort unset)', () => {
    renderInput({ hasEffort: undefined })
    expect(screen.queryByText('High')).not.toBeInTheDocument()
  })

  it('never renders a standalone effort button beside the model chip', () => {
    renderInput()
    expect(screen.queryByTestId('composer-effort-chip')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Reasoning effort' })).toBeNull()
    expect(screen.getByTestId('composer-model-chip')).toHaveTextContent('High')
  })


  it('calls onModelClick with rect on click (reasoning effort merged into model button)', () => {
    const onModelClick = vi.fn()
    renderInput({ onModelClick })
    fireEvent.click(screen.getByTitle('Model: claude-opus-4.7 · Reasoning effort: High'))
    expect(onModelClick).toHaveBeenCalledTimes(1)
    expect(onModelClick.mock.calls[0][0]).toHaveProperty('x')
  })

  it('carries the effort level in the chip\'s accessible name and hover title', () => {
    // `aria-label` replaces the button's content in its accessible name, so a
    // level that is only rendered INSIDE the chip is announced nowhere; the
    // title is the one readout left when the shelf is too narrow to show it.
    renderInput()
    const chip = screen.getByTestId('composer-model-chip')
    expect(chip).toHaveAccessibleName('Model: claude-opus-4.7 · Reasoning effort: High')
    expect(chip).toHaveAttribute('title', 'Model: claude-opus-4.7 · Reasoning effort: High')
  })

  it('shows the concrete level on the chip and keeps "default" for its name', () => {
    // The user needs the level in force, not which setting chose it; the
    // accessible name and tooltip still say it is the default.
    renderInput({ effortIsDefault: true })
    const chip = screen.getByTestId('composer-model-chip')
    expect(chip).toHaveTextContent(/^claude-opus-4\.7·High$/)
    expect(chip).toHaveAccessibleName('Model: claude-opus-4.7 · Reasoning effort: Default · High')
  })

  it('does not mark an inherited default model on the chip', () => {
    // The id already names the model the user chose as their default, so a
    // "default" word beside it adds nothing; the accessible name still says
    // it is inherited.
    renderInput({ effortIsDefault: true, modelIsInheritedDefault: true })
    const chip = screen.getByTestId('composer-model-chip')
    expect(chip).toHaveTextContent(/^claude-opus-4\.7·High$/)
    expect(chip).toHaveAccessibleName(
      'This session runs on the default model (claude-opus-4.7) and changes when the default does. Click to pin one. · Reasoning effort: Default · High',
    )
  })

  it('never says Default on the chip when the model is inherited and no level is set', () => {
    renderInput({ reasoningEffort: '', modelIsInheritedDefault: true })
    expect(screen.getByTestId('composer-model-chip')).toHaveTextContent(/^claude-opus-4\.7$/)
  })

  it('names the level that runs when the model does not offer the picked one', () => {
    renderInput({ reasoningEffort: 'high', effortNotOffered: 'max' })
    const chip = screen.getByTestId('composer-model-chip')
    expect(chip).toHaveTextContent(/^claude-opus-4\.7·High·Max not offered$/)
    expect(chip).toHaveAccessibleName(
      'Model: claude-opus-4.7 · Reasoning effort: High (Max is not offered by this model)',
    )
    expect(chip).toHaveAttribute('title', 'Model: claude-opus-4.7 · Reasoning effort: High (Max is not offered by this model)')
  })

  it('says the model decides the level when that level has no name', () => {
    renderInput({ reasoningEffort: '', effortNotOffered: 'max' })
    const chip = screen.getByTestId('composer-model-chip')
    expect(chip).toHaveTextContent(/^claude-opus-4\.7·Model decides·Max not offered$/)
    expect(chip).toHaveAccessibleName(
      'Model: claude-opus-4.7 · Reasoning effort: The model decides the level (Max is not offered by this model)',
    )
  })

  it('names only the model when the capability is off', () => {
    renderInput({ hasEffort: undefined })
    expect(screen.getByTestId('composer-model-chip')).toHaveAccessibleName('Model: claude-opus-4.7')
  })

  it('stays enabled when running, still names the level, and says a pick applies next', () => {
    renderInput({ isRunning: true })
    const btn = screen.getByTestId('composer-model-chip')
    expect(btn).toBeEnabled()
    expect(btn).toHaveAccessibleName(
      'Model: claude-opus-4.7 · Reasoning effort: High\nYour next message runs on the model you pick. This reply finishes on the model it started with.',
    )
  })

  it('EFFORT_LABEL_KEY covers all valid values incl xhigh', () => {
    expect(EFFORT_LABEL_KEY['']).toBeDefined()
    expect(EFFORT_LABEL_KEY['low']).toBeDefined()
    expect(EFFORT_LABEL_KEY['medium']).toBeDefined()
    expect(EFFORT_LABEL_KEY['high']).toBeDefined()
    expect(EFFORT_LABEL_KEY['xhigh']).toBeDefined()
    expect(EFFORT_LABEL_KEY['max']).toBeDefined()
  })

  it('REASONING_EFFORT_PROVIDERS is acp-only (kiro-cli is the sole provider)', () => {
    expect(REASONING_EFFORT_PROVIDERS.has('acp')).toBe(true)
    expect(REASONING_EFFORT_PROVIDERS.has('claude_code')).toBe(false)
  })

  it('modelSupportsEffort gates per-model (Fable/Opus/Sonnet/GPT-5.x)', () => {
    // Capable: Fable/Opus/Sonnet in either naming convention.
    expect(modelSupportsEffort('claude-fable-5')).toBe(true)
    expect(modelSupportsEffort('global.anthropic.claude-fable-5[1m]')).toBe(true)
    expect(modelSupportsEffort('claude-opus-4.7')).toBe(true)
    expect(modelSupportsEffort('claude-sonnet-4.6')).toBe(true)
    expect(modelSupportsEffort('global.anthropic.claude-opus-4-8[1m]')).toBe(true)
    // Capable: GPT-5.x (kiro applies effort to GPT models too).
    expect(modelSupportsEffort('gpt-5.6-sol')).toBe(true)
    expect(modelSupportsEffort('gpt-5.6-luna')).toBe(true)
    // Not capable: haiku, auto, empty/undefined, other third-party.
    expect(modelSupportsEffort('claude-haiku-4.5')).toBe(false)
    expect(modelSupportsEffort('auto')).toBe(false)
    expect(modelSupportsEffort('')).toBe(false)
    expect(modelSupportsEffort(undefined)).toBe(false)
    expect(modelSupportsEffort('deepseek-3.2')).toBe(false)
    expect(modelSupportsEffort('minimax-m2.5')).toBe(false)
    expect(modelSupportsEffort('glm-5')).toBe(false)
  })

  it('modelSupportsEffort offers no level for Ergo, which reasons at one fixed effort', () => {
    expect(modelSupportsEffort('amazon-ergo')).toBe(false)
    expect(supportsEffort('amazon-ergo')).toBe(false)
  })

  it('modelSupportsEffort offers Haiku 5.5 and later, never older Haiku (#26173)', () => {
    // kiro-cli accepts /effort on claude-haiku-5.5 and refuses it on 4.5.
    expect(modelSupportsEffort('claude-haiku-5.5')).toBe(true)
    expect(modelSupportsEffort('global.anthropic.claude-haiku-5-5[1m]')).toBe(true)
    expect(modelSupportsEffort('claude-haiku-5.6')).toBe(true)
    expect(modelSupportsEffort('claude-haiku-6')).toBe(true)
    expect(modelSupportsEffort('claude-haiku-4.5')).toBe(false)
    expect(modelSupportsEffort('anthropic.claude-haiku-4-5-20251001-v1:0')).toBe(false)
    expect(modelSupportsEffort('claude-3-5-haiku-20241022')).toBe(false)
    expect(modelSupportsEffort('claude-haiku-5')).toBe(false)
    expect(modelSupportsEffort('claude-haiku')).toBe(false)
  })

  it('modelSupportsEffort answers the bare haiku alias from the registry row that owns it', () => {
    // Claude Code passes `haiku` through to its current Haiku; the row listing
    // the alias says which release that is, as it does for `opus` and `sonnet`.
    expect(modelSupportsEffort('haiku')).toBe(true)
    expect(modelSupportsEffort('some-haiku-thing')).toBe(false)
  })
})

const mockApi = vi.hoisted(() => ({ chatSlotReasoningEffort: vi.fn().mockResolvedValue({ ok: true }), effortLevels: vi.fn().mockResolvedValue(['low', 'medium', 'high', 'xhigh', 'max']) }))
vi.mock('../api/client', () => ({ api: mockApi, SEARCH_MIN_CHARS: 2 }))

function renderDropdown(props: Partial<Parameters<typeof ReasoningEffortDropdown>[0]> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const defaults = { slot: 's1', currentEffort: 'high', onClose: vi.fn() }
  // The dropdown writes the slot's effort into the store on persist success
  // (#5120), so the harness carries a real store seeded with the slot row.
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: { slots: [{ key: defaults.slot, messages: 0, running: false, reasoning_effort: defaults.currentEffort }], unreadSlots: [], refreshTrigger: 0, subagentRunning: {}, subagentDetails: {}, subagentText: {} } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
  return Object.assign(render(<QueryClientProvider client={qc}><Provider store={store}><ReasoningEffortDropdown {...defaults} {...props} /></Provider></QueryClientProvider>), { store })
}

describe('ReasoningEffortDropdown', () => {
  beforeEach(() => { mockApi.effortLevels.mockClear(); mockApi.chatSlotReasoningEffort.mockClear() })

  it('uses ACP-advertised Pi levels in their reported order', async () => {
    renderDropdown({ currentEffort: 'minimal', levelsOverride: ['off', 'minimal', 'high'] })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    expect(slider).toHaveAttribute('aria-valuemax', '2')
    expect(slider).toHaveAttribute('aria-valuenow', '1')
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'high'))
    expect(mockApi.effortLevels).not.toHaveBeenCalled()
  })

  it('renders a slider over the concrete levels with the current value', async () => {
    renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    // 5 concrete levels (low..max) -> index range 0..4, current 'high' = index 2.
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
    expect(slider.getAttribute('aria-valuemin')).toBe('0')
    expect(slider.getAttribute('aria-valuenow')).toBe('2')
    expect(slider.getAttribute('aria-valuetext')).toBe('High')
  })

  it('persists the level for the slot when stepped up', async () => {
    renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
    // high (index 2) -> ArrowRight -> xhigh (index 3)
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'xhigh'))
  })

  it('writes the persisted level into the slot row on API success (#5120)', async () => {
    // The local optimistic state masks staleness in THIS popover, but the
    // STORE is what the Alt+Shift effort cycle steps from — the persist must
    // write it. No websocket exists in this harness, so the row can only
    // move if the persist path writes it. The response echoes the STORED
    // value; the mock answers {ok} with no reasoning_effort, exercising the
    // requested-level fallback.
    const { store } = renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'xhigh'))
    await vi.waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === 's1')?.reasoning_effort).toBe('xhigh'))
  })

  it('updates the model row when an effort pick normalizes a legacy Codex pair', async () => {
    mockApi.chatSlotReasoningEffort.mockResolvedValueOnce({ ok: true, reasoning_effort: '', model: 'gpt-6-sol' })
    const { store } = renderDropdown({ currentEffort: 'high' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))

    fireEvent.click(screen.getByRole('switch', { name: 'Use default effort' }))

    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', ''))
    await vi.waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === 's1')?.model).toBe('gpt-6-sol'))
  })

  it('stages the pick synchronously so a cycle press inside the debounce window sees it (#5120)', async () => {
    // The persist is debounced 150ms (one write per drag). Without staging,
    // an Alt+Shift+D press right after a dropdown pick reads a base that
    // ignores the pick and re-selects it instead of advancing past it. The
    // staged target must be visible IMMEDIATELY after the pick, before any
    // wire call fires.
    renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    // Synchronous: no debounce flush, no API call yet — the cycle shortcuts'
    // base accessor already reports the pick as the newest intent.
    expect(pendingSlotSwitchTarget('reasoning_effort', 's1')).toBe('xhigh')
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
    // The debounced persist then goes to the wire as usual.
    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'xhigh'))
  })

  it('discards the debounced persist when a newer request supersedes the pick (#5120)', async () => {
    // GPT round-5 scenario: dropdown picks 'xhigh', a cycle shortcut fires
    // its own request within the 150ms debounce. The shortcut's request
    // begins immediately (clearing the stage), so when the timer fires the
    // pick is no longer the newest intent — persisting it then would make
    // the STALE pick the newest request and win the adjudication, reverting
    // the user's newer choice. The timer must discard it.
    vi.useFakeTimers()
    try {
      renderDropdown()
      await vi.waitFor(() => expect(screen.getByRole('slider', { name: 'Reasoning effort' }).getAttribute('aria-valuemax')).toBe('4'))
      const slider = screen.getByRole('slider', { name: 'Reasoning effort' })
      fireEvent.keyDown(slider, { key: 'ArrowRight' })
      expect(pendingSlotSwitchTarget('reasoning_effort', 's1')).toBe('xhigh')
      // A competing request (the cycle shortcut's) begins inside the window.
      const race = performSlotSwitch('reasoning_effort', 's1', 'max',
        async () => 'max', () => {})
      // The pick is no longer the newest intent...
      expect(pendingSlotSwitchTarget('reasoning_effort', 's1')).toBe('max')
      // ...so the debounce firing must NOT put 'xhigh' on the wire.
      await act(async () => { await vi.advanceTimersByTimeAsync(200) })
      expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalledWith('s1', 'xhigh')
      await race
    } finally {
      vi.useRealTimers()
    }
  })

  it('leaves the slot row untouched when the persist call fails (#5120)', async () => {
    mockApi.chatSlotReasoningEffort.mockRejectedValueOnce(new Error('boom'))
    const { store } = renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    await waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalled())
    // The failure rolls the popover back to the authoritative level, which
    // lands after the rejected persist. Wait for that before reading the store.
    await waitFor(() => expect(slider.getAttribute('aria-valuetext')).toBe('High'))
    // The failed pick changed nothing server-side; the store keeps the
    // pre-pick value (the popover's own optimistic label is local-only).
    expect(store.getState().dashboard.slots.find(s => s.key === 's1')?.reasoning_effort).toBe('high')
  })

  it('rolls the optimistic control back and announces the newest persist failure', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    mockApi.chatSlotReasoningEffort.mockRejectedValueOnce(new Error('effort rejected'))
    const { store } = renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))

    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    expect(slider.getAttribute('aria-valuetext')).toBe('Extra High')

    await waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'xhigh'))
    await waitFor(() => expect(slider.getAttribute('aria-valuetext')).toBe('High'))
    expect(store.getState().chat.agentSwitchNotice?.message).toBe('effort rejected')
  })

  it('rolls back and announces when the current target times out while still in flight', async () => {
    vi.useFakeTimers()
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    let resolveRequest!: (value: { reasoning_effort: string }) => void
    mockApi.chatSlotReasoningEffort.mockImplementationOnce(() => new Promise((resolve) => { resolveRequest = resolve }))
    try {
      const { store } = renderDropdown()
      await vi.waitFor(() => expect(screen.getByRole('slider', { name: 'Reasoning effort' }).getAttribute('aria-valuemax')).toBe('4'))
      const slider = screen.getByRole('slider', { name: 'Reasoning effort' })

      fireEvent.keyDown(slider, { key: 'ArrowRight' })
      expect(slider.getAttribute('aria-valuetext')).toBe('Extra High')

      await act(async () => { await vi.advanceTimersByTimeAsync(150) })
      expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'xhigh')
      expect(pendingSlotSwitchTarget('reasoning_effort', 's1')).toBe('xhigh')

      await act(async () => { await vi.advanceTimersByTimeAsync(SWITCH_CONFIRM_TIMEOUT_MS) })
      await vi.waitFor(() => expect(slider.getAttribute('aria-valuetext')).toBe('High'))
      await vi.waitFor(() => expect(store.getState().chat.agentSwitchNotice?.message).toBe(
        'Switch not confirmed yet — it will apply if the connection recovers.',
      ))
    } finally {
      await act(async () => {
        resolveRequest({ reasoning_effort: 'xhigh' })
        await vi.advanceTimersByTimeAsync(0)
      })
      vi.useRealTimers()
    }
  })

  it('announces a failed pending write flushed while the dropdown closes', async () => {
    mockApi.chatSlotReasoningEffort.mockRejectedValueOnce(new Error('close flush rejected'))
    const { store, unmount } = renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))

    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    unmount()

    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'xhigh'))
    await vi.waitFor(() => expect(store.getState().chat.agentSwitchNotice?.message).toBe('close flush rejected'))
  })

  it('does not let an older failure roll back or warn over a newer pick', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    let rejectFirst!: (error: Error) => void
    mockApi.chatSlotReasoningEffort
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectFirst = reject }))
      .mockResolvedValueOnce({ reasoning_effort: 'max' })
    const { store } = renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))

    fireEvent.keyDown(slider, { key: 'ArrowRight' }) // high -> xhigh
    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'xhigh'))
    fireEvent.keyDown(slider, { key: 'ArrowRight' }) // newer intent: max
    expect(slider.getAttribute('aria-valuetext')).toBe('Max')
    rejectFirst(new Error('superseded failure'))

    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'max'))
    expect(slider.getAttribute('aria-valuetext')).toBe('Max')
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
  })

  it('reflects the active level as the slider value', async () => {
    renderDropdown({ currentEffort: 'max' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuetext')).toBe('Max'))
  })

  it('renders one tick mark per level boundary', async () => {
    const { container } = renderDropdown()
    await screen.findByRole('slider', { name: 'Reasoning effort' })
    // 5 concrete levels -> 4 segments -> 5 tick marks
    await vi.waitFor(() => expect(container.querySelectorAll('[aria-hidden] > span').length).toBe(5))
  })

  it('always shows the current effort even when absent from the reported list', async () => {
    // Slot is on 'xhigh' but this model only reports low/medium/high.
    mockApi.effortLevels.mockResolvedValueOnce(['low', 'medium', 'high'])
    renderDropdown({ currentEffort: 'xhigh' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    // concrete = [low, medium, high, xhigh] -> xhigh is the last index (3).
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuetext')).toBe('Extra High'))
    expect(slider.getAttribute('aria-valuenow')).toBe('3')
  })

  it('fetches effort levels scoped to the slot', async () => {
    renderDropdown({ slot: 'slot-xyz' })
    await vi.waitFor(() => expect(mockApi.effortLevels).toHaveBeenCalledWith('slot-xyz'))
  })

  it('drops the "default" string from the concrete level set', async () => {
    mockApi.effortLevels.mockResolvedValueOnce(['default', 'high', 'low', 'max', 'medium', 'xhigh'])
    renderDropdown()
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    // 5 concrete levels -> max index 4 (no stray 'default'/'' notch).
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
  })

  it('disables the slider while the default mode is active', async () => {
    renderDropdown({ currentEffort: '' })
    const toggle = await screen.findByRole('switch', { name: 'Use default effort' })
    expect(toggle.getAttribute('aria-checked')).toBe('true')
    const slider = screen.getByRole('slider', { name: 'Reasoning effort' })
    expect(slider.getAttribute('aria-disabled')).toBe('true')
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    expect(toggle.getAttribute('aria-checked')).toBe('true')
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
  })

  it('toggling default on persists the empty sentinel; off persists a concrete level', async () => {
    // Start explicit ('high') -> toggle on -> persists ''.
    renderDropdown({ currentEffort: 'high' })
    const toggle = await screen.findByRole('switch', { name: 'Use default effort' })
    expect(toggle.getAttribute('aria-checked')).toBe('false')
    fireEvent.click(toggle)
    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', ''))
  })

  it('toggling default off persists the slider level (not empty)', async () => {
    renderDropdown({ currentEffort: '' })
    const toggle = await screen.findByRole('switch', { name: 'Use default effort' })
    expect(toggle.getAttribute('aria-checked')).toBe('true')
    fireEvent.click(toggle)
    // default idx for an unset slot is 'high' (index 2 of low..max).
    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'high'))
  })

  // With a configured default and no override, the thumb is the only
  // graphical readout of the level and must sit where the header and the
  // switch say the session runs. A fixed middle notch looked right only when
  // the default happened to be High.
  it('starts the thumb on the configured default when the slot has no override', async () => {
    renderDropdown({ currentEffort: '', defaultEffort: 'xhigh' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
    expect(slider).toHaveAttribute('aria-valuenow', '3')
    expect(slider).toHaveAttribute('aria-valuetext', 'Extra High')
    expect(screen.getByText('Default · Extra High')).toBeInTheDocument()
  })

  it('seeds a default below the middle notch too', async () => {
    renderDropdown({ currentEffort: '', defaultEffort: 'low' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
    expect(slider).toHaveAttribute('aria-valuenow', '0')
    expect(slider).toHaveAttribute('aria-valuetext', 'Low')
  })

  // With no configured default the model picks its own level, which no notch
  // names, so the locked slider must not read as its middle notch ("High").
  it('names no level on the locked slider while the model decides', () => {
    const levels = ['low', 'medium', 'high', 'xhigh', 'max']
    const view = renderDropdown({ currentEffort: '', levelsOverride: levels })
    const slider = screen.getByRole('slider', { name: 'Reasoning effort' })
    const knob = () => slider.querySelector('.bg-white')?.parentElement
    expect(screen.getByText('Default')).toBeInTheDocument()
    expect(slider).toHaveAttribute('aria-valuetext', 'Model decides')
    expect(knob()).toHaveClass('opacity-0')
    view.rerender(
      <QueryClientProvider client={new QueryClient()}>
        <Provider store={view.store}>
          <ReasoningEffortDropdown slot="s1" currentEffort="" defaultEffort="medium" onClose={vi.fn()} levelsOverride={levels} />
        </Provider>
      </QueryClientProvider>,
    )
    expect(slider).toHaveAttribute('aria-valuetext', 'Medium')
    expect(knob()).not.toHaveClass('opacity-0')
  })

  it('toggling default off pins the configured default, not the middle notch', async () => {
    renderDropdown({ currentEffort: '', defaultEffort: 'xhigh' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('4'))
    fireEvent.click(screen.getByRole('switch', { name: 'Use default effort (Extra High)' }))
    await vi.waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'xhigh'))
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalledWith('s1', 'high')
    expect(slider).toHaveAttribute('aria-valuetext', 'Extra High')
  })

  it('follows the configured default while the switch is on', async () => {
    const view = renderDropdown({ currentEffort: '', defaultEffort: 'high', levelsOverride: ['low', 'medium', 'high', 'xhigh', 'max'] })
    const slider = screen.getByRole('slider', { name: 'Reasoning effort' })
    expect(slider).toHaveAttribute('aria-valuenow', '2')
    view.rerender(
      <QueryClientProvider client={new QueryClient()}>
        <Provider store={view.store}>
          <ReasoningEffortDropdown slot="s1" currentEffort="" defaultEffort="max" onClose={vi.fn()} levelsOverride={['low', 'medium', 'high', 'xhigh', 'max']} />
        </Provider>
      </QueryClientProvider>,
    )
    expect(slider).toHaveAttribute('aria-valuenow', '4')
    expect(slider).toHaveAttribute('aria-valuetext', 'Max')
  })

  // With a Settings default configured, the no-override state names the
  // configured value ("Default · High") rather than a bare "Default", which
  // would read as "the model decides" and hide the value the turn runs at.
  it('names the inherited value when the slot has no override', async () => {
    renderDropdown({ currentEffort: '', defaultEffort: 'high' })
    await screen.findByRole('slider', { name: 'Reasoning effort' })
    expect(screen.getByText('Default · High')).toBeInTheDocument()
  })

  it('shows the locked slider hint as visible text that is also its description', async () => {
    // The hint was a bare `title`, then a `title` plus an sr-only span: a
    // touch reader -- the one most likely to poke a dead track -- never
    // hovers and never hears the sr-only copy. One visible element serves
    // every reader and is the slider's accessible description.
    renderDropdown({ currentEffort: '', defaultEffort: 'high' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    const hint = screen.getByText('Locked to the default. Turn the switch off to pick a level.')
    expect(hint).toBeVisible()
    expect(hint).not.toHaveClass('sr-only')
    expect(slider).toHaveAccessibleDescription(/Turn the switch off/)
    expect(slider.closest('[title]')).toBeNull()
  })

  it('labels the toggle for the configured default and names its level', async () => {
    // "Use default effort" alone leaves the reader guessing what the default
    // runs at; the label carries the level so the toggle's outcome is legible
    // without a trip to Settings. Same stem in both states -- only the level
    // suffix differs -- so the switch never reads as two different controls.
    // Without a configured default the frontend has no level to name (the
    // model's own is not exposed), so that label stays plain.
    renderDropdown({ currentEffort: '', defaultEffort: 'high' })
    const toggle = await screen.findByRole('switch', { name: 'Use default effort (High)' })
    expect(toggle.getAttribute('aria-checked')).toBe('true')
    expect(screen.queryByRole('switch', { name: 'Use default effort' })).not.toBeInTheDocument()
  })

  it('syncs the default thumb when live levels arrive asynchronously', async () => {
    mockApi.effortLevels.mockResolvedValueOnce(['low', 'max'])
    const { store } = renderDropdown({ currentEffort: '', defaultEffort: 'max' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await waitFor(() => expect(slider.getAttribute('aria-valuemax')).toBe('1'))
    const toggle = screen.getByRole('switch', { name: 'Use default effort (Max)' })
    fireEvent.click(toggle)
    await waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'max'))
    // The debounced persist writes the slot row after the mock resolves; wait
    // for that write so it lands inside the waiting window, not after the test.
    await waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === 's1')?.reasoning_effort).toBe('max'))
  })

  it('pins the configured default when the switch flips in the render the level list changes in', async () => {
    // The thumb follows the default through an effect, so for one render after
    // the list changes the stored index still points into the old list. A
    // click landing in that render (as on a loaded runner) must still pin
    // the level the switch names: here 'high', which sits at index 0 of the
    // new list while the stale index 2 is past its end.
    function FlipWhenLevelsChange({ levels }: { levels: string[] }) {
      useLayoutEffect(() => {
        if (levels.length === 2) screen.getByRole('switch', { name: 'Use default effort (High)' }).click()
      }, [levels])
      return <ReasoningEffortDropdown slot="s1" currentEffort="" defaultEffort="high" onClose={vi.fn()} levelsOverride={levels} />
    }
    const store = configureStore({
      reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
      preloadedState: {
        dashboard: { slots: [{ key: 's1', messages: 0, running: false, reasoning_effort: '' }], unreadSlots: [], refreshTrigger: 0, subagentRunning: {}, subagentDetails: {}, subagentText: {} } as unknown as RootState['dashboard'],
      } as Partial<RootState>,
    })
    const tree = (levels: string[]) => <QueryClientProvider client={new QueryClient()}><Provider store={store}><FlipWhenLevelsChange levels={levels} /></Provider></QueryClientProvider>
    const view = render(tree(['low', 'medium', 'high', 'xhigh', 'max']))
    view.rerender(tree(['high', 'max']))
    await waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', 'high'))
    expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(store.getState().dashboard.slots.find(s => s.key === 's1')?.reasoning_effort).toBe('high'))
  })

  it('keeps the remembered concrete pick while persisting default inheritance', async () => {
    vi.useFakeTimers()
    let rejectWrite!: (error: Error) => void
    mockApi.chatSlotReasoningEffort.mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectWrite = reject }))
    try {
      renderDropdown({ currentEffort: 'low', defaultEffort: 'high', levelsOverride: ['low', 'medium', 'high'] })
      const slider = screen.getByRole('slider', { name: 'Reasoning effort' })
      const toggle = screen.getByRole('switch', { name: 'Use default effort (High)' })
      expect(toggle).toHaveAttribute('aria-checked', 'false')
      expect(slider).toHaveAttribute('aria-valuetext', 'Low')
      fireEvent.click(toggle)
      expect(toggle).toHaveAttribute('aria-checked', 'true')
      expect(slider).toHaveAttribute('aria-disabled', 'true')
      expect(slider).toHaveAttribute('aria-valuenow', '0')
      expect(slider).toHaveAttribute('aria-valuetext', 'Low')
      expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
      await act(async () => { await vi.advanceTimersByTimeAsync(150) })
      expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('s1', '')
      expect(slider).toHaveAttribute('aria-valuetext', 'Low')
      await act(async () => { rejectWrite(new Error('save failed')); await vi.advanceTimersByTimeAsync(0) })
      expect(toggle).toHaveAttribute('aria-checked', 'false')
      expect(slider).toHaveAttribute('aria-valuetext', 'Low')
    } finally {
      vi.useRealTimers()
    }
  })

  it('marks the configured default independently from the current thumb', async () => {
    renderDropdown({ currentEffort: 'low', defaultEffort: 'high' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuetext')).toBe('Low'))
    const marker = screen.getByRole('img', { name: 'Default effort' })
    expect(marker).toHaveAttribute('data-slider-marker')
    expect(slider.getAttribute('aria-valuenow')).toBe('0')
  })

  it('drops the default marker and names the way back while the switch is on', async () => {
    renderDropdown({ currentEffort: '', defaultEffort: 'high' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    const toggle = screen.getByRole('switch', { name: 'Use default effort (High)' })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    // The header and the switch already say "default" and "High"; a third
    // "Default" label on the track would repeat them.
    expect(screen.queryByRole('img', { name: 'Default effort' })).toBeNull()
    // The inert track says how to unlock it, in visible text under the track.
    expect(screen.getByText('Locked to the default. Turn the switch off to pick a level.')).toBeVisible()
    fireEvent.click(toggle)
    expect(screen.getByRole('img', { name: 'Default effort' })).toBeInTheDocument()
    expect(screen.queryByText('Locked to the default. Turn the switch off to pick a level.')).toBeNull()
    expect(slider).not.toHaveAttribute('aria-describedby')
  })

  it('does not render a default marker without a configured level or when it is absent', async () => {
    const view = renderDropdown({ defaultEffort: '' })
    await screen.findByRole('slider', { name: 'Reasoning effort' })
    expect(screen.queryByRole('img', { name: 'Default effort' })).toBeNull()
    view.rerender(
      <QueryClientProvider client={new QueryClient()}>
        <Provider store={view.store}>
          <ReasoningEffortDropdown slot="s1" currentEffort="low" defaultEffort="ultra" onClose={vi.fn()} levelsOverride={['low', 'medium', 'high']} />
        </Provider>
      </QueryClientProvider>,
    )
    expect(screen.queryByRole('img', { name: 'Default effort' })).toBeNull()
  })

  it('retains the help and Faster / Smarter labels in the inline control', async () => {
    renderDropdown()
    await screen.findByRole('slider', { name: 'Reasoning effort' })
    expect(screen.getByText('Faster')).toBeInTheDocument()
    expect(screen.getByText('Smarter')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'More information' })).toBeInTheDocument()
  })

  it('keeps the bare "Default" wording when no default is configured', async () => {
    renderDropdown({ currentEffort: '', defaultEffort: '' })
    await screen.findByRole('slider', { name: 'Reasoning effort' })
    expect(screen.getByText('Default')).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Use default effort' })).toBeInTheDocument()
  })

  it('an explicit per-slot override still outranks the configured default', async () => {
    renderDropdown({ currentEffort: 'low', defaultEffort: 'max' })
    const slider = await screen.findByRole('slider', { name: 'Reasoning effort' })
    await vi.waitFor(() => expect(slider.getAttribute('aria-valuetext')).toBe('Low'))
    // The header names the override, not "Default · Max", and the toggle is off;
    // the default marker still labels where the configured level sits.
    expect(screen.queryByText(/^Default · /)).not.toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Use default effort (Max)' })).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByRole('img', { name: 'Default effort' })).toBeInTheDocument()
  })
})
