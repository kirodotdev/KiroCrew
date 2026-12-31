/**
 * The desktop agent panel (`/desktop-agent`): its three faces (the input pill,
 * the run's mark at the top center, the island the mark opens) and how it
 * moves between them, Stop (one stop request per press, and none for a stop
 * the shell sent), Escape and Command+D, what the app's shortcut means in each
 * state, and that the shortcut never asks macOS for the microphone. Also what each step's glyph
 * says, that the feed keeps the newest step in view, the approval and question
 * cards the run waits on (they open the island by themselves), the marks that
 * tell the gateway an input was the panel's own, and the size the page reports
 * to the shell. The caption's timers are `useIslandView.test.ts`'s, the send
 * order and every send receipt's ruling `DesktopAgentPage.sending.test.tsx`'s,
 * and the fakes and helpers both files share `src/test/desktopAgentPageSetup.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react'
import { bridge, calls, commandD, echoSteer, endDesktopAgentPageCase, enter, escape, field, fx, installBridge, iconRuns, mount, openIsland, panel, press, pressOn, ready, reply, resetDesktopAgentPageCase, runningStore, sendFailed, shellStop, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import type { DesktopAgentState } from '../../api/client/browserAndComputerUse'
import { api, ApiError } from '../../api/client'
import { createTestStore, renderHookWithProviders } from '../../test/helpers'
import { appendSlotMessage, resolveNativeApprovalRows, selectSlotMessages, setQuestionCard, sseToolActivity, sseToolResult, syncSlotRunningFromServer } from '../../store/chatSlice'
import { answerRestoredNotice } from '../../utils/questionAnswers'
import { denyOverrideFamilyLine } from '../../components/DenyOverrideDropdown'
import { i18nT } from '../../i18n/t'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { INPUT_MODE_STORAGE_KEY, panelStatusKey, useDesktopAgentPanel } from './useDesktopAgentPanel'
import { WINDOW_GROW_WAIT_MS } from './useIslandWindow'
import { ghostMood } from './desktopAgentIsland'

/** Whether a browser would hand *el* a press. jsdom dispatches to any element, so this
 *  reads what decides it there: the nearest `pointer-events`, on *el* or an ancestor. */
function takesPress(el: Element): boolean {
  for (let node: Element | null = el; node; node = node.parentElement) {
    const declared = node instanceof HTMLElement ? node.style.pointerEvents : ''
    if (declared) return declared !== 'none'
    if (node.classList.contains('pointer-events-none')) return false
    if (node.classList.contains('pointer-events-auto')) return true
  }
  return true
}

beforeEach(() => {
  resetDesktopAgentPageCase()
})

afterEach(() => {
  // A case may answer the send, or a Pause, itself; its answer ends with the case.
  fx.sendTurn.mockReset()
  vi.mocked(api.pauseDesktopAgent).mockReset()
  endDesktopAgentPageCase()
})

