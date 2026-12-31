/**
 * The menu bar item's face as the desktop agent panel's page reports it.
 * Every state report carries the face the page rules in the same render
 * (`orbRuling.ts` `trayFace`): `needs` while a card waits, live or not, and
 * `mic` while the panel listens, since the icon shows neither in words; `rest`
 * while a run is live; `done` and `notdone` while an ending is unread, however
 * long it stays so, else `rest`. An ending that comes while the run shows is
 * read; one under a card's own face is not, nor one the icon alone shows, nor
 * one that comes behind a lock, whatever the pointer or the focus was on.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, enter, escape, field, fx, iconRuns, mount, panelHidden, panelShown, ready, reply, resetDesktopAgentPageCase, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { appendSlotMessage, clearQuestionCard, clearSlotCache, resolveNativeApprovalRows, setQuestionCard } from '../../store/chatSlice'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

const CARD = { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } }
const QUESTIONS = [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }]
const DONE = { ...state('idle'), run: { state: 'idle' as const, reason: 'done', target_app: '' } }

/** The face the newest state report carried. */
const lastFace = () => (bridge.reportState.mock.calls.at(-1)?.[0] as { tray?: string } | undefined)?.tray
const faceIs = (tray: string) => waitFor(() => expect(lastFace()).toBe(tray))

beforeEach(() => {
  resetDesktopAgentPageCase()
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
})

afterEach(() => {
  endDesktopAgentPageCase()
})

