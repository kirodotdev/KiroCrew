/**
 * The icon on the desktop agent panel's page: the frame pinned at the window's
 * top left on a shell that keeps that corner, so the pill grows right and
 * down beside an icon that stays, and centered on an older shell, whose window grows both
 * ways from its top center; the field that goes when the window loses the keys, and a
 * press on the icon opening it, never the microphone, its field taking the
 * keys with no scroll; the keys staying in
 * the panel when the field leaves while it has them (the icon
 * takes them, its keyboard focus drawn on its own edge in accent, not
 * as a circle round it, and the edge's halo is the field's focus alone),
 * and when the switch does; a session's two
 * Escapes with no field on the face; the pointer's reveal, heard on the frame, which
 * brings Stop and never moves the keys; and the one announcer of how a run ended. The rulings are
 * `orbRuling.test.ts`'s and `useAttention.test.tsx`'s.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { bridge, commandD, endDesktopAgentPageCase, enter, escape, field, fx, iconRuns, mount, panel, ready, resetDesktopAgentPageCase, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'
import { appendSlotMessage, setVoicePlaying } from '../../store/chatSlice'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { contrastRatio, parseCssColor, relativeLuminance } from '../../lib/iconContrast'
import { resolveVar } from '../../test/themePalette'

beforeEach(() => {
  resetDesktopAgentPageCase()
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
})

afterEach(() => {
  fx.sendTurn.mockReset()
  endDesktopAgentPageCase()
})

/** The window loses the keys to another app. */
const keysLeave = () => { fireEvent.blur(window) }