describe('desktop agent panel: its faces', () => {
  it('idle, it is the input pill: the ghost, the field and the input switch, on a clear document', async () => {
    mount(state('idle'))
    await ready()
    expect(panel()).toHaveAttribute('data-view', 'pill')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'idle')
    expect(field()).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-mode')).toBeInTheDocument()
    // No last chat to leave, nothing to stop.
    expect(screen.queryByTestId('desktop-agent-new')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-stop')).toBeNull()
    expect(document.documentElement.hasAttribute('data-desktop-agent-island')).toBe(true)
  })

  it('listening, the ghost listens in its breathing ring beside Stop listening and the level bars, and the orb is Type instead', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
    expect(panel()).toHaveAttribute('data-view', 'pill')
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'listening')
    const row = screen.getByTestId('desktop-agent-voice-row')
    // The words line is the field, sized to its words: the bars while it is empty.
    expect(within(row).getByTestId('desktop-agent-field')).toHaveAttribute('placeholder', i18nT('desktopAgent.panel.status_listening'))
    expect(screen.queryByTestId('desktop-agent-mode')).toBeNull()
    expect(within(row).getByTestId('desktop-agent-stop-listening')).toHaveAccessibleName(i18nT('desktopAgent.panel.stop_listening'))
    expect(within(row).getByTestId('desktop-agent-bars')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-orb')).toHaveAccessibleName(i18nT('components.chatInput.type_label'))
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Listening')
  })

  it('listening with no words yet, the level bars are the words line\'s width: the field lies over them and its unseen placeholder holds no room', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
    const bars = within(screen.getByTestId('desktop-agent-voice-row')).getByTestId('desktop-agent-bars')
    const line = bars.parentElement!
    // The bars stand in the line's flow; the field, over them, takes the line's width.
    expect(field().parentElement).toBe(line)
    expect(field()).toHaveClass('absolute', 'inset-0', 'w-full')
    expect(field()).not.toHaveClass('field-sizing-content')
    expect(field().className).toContain('placeholder:text-transparent')
    // Words take the bars' place, and the field is as wide as they are.
    const listening = field()
    type('open')
    expect(field()).toBe(listening)
    expect(field()).not.toHaveClass('absolute')
    expect(field()).toHaveClass('field-sizing-content')
    expect(screen.queryByTestId('desktop-agent-bars')).toBeNull()
  })

  it('a send collapses the pill to the run\'s one-row face: the ghost at work in its ring, and Stop', async () => {
    mount(state('idle'))
    await ready()
    type('press 3 in Calculator')
    enter()
    await viewIs('mark')
    expect(screen.queryByTestId('desktop-agent-field')).toBeNull()
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'working')
    expect(screen.getByTestId('desktop-agent-ghost-body').dataset.desktopAgentLife).toBe('work')
    expect(['sending', 'working']).toContain(screen.getByTestId('desktop-agent-ring').getAttribute('data-ring'))
    expect(within(screen.getByTestId('desktop-agent-chip')).getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Working')
  })

  it('the mark opens the island, and its ghost and Escape close it again; Escape never stops the run', async () => {
    mount(state('running'))
    await viewIs('mark')
    await openIsland()
    expect(screen.getByTestId('desktop-agent-pause')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(field()).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('desktop-agent-collapse'))
    await viewIs('mark')
    // A press on the face's row opens it too, with no click to go on, and Escape closes it.
    pressOn(screen.getByTestId('desktop-agent-chip'))
    await viewIs('island')
    escape()
    await viewIs('mark')
    escape()
    expect(panel()).toHaveAttribute('data-view', 'mark')
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('the chip\'s Stop stops the run without opening the island', async () => {
    mount(state('running'))
    await viewIs('mark')
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    expect(panel()).not.toHaveAttribute('data-view', 'island')
  })

  it('paused, the chip reads Paused and offers Resume beside Stop', async () => {
    mount(state('paused', { run: { state: 'paused', reason: 'takeover', target_app: 'Notes' } }))
    await viewIs('mark')
    const chip = screen.getByTestId('desktop-agent-chip')
    expect(chip).toHaveTextContent('Paused')
    // Stop stays in view for the whole run, a paused one too.
    expect(within(chip).getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'paused')
    fireEvent.click(within(chip).getByTestId('desktop-agent-resume'))
    await waitFor(() => expect(api.resumeDesktopAgent).toHaveBeenCalledTimes(1))
    expect(panel()).toHaveAttribute('data-view', 'mark')
    expect(within(screen.getByTestId('desktop-agent-chip')).queryByTestId('desktop-agent-resume')).toBeNull()
  })

  it('a new step shows its words on the run\'s row', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('Click in Notes'))
    // A press on the words opens the island.
    pressOn(screen.getByTestId('desktop-agent-chip-word'))
    await viewIs('island')
    expect(screen.queryByTestId('desktop-agent-caption')).toBeNull()
  })

  it('a press on the capsule\'s copy, while the capsule waits for room to grow, opens the island', async () => {
    // Each face measures its own size, the mark taller once its caption shows, as its copy does;
    // the surface draws its own style's size.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const face = this.dataset.desktopAgentFace
      const caption = face === 'mark' && this.querySelector('[data-testid="desktop-agent-chip-word"]')?.textContent === 'Click in Notes'
      const size = this.hasAttribute('data-desktop-agent-surface')
        ? { width: Number.parseFloat(this.style.width) || 0, height: Number.parseFloat(this.style.height) || 0 }
        : face === 'mark' ? (caption ? { width: 320, height: 98 } : { width: 146, height: 54 })
          : face === 'pill' ? { width: 480, height: 56 } : face || this.parentElement?.dataset.testid === 'desktop-agent-leaving' ? { width: 480, height: 300 } : { width: 0, height: 0 }
      return { ...size, x: 0, y: 0, top: 0, left: 0, right: size.width, bottom: size.height, toJSON: () => ({}) } as DOMRect
    })
    // The shell takes the first size, and has not answered the larger one yet. The fake is
    // this test's own, so its answers cannot reach the next test.
    bridge.setPanelSize = vi.fn().mockImplementationOnce(async () => true).mockImplementation(() => new Promise(() => {}))
    const view = mount(state('running'))
    await viewIs('mark')
    // The capsule in full view: the face it came from has faded out.
    const layer = screen.getByTestId('desktop-agent-leaving')
    await waitFor(() => expect(layer.childElementCount).toBe(0))
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    await waitFor(() => expect(layer.style.pointerEvents).toBe('auto'))
    expect(layer.childElementCount).toBe(1)
    pressOn(layer)
    await viewIs('island')
  })

  it('done: the ghost\'s done pose with the reply as the caption', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'done'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'done')
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'done')
    expect(screen.getByTestId('desktop-agent-slot')).toHaveAttribute('data-desktop-agent-slot', 'done')
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Done$/)
    expect(screen.getByTestId('desktop-agent-caption')).toHaveTextContent('It is 4.')
    expect(screen.queryByTestId('desktop-agent-stop')).toBeNull()
  })

  it('done: the reply stays for as long as the person attends, and the panel never hides by itself', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    act(() => { vi.advanceTimersByTime(3_600_000) })
    expect(screen.getByTestId('desktop-agent-caption')).toHaveTextContent('It is 4.')
    expect(panel()).toHaveAttribute('data-view', 'mark')
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('a refused step: the stopped pose, Not done, and the step stays under the mark', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } } as never }))
      // The turn ended, so the State calls the run done; its last step was not.
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'not-done'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'stopped')
    expect(screen.getByTestId('desktop-agent-chip')).toHaveTextContent('Not done')
    expect(screen.getByTestId('desktop-agent-caption')).toHaveTextContent('Click in Notes')
    // The status line says it too, and so does the opened island's row.
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Not done')
    // Opened, the step carries its cross.
    fireEvent.click(screen.getByTestId('desktop-agent-mark'))
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-step')).toHaveAttribute('data-mark', 'failed')
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Not done')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'stopped')
  })

  it('a step left to the person: Needs you with the reply, folded and opened, neither done nor failed', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { ...reply('I did not press it.'), meta: { ending: 'needs-you' } } }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'needs-you'))
    expect(screen.getByTestId('desktop-agent-slot')).toHaveAttribute('data-desktop-agent-slot', 'needs-you')
    expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'attention')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'waiting')
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent('Needs you')
    expect(screen.getByTestId('desktop-agent-chip-word')).not.toHaveClass('text-danger-text')
    expect(screen.getByTestId('desktop-agent-caption')).toHaveTextContent('I did not press it.')
    // It waits for the person, so the face has the button that hides it.
    expect(screen.getByTestId('desktop-agent-hide')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Needs you')
    fireEvent.click(screen.getByTestId('desktop-agent-mark'))
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Needs you')
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'waiting')
    // All of what is left to the person shows.
    const said = screen.getByTestId('desktop-agent-reply')
    expect(said).not.toHaveClass('max-h-15')
    // A long one gives way to the field under it.
    expect(said).toHaveClass('min-h-0', 'overflow-y-auto')
    expect(said).not.toHaveClass('shrink-0')
  })

  it('a Pause that did not go through says so while the run is live, and nothing once it is over: the run ended as it ended', async () => {
    vi.mocked(api.pauseDesktopAgent).mockRejectedValueOnce(new Error('offline'))
    const failed = i18nT('desktopAgent.panel.action_failed')
    const view = mount(state('running'))
    await viewIs('mark')
    await openIsland()
    fireEvent.click(screen.getByTestId('desktop-agent-pause'))
    await waitFor(() => expect(screen.getByTestId('desktop-agent-error')).toHaveTextContent(failed))
    escape()
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'done'))
    expect(screen.queryByText(failed)).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('a Pause whose failure comes once the run is over says nothing', async () => {
    let fail: (e: Error) => void = () => {}
    vi.mocked(api.pauseDesktopAgent).mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
    const view = mount(state('running'))
    await viewIs('mark')
    await openIsland()
    fireEvent.click(screen.getByTestId('desktop-agent-pause'))
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-live', 'false'))
    await act(async () => { fail(new Error('offline')) })
    expect(screen.queryByText(i18nT('desktopAgent.panel.action_failed'))).toBeNull()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Done')
  })

  it.each([
    ['failed', (settle: { ok: (v: unknown) => void; fail: (e: Error) => void }) => settle.fail(new Error('offline'))],
    ['went through', (settle: { ok: (v: unknown) => void; fail: (e: Error) => void }) => settle.ok(state('paused'))],
  ])('a Pause of the run before that %s once the next run works says and changes nothing', async (_how, late) => {
    const settle = { ok: (_: unknown) => {}, fail: (_: Error) => {} }
    vi.mocked(api.pauseDesktopAgent).mockReturnValueOnce(new Promise((resolve, reject) => { settle.ok = resolve as (v: unknown) => void; settle.fail = reject }))
    const view = mount(state('running'))
    await viewIs('mark')
    await openIsland()
    fireEvent.click(screen.getByTestId('desktop-agent-pause'))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { run: { state: 'idle', reason: 'done', target_app: '' } })) })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'true'))
    await act(async () => { late(settle) })
    expect(view.queryClient.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toMatchObject({ run: { state: 'running' } })
    expect(screen.queryByText(i18nT('desktopAgent.panel.action_failed'))).toBeNull()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Working')
  })

  it('a Stop while a step\'s card waits ends Stopped, though the Stop refused that step', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } } as never }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } }))
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-mark-face')).toHaveAttribute('data-ending', 'stopped'))
    expect(screen.getByTestId('desktop-agent-chip')).toHaveTextContent('Stopped')
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopped$/)
  })

  it('a summons while the ending is unread opens the ended run; once seen, a summons shows the pill, with New to leave the last chat', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle'))
    })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    act(() => shortcut())
    await viewIs('island')
    expect(document.activeElement).toBe(field())
    act(() => shortcut())
    await viewIs('pill')
    // New shows its word, not the icon alone.
    expect(screen.getByTestId('desktop-agent-new')).toHaveTextContent(/^New$/)
    fireEvent.click(screen.getByTestId('desktop-agent-new'))
    expect(api.summonDesktopAgent).toHaveBeenLastCalledWith(false)
    act(() => shortcut())
    await waitFor(() => expect(api.summonDesktopAgent).toHaveBeenLastCalledWith(true))
    expect(screen.queryByTestId('desktop-agent-new')).toBeNull()
    type('open Notes')
    enter()
    await waitFor(() => expect(api.askDesktopAgent).toHaveBeenCalledWith(true, expect.any(String), undefined))
  })

  it('reports its size to the shell', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const face = this.dataset.desktopAgentFace !== undefined
      return { width: face ? 479.5 : 0, height: face ? 55.2 : 0, x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, toJSON: () => ({}) } as DOMRect
    })
    mount(state('idle'))
    await waitFor(() => expect(bridge.setPanelSize).toHaveBeenCalledWith({ width: 480, height: 56 }))
  })

  it('shows nothing, and takes no press, until the shell took a size for this document', async () => {
    // The pill measures 480 by 56; the surface draws its own style's size.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const size = this.hasAttribute('data-desktop-agent-surface')
        ? { width: Number.parseFloat(this.style.width) || 0, height: Number.parseFloat(this.style.height) || 0 }
        : this.dataset.desktopAgentFace !== undefined ? { width: 480, height: 56 } : { width: 0, height: 0 }
      return { ...size, x: 0, y: 0, top: 0, left: 0, right: size.width, bottom: size.height, toJSON: () => ({}) } as DOMRect
    })
    // This test's own fake: every size the page tells waits on one answer the test holds.
    let take: (taken: boolean) => void = () => {}
    const answer = new Promise<boolean>(resolve => { take = resolve })
    bridge.setPanelSize = vi.fn(() => answer)
    // Its own fit, not the setup's: the faces have sizes here.
    fx.placed = null
    // Only setTimeout is fake: the test holds the page short of WINDOW_GROW_WAIT_MS, the
    // wait that shows an unanswered page anyway, while promises and effects still run.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    mount(state('idle'))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(bridge.setPanelSize).toHaveBeenCalledWith({ width: 480, height: 56 })
    const frame = screen.getByTestId('desktop-agent-frame')
    const face = frame.querySelector('[data-desktop-agent-face]')
    const controls = () => [...frame.querySelectorAll('button, input, textarea, [role="button"], [data-desktop-agent-surface]')]
    expect(face).not.toBeNull()
    expect(controls().length).toBeGreaterThan(0)
    const unplaced = () => {
      expect(frame).toHaveAttribute('data-placed', 'false')
      expect(face).not.toBeVisible()
      expect(controls().filter(takesPress)).toEqual([])
    }
    unplaced()
    await act(async () => { await vi.advanceTimersByTimeAsync(WINDOW_GROW_WAIT_MS - 1) })
    unplaced()

    await act(async () => { take(true); await vi.advanceTimersByTimeAsync(0) })
    expect(frame).toHaveAttribute('data-placed', 'true')
    expect(face).toBeVisible()
    expect(takesPress(field())).toBe(true)
  })

  it('pill, mark, island and back are one surface: the same element, the ghost on it the whole way', async () => {
    mount(state('idle'))
    await ready()
    const surface = document.querySelector('[data-desktop-agent-surface]')
    const ghost = screen.getByTestId('desktop-agent-ghost-spot')
    expect(surface).not.toBeNull()
    const same = () => {
      expect(document.querySelector('[data-desktop-agent-surface]')).toBe(surface)
      expect(screen.getByTestId('desktop-agent-ghost-spot')).toBe(ghost)
      expect(surface!.contains(screen.getByTestId('desktop-agent-ghost'))).toBe(true)
    }
    type('press 3 in Calculator')
    enter()
    await viewIs('mark')
    same()
    await openIsland()
    same()
    fireEvent.click(screen.getByTestId('desktop-agent-collapse'))
    await viewIs('mark')
    same()
  })
})

