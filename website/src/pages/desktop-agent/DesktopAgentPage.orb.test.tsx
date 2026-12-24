/**
 * The orb on the desktop agent panel's page: the frame pinned at the window's
 * top left on a shell that keeps that corner, so every face grows right and
 * down from the orb, and centered on an older shell, whose window grows both
 * ways from its top center; the empty typing
 * face folding to the orb when its field loses the keys, with no timer, and a
 * press on the orb opening typing, never the microphone, its field taking the
 * keys with no scroll that would slide the ghost out; the keys staying in
 * the panel when the field leaves while it has them (the next face's orb
 * takes them, its keyboard focus drawn on the surface's edge in accent, not
 * as a circle round the orb, and the edge's halo is the field's focus alone),
 * and when the switch does (Stop listening in
 * its place takes them, and the switch again after it); a session's two
 * Escapes with no field on the face; the reading-aloud face's orb, Steps,
 * which opens the run; the working face's reveal, heard on the frame, which
 * adds its step, never Pause, and never moves the keys; and the opened
 * run's one announcer for each new step. The faces' own rulings are
 * `orbRuling.test.ts`'s, `DesktopAgentOrb.test.tsx`'s and
 * `useOrbReveal.test.ts`'s.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { bridge, commandD, endDesktopAgentPageCase, enter, escape, field, fx, mount, openIsland, panel, press, ready, resetDesktopAgentPageCase, shortcut, SLOT, state, tool, type, viewIs } from '../../test/desktopAgentPageSetup'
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

/** The field loses the keys to another app: its blur to nothing in the page. */
const keysLeave = () => fireEvent.blur(field(), { relatedTarget: null })