describe('desktop agent panel: the orb', () => {
  it('pins the frame at the window\'s top left, so the orb never moves', async () => {
    mount(state('idle'))
    await ready()
    const frame = screen.getByTestId('desktop-agent-frame')
    expect(frame).toHaveClass('absolute', 'top-0', 'left-0')
    expect(frame).not.toHaveClass('left-1/2')
    expect(frame.className).not.toContain('translate')
    // A summons' way in moves the ghost inside the icon, by position; no box the window's
    // fit reads is scaled, so the window is never told a size the face is not.
    const spot = screen.getByTestId('desktop-agent-ghost-spot')
    expect(screen.getByTestId('desktop-agent-icon')).toContainElement(spot)
    expect(screen.getByTestId('desktop-agent-icon')).toHaveClass('size-(--da-orb)', 'shrink-0')
    expect(spot).toHaveClass('absolute', 'top-0', 'left-0', 'size-9')
    expect(screen.queryByTestId('desktop-agent-summon')).toBeNull()
  })

  it('on an older shell, which does not say it keeps the top-left corner, keeps the centered frame its window grows around', async () => {
    delete (bridge as { pinsPanelOrigin?: boolean }).pinsPanelOrigin
    mount(state('idle'))
    await ready()
    const frame = screen.getByTestId('desktop-agent-frame')
    expect(frame).toHaveClass('absolute', 'top-0', 'left-1/2', '-translate-x-1/2')
    expect(frame).not.toHaveClass('left-0')
  })

  it('takes only a literal true as the promise: anything else keeps the centered frame', async () => {
    (bridge as { pinsPanelOrigin?: unknown }).pinsPanelOrigin = 'true'
    mount(state('idle'))
    await ready()
    expect(screen.getByTestId('desktop-agent-frame')).toHaveClass('left-1/2', '-translate-x-1/2')
  })

  it('Command+D on the orb in voice mode opens the field, which has the keys', async () => {
    fx.attends = false
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    mount(state('idle'))
    await ready()
    await viewIs('orb')
    act(() => { screen.getByTestId('desktop-agent-orb').focus() })
    commandD()
    await viewIs('pill')
    await waitFor(() => expect(document.activeElement).toBe(field()))
  })

  it('the summoned field folds to the icon when the window loses the keys, words or not, and the words are there again', async () => {
    fx.attends = false
    mount(state('idle'))
    await ready()
    expect(panel()).toHaveAttribute('data-view', 'orb')
    expect(screen.queryByTestId('desktop-agent-field')).toBeNull()
    act(() => shortcut())
    await viewIs('pill')
    act(() => { keysLeave() })
    await viewIs('orb')
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(orb).toHaveAccessibleName(i18nT('desktopAgent.ask'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'idle')
    expect(screen.queryByTestId('desktop-agent-ring')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-icon-mark')).toBeNull()
    act(() => shortcut())
    await viewIs('pill')
    type('open Notes')
    act(() => { keysLeave() })
    await viewIs('orb')
    expect(screen.getByTestId('desktop-agent-icon-mark')).toHaveAttribute('data-mark', 'draft')
    for (const back of [() => fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' }), () => fireEvent.click(screen.getByTestId('desktop-agent-orb')), () => shortcut()]) {
      act(() => { back() })
      await viewIs('pill')
      expect(field()).toHaveValue('open Notes')
      act(() => { keysLeave() })
      fireEvent.pointerLeave(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
      await viewIs('orb')
    }
    expect(fx.sendTurn).not.toHaveBeenCalled()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('a press on the orb at rest opens typing with the keys, never the microphone', async () => {
    fx.attends = false
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    mount(state('idle'))
    await ready()
    await viewIs('orb')
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ live: false, listening: true }))
  })

  it('a summons on the orb shows the input again', async () => {
    fx.attends = false
    mount(state('idle'))
    await ready()
    await viewIs('orb')
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
  })

  it.each([
    ['a press on the orb', () => fireEvent.click(screen.getByTestId('desktop-agent-orb'))],
    ['a summons', () => shortcut()],
  ])('%s gives the field the keys without scrolling it into view: the pill still comes out of the icon, and a scroll would slide it', async (_, open) => {
    fx.attends = false
    mount(state('idle'))
    await ready()
    await viewIs('orb')
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    const focus = vi.spyOn(HTMLElement.prototype, 'focus')
    onTestFinished(() => { focus.mockRestore() })
    act(() => open())
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
    const onField = focus.mock.contexts.flatMap((el, i) => (el === field() ? [focus.mock.calls[i][0]] : []))
    expect(onField).not.toHaveLength(0)
    for (const options of onField) expect(options).toEqual({ preventScroll: true })
  })

  it('the keys on the switch stay on it as the listening starts and ends', async () => {
    mount(state('idle'))
    await ready()
    const mode = screen.getByTestId('desktop-agent-mode')
    fireEvent.keyDown(mode, { key: 'Tab' })
    act(() => { mode.focus() })
    fireEvent.keyDown(mode, { key: 'Enter' })
    fireEvent.click(mode)
    const stop = await screen.findByTestId('desktop-agent-stop-listening')
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('desktop-agent-mode')))
    fireEvent.keyDown(stop, { key: 'Tab' })
    act(() => { stop.focus() })
    fireEvent.keyDown(stop, { key: 'Enter' })
    fireEvent.click(stop)
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop-listening')).toBeNull())
    const back = screen.getByTestId('desktop-agent-mode')
    expect(back).toHaveAttribute('data-mode', 'voice')
    expect(document.activeElement).toBe(back)
  })

  it('the orb takes the keys when the field leaves the screen while it has them', async () => {
    fx.attends = false
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    await viewIs('pill')
    field().focus()
    expect(document.activeElement).toBe(field())
    type('press 3 in Calculator')
    enter()
    await viewIs('mark')
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(orb).toHaveAccessibleName(i18nT('desktopAgent.ask'))
    expect(document.activeElement).toBe(orb)
  })

  /** The options of each `focus()` on *el* since *spy* was set. */
  const focusesOn = (spy: ReturnType<typeof vi.spyOn>, el: HTMLElement) =>
    spy.mock.contexts.flatMap((ctx, i) => (ctx === el ? [spy.mock.calls[i][0] as FocusOptions | undefined] : []))

  it('after a press, the orb takes the keys the field had with no keyboard ring', async () => {
    fx.attends = false
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    await viewIs('pill')
    field().focus()
    type('press 3 in Calculator')
    const focus = vi.spyOn(HTMLElement.prototype, 'focus')
    const send = screen.getByTestId('desktop-agent-send')
    fireEvent.pointerDown(send)
    fireEvent.click(send)
    await viewIs('mark')
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(document.activeElement).toBe(orb)
    expect(focusesOn(focus, orb)).toEqual([{ preventScroll: true, focusVisible: false }])
  })

  it('after a key, the orb takes the keys with its ring, to show where they went', async () => {
    fx.attends = false
    mount(state('idle'))
    await ready()
    act(() => shortcut())
    await viewIs('pill')
    field().focus()
    type('press 3 in Calculator')
    const focus = vi.spyOn(HTMLElement.prototype, 'focus')
    enter()
    await viewIs('mark')
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(document.activeElement).toBe(orb)
    expect(focusesOn(focus, orb)).toEqual([{ preventScroll: true }])
  })

  it('the surface\'s edge rings for the field\'s focus alone, never for a control pressed inside the face', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/pages/desktop-agent/desktopAgentIsland.css'), 'utf-8')
    const ring = css.split('}').find(rule => rule.includes('> [data-desktop-agent-edge]') && rule.includes('border-color: var(--ring)'))
    expect(ring).toBeDefined()
    expect(ring).toContain(':has([data-desktop-agent-field]:focus-visible)')
    expect(ring).not.toContain(':focus-within')
  })

  it('the icon\'s keyboard focus is its own edge in accent, 2 pt wide, never a circle round the orb on its state ring', () => {
    const rules = readFileSync(resolve(process.cwd(), 'src/pages/desktop-agent/desktopAgentIsland.css'), 'utf-8').split('}')
    const own = rules.find(rule => rule.includes('[data-desktop-agent-orb]:focus-visible') && !rule.includes(':has('))
    expect(own).toBeDefined()
    expect(own).toContain('outline: none')
    expect(own).not.toContain('outline-offset')
    const edge = rules.find(rule => rule.includes(':has([data-desktop-agent-orb]:focus-visible) > [data-desktop-agent-edge]'))
    expect(edge).toBeDefined()
    expect(edge).toContain('border-color: var(--accent)')
    expect(edge).toContain('border-width: 2px')
    // No halo: that is the field's focus, which the frame probe holds to the field.
    expect(edge).not.toContain('box-shadow')
  })

  it('the orb\'s focus edge clears 3:1 against the surface in the default light and dark palettes', () => {
    const rgb = (theme: string, prop: string) => {
      const c = parseCssColor(resolveVar(theme, prop) ?? '')
      if (!c) throw new Error(`${theme}: ${prop} is no colour`)
      return relativeLuminance(c.r, c.g, c.b)
    }
    for (const theme of ['kiro-light', 'kiro-dark']) {
      expect(contrastRatio(rgb(theme, '--accent'), rgb(theme, '--bg-elevated')), theme).toBeGreaterThanOrEqual(3)
    }
  })

  it('two Escapes close a session on a face whose field is off the screen, and the keys stay in the panel', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    const view = mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: true })))
    act(() => { field().focus() })
    // A reply read aloud: the face says Reading aloud in the field's place.
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    expect(field()).toHaveClass('sr-only')
    escape()
    escape()
    await waitFor(() => expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ live: false, listening: false })))
    expect(panel()).toHaveAttribute('data-view', 'pill')
    expect(document.activeElement).toBe(field())
  })
})