describe('desktop agent panel: live run', () => {
  it('the island shows Pause and Stop while running, and Stop calls the route', async () => {
    mount(state('running'))
    await viewIs('mark')
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Working in Calculator')
    await openIsland()
    expect(screen.queryByTestId('desktop-agent-new')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-send')).toBeNull()
    fireEvent.click(screen.getByTestId('desktop-agent-pause'))
    await waitFor(() => expect(api.pauseDesktopAgent).toHaveBeenCalledTimes(1))
    await screen.findByTestId('desktop-agent-resume')
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopped$/))
  })

  it('a takeover pause reads Paused, with Resume and Stop', async () => {
    mount(state('paused', { run: { state: 'paused', reason: 'takeover', target_app: 'Notes' } }))
    await viewIs('mark')
    await openIsland()
    expect(screen.getByTestId('desktop-agent-resume')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Paused$/)
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
  })

  it('marks the last step current while running, and no step while paused', async () => {
    const view = mount(state('running'))
    await openIsland()
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { status: 'completed' }) })) })
    expect((await screen.findByTestId('desktop-agent-step')).dataset.current).toBe('true')
    fireEvent.click(screen.getByTestId('desktop-agent-pause'))
    await screen.findByTestId('desktop-agent-resume')
    expect(screen.getByTestId('desktop-agent-step').dataset.current).toBe('false')
  })

  const marks = () => screen.getAllByTestId('desktop-agent-step').map(el => el.dataset.mark)

  it('checks a step only once its call returned', async () => {
    const view = mount(state('running'))
    await openIsland()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-2', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-3') }))
    })
    await waitFor(() => expect(marks()).toEqual(['open', 'done', 'current']))
    const [open, done] = screen.getAllByTestId('desktop-agent-step')
    expect(done).toHaveTextContent('Done')
    expect(open).not.toHaveTextContent('Done')
  })

  it('the last step of a paused run reads Paused, of a stopped run Stopped', async () => {
    const view = mount(state('running'))
    await openIsland()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-2') }))
    })
    await waitFor(() => expect(marks()).toEqual(['done', 'current']))
    fireEvent.click(screen.getByTestId('desktop-agent-pause'))
    await waitFor(() => expect(marks()).toEqual(['done', 'paused']))
    expect(screen.getAllByTestId('desktop-agent-step')[1]).toHaveTextContent('Paused')
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(marks()).toEqual(['done', 'stopped']))
    expect(screen.getAllByTestId('desktop-agent-step')[1]).toHaveTextContent('Stopped')
  })

  it('every mark sits in one box of the same size, so the steps\' words line up', async () => {
    const view = mount(state('running'))
    await openIsland()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-2') }))
    })
    const boxes = () => screen.getAllByTestId('desktop-agent-step').map(row => row.firstElementChild)
    const sameBox = () => {
      const all = boxes()
      for (const box of all) {
        expect(box).toHaveAttribute('data-testid', 'desktop-agent-step-glyph')
        expect(box?.className).toBe(all[0]?.className)
      }
    }
    await waitFor(() => expect(marks()).toEqual(['done', 'current']))
    sameBox()
    fireEvent.click(screen.getByTestId('desktop-agent-pause'))
    await waitFor(() => expect(marks()).toEqual(['done', 'paused']))
    sameBox()
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    await waitFor(() => expect(marks()).toEqual(['done', 'stopped']))
    sameBox()
  })

  it('the Stop button sends one stop request and the status reads Stopping until the run ends', async () => {
    let answerStop: (value: DesktopAgentState) => void = () => {}
    vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise(resolve => { calls.push('stop'); answerStop = resolve }))
    mount(state('running'))
    const button = await screen.findByTestId('desktop-agent-stop')
    // The danger-edged button with its word on the run's row: Stop ends work.
    expect(button).toHaveClass('border', 'text-danger', 'h-6')
    expect(within(button).getByTestId('desktop-agent-stop-word')).toHaveTextContent(/^Stop$/)
    expect(button).toHaveAccessibleName('Stop')
    expect(button).toHaveAttribute('title', 'Stop')
    fireEvent.click(button)
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopping$/)
    expect(screen.getByTestId('desktop-agent-chip')).toHaveTextContent('Stopping')
    // The status says Stopping; the button still names what a press does.
    expect(screen.getByTestId('desktop-agent-stop')).toHaveAccessibleName('Stop')
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    await act(async () => { answerStop(state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } })) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopped$/))
  })

  it('a run stopped while its chat still winds down reads Stopping, not Working, and keeps its Stop', async () => {
    // A panel document that never pressed Stop: the shell sent it, or a document before this one.
    mount(state('stopped', { run: { state: 'stopped', reason: 'person', target_app: 'Calculator' } }), runningStore())
    await ready()
    await viewIs('mark')
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopping$/)
    expect(screen.getByTestId('desktop-agent-chip')).toHaveTextContent('Stopping')
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
  })

  it('only a live run the State says was stopped by a stop reads Stopping', () => {
    const stopped = (reason: string) => state('stopped', { run: { state: 'stopped', reason, target_app: '' } })
    expect(panelStatusKey(stopped('person'), true, false, false)).toBe('desktopAgent.panel.status_stopping')
    expect(panelStatusKey(stopped('person'), false, false, false)).toBe('desktopAgent.panel.status_stopped')
    // Computer Use turned off leaves the turn waiting on its card: not a stop on its way.
    expect(panelStatusKey(stopped('computer_use_off'), true, false, false)).not.toBe('desktopAgent.panel.status_stopping')
  })

  it('while it listens a reply read aloud reads Speaking; a live run keeps its own status', () => {
    expect(panelStatusKey(state('idle'), false, true, false, false, true)).toBe('desktopAgent.panel.status_speaking')
    expect(panelStatusKey(state('idle'), false, true, false, false, false)).toBe('desktopAgent.panel.status_listening')
    expect(panelStatusKey(state('running'), true, true, false, false, true)).toBe('desktopAgent.panel.status_working_in')
    expect(ghostMood('desktopAgent.panel.status_speaking', false)).toBe('speaking')
  })

  it('reports live to the app; a stop the shell sent sends nothing more from here', async () => {
    const view = mount(state('running'))
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: true, listening: false })))
    await act(async () => { shellStop() })
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopping$/)
    // The gateway's own state frame ends the run.
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } })) })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopped$/)
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
  })

  it('a stop the shell sent ends the panel\'s listening, and sends no stop', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    await act(async () => { shellStop() })
    // The session's capture is dropped with whatever nothing judged yet.
    expect(fx.cancelVoice).toHaveBeenCalledTimes(1)
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
  })
})

describe('desktop agent panel: the step feed follows', () => {
  /** Gives the feed a scroll box jsdom does not lay out: *height* is the
   *  content's, and 100 px of it shows. */
  function scrollBox() {
    const box = screen.getByTestId('desktop-agent-feed')
    const metrics = { height: 0, top: 0 }
    Object.defineProperty(box, 'scrollHeight', { configurable: true, get: () => metrics.height })
    Object.defineProperty(box, 'clientHeight', { configurable: true, get: () => 100 })
    Object.defineProperty(box, 'scrollTop', { configurable: true, get: () => metrics.top, set: (v: number) => { metrics.top = v } })
    const scrollTo = (top: number) => { metrics.top = top; fireEvent.scroll(box) }
    return { metrics, scrollTo }
  }

  it('keeps the newest step in view, stays put once scrolled up, and follows again at the bottom', async () => {
    const view = mount(state('running'))
    await openIsland()
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-0', { done: true }) })) })
    await screen.findByTestId('desktop-agent-feed')
    const { metrics, scrollTo } = scrollBox()
    const add = (id: string, height: number) => {
      metrics.height = height
      act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool(id, { done: true }) })) })
    }
    add('call-1', 500)
    expect(metrics.top).toBe(500)
    add('call-2', 800)
    expect(metrics.top).toBe(800)

    // The person scrolls up to read: a new step leaves them there.
    scrollTo(100)
    add('call-3', 1000)
    expect(metrics.top).toBe(100)

    // Back at the bottom (within the slack), the feed follows again, and the
    // run's end is shown too.
    scrollTo(1000 - 100 - 10)
    metrics.height = 1200
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } })) })
    expect(await screen.findByTestId('desktop-agent-new')).toHaveTextContent(/^New$/)
    expect(metrics.top).toBe(1200)
  })
})

