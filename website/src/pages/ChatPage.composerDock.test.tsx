/**
 * The composer dock view (pages/chat/page/ComposerDockView.tsx), rendered
 * directly with its children stubbed and their props captured: the actions the
 * dock wires into the composer, the knowledge picker, the follow-up card, the
 * agent and model pop-ups, the project picker's AWS footer and an app's
 * session control.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, act, screen, fireEvent } from '@testing-library/react'
import { forwardRef, type ReactNode } from 'react'

type Captured = Record<string, (...args: never[]) => unknown> & Record<string, unknown>
const seen = vi.hoisted(() => ({} as Record<string, Captured | null>))

vi.mock('../components/AgentDropdownList', () => ({
  default: () => null,
  isCrewmateChat: () => true,
  DefaultAgentRow: () => null,
  defaultWriteKind: () => 'agent',
  ManageAgentsFooter: (p: Captured) => { seen.manageAgents = p; return null },
}))
vi.mock('../components/ProjectPicker', () => ({ default: (p: Captured & { footer?: ReactNode }) => { seen.projectPicker = p; return <>{p.footer}</> } }))
vi.mock('../components/ProjectAwsProfile', () => ({ ProjectAwsProfileSection: (p: Captured) => { seen.awsProfile = p; return null } }))
// The model picker's props are captured; a case that sets `realModelPicker.on` also
// draws the real picker, to see which session switches the dock's props give it.
const realModelPicker = vi.hoisted(() => ({ on: false }))
vi.mock('../components/ModelEffortDropdown', async (orig) => {
  const { default: RealModelEffortDropdown } = await orig<typeof import('../components/ModelEffortDropdown')>()
  return {
    default: (p: Captured) => {
      seen.modelDropdown = p
      return realModelPicker.on ? <RealModelEffortDropdown {...(p as unknown as Parameters<typeof RealModelEffortDropdown>[0])} /> : null
    },
  }
})
vi.mock('../components/ChatInput', () => ({ default: (p: Captured) => { seen.chatInput = p; return null } }))
vi.mock('../components/SessionControlHost', () => ({ default: (p: Captured) => { seen.sessionControl = p; return null } }))
vi.mock('../components/ErrorNotice', () => ({ default: () => null }))
vi.mock('../components/KiroSignInPrompt', () => ({ default: () => null }))
vi.mock('../components/FollowUpCard', () => ({ default: (p: Captured) => { seen.followUp = p; return null } }))
vi.mock('../components/PendingQuestionCard', () => ({ default: () => null }))
vi.mock('../components/FlyingQuote', () => ({ default: () => null }))
vi.mock('../components/QueueStack', () => ({ default: () => null, SubagentDeliveryProgress: () => null }))
vi.mock('../components/MemoryModeChip', () => ({ MemoryModeChip: () => null }))
// The dock is driven by props here; the Crew Mode root read is a store/query hook.
vi.mock('../components/crew/useCrewRoot', () => ({ useCrewRoot: () => ({ rootClosed: false, rootTitle: '', workers: undefined, failed: false }) }))
vi.mock('../chat-core/composer/Composer', () => ({ useComposerDraftText: () => null, Composer: forwardRef(({ children }: { children: ReactNode }, _ref) => <>{children}</>) }))
vi.mock('../composerActions/useComposerActionItems', () => ({ useComposerActionItems: () => [] }))
vi.mock('./chat/McpLoadingBar', () => ({ default: () => null }))
vi.mock('./chat/SubagentProgressBar', () => ({ default: () => null }))
vi.mock('./chat/TaskProgressBar', () => ({ default: () => null }))
vi.mock('./chat/TurnClock', () => ({ default: () => null }))
vi.mock('./chat/WorkflowProgressBar', () => ({ default: () => null }))
vi.mock('../components/workflows/kas/KasChatDock', () => ({ KasChatDock: () => null }))
vi.mock('./chat/KnowledgePicker', () => ({ KnowledgePicker: (p: Captured) => { seen.knowledge = p; return null } }))
vi.mock('../app-sdk/ChatScrollChrome', async (orig) => ({ ...(await orig<typeof import('../app-sdk/ChatScrollChrome')>()), JumpToBottomButton: () => null }))
// The dock reads where the chat runs (a react-query read); here it runs on this machine.
const runsHere = vi.hoisted(() => ({ value: true as boolean | undefined }))
vi.mock('../components/sessionEnvironmentHooks', async (orig) => ({
  ...(await orig<typeof import('../components/sessionEnvironmentHooks')>()),
  useSlotRunsHere: () => runsHere.value,
}))

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const closeAsk = vi.hoisted(() => ({ prompt: null as unknown, closed: [] as string[], asked: [] as string[], noAsk: [] as unknown[] }))
vi.mock('../lib/closeConfirmPrompt', async (orig) => ({
  ...(await orig<typeof import('../lib/closeConfirmPrompt')>()),
  closeConfirmPrompt: (_state: unknown, slot: string) => { closeAsk.asked.push(slot); return closeAsk.prompt },
}))
vi.mock('../hooks/useSessionActions', async (orig) => ({
  ...(await orig<typeof import('../hooks/useSessionActions')>()),
  closeSessionAsking: (_d: unknown, slot: string, onNoAsk?: () => void) => { closeAsk.closed.push(slot); closeAsk.noAsk.push(onNoAsk) },
}))

const postOptionNote = vi.hoisted(() => vi.fn())
vi.mock('../api/client', async (orig) => {
  const real = await orig<typeof import('../api/client')>()
  return { ...real, api: { ...real.api, postOptionNote } }
})

import ComposerDockView from './chat/page/ComposerDockView'
import { dismissFollowupItem } from '../store/chatSlice'
import { i18nT } from '../i18n/t'
import { OVERLAY_Z_MAX } from '../lib/themeDecorLayer'
import { pressMouse } from '../test/mousePress'

type DockProps = Parameters<typeof ComposerDockView>[0]

function dockProps(over: Partial<DockProps> = {}): DockProps {
  return {
    activeSlot: 'slot-a', currentSlot: { key: 'slot-a', project: '/p', folder_id: 'f1' } as never, dispatch: vi.fn() as never,
    navigate: vi.fn() as never, messages: [], embedded: false, knowledgeFetch: { results: [], loading: false, error: null } as never,
    historySuggestions: [], sessionControls: [], composerAbove: null as never, queuedMessages: [] as never,
    agentDropdown: false, modelDropdown: false, projectPickerOpen: false, openSessionControl: null, followUpOptions: [],
    pasteSlice: {} as never, composerChips: {} as never, chatConfig: {} as never, messageQuote: { pendingQuote: null, clearQuote: vi.fn() } as never,
    dropTargetProps: {} as never, followUpPickedRef: { current: new Set() } as never, effectiveAgents: [] as never,
    hiddenModelsQ: { isError: false, refetch: vi.fn() } as never, modelPickerReturnsFocusRef: { current: false } as never,
    provider: { id: 'acp', capabilities: {}, getContextWindow: () => undefined } as never, refusedPress: null as never,
    ...over,
  } as DockProps
}

beforeEach(() => { for (const k of Object.keys(seen)) seen[k] = null; runsHere.value = true; realModelPicker.on = false })

describe('ComposerDockView', () => {
  it.each([
    [true, 'local'],
    [false, 'remote'],
    [undefined, 'pending'],
  ] as const)('sends ! commands where the chat runs (runs here: %s -> %s)', (here, target) => {
    runsHere.value = here
    render(<ComposerDockView {...dockProps()} />)
    expect(seen.chatInput!.terminalCommands).toBe(target)
  })

  // The phone mute toggle portals into this slot (#43431). Theme overlays paint
  // in the shell's decor slot at OVERLAY_Z_MAX, and one with pointer events
  // would swallow taps on a toggle beneath it, so the slot must outrank it, and
  // nothing between the slot and the dock root may trap it in a lower context.
  it('lifts the theme mute slot above every theme overlay (OVERLAY_Z_MAX)', () => {
    render(<ComposerDockView {...dockProps()} />)
    const slot = screen.getByTestId('theme-mute-slot')
    expect(Number(slot.style.zIndex)).toBeGreaterThan(OVERLAY_Z_MAX)
    const root = screen.getByTestId('composer-dock-root')
    for (let el = slot.parentElement; el; el = el.parentElement) {
      expect(el.style.zIndex).toBe('')
      expect(el.className).not.toMatch(/(^|\s)(z-|transform|filter|isolate|backdrop-)/)
      if (el === root) break
    }
  })

  it('dismisses the prefill hint from the composer', () => {
    const setPrefillHint = vi.fn()
    render(<ComposerDockView {...dockProps({ setPrefillHint })} />)
    act(() => { (seen.chatInput!.onDismissHint as () => void)() })
    expect(setPrefillHint).toHaveBeenCalledWith(false)
  })

  it('injects or skips knowledge results', () => {
    const inject = vi.fn()
    const clearResults = vi.fn()
    render(<ComposerDockView {...dockProps({ knowledgeFetch: { results: [{ id: 'r1' }], loading: false, error: null, inject, clearResults } as never })} />)
    const picked = [{ id: 'r1' }]
    act(() => { (seen.knowledge!.onInject as (s: unknown) => void)(picked) })
    expect(inject).toHaveBeenCalledWith(picked)
    act(() => { (seen.knowledge!.onSkip as () => void)() })
    expect(clearResults).toHaveBeenCalled()
  })

  it('skips one follow-up item on its own card', () => {
    const p = dockProps({ pendingFollowup: { items: [{ prompt: 'x' }], ts: 42 } as never })
    render(<ComposerDockView {...p} />)
    act(() => { (seen.followUp!.onSkip as (i: number) => void)(0) })
    expect(p.dispatch).toHaveBeenCalledWith(dismissFollowupItem({ slot: 'slot-a', index: 0, ts: 42 }))
  })

  it('closes the agent pop-up on the way to the crews page', () => {
    const setAgentDropdown = vi.fn()
    const p = dockProps({ agentDropdown: true, agentBtnRect: { top: 0, left: 0, width: 10, height: 10 } as never, setAgentDropdown, filteredAgents: [] as never })
    render(<ComposerDockView {...p} />)
    act(() => { (seen.manageAgents!.onManage as () => void)() })
    expect(setAgentDropdown).toHaveBeenCalledWith(false)
    expect(p.navigate).toHaveBeenCalledWith('/capabilities?tab=crews')
  })

  it('closes the model pop-up, retries the visibility read, and pins the slot model to its agent', () => {
    const setModelDropdown = vi.fn()
    const refetch = vi.fn()
    const mutate = vi.fn()
    render(<ComposerDockView {...dockProps({
      modelDropdown: true, modelBtnRect: { top: 0, left: 0, width: 10, height: 10 } as never, setModelDropdown,
      hiddenModelsQ: { isError: true, refetch } as never, pinModelToAgentMut: { mutate } as never,
      _modelPinAgent: 'helper', _modelPinActive: 'auto', modelPickerConfigured: true,
    })} />)
    act(() => { (seen.modelDropdown!.onClose as () => void)() })
    expect(setModelDropdown).toHaveBeenCalledWith(false)
    act(() => { (seen.modelDropdown!.onRetryModelVisibility as () => void)() })
    expect(refetch).toHaveBeenCalled()
    act(() => { (seen.modelDropdown!.onPinToAgent as () => void)() })
    // 'auto' is the display fallback, never a pin: the pin writes the empty "no pin" model.
    expect(mutate).toHaveBeenCalledWith({ agent: 'helper', model: '' })
  })

  it.each([
    [{ fastMode: false }, true],
    [{}, false],
  ])("draws the model picker's Fast mode switch only while the slot's read carries it (%o)", (over, shown) => {
    realModelPicker.on = true
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ComposerDockView {...dockProps({ modelDropdown: true, modelBtnRect: { top: 0, left: 0, width: 10, height: 10 } as never, filteredModels: [], ...over })} />
      </QueryClientProvider>,
    )
    const toggle = screen.queryByRole('switch', { name: i18nT('components.fastModeToggle.label') })
    expect(toggle !== null).toBe(shown)
    if (toggle) expect(toggle.getAttribute('aria-disabled')).toBeNull()
  })

  it("draws a Fast mode switch the harness says cannot be turned on disabled, with the harness's reason", () => {
    realModelPicker.on = true
    const reason = 'disabled by environment configuration'
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ComposerDockView {...dockProps({
          modelDropdown: true, modelBtnRect: { top: 0, left: 0, width: 10, height: 10 } as never, filteredModels: [],
          fastMode: false, fastUnavailable: reason,
        })} />
      </QueryClientProvider>,
    )
    const toggle = screen.getByRole('switch', { name: i18nT('components.fastModeToggle.label') })
    expect(toggle.getAttribute('aria-disabled')).toBe('true')
    expect(document.getElementById(toggle.getAttribute('aria-describedby') ?? '')?.textContent)
      .toBe(i18nT('components.fastModeToggle.unavailable', { reason }))
  })

  it('closes the project picker when its AWS profile footer hands off', () => {
    const setProjectPickerOpen = vi.fn()
    render(<ComposerDockView {...dockProps({ _slotProject: '/p', projectPickerOpen: true, setProjectPickerOpen })} />)
    act(() => { (seen.awsProfile!.onHandoff as () => void)() })
    expect(setProjectPickerOpen).toHaveBeenCalledWith(false)
  })

  it("closes an app's session control and refreshes the control statuses", () => {
    const setOpenSessionControl = vi.fn()
    const refreshSessionControlStatuses = vi.fn()
    render(<ComposerDockView {...dockProps({
      openSessionControl: { key: 'c1', slot: 'slot-a' }, sessionControls: [{ key: 'c1' }] as never,
      setOpenSessionControl, refreshSessionControlStatuses,
    })} />)
    act(() => { (seen.sessionControl!.onClose as () => void)() })
    expect(setOpenSessionControl).toHaveBeenCalledWith(null)
    expect(refreshSessionControlStatuses).toHaveBeenCalled()
  })

  it('labels an untitled history suggestion "Untitled session" and resumes its key (#20877)', () => {
    const handleResumeSession = vi.fn()
    render(<ComposerDockView {...dockProps({
      showHistorySuggestions: true,
      handleResumeSession,
      historySuggestions: [
        { key: 'chat-9-1785440411', title: '' },
        { key: 'chat-8-1785440400', title: 'chat-8-1785440400' },
        { key: 's-named', title: 'Named work' },
      ] as never,
    })} />)
    const options = screen.getAllByRole('option')
    // The name line never shows the key; an untitled row's second line does,
    // so two untitled rows stay distinct.
    expect(options.map(o => o.querySelector('.text-\\[13px\\]')?.textContent)).toEqual(['Untitled session', 'Untitled session', 'Named work'])
    expect(options.map(o => o.querySelector('.text-\\[11px\\]')?.textContent ?? null)).toEqual(['chat-9-1785440411', 'chat-8-1785440400', null])

    // Mouse and keyboard resume still send the key and the old `title || key`.
    pressMouse(options[0])
    expect(handleResumeSession).toHaveBeenLastCalledWith('chat-9-1785440411', 'chat-9-1785440411')
    fireEvent.keyDown(options[1], { key: 'Enter' })
    expect(handleResumeSession).toHaveBeenLastCalledWith('chat-8-1785440400', 'chat-8-1785440400')
  })

  it('hands the transcript quote jump to the composer, so the staged card jumps like a sent one (#34335)', () => {
    const onJumpToQuote = vi.fn()
    render(<ComposerDockView {...dockProps({ onJumpToQuote })} />)
    const quote = { role: 'user' as const, text: 'q', ts: 't1' }
    act(() => { (seen.chatInput!.onJumpToQuote as (q: typeof quote) => void)(quote) })
    expect(onJumpToQuote).toHaveBeenCalledWith(quote)
  })

  it('asks for a second click only where the shared close would not ask, and closes the active slot', () => {
    const action = { label: 'Done' }
    closeAsk.closed = []
    closeAsk.asked = []
    render(<ComposerDockView {...dockProps({ followUpAction: action })} />)
    expect(seen.chatInput!.followUpAction).toEqual(action)
    const needsSecond = seen.chatInput!.followUpActionNeedsSecondClick as () => boolean
    closeAsk.prompt = null
    expect(needsSecond()).toBe(true)
    closeAsk.prompt = { title: 'Close this session?' }
    expect(needsSecond()).toBe(false)
    expect(closeAsk.asked).toEqual(['slot-a', 'slot-a'])
    closeAsk.prompt = null
    const armInstead = () => {}
    closeAsk.noAsk = []
    act(() => { (seen.chatInput!.onFollowUpAction as (a: typeof action, arm?: () => void) => void)(action, armInstead) })
    expect(closeAsk.closed).toEqual(['slot-a'])
    // The chip's arm reaches the close, which runs it where its own final check asks nothing.
    expect(closeAsk.noAsk).toEqual([armInstead])
  })

  it('offers no close chip in an embedded panel', () => {
    render(<ComposerDockView {...dockProps({ embedded: true, followUpAction: { label: 'Done' } })} />)
    expect(seen.chatInput!.followUpAction).toBeNull()
  })

  it("posts a note chip to the active slot's note route, then offers nothing from that row", async () => {
    postOptionNote.mockReset().mockResolvedValue({ ok: true })
    render(<ComposerDockView {...dockProps({
      followUpOptions: ['Show the log'], followUpNotes: ['Wait for CI'], followUpAction: { label: 'Done' }, followUpSourceKey: 'row-1',
    })} />)
    expect(seen.chatInput!.followUpNotes).toEqual(['Wait for CI'])
    await act(async () => { await (seen.chatInput!.onFollowUpNote as (l: string) => Promise<unknown>)('Wait for CI') })
    expect(postOptionNote).toHaveBeenCalledWith('slot-a', 'Wait for CI')
    expect(seen.chatInput!.followUpOptions).toEqual([])
    expect(seen.chatInput!.followUpNotes).toEqual([])
    expect(seen.chatInput!.followUpAction).toBeNull()
  })

  it('offers note chips in an embedded panel', () => {
    render(<ComposerDockView {...dockProps({ embedded: true, followUpNotes: ['Wait for CI'], followUpSourceKey: 'row-1' })} />)
    expect(seen.chatInput!.followUpNotes).toEqual(['Wait for CI'])
    expect(seen.chatInput!.onFollowUpNote).toEqual(expect.any(Function))
  })
})