describe('desktop agent panel: the icon while the panel listens or reads aloud', () => {
  it('keeps its name and says what goes on; a press changes nothing of the voice', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    const view = mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
    fx.stopSpeaking.mockClear()
    const icon = screen.getByTestId('desktop-agent-orb')
    expect(icon).toHaveAccessibleName(i18nT('desktopAgent.ask'))
    expect(icon).toHaveAccessibleDescription(i18nT('desktopAgent.panel.status_listening'))
    fireEvent.click(icon)
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'speaking'))
    fireEvent.click(icon)
    expect(panel()).toHaveAttribute('data-view', 'pill')
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
    expect(fx.stopSpeaking).not.toHaveBeenCalled()
    expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: true }))
  })
})

describe('desktop agent panel: what a screen reader hears of a run', () => {
  const said = () => screen.getByTestId('desktop-agent-step-said')

  it('the status words from the status line, no step, and how it ended once, whether it shows or not', async () => {
    fx.attends = false
    const view = mount(state('running'))
    await iconRuns()
    expect(said()).toHaveAttribute('aria-live', 'polite')
    expect(said()).toHaveClass('sr-only')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1', { done: true }) })) })
    expect(said()).toBeEmptyDOMElement()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent('Working in Calculator')
    // The line beside the icon says the same to the eye alone.
    expect(screen.getByTestId('desktop-agent-run-label')).toHaveAttribute('aria-hidden', 'true')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'assistant', content: 'It is 4.', cls: 'msg msg-a' } }))
      view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, { ...state('idle'), run: { state: 'idle', reason: 'done', target_app: '' } })
    })
    await waitFor(() => expect(said()).toHaveTextContent('It is 4.'))
    expect(panel()).toHaveAttribute('data-view', 'orb')
    fireEvent.pointerEnter(screen.getByTestId('desktop-agent-frame'), { pointerType: 'mouse' })
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-reply').closest('[aria-live]')).toBeNull()
  })
})