describe('desktop agent panel: a step that was not done', () => {
  const marks = () => screen.getAllByTestId('desktop-agent-step').map(el => el.dataset.mark)
  const firstStep = () => screen.getAllByTestId('desktop-agent-step')[0]

  async function feedOf(rows: Record<string, unknown>[], live?: (store: ReturnType<typeof createTestStore>) => void) {
    const view = mount(state('running'))
    await openIsland()
    act(() => {
      for (const message of rows) view.store.dispatch(appendSlotMessage({ slot: SLOT, message: message as never }))
      live?.(view.store)
    })
    return view
  }
  const expectNotDone = async () => {
    await waitFor(() => expect(marks()).toEqual(['failed', 'current']))
    expect(within(firstStep()).getByText('Not done')).toBeInTheDocument()
    expect(within(firstStep()).queryByText('Done')).toBeNull()
  }

  it('a denied approval', async () => {
    await feedOf([
      { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1', resolved: 'rejected' } },
      tool('call-1', { done: true }),
      tool('call-2'),
    ])
    await expectNotDone()
  })

  it('an approval that timed out', async () => {
    await feedOf([
      { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1', resolved: 'expired' } },
      tool('call-1', { done: true }),
      tool('call-2'),
    ])
    await expectNotDone()
  })

  it('a call the gateway refused before it ran', async () => {
    await feedOf([
      tool('call-1', { done: true }),
      { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } },
      tool('call-2'),
    ])
    await expectNotDone()
  })

  it('a hold refusal, read from the live tool log', async () => {
    await feedOf([tool('call-1', { done: true }), tool('call-2')], store => {
      store.dispatch(sseToolActivity({ slot: SLOT, tool: 'computer_click', kind: 'other', purpose: '', input_preview: '', tool_call_id: 'call-1', tool_name: 'computer_click' }))
      store.dispatch(sseToolResult({ slot: SLOT, tool_call_id: 'call-1', output: 'Error: Paused by the person.' }))
    })
    await expectNotDone()
  })

  it('a tool error, read from the row a reload brings back', async () => {
    await feedOf([tool('call-1', { done: true, output: 'Error: Calculator is not running.' }), tool('call-2')])
    await expectNotDone()
  })

  it('a call that did what it asked keeps its check', async () => {
    await feedOf([tool('call-1', { done: true, output: 'Clicked.' }), tool('call-2')])
    await waitFor(() => expect(marks()).toEqual(['done', 'current']))
    expect(within(firstStep()).getByText('Done')).toBeInTheDocument()
  })
})

describe('desktop agent panel: steps that read the same', () => {
  const rows = () => screen.getAllByTestId('desktop-agent-step')

  it('are one row with a count, and a different step starts a new row', async () => {
    const view = mount(state('running'), runningStore())
    await viewIs('mark')
    await openIsland()
    act(() => {
      for (let i = 1; i <= 6; i += 1) view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool(`call-${i}`, { done: true }) }))
    })
    await waitFor(() => expect(rows()).toHaveLength(1))
    expect(rows()[0]).toHaveTextContent('Click in Notes')
    expect(within(rows()[0]).getByTestId('desktop-agent-step-count')).toHaveTextContent(/^×6$/)
    expect(rows()[0]).toHaveAttribute('data-mark', 'done')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-7', { input: { app: 'Safari' } }) })) })
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(rows()[1]).toHaveTextContent('Click in Safari')
    expect(rows()[1]).toHaveAttribute('data-mark', 'current')
    expect(within(rows()[1]).queryByTestId('desktop-agent-step-count')).toBeNull()
  })
})

describe('desktop agent panel: a turn that ended with its reply', () => {
  const head = () => screen.getByTestId('desktop-agent-run-row')

  it('stops reading Working, with no Pause or Stop, though the State still says running', async () => {
    const view = mount(state('running'), runningStore())
    await viewIs('mark')
    await openIsland()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
    })
    // The turn still runs: the model may call another tool, so Stop stays.
    await screen.findByText('It is 4.')
    expect(within(head()).getByTestId('desktop-agent-pause')).toBeInTheDocument()
    expect(within(head()).getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Working in Calculator')
    // The chat's turn ends before the State frame that says the run is done.
    act(() => { view.store.dispatch(syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })) })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    expect(view.queryClient.getQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY)?.run.state).toBe('running')
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-stop')).toBeNull()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Done$/)
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'done')
  })

  it('a paused run keeps Resume and Stop, as the gateway keeps it paused', async () => {
    const view = mount(state('paused', { run: { state: 'paused', reason: 'person', target_app: 'Notes' } }))
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('Paused here.') })) })
    await openIsland()
    expect(within(head()).getByTestId('desktop-agent-resume')).toBeInTheDocument()
    expect(within(head()).getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Paused$/)
  })

  it('a reply still streaming keeps Working and Stop', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'streaming', content: 'It is', cls: 'msg msg-a' } })) })
    await openIsland()
    expect(within(head()).getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Working in Calculator')
  })
})

describe('desktop agent panel: Escape and Command+D', () => {
  it('Escape hides the panel when nothing runs', async () => {
    mount(state('idle'))
    await ready()
    escape()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  })

  it('an Escape a surface opened over the panel takes leaves the panel open', async () => {
    mount(state('idle'))
    await ready()
    const menu = renderHook(() => useEscapeLayer(true, () => 'take', ESCAPE_PRIORITY.menu))
    escape()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    menu.unmount()
    escape()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  })

  it('under a card the chat waits on, Escape is the panel\'s own: it hides an idle panel', async () => {
    const view = mount(state('idle'))
    await ready()
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] })) })
    await viewIs('island')
    escape()
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
  })

  it('an Escape that ends an IME composition does not hide the panel', async () => {
    mount(state('idle'))
    await ready()
    press({ key: 'Escape', code: 'Escape', isComposing: true })
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('a bare Escape neither hides nor stops a live run', async () => {
    mount(state('running'))
    await screen.findByTestId('desktop-agent-stop')
    escape()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
  })

  it('Command+D switches between voice and typing and keeps the choice', async () => {
    mount(state('idle'))
    const mode = await screen.findByTestId('desktop-agent-mode')
    expect(mode).toHaveAttribute('data-mode', 'voice')
    commandD()
    expect(screen.getByTestId('desktop-agent-mode')).toHaveAttribute('data-mode', 'typing')
    expect(localStorage.getItem(INPUT_MODE_STORAGE_KEY)).toBe('typing')
    expect(document.activeElement).toBe(field())
    commandD()
    expect(screen.getByTestId('desktop-agent-mode')).toHaveAttribute('data-mode', 'voice')
    await waitFor(() => expect(fx.startVoice).toHaveBeenCalledTimes(1))
  })

  it('the input switch shows and names what a press does: the other input', async () => {
    mount(state('idle'))
    const mode = await screen.findByTestId('desktop-agent-mode')
    // Voice now: the switch offers typing.
    expect(mode).toHaveAttribute('data-mode', 'voice')
    expect(mode).toHaveAccessibleName(i18nT('components.chatInput.type_label'))
    // Its tooltip is its name, the native one the window's edge does not cut.
    expect(mode).toHaveAttribute('title', i18nT('components.chatInput.type_label'))
    expect(mode.querySelector('.lucide-keyboard')).not.toBeNull()
    expect(mode.querySelector('.lucide-mic')).toBeNull()
    expect(mode).not.toHaveAttribute('aria-pressed')
    fireEvent.click(mode)
    // Typing now: the switch offers voice.
    const typing = screen.getByTestId('desktop-agent-mode')
    expect(typing).toHaveAttribute('data-mode', 'typing')
    expect(typing).toHaveAccessibleName(i18nT('components.chatInput.switch_to_voice'))
    expect(typing).toHaveAttribute('title', i18nT('components.chatInput.switch_to_voice'))
    expect(typing.querySelector('.lucide-mic')).not.toBeNull()
    expect(typing.querySelector('.lucide-keyboard')).toBeNull()
    expect(typing).not.toHaveAttribute('aria-pressed')
  })

  it('while listening, Stop listening takes the switch\'s place, and Command+D still switches to typing', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
    expect(screen.queryByTestId('desktop-agent-mode')).toBeNull()
    const stop = screen.getByTestId('desktop-agent-stop-listening')
    // A recorder's stop and its name, in the listening color: the bare
    // square is the run's Stop alone, and the slashed microphone says the
    // voice is off.
    expect(stop).toHaveAttribute('data-desktop-agent-slot', 'stop-listening')
    expect(stop.querySelector('svg[data-desktop-agent-glyph="circle-stop"]')).not.toBeNull()
    expect(within(stop).getByTestId('desktop-agent-stop-name')).toHaveTextContent(i18nT('desktopAgent.panel.stop_listening'))
    expect(stop.querySelector('.rounded-\\[2px\\]')).toBeNull()
    // The orb here switches to typing, so no chevron says it opens a run.
    expect(screen.queryByTestId('desktop-agent-open-cue')).toBeNull()
    expect(stop).toHaveAttribute('title', i18nT('desktopAgent.panel.stop_listening'))
    commandD()
    const mode = screen.getByTestId('desktop-agent-mode')
    expect(mode).toHaveAttribute('data-mode', 'typing')
    expect(mode).not.toHaveAttribute('aria-pressed')
    expect(screen.queryByTestId('desktop-agent-stop-listening')).toBeNull()
  })

  it('Command+Shift+D does not switch', async () => {
    mount(state('idle'))
    await screen.findByTestId('desktop-agent-mode')
    press({ key: 'D', code: 'KeyD', metaKey: true, shiftKey: true })
    expect(screen.getByTestId('desktop-agent-mode')).toHaveAttribute('data-mode', 'voice')
  })
})