describe('desktop agent panel: the menu bar item\'s face', () => {
  it('is rest with nothing on screen, and rest while a run is live, paused included: the panel shows the run', async () => {
    const view = mount(state('idle'))
    await ready()
    await faceIs('rest')
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: true, listening: false, tray: 'rest' }))
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: true, listening: false, tray: 'rest' }))
  })

  it('is needs while a card waits, and rest once it is answered', async () => {
    const view = mount(state('running'))
    await faceIs('rest')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD })) })
    await screen.findByTestId('desktop-agent-approval')
    await faceIs('needs')
    act(() => { view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision: 'approved' })) })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-approval')).toBeNull())
    await faceIs('rest')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS })) })
    await screen.findByTestId('compact-question-card')
    await faceIs('needs')
  })

  it('is mic while the panel listens, during a run too, and a card that waits comes first', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    fx.attends = false
    const view = mount(state('idle'))
    await ready()
    act(() => shortcut())
    await faceIs('mic')
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith({ live: true, listening: true, tray: 'mic' }))
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS })) })
    await faceIs('needs')
    expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-view', 'mark')
  })

  it('is needs while a card waits after the run ended with its ending unread, and the ending\'s once it is answered', async () => {
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await faceIs('done')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-2', questions: QUESTIONS })) })
    await faceIs('needs')
    act(() => { view.store.dispatch(clearQuestionCard({ slot: SLOT })) })
    await faceIs('done')
  })

  it.each([
    ['shows at once', false],
    ['waits for the window\'s room first', true],
  ])('gives an ending that comes while the person looks at the run no badge, and the next summons shows the input: it %s', async (_how, waits) => {
    const view = mount(state('running'))
    await viewIs('island')
    fx.held = waits
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-live', 'false'))
    fx.held = false
    // A commit after the window's answer shows the face.
    type('x')
    type('')
    expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-view', 'island')
    const faces = () => bridge.reportState.mock.calls.map(c => (c[0] as { tray?: string }).tray)
    expect(faces()).not.toContain('done')
    act(() => shortcut())
    await viewIs('pill')
    expect(faces()).not.toContain('done')
    expect(lastFace()).toBe('rest')
  })

  it('keeps an ending that came under a card\'s own face unread: once the card goes, done', async () => {
    const view = mount(state('running'))
    await viewIs('island')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-3', questions: QUESTIONS })) })
    await screen.findByTestId('compact-question-card')
    await viewIs('island')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-live', 'false'))
    expect(lastFace()).toBe('needs')
    // The person looked at the card, not at the run, and left.
    fx.attends = false
    act(() => { view.store.dispatch(clearQuestionCard({ slot: SLOT })) })
    await viewIs('orb')
    await faceIs('done')
  })

  it('keeps an ending nobody has read for as long as it takes, on the icon and in the menu bar, until the person looks', async () => {
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      act(() => {
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
        view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
        view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
      })
      act(() => { vi.advanceTimersByTime(3_600_000) })
      expect(lastFace()).toBe('done')
      expect(screen.getByTestId('desktop-agent-icon-mark')).toHaveAttribute('data-mark', 'done')
      expect(bridge.hidePanel).not.toHaveBeenCalled()
      fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
      act(() => { vi.advanceTimersByTime(200) })
      expect(screen.getByTestId('desktop-agent-reply')).toHaveTextContent('It is 4.')
      expect(lastFace()).toBe('rest')
      fireEvent.pointerLeave(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
      act(() => { vi.advanceTimersByTime(500) })
      // Read, so the icon rests, and stays on the screen.
      expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-view', 'orb')
      expect(screen.queryByTestId('desktop-agent-ring')).toBeNull()
      expect(bridge.hidePanel).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it.each([
    ['its rows gone', (view: ReturnType<typeof mount>) => { view.store.dispatch(clearSlotCache(SLOT)) }],
    ['another chat', (view: ReturnType<typeof mount>) => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...DONE, slot: 'desktop-2', session_key: 'session-2' }) }],
  ])('lets the ending go with its run: after %s it is rest, and the next summons shows the input', async (_way, leave) => {
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await faceIs('done')
    act(() => { leave(view) })
    await faceIs('rest')
    act(() => shortcut())
    await waitFor(() => expect(screen.getByTestId('desktop-agent-field')).toBeInTheDocument())
    expect(screen.getByTestId('desktop-agent-panel')).toHaveAttribute('data-view', 'pill')
  })

  // The order a Mac gives them in: the shell shows the panel with the keys, the
  // window's focus comes, then the focused element's, then the shortcut.
  it('the shortcut opens a run that ended not done while another app had the keys', async () => {
    fx.attends = false
    const view = mount(state('idle'))
    await ready()
    act(() => shortcut())
    await viewIs('pill')
    act(() => { field().focus() })
    type('add milk to my groceries')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    // The request is on its way: the icon and its line again.
    await viewIs('mark')
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('running')) })
    const orb = () => screen.getByTestId('desktop-agent-orb')
    await waitFor(() => expect(document.activeElement).toBe(orb()))
    act(() => { fireEvent.blur(orb()); fireEvent.blur(window) })
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } } as never }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await faceIs('notdone')
    act(() => { fireEvent.focus(window); fireEvent.focus(orb()) })
    expect(lastFace()).toBe('notdone')
    act(() => shortcut())
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-now')).toHaveTextContent('Not done')
  })

  it.each([
    ['the pointer rests on the orb', () => { fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' }) }],
    ['the keyboard\'s focus is on the orb', () => { fireEvent.keyDown(document.body, { key: 'Tab' }); screen.getByTestId('desktop-agent-orb').focus() }],
    ['a press on it is still down', () => { fireEvent.pointerDown(screen.getByTestId('desktop-agent-orb'), { pointerId: 1, button: 0 }) }],
  ])('keeps an ending that comes behind a lock unread while %s: the badge is there after the unlock, and the summons opens the run', async (_what, rests) => {
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    act(() => { rests() })
    act(() => panelHidden())
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await viewIs('orb')
    await faceIs('done')
    act(() => panelShown())
    // The release of a press from before the lock opens nothing.
    fireEvent.pointerUp(document.body, { pointerId: 1, button: 0 })
    await viewIs('orb')
    expect(lastFace()).toBe('done')
    act(() => shortcut())
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-reply')).toHaveTextContent('It is 4.')
    await faceIs('rest')
  })

  it('keeps an unread ending whose run was closed before the window had room to show it: Escape loses neither the badge nor the run', async () => {
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await faceIs('done')
    fx.held = true
    act(() => shortcut())
    await viewIs('island')
    expect(lastFace()).toBe('done')
    escape()
    // With nothing running it hides the panel.
    expect(bridge.hidePanel).toHaveBeenCalledTimes(1)
    act(() => panelHidden())
    await viewIs('orb')
    expect(lastFace()).toBe('done')
    act(() => panelShown())
    fx.held = false
    act(() => shortcut())
    await viewIs('island')
    await faceIs('rest')
  })

  it('reads an ending from behind a lock once the pointer comes onto it after the unlock, not before', async () => {
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    act(() => panelHidden())
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: reply('It is 4.') }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await faceIs('done')
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    act(() => panelShown())
    expect(lastFace()).toBe('done')
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await faceIs('rest')
  })

  it('is notdone while a not done ending is unread, and rest once the run is opened', async () => {
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'call-1' } } as never }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, DONE)
    })
    await faceIs('notdone')
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs('island')
    await faceIs('rest')
  })
})