describe('desktop agent panel: the orb', () => {
  it('pins the frame at the window\'s top left, so the orb never moves', async () => {
    mount(state('idle'))
    await ready()
    const frame = screen.getByTestId('desktop-agent-frame')
    expect(frame).toHaveClass('absolute', 'top-0', 'left-0')
    expect(frame).not.toHaveClass('left-1/2')
    expect(frame.className).not.toContain('translate')
    // A summons' way in moves the ghost's spot, the orb's 36 pt at the
    // surface's top left, by position; no box the window's fit reads is
    // scaled, so the window is never told a size the face is not.
    const spot = screen.getByTestId('desktop-agent-ghost-spot')
    expect(screen.getByTestId('desktop-agent-surface')).toContainElement(spot)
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
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    mount(state('idle'))
    await ready()
    act(() => { field().focus() })
    act(() => { keysLeave() })
    await viewIs('orb')
    act(() => { screen.getByTestId('desktop-agent-orb').focus() })
    commandD()
    await viewIs('pill')
    await waitFor(() => expect(document.activeElement).toBe(field()))
  })

  it('the empty typing face folds to the orb when its field loses the keys, with no timer, and stays', async () => {
    mount(state('idle'))
    await ready()
    expect(panel()).toHaveAttribute('data-view', 'pill')
    act(() => { keysLeave() })
    await viewIs('orb')
    expect(screen.queryByTestId('desktop-agent-field')).toBeNull()
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(orb).toHaveAccessibleName(i18nT('desktopAgent.ask'))
    expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'idle')
    expect(screen.queryByTestId('desktop-agent-ring')).toBeNull()
    expect(bridge.hidePanel).not.toHaveBeenCalled()
  })

  it('a typing face with words, or a press inside the panel, does not fold', async () => {
    mount(state('idle'))
    await ready()
    type('open Notes')
    act(() => { keysLeave() })
    expect(panel()).toHaveAttribute('data-view', 'pill')
    type('')
    // The keys go to a control on the face: still the panel's.
    act(() => { fireEvent.blur(field(), { relatedTarget: screen.getByTestId('desktop-agent-mode') }) })
    expect(panel()).toHaveAttribute('data-view', 'pill')
  })

  it('so it does when a control beside the field loses them, and not for a move between the two', async () => {
    mount(state('idle'))
    await ready()
    act(() => { field().focus() })
    const other = screen.getByTestId('desktop-agent-mode')
    act(() => { other.focus() })
    expect(panel()).toHaveAttribute('data-view', 'pill')
    act(() => { other.blur() })
    await viewIs('orb')
  })

  it('a listening face never folds', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
    act(() => { keysLeave() })
    expect(panel()).toHaveAttribute('data-view', 'pill')
    expect(screen.getByTestId('desktop-agent-voice-row')).toBeInTheDocument()
  })

  it('a press on the orb at rest opens typing with the keys, never the microphone', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    mount(state('idle'))
    await ready()
    act(() => { keysLeave() })
    await viewIs('orb')
    fireEvent.click(screen.getByTestId('desktop-agent-orb'))
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
    expect(fx.startVoice).not.toHaveBeenCalled()
    expect(bridge.reportState).not.toHaveBeenCalledWith(expect.objectContaining({ live: false, listening: true }))
  })

  it('a summons on the orb shows the input again', async () => {
    mount(state('idle'))
    await ready()
    act(() => { keysLeave() })
    await viewIs('orb')
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await viewIs('pill')
    expect(document.activeElement).toBe(field())
  })

  it.each([
    ['a press on the orb', () => fireEvent.click(screen.getByTestId('desktop-agent-orb'))],
    ['a summons', () => shortcut()],
  ])('%s gives the field the keys without scrolling it into view: the surface is still the orb\'s size, and a scroll would slide the ghost out of it', async (_, open) => {
    mount(state('idle'))
    await ready()
    act(() => { keysLeave() })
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

  it('the keys on the switch go to Stop listening in its place, and back to the switch, never to the page', async () => {
    mount(state('idle'))
    await ready()
    const mode = screen.getByTestId('desktop-agent-mode')
    fireEvent.keyDown(mode, { key: 'Tab' })
    act(() => { mode.focus() })
    fireEvent.keyDown(mode, { key: 'Enter' })
    fireEvent.click(mode)
    const stop = await screen.findByTestId('desktop-agent-stop-listening')
    expect(document.activeElement).toBe(stop)
    fireEvent.keyDown(stop, { key: 'Enter' })
    fireEvent.click(stop)
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-stop-listening')).toBeNull())
    const back = screen.getByTestId('desktop-agent-mode')
    expect(back).toHaveAttribute('data-mode', 'voice')
    expect(document.activeElement).toBe(back)
  })

  it('the orb takes the keys when the field leaves the screen while it has them', async () => {
    mount(state('idle'))
    await ready()
    field().focus()
    expect(document.activeElement).toBe(field())
    type('press 3 in Calculator')
    enter()
    await viewIs('mark')
    const orb = screen.getByTestId('desktop-agent-mark')
    expect(orb).toHaveAccessibleName(i18nT('desktopAgent.panel.steps'))
    expect(document.activeElement).toBe(orb)
  })

  /** The options of each `focus()` on *el* since *spy* was set. */
  const focusesOn = (spy: ReturnType<typeof vi.spyOn>, el: HTMLElement) =>
    spy.mock.contexts.flatMap((ctx, i) => (ctx === el ? [spy.mock.calls[i][0] as FocusOptions | undefined] : []))

  it('after a press, the orb takes the keys the field had with no keyboard ring', async () => {
    mount(state('idle'))
    await ready()
    field().focus()
    type('press 3 in Calculator')
    const focus = vi.spyOn(HTMLElement.prototype, 'focus')
    const send = screen.getByTestId('desktop-agent-send')
    fireEvent.pointerDown(send)
    fireEvent.click(send)
    await viewIs('mark')
    const orb = screen.getByTestId('desktop-agent-mark')
    expect(document.activeElement).toBe(orb)
    expect(focusesOn(focus, orb)).toEqual([{ preventScroll: true, focusVisible: false }])
  })

  it('after a key, the orb takes the keys with its ring, to show where they went', async () => {
    mount(state('idle'))
    await ready()
    field().focus()
    type('press 3 in Calculator')
    const focus = vi.spyOn(HTMLElement.prototype, 'focus')
    enter()
    await viewIs('mark')
    const orb = screen.getByTestId('desktop-agent-mark')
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

  it('the orb\'s keyboard focus is the surface\'s edge in accent, 2 pt wide, never a circle round the orb on its state ring', () => {
    const rules = readFileSync(resolve(process.cwd(), 'src/pages/desktop-agent/desktopAgentIsland.css'), 'utf-8').split('}')
    const own = rules.find(rule => rule.includes('[data-desktop-agent-orb]:focus-visible,') && !rule.includes(':has('))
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

describe('desktop agent panel: the reading-aloud face', () => {
  it('its orb is Steps, closed, and a press opens the run the reply answers; listening, it is Type instead', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'voice')
    const view = mount(state('idle'))
    await waitFor(() => expect(bridge.onShortcut).toHaveBeenCalled())
    act(() => shortcut())
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'listening'))
    expect(screen.getByTestId('desktop-agent-orb')).toHaveAccessibleName(i18nT('components.chatInput.type_label'))
    act(() => { view.store.dispatch(setVoicePlaying(true)) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ghost')).toHaveAttribute('data-mood', 'speaking'))
    const orb = screen.getByTestId('desktop-agent-orb')
    expect(orb).toHaveAccessibleName(i18nT('desktopAgent.panel.steps'))
    expect(orb).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(orb)
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-run-row')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-collapse')).toHaveAttribute('aria-expanded', 'true')
    // The press opens the run and leaves the input as it was.
    expect(fx.startVoice).toHaveBeenCalledTimes(1)
    expect(bridge.reportState).toHaveBeenLastCalledWith(expect.objectContaining({ listening: true }))
  })
})

describe('desktop agent panel: the opened run says each new step', () => {
  const said = () => screen.getByTestId('desktop-agent-step-said')
  const clickInNotes = i18nT('desktopAgent.step.click', { app: 'Notes' })

  it('one polite sr-only region reads each new step; the status words stay the status line\'s', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    await openIsland()
    expect(said()).toHaveAttribute('aria-live', 'polite')
    expect(said()).toHaveClass('sr-only')
    // Before the first step the status line alone says the status words.
    expect(said()).toBeEmptyDOMElement()
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_working'))
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    await waitFor(() => expect(said()).toHaveTextContent(clickInNotes))
    // The face's one live region: the step list and the visible status words say nothing of their own.
    const island = screen.getByTestId('desktop-agent-island')
    expect([...island.querySelectorAll('[aria-live], [role="status"], [role="log"]')]).toEqual([said()])
    expect(screen.getByTestId('desktop-agent-now')).toHaveAttribute('aria-hidden', 'true')
    // A pause changes the status line and not the step: nothing is said twice.
    act(() => { view.queryClient.setQueryData(DESKTOP_AGENT_STATE_QUERY_KEY, state('paused')) })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_paused')))
    expect(said()).toHaveTextContent(clickInNotes)
  })

  it('the one-row face keeps its own announcer, the caption, and has no second one', async () => {
    const view = mount(state('running'))
    await viewIs('mark')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: tool('call-1') })) })
    const caption = await screen.findByTestId('desktop-agent-caption')
    expect(caption).toHaveTextContent(clickInNotes)
    expect(caption.closest('[aria-live="polite"]')).not.toBeNull()
    expect(screen.queryByTestId('desktop-agent-step-said')).toBeNull()
  })
})