describe('desktop agent panel: the shortcut', () => {
  it('idle in voice mode: listens, and claims the microphone once the capture runs', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.claimMic).toHaveBeenCalledTimes(1))
    expect(calls).toEqual(['summon', 'startVoice', 'claimMic'])
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Listening')
  })

  it('voice off: points at its setup, focuses the field and leaves the microphone to the dashboard', async () => {
    fx.sttReady = false
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    expect(await screen.findByTestId('desktop-agent-voice-off')).toHaveTextContent('Set up voice input in Settings')
    expect(document.activeElement).toBe(field())
    expect(bridge.claimMic).not.toHaveBeenCalled()
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ live: false, listening: true }))
  })

  it('a notice under a one-row face widens the face up to the panel\'s widest before it wraps', async () => {
    fx.sttReady = false
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    const link = await screen.findByTestId('desktop-agent-voice-settings')
    const notes = screen.getByTestId('desktop-agent-notes')
    expect(notes).toContainElement(link)
    // As wide as its words, at least the typing face, and no wider than the face may grow.
    expect(notes).toHaveClass('w-max', 'min-w-68', 'max-w-full')
    expect(notes).not.toHaveClass('w-68')
    expect(screen.getByTestId('desktop-agent-island').className).toContain('max-w-[min(340px,var(--da-room-w,340px))]')
  })

  it('voice off after Live conversation lacked a step: its setup still opens Settings > Voice', async () => {
    fx.sttReady = false
    fx.voiceErrorCode = 'duplex_not_ready'
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    fireEvent.click(await screen.findByTestId('desktop-agent-voice-settings'))
    expect(fx.forwardToMain).toHaveBeenCalledExactlyOnceWith({ path: '/settings/voice' })
  })

  it('voice unable to run: points at its setup', async () => {
    fx.sttReady = false
    fx.sttReason = 'unavailable'
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    expect(await screen.findByTestId('desktop-agent-voice-off')).toHaveTextContent('Set up voice input in Settings')
    expect(bridge.claimMic).not.toHaveBeenCalled()
  })

  it('a provider already known to have no sign-in: says so, and what to sign in to, on the way to its setup', async () => {
    fx.sttReady = false
    fx.sttReason = 'unavailable'
    fx.sttNotice = { reason: 'Not signed in to Acme.', error: false, action: { kind: 'login', label: 'Acme account' } }
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    const why = await screen.findByTestId('desktop-agent-voice-refused')
    expect(why).toHaveAttribute('role', 'status')
    // An account's name can be one long word.
    expect(why).toHaveClass('[overflow-wrap:anywhere]')
    expect(why.textContent).toBe('Not signed in to Acme. Sign in with your Acme account to use it.')
    // The button is named by what it does alone.
    expect(screen.getByTestId('desktop-agent-voice-settings')).toHaveAccessibleName('Open settings')
  })

  it('a provider whose check failed: the panel\'s own words, as an error, and none of the check\'s', async () => {
    fx.sttReady = false
    fx.sttReason = 'unavailable'
    fx.sttNotice = { reason: 'the provider did not answer in time', error: true, action: null }
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    const why = await screen.findByTestId('desktop-agent-voice-refused')
    expect(why).toHaveAttribute('role', 'alert')
    expect(why).toHaveTextContent('This provider can\'t run right now.')
    expect(document.body).not.toHaveTextContent('did not answer in time')
    expect(screen.getByTestId('desktop-agent-voice-settings')).toHaveAccessibleName('Open settings')
  })

  it('voice input turned off names no account, whatever its provider would ask for', async () => {
    fx.sttReady = false
    fx.sttNotice = { reason: 'Not signed in to Acme.', error: false, action: { kind: 'login', label: 'Acme account' } }
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    expect((await screen.findByTestId('desktop-agent-voice-settings')).textContent).toBe('Set up voice input in Settings')
  })

  it('shows the dictation engine\'s error', async () => {
    fx.voiceError = 'Microphone not found'
    mount(state('idle'))
    expect(await screen.findByText('Microphone not found')).toBeInTheDocument()
  })

  it('idle in typing mode: focuses the field and does not listen', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(document.activeElement).toBe(field()))
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(bridge.getMicStatus).not.toHaveBeenCalled()
  })

  // The mark has no field and the opened island's is not the pill's: the field
  // the summons focuses mounts with the pill, after the press.
  it.each([
    ['the done mark, unread', 'done', { state: 'idle', reason: '', target_app: '' }, false, 'island'],
    ['the stopped mark', 'stopped', { state: 'stopped', reason: 'person', target_app: '' }, false, 'pill'],
    ['the island opened from the done mark', 'done', { state: 'idle', reason: '', target_app: '' }, true, 'pill'],
  ] as const)('typing mode, the shortcut on %s shows the face with its field focused', async (_where, ending, run, opened, shows) => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    // Unread, as nobody attends to the panel.
    const unread = shows === 'island'
    fx.attends = !unread
    const view = mount(state('running'))
    await (unread ? iconRuns() : viewIs('mark'))
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state(run.state, { run: { ...run } }))
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', ending))
    if (opened) await openIsland()
    act(() => shortcut())
    await viewIs(shows)
    expect(document.activeElement).toBe(field())
  })

  it('listening: sends what was heard', async () => {
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    act(() => shortcut())
    expect(fx.stopVoice).toHaveBeenLastCalledWith('send')
    expect(api.summonDesktopAgent).toHaveBeenCalledTimes(1)

    // The engine hands over the transcript, then fires its release submit.
    act(() => fx.host?.setInput('open Safari'))
    act(() => fx.host?.onAutoSubmit())
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledWith(expect.objectContaining({ message: 'open Safari' })))
  })

  it('live: stops the run', async () => {
    mount(state('running'))
    await screen.findByTestId('desktop-agent-stop')
    await act(async () => { shortcut() })
    expect(api.stopDesktopAgent).toHaveBeenCalledTimes(1)
    expect(api.summonDesktopAgent).not.toHaveBeenCalled()
    expect(fx.startVoice).not.toHaveBeenCalled()
  })

  it('never asks macOS for the microphone: shows Allow microphone instead', async () => {
    installBridge('not-determined')
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    expect(await screen.findByTestId('desktop-agent-allow-mic')).toHaveTextContent('Allow microphone in Settings')
    expect(bridge.askMic).not.toHaveBeenCalled()
    expect(bridge.claimMic).not.toHaveBeenCalled()
    expect(fx.startVoice).not.toHaveBeenCalled()
  })

  // The notes line says each with its own icon; a glyph in the slot beside
  // it would only repeat it, and read as a control.
  it.each([
    ['the microphone is blocked', 'desktop-agent-allow-mic'],
    ['voice is off', 'desktop-agent-voice-off'],
  ] as const)('an opened run that stopped while %s: no glyph in its slot, the notes line says it', async (_case, note) => {
    if (note === 'desktop-agent-allow-mic') installBridge('not-determined')
    else fx.sttReady = false
    const view = mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await screen.findByTestId(note)
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await viewIs('mark')
    await openIsland()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } })) })
    const row = screen.getByTestId('desktop-agent-run-row')
    await waitFor(() => expect(within(row).queryByTestId('desktop-agent-stop')).toBeNull())
    expect(within(row).queryByTestId('desktop-agent-slot')).toBeNull()
    expect(row.querySelector('.lucide-mic-off, .lucide-mic')).toBeNull()
    expect(screen.getByTestId(note)).toBeInTheDocument()
  })
})