describe('desktop agent panel: the icon opens the run, and closes it', () => {
  const frame = () => screen.getByTestId('desktop-agent-frame')
  /** What the page asked of the shell, apart from the window's size and the
   *  state it reports: its calls, not the flags it declares. */
  const asked = () => Object.entries(bridge).filter(([name, fn]) => typeof fn === 'function' && name !== 'setPanelSize' && name !== 'reportState' && name !== 'getConfig').map(([name, fn]) => [name, fn.mock.calls.length])

  it('the pointer brings Stop and the ways to type, takes them along, and neither moves the keys nor asks the shell for them', async () => {
    fx.attends = false
    mount(state('running'))
    await iconRuns()
    const OFF = ['desktop-agent-stop', 'desktop-agent-pause', 'desktop-agent-hide', 'desktop-agent-field', 'desktop-agent-mode', 'desktop-agent-hide-tip']
    for (const id of OFF) expect(screen.queryByTestId(id)).toBeNull()
    expect(screen.getByTestId('desktop-agent-run-label')).toHaveTextContent('Working in Calculator')
    const keys = document.activeElement
    const before = asked()
    fireEvent.pointerEnter(frame(), { pointerType: 'mouse' })
    await viewIs('island')
    for (const id of OFF.slice(0, 5)) expect(screen.getByTestId(id)).toBeInTheDocument()
    expect(document.activeElement).toBe(keys)
    expect(asked()).toEqual(before)
    fireEvent.pointerLeave(frame(), { pointerType: 'mouse' })
    await viewIs('mark')
  })

  it('a press on it opens the run, and it closes once the keys leave, or at Escape', async () => {
    fx.attends = false
    mount(state('running'))
    await iconRuns()
    expect(screen.getByTestId('desktop-agent-orb')).toHaveAccessibleName(i18nT('desktopAgent.ask'))
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs('island')
    fireEvent.click(screen.getByTestId('desktop-agent-pause'))
    await waitFor(() => expect(api.pauseDesktopAgent).toHaveBeenCalledTimes(1))
    act(() => { keysLeave() })
    await viewIs('mark')
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs('island')
    escape()
    await viewIs('mark')
    expect(api.stopDesktopAgent).not.toHaveBeenCalled()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })
})