describe('desktop agent panel: the working face reveals its step, never Pause', () => {
  const frame = () => screen.getByTestId('desktop-agent-frame')
  const revealed = () => screen.getByTestId('desktop-agent-mark-face').dataset.revealed
  /** What the page asked of the shell, apart from the window's size and the
   *  state it reports: its calls, not the flags it declares. */
  const asked = () => Object.entries(bridge).filter(([name, fn]) => typeof fn === 'function' && name !== 'setPanelSize' && name !== 'reportState').map(([name, fn]) => [name, fn.mock.calls.length])

  it('a hover on the frame reveals the face with no Pause, leaving hides it, and neither moves the keys nor asks the shell for them', async () => {
    mount(state('running'))
    await viewIs('mark')
    expect(revealed()).toBe('false')
    const keys = document.activeElement
    const before = asked()
    fireEvent.pointerEnter(frame(), { pointerType: 'mouse' })
    await waitFor(() => expect(revealed()).toBe('true'))
    expect(screen.getByTestId('desktop-agent-chip-word')).toHaveTextContent(/\S/)
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
    expect(document.activeElement).toBe(keys)
    expect(asked()).toEqual(before)
    fireEvent.pointerLeave(frame(), { pointerType: 'mouse' })
    await waitFor(() => expect(revealed()).toBe('false'))
  })

  it('a Tab into the face reveals it with no Pause, a program\'s focus reveals nothing, and Pause is on the opened run\'s head row', async () => {
    mount(state('running'))
    await viewIs('mark')
    act(() => { screen.getByTestId('desktop-agent-mark').focus() })
    expect(revealed()).toBe('false')
    act(() => { screen.getByTestId('desktop-agent-mark').blur() })
    press({ key: 'Tab', code: 'Tab' })
    act(() => { screen.getByTestId('desktop-agent-stop').focus() })
    expect(revealed()).toBe('true')
    expect(screen.queryByTestId('desktop-agent-pause')).toBeNull()
    await openIsland()
    fireEvent.click(screen.getByTestId('desktop-agent-run-row').querySelector('[data-testid="desktop-agent-pause"]') as HTMLElement)
    await waitFor(() => expect(api.pauseDesktopAgent).toHaveBeenCalledTimes(1))
  })
})