describe('desktop agent panel: its own input', () => {
  it('marks a pointer down and a key down in the window once each, before the page sees them', async () => {
    mount(state('running'))
    await openIsland()
    vi.mocked(api.noteDesktopAgentPanelInput).mockClear()
    // Capture phase: a control that stops the event still leaves the mark.
    field().addEventListener('keydown', e => e.stopPropagation())
    fireEvent.pointerDown(panel())
    expect(api.noteDesktopAgentPanelInput).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(field(), { key: 'a', code: 'KeyA' })
    expect(api.noteDesktopAgentPanelInput).toHaveBeenCalledTimes(2)
  })

  it('a refused mark throws nothing and shows nothing', async () => {
    vi.spyOn(api, 'noteDesktopAgentPanelInput').mockRejectedValue(new ApiError(404, 'not found'))
    mount(state('idle'))
    await ready()
    await act(async () => { fireEvent.pointerDown(panel()) })
    expect(api.noteDesktopAgentPanelInput).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('stops marking once the panel unmounts', async () => {
    const view = mount(state('idle'))
    await ready()
    view.unmount()
    fireEvent.pointerDown(document.body)
    fireEvent.keyDown(document.body, { key: 'a', code: 'KeyA' })
    expect(api.noteDesktopAgentPanelInput).not.toHaveBeenCalled()
  })
})

describe('desktop agent panel: approvals', () => {
  const PENDING = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes' }
  const CARD = { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } }
  const cardRow = (store: ReturnType<typeof createTestStore>) =>
    selectSlotMessages(store.getState(), SLOT).find(m => m.role === 'permission')
  const runTo = (view: ReturnType<typeof mount>, run: DesktopAgentState['run']) =>
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state(run.state, { run })) })
  async function withCard(store = createTestStore()) {
    const view = mount(state('running'), store)
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD })) })
    await screen.findByTestId('desktop-agent-approval')
    return view
  }

  it('a card opens the island by itself, and the island closes back to the mark once it is answered', async () => {
    const view = await withCard()
    expect(panel()).toHaveAttribute('data-view', 'island')
    // Escape does not close a card the run waits on.
    escape()
    expect(panel()).toHaveAttribute('data-view', 'island')
    act(() => { view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision: 'approved' })) })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-approval')).toBeNull())
    await viewIs('mark')
  })

  it('the person\'s Stop settles the card as denied, so it goes', async () => {
    const view = await withCard()
    runTo(view, { state: 'stopped', reason: 'person', target_app: '' })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-approval')).toBeNull())
    expect(cardRow(view.store)?.meta?.resolved).toBe('rejected')
  })

  it('the person\'s Stop clears every card the run raised, a coordinator\'s and a question included', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: {
        role: 'permission', content: 'Write File', cls: 'msg msg-p',
        meta: { approval_id: 'co-1', registry: 'coordinator', source: 'subagent', approval_target: { origin: 'coordinator', id: 'co-1', slot: SLOT, instance: 'inst-1' } },
      } }))
      view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }] }] }))
    })
    await screen.findByTestId('desktop-agent-approval')
    // One card at a time, the approval first: the question waits behind it.
    expect(screen.queryByText('Which note?')).toBeNull()
    expect(panel()).toHaveAttribute('data-view', 'island')
    runTo(view, { state: 'stopped', reason: 'person', target_app: '' })
    // Stopped never shows beside a card that still asks.
    await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopped$/))
    expect(screen.queryByTestId('desktop-agent-approval')).toBeNull()
    expect(screen.queryByText('Which note?')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-deny')).toBeNull()
  })

  it('a run that ended keeps its card, with its answers, until the gateway closes it', async () => {
    // A card outlives the turn that asked, and only the gateway knows when it is over.
    const view = await withCard()
    runTo(view, { state: 'idle', reason: 'done', target_app: '' })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    expect(panel()).toHaveAttribute('data-view', 'island')
    expect(screen.getByTestId('desktop-agent-allow')).toBeEnabled()
    expect(screen.getByTestId('desktop-agent-deny')).toBeEnabled()
    expect(cardRow(view.store)?.meta?.resolved).toBeUndefined()
    act(() => { view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision: 'stale' })) })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-approval')).toBeNull())
  })

  it('a turn that ended with its reply in does not read as done while its card is open', async () => {
    const view = await withCard()
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'assistant', content: 'It waits for your approval.', cls: 'msg msg-a', meta: { mid: 'a-9' } } })) })
    expect(panel()).toHaveAttribute('data-live', 'true')
    expect(screen.getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-allow')).toBeEnabled()
    act(() => { view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision: 'rejected' })) })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
  })

  it('a run that is idle while its chat\'s turn still runs keeps the card', async () => {
    const view = await withCard(runningStore())
    runTo(view, { state: 'idle', reason: '', target_app: '' })
    await screen.findByTestId('desktop-agent-stop')
    expect(screen.getByTestId('desktop-agent-approval')).toBeInTheDocument()
    expect(cardRow(view.store)?.meta?.resolved).toBeUndefined()
  })

  it('a paused run, and a stop for Computer Use turned off, keep the card in view', async () => {
    const view = await withCard()
    runTo(view, { state: 'paused', reason: 'takeover', target_app: 'Notes' })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_paused')))
    expect(screen.getByTestId('desktop-agent-approval')).toBeInTheDocument()
    runTo(view, { state: 'stopped', reason: 'computer_use_off', target_app: '' })
    await waitFor(() => expect(panel()).toHaveAttribute('data-live', 'false'))
    expect(screen.getByTestId('desktop-agent-approval')).toBeInTheDocument()
    expect(panel()).toHaveAttribute('data-view', 'island')
    expect(cardRow(view.store)?.meta?.resolved).toBeUndefined()
  })

  it('an ordinary card is Deny or Allow', async () => {
    fx.approval = PENDING
    mount(state('running'))
    const card = await screen.findByTestId('desktop-agent-approval')
    expect(panel()).toHaveAttribute('data-view', 'island')
    expect(card).toHaveAttribute('data-deny-override', 'false')
    expect(screen.queryByTestId('deny-override-trigger')).toBeNull()
    expect(screen.queryByTestId('deny-override-warning')).toBeNull()
    fireEvent.click(screen.getByTestId('desktop-agent-allow'))
    expect(fx.handleApprovalAction).toHaveBeenLastCalledWith('approved')
    fireEvent.click(screen.getByTestId('desktop-agent-deny'))
    expect(fx.handleApprovalAction).toHaveBeenLastCalledWith('rejected')
  })

  it.each([
    ['Allow once', 'deny_override_once'],
    ['Allow for this session', 'deny_override_session'],
  ])('a security-rule override card offers the chat\'s override: %s', async (label, action) => {
    fx.approval = {
      ...PENDING,
      approvalLabel: 'Running: rm -rf /',
      approvalDenyRule: 'rm -rf /.*',
      approvalDenyFamily: 'wipe',
      approvalDenyDetail: 'Blocks recursive force-deletion rooted at the filesystem root.',
      approvalDenyCommand: 'rm -rf /',
    }
    mount(state('running'))
    const card = await screen.findByTestId('desktop-agent-approval')
    expect(card).toHaveAttribute('data-deny-override', 'true')
    // No plain Allow: it would answer a card only the override decisions settle.
    expect(screen.queryByTestId('desktop-agent-allow')).toBeNull()
    expect(within(card).getByTestId('desktop-agent-approval-request')).toHaveTextContent(denyOverrideFamilyLine('wipe'))
    expect(within(card).getByTestId('desktop-agent-approval-request')).not.toHaveTextContent('rm -rf /')
    expect(screen.getByTestId('deny-override-warning')).toHaveTextContent(i18nT('components.denyOverride.not_run'))
    expect(screen.getByRole('region', { name: i18nT('components.denyOverride.command_label') })).toHaveTextContent('rm -rf /')
    // A scope is one deliberate step away: shown in the card under its
    // buttons, the command still in view.
    fireEvent.click(within(card).getByTestId('deny-override-trigger'))
    expect(fx.handleApprovalAction).not.toHaveBeenCalled()
    const scopes = within(card).getByTestId('deny-override-scopes')
    expect(scopes.contains(within(card).getByTestId('deny-override-command'))).toBe(false)
    fireEvent.click(within(scopes).getAllByRole('button').find(item => item.textContent?.startsWith(label))!)
    expect(fx.handleApprovalAction).toHaveBeenCalledExactlyOnceWith(action)
    fireEvent.click(screen.getByTestId('desktop-agent-deny'))
    expect(fx.handleApprovalAction).toHaveBeenLastCalledWith('rejected')
  })

  it.each([
    ['session', '1', 'Allow for this session: file permission changes', 'deny_override_session'],
    ['session', '1\naws ec2', 'Allow for this session: file permission changes and all aws ec2 commands', 'deny_override_session'],
    ['once', '', 'Allow once', 'deny_override_once'],
  ])('an override card with one answer (%s, %j) is one button that names every scope, with no menu', async (only, covers, label, action) => {
    fx.approval = { ...PENDING, approvalDenyRule: 'chmod', approvalDenyFamily: 'permissions', approvalDenyCommand: 'chmod 777 x', approvalDenyOnly: only, approvalDenySession: covers }
    mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    expect(screen.queryByTestId('deny-override-trigger')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: label }))
    expect(fx.handleApprovalAction).toHaveBeenCalledExactlyOnceWith(action)
  })

  it('an ordinary card names what a yes covers for the rest of the session', async () => {
    fx.approval = { ...PENDING, approvalSessionAllow: 'aws ec2' }
    mount(state('running'))
    expect(await screen.findByTestId('desktop-agent-allow')).toHaveTextContent('Allow for this session: all aws ec2 commands')
    expect(screen.getByTestId('high-risk-line')).toBeInTheDocument()
  })

  it.each([
    ['the panel\'s Stop', () => fireEvent.click(screen.getByTestId('desktop-agent-stop'))],
    ['a stop the shell sent', () => shellStop()],
  ])('from %s on, the card sends no decision, though the stop is still on its way', async (_, pressStop) => {
    fx.approval = PENDING
    let answerStop: (s: DesktopAgentState) => void = () => {}
    vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise(resolve => { answerStop = resolve }))
    const view = mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    act(() => {
      pressStop()
      // Allow pressed before the render that locks the card.
      fireEvent.click(screen.getByTestId('desktop-agent-allow'))
    })
    expect(fx.handleApprovalAction).not.toHaveBeenCalled()
    expect(screen.getByTestId('desktop-agent-allow')).toBeDisabled()
    expect(screen.getByTestId('desktop-agent-deny')).toBeDisabled()
    fireEvent.click(screen.getByTestId('desktop-agent-allow'))
    fireEvent.click(screen.getByTestId('desktop-agent-deny'))
    expect(fx.handleApprovalAction).not.toHaveBeenCalled()
    const stopped = state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } })
    await act(async () => { answerStop(stopped) })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, stopped) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopped$/))
    expect(fx.handleApprovalAction).not.toHaveBeenCalled()
  })

  it('a security-rule override card is locked from the Stop too', async () => {
    fx.approval = { ...PENDING, approvalDenyRule: 'rm -rf /.*', approvalDenyFamily: 'wipe', approvalDenyCommand: 'rm -rf /' }
    vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise(() => {}))
    mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    expect(screen.getByTestId('deny-override-trigger')).toBeDisabled()
    expect(screen.getByTestId('desktop-agent-deny')).toBeDisabled()
  })

  it('a Stop whose request failed opens the card again', async () => {
    fx.approval = PENDING
    let failStop: () => void = () => {}
    vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise((_, reject) => { failStop = () => reject(new ApiError(500, 'down')) }))
    mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    fireEvent.click(screen.getByTestId('desktop-agent-stop'))
    expect(screen.getByTestId('desktop-agent-allow')).toBeDisabled()
    await act(async () => { failStop() })
    expect(screen.getByTestId('desktop-agent-allow')).not.toBeDisabled()
    fireEvent.click(screen.getByTestId('desktop-agent-allow'))
    expect(fx.handleApprovalAction).toHaveBeenCalledExactlyOnceWith('approved')
  })

  it('once the stopped run is no longer live, the next run\'s card is open', async () => {
    fx.approval = PENDING
    const view = mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    await act(async () => { shellStop() })
    expect(screen.getByTestId('desktop-agent-allow')).toBeDisabled()
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('idle', { run: { state: 'idle', reason: 'done', target_app: '' } })) })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-allow')).not.toBeDisabled())
    fireEvent.click(screen.getByTestId('desktop-agent-allow'))
    expect(fx.handleApprovalAction).toHaveBeenCalledExactlyOnceWith('approved')
  })

  it('a stop the shell sent while nothing ran leaves the next run\'s card open', async () => {
    fx.approval = PENDING
    const view = mount(state('idle'))
    await screen.findByTestId('desktop-agent-approval')
    await act(async () => { shellStop() })
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await screen.findByTestId('desktop-agent-stop')
    expect(screen.getByTestId('desktop-agent-allow')).not.toBeDisabled()
    fireEvent.click(screen.getByTestId('desktop-agent-allow'))
    expect(fx.handleApprovalAction).toHaveBeenCalledExactlyOnceWith('approved')
  })

  it('a decision that did not land shows as an error while the card stays pending', async () => {
    fx.approval = { ...PENDING, approvalNoticeKind: 'error', approvalNotice: 'Could not submit that decision.' }
    mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    const notice = screen.getByTestId('desktop-agent-approval-error')
    expect(notice).toHaveTextContent(i18nT('desktopAgent.panel.answer_not_sent'))
    expect(notice).not.toHaveTextContent(i18nT('components.askAgent.ask_the_agent'))
    expect(screen.queryByTestId('desktop-agent-approval-status')).toBeNull()
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
    expect(fx.setApprovalNotice).toHaveBeenCalledWith(null)
  })

  it('a settled decision reads as status in the opened island, not as an error, and holds nothing open', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    await openIsland()
    fx.approval = { approvalNoticeKind: 'settled', approvalNotice: 'Allowed' }
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    expect(screen.getByTestId('desktop-agent-approval-status')).toHaveTextContent('Allowed')
    expect(screen.queryByTestId('desktop-agent-approval-error')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-approval')).toBeNull()
    // It was seen as it came, so it goes with its eight seconds.
    fx.approval = {}
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-2') })) })
    expect(screen.queryByTestId('desktop-agent-approval-status')).toBeNull()
  })

  it('a card somebody else answers while it is on screen leaves its word in the opened run, not nowhere', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    fx.approval = { pendingApproval: true, approvalLabel: 'Click in Notes', approvalKey: 'ap-1' }
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    await viewIs('island')
    fx.approval = { approvalNoticeKind: 'settled', approvalNotice: 'Approved by Sam' }
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-2') })) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-approval-status')).toHaveTextContent('Approved by Sam'))
    await viewIs('island')
  })
})

describe('desktop agent panel: questions', () => {
  const QUESTIONS = [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }]
  const ask = (store: ReturnType<typeof createTestStore>, card: { ask_id?: string; card_id?: string; native?: boolean }) =>
    act(() => { store.dispatch(setQuestionCard({ slot: SLOT, questions: QUESTIONS, ...card })) })
  const answer = (label: string) => {
    fireEvent.click(screen.getByText(label))
    fireEvent.click(screen.getByText('Submit'))
  }

  it('a question opens the island, is answered through its wait, and the island closes back to the mark', async () => {
    const resolve = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    const view = mount(state('running'))
    await viewIs('mark')
    ask(view.store, { ask_id: 'ask-1' })
    await viewIs('island')
    answer('Groceries')
    await waitFor(() => expect(resolve).toHaveBeenCalledWith('ask-1', { 'Which note?': 'Groceries' }))
    expect(fx.sendTurn).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByText('Which note?')).toBeNull())
    await viewIs('mark')
  })

  it('the card is not held below its own height, so its buttons show', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    ask(view.store, { ask_id: 'ask-1' })
    const region = await screen.findByTestId('desktop-agent-question')
    expect(region).toHaveTextContent('Submit')
    expect(region.className).not.toContain('max-h-')
    expect(region.className).toContain('min-h-0')
  })

  it('shows only the desktop chat\'s card', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.store.dispatch(setQuestionCard({ slot: 'other-chat', ask_id: 'ask-9', questions: QUESTIONS })) })
    expect(screen.queryByText('Which note?')).toBeNull()
    expect(panel()).toHaveAttribute('data-view', 'mark')
  })

  it('a native card\'s answer steers into the turn waiting on it', async () => {
    const view = mount(state('running'), runningStore())
    await viewIs('mark')
    ask(view.store, { card_id: 'card-1', native: true })
    await viewIs('island')
    answer('Work')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledWith({ slot: SLOT, message: 'Work', steer: true, meta: { sendId: expect.any(String) } }))
    expect(api.askDesktopAgent).not.toHaveBeenCalled()
  })

  /** A native card answered with Work while its turn runs, the chat's answer
   *  to that steer held until the returned function gives it; with *echoed*,
   *  the gateway's echo of the steer lands first. */
  async function nativeAnswerHeld(echoed: boolean) {
    let answerSend: (value: Record<string, unknown>) => void = () => {}
    const store = runningStore()
    mount(state('running'), store)
    await viewIs('mark')
    fx.sendTurn.mockImplementation(() => new Promise(resolve => { answerSend = resolve }))
    ask(store, { card_id: 'card-1', native: true })
    await viewIs('island')
    answer('Work')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    if (echoed) echoSteer(store, fx.sendTurn.mock.calls[0][0])
    return async (receipt: Record<string, unknown>) => { await act(async () => { answerSend({ body: {}, ...receipt }) }) }
  }
  const fieldWords = () => (screen.queryByTestId('desktop-agent-field') as HTMLInputElement | null)?.value ?? ''

  it.each([
    ['answered too late', 'response-late'],
    ['lost on its way back', 'transport-error'],
  ])('a native card\'s answer %s after the gateway echoed it stays sent: nothing comes back', async (_how, status) => {
    const settle = await nativeAnswerHeld(true)
    await settle({ status })
    expect(fieldWords()).toBe('')
    expect(screen.queryByTestId('desktop-agent-unconfirmed')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-error')).toBeNull()
    expect(fx.sendTurn).toHaveBeenCalledTimes(1)
  })

  it('a native card\'s answer answered too late with no echo comes back into the field with the line', async () => {
    const settle = await nativeAnswerHeld(false)
    await settle({ status: 'response-late' })
    expect(await screen.findByTestId('desktop-agent-unconfirmed')).toBeInTheDocument()
    expect(field().value).toBe('Work')
  })

  it('a native card\'s answer lost on its way back with no echo comes back into the field with the error', async () => {
    const settle = await nativeAnswerHeld(false)
    await settle({ status: 'transport-error' })
    expect(await screen.findByText(sendFailed())).toBeInTheDocument()
    expect(field().value).toBe('Work')
  })

  it('any other answer is sent as a request and leaves the field\'s words', async () => {
    const view = mount(state('idle'))
    await ready()
    type('my draft')
    ask(view.store, {})
    await viewIs('island')
    answer('Work')
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledWith(expect.objectContaining({ slot: SLOT, message: 'Work' })))
    expect(calls).toEqual(['summon', 'ask', 'sendTurn'])
    await viewIs('mark')
    await openIsland()
    expect(field().value).toBe('my draft')
  })

  it('an answer whose wait is gone comes back into the field, unsent', async () => {
    vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(404, 'gone'))
    const view = mount(state('running'))
    await viewIs('mark')
    ask(view.store, { ask_id: 'ask-1' })
    await viewIs('island')
    answer('Groceries')
    await waitFor(() => expect(field().value).toBe('Groceries'))
    expect(screen.getByTestId('desktop-agent-error')).toHaveTextContent(answerRestoredNotice(QUESTIONS))
    expect(panel()).toHaveAttribute('data-view', 'island')
    expect(fx.sendTurn).not.toHaveBeenCalled()
  })

  describe('from the person\'s Stop until the run ends, no card is answered here', () => {
    const STOPS = [
      ['the panel\'s Stop', () => fireEvent.click(screen.getByTestId('desktop-agent-stop'))],
      ['a stop the shell sent', () => shellStop()],
    ] as const
    const inCard = () => within(screen.getByTestId('desktop-agent-question'))
    const submitOf = () => inCard().getByRole('button', { name: /Submit/ })
    const dismissOf = () => inCard().getByRole('button', { name: i18nT('components.questionCard.dismiss_question_without_answering') })
    const enterInAnswerField = () => fireEvent.keyDown(inCard().getByPlaceholderText(i18nT('components.questionCard.custom_answer')), { key: 'Enter', code: 'Enter' })
    const PRESSES = [
      ['Submit', () => fireEvent.click(submitOf())],
      ['Dismiss', () => fireEvent.click(dismissOf())],
      ['Enter in its answer field', enterInAnswerField],
    ] as const
    const CASES = STOPS.flatMap(([stop, pressStop]) => PRESSES.map(([control, pressCard]) => [stop, control, pressStop, pressCard] as const))
    /** The panel's stop request, still on its way until the test answers it. */
    function stopOnItsWay() {
      let answerStop: (s: DesktopAgentState) => void = () => {}
      vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise(resolve => { answerStop = resolve }))
      return (s: DesktopAgentState) => answerStop(s)
    }
    const STOPPED = state('stopped', { run: { state: 'stopped', reason: 'person', target_app: '' } })

    it.each(CASES)('from %s on, %s on a card with a wait answers nothing, though the stop is still on its way', async (_, _control, pressStop, pressCard) => {
      const resolve = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
      const answerStop = stopOnItsWay()
      const view = mount(state('running'))
      await viewIs('mark')
      ask(view.store, { ask_id: 'ask-1' })
      await viewIs('island')
      fireEvent.click(screen.getByText('Groceries'))
      act(() => {
        pressStop()
        // Pressed before the render that locks the card.
        pressCard()
      })
      expect(resolve).not.toHaveBeenCalled()
      expect(submitOf()).toBeDisabled()
      expect(dismissOf()).toBeDisabled()
      fireEvent.click(submitOf())
      fireEvent.click(dismissOf())
      enterInAnswerField()
      expect(resolve).not.toHaveBeenCalled()
      await act(async () => { answerStop(STOPPED) })
      act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, STOPPED) })
      await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(/^Stopped$/))
      expect(resolve).not.toHaveBeenCalled()
    })

    it.each(CASES)('from %s on, %s on a card with no wait sends no request and posts no dismissal', async (_, _control, pressStop, pressCard) => {
      const dismissStatus = vi.spyOn(api, 'dismissQuestionCard').mockResolvedValue({ ok: true } as never)
      stopOnItsWay()
      const view = mount(state('running'))
      await viewIs('mark')
      ask(view.store, { card_id: 'card-1' })
      await viewIs('island')
      fireEvent.click(screen.getByText('Work'))
      act(() => {
        pressStop()
        pressCard()
      })
      // A request's send starts by disarming the dictation, before anything it awaits.
      expect(fx.disarmForSend).not.toHaveBeenCalled()
      expect(fx.sendTurn).not.toHaveBeenCalled()
      expect(dismissStatus).not.toHaveBeenCalled()
      expect(inCard().getByText('Which note?')).toBeInTheDocument()
      expect(submitOf()).toBeDisabled()
      expect(dismissOf()).toBeDisabled()
    })

    it('a Stop whose request failed opens the card again', async () => {
      const resolve = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
      let failStop: () => void = () => {}
      vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise((_, reject) => { failStop = () => reject(new ApiError(500, 'down')) }))
      const view = mount(state('running'))
      await viewIs('mark')
      ask(view.store, { ask_id: 'ask-1' })
      await viewIs('island')
      fireEvent.click(screen.getByTestId('desktop-agent-stop'))
      expect(dismissOf()).toBeDisabled()
      await act(async () => { failStop() })
      expect(dismissOf()).not.toBeDisabled()
      answer('Groceries')
      expect(resolve).toHaveBeenCalledExactlyOnceWith('ask-1', { 'Which note?': 'Groceries' })
      // The answer settles: the card lets go of its request.
      await act(async () => {})
    })

    it('while the stop is on its way, the card says Stopping after its Stop, as the run\'s face does', async () => {
      stopOnItsWay()
      const view = mount(state('running'))
      await viewIs('mark')
      ask(view.store, { ask_id: 'ask-1' })
      await viewIs('island')
      const head = within(screen.getByTestId('compact-question-head'))
      expect(head.getByTestId('desktop-agent-card-state')).toHaveTextContent(i18nT('desktopAgent.panel.card_has_question'))
      fireEvent.click(head.getByTestId('desktop-agent-stop'))
      expect(head.getByTestId('desktop-agent-stop')).toHaveAttribute('data-stop-busy', 'true')
      expect(head.getByTestId('desktop-agent-card-state')).toHaveTextContent(i18nT('desktopAgent.panel.status_stopping'))
    })

    it.each([
      ['steered into the turn a native card waits on', true],
      ['sent as a request', false],
    ])('an answer that reaches the panel is not %s: it comes back into the field', async (_, native) => {
      stopOnItsWay()
      vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('running'))
      const store = native ? runningStore() : createTestStore()
      if (native) store.dispatch(setQuestionCard({ slot: SLOT, card_id: 'card-1', native: true, questions: QUESTIONS }))
      const { result } = renderHookWithProviders(() => useDesktopAgentPanel(), { store })
      await waitFor(() => expect(result.current.slot).toBe(SLOT))
      expect(result.current.live).toBe(true)
      act(() => { void result.current.stop() })
      expect(result.current.cardsOpen()).toBe(false)
      act(() => { result.current.answerQuestion('Work') })
      expect(fx.sendTurn).not.toHaveBeenCalled()
      expect(fx.disarmForSend).not.toHaveBeenCalled()
      expect(result.current.text).toBe('Work')
    })

    // The card reads the same lock first, so only the hook reaches this.
    it('an answer that reaches the panel after the Stop comes back into a focused field', async () => {
      stopOnItsWay()
      vi.spyOn(api, 'getDesktopAgentState').mockResolvedValue(state('running'))
      const { result } = renderHookWithProviders(() => useDesktopAgentPanel(), { store: createTestStore() })
      await waitFor(() => expect(result.current.slot).toBe(SLOT))
      // The field on screen, which the hook sees only through its ref.
      const input = document.createElement('input')
      document.body.append(input)
      onTestFinished(() => input.remove())
      act(() => result.current.fieldRef(input))
      expect(document.activeElement).not.toBe(input)
      act(() => { void result.current.stop() })
      act(() => { result.current.answerQuestion('Work') })
      expect(result.current.text).toBe('Work')
      expect(document.activeElement).toBe(input)
    })
  })
})

describe('desktop agent panel: voice settings', () => {
  it('the voice-off hint opens Settings > Voice in the main window and steps aside', async () => {
    fx.sttReady = false
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    fireEvent.click(await screen.findByTestId('desktop-agent-voice-settings'))
    expect(fx.forwardToMain).toHaveBeenCalledExactlyOnceWith({ path: '/settings/voice' })
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('desktop-agent-voice-off')).toBeNull()
  })
})
