import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import '../../i18n/all'
import { TraySettingsMenu, type TraySettingsMenuProps } from './TraySettingsMenu'
import { TRAY_SETTINGS_KEY, parseTraySettings, readTraySettings, useTraySettings } from './traySettings'

function Menu(props: Omit<TraySettingsMenuProps, 'settings'>) {
  return <TraySettingsMenu settings={useTraySettings()} {...props} />
}

const panel = () => screen.queryByTestId('decision-settings-panel')
/** The copies of the panel that fade: on the page, out of reach of a press and of a screen reader. */
const copies = () => [...document.querySelectorAll<HTMLElement>('body > [inert][aria-hidden=true]')]

const nativeAnimate = HTMLElement.prototype.animate
let end: { done: () => void; cancel: () => void }
beforeEach(() => {
  localStorage.removeItem(TRAY_SETTINGS_KEY)
  HTMLElement.prototype.animate = vi.fn(() => ({ finished: new Promise<void>((done, cancel) => { end = { done, cancel } }) }) as unknown as Animation)
})
afterEach(() => { cleanup(); HTMLElement.prototype.animate = nativeAnimate; localStorage.removeItem(TRAY_SETTINGS_KEY) })

describe('the tray\u2019s settings', () => {
  it('opens at its button, and a choice is kept as it is made', () => {
    render(<Menu reduced />)
    expect(panel()).toBeNull()
    fireEvent.click(screen.getByTestId('decision-tray-settings'))
    const first = screen.getByRole('radio', { name: 'First' }), last = screen.getByRole('radio', { name: 'Last' })
    expect(first).toBeChecked()
    fireEvent.click(last)
    expect(last).toBeChecked()
    expect(first).not.toBeChecked()
    expect(readTraySettings().newCards).toBe('last')
    expect(panel()).not.toBeNull()
  })

  it.each([['a computer', undefined, true], ['a phone', 'phone', false]] as const)('opens new cards by itself on %s as that does untouched, and keeps the choice only once it is made', (_, onCard, by) => {
    // As it was stored before there was this setting.
    localStorage.setItem(TRAY_SETTINGS_KEY, '{"newCards":"last"}')
    render(<Menu reduced onCard={onCard} />)
    fireEvent.click(screen.getByTestId(onCard ? 'decision-card-settings' : 'decision-tray-settings'))
    const auto = screen.getByRole('switch', { name: 'Auto-open new cards' }), stored = () => JSON.parse(localStorage.getItem(TRAY_SETTINGS_KEY)!)
    expect(auto).toHaveAttribute('aria-checked', String(by))
    // The tip says what opens: the tray, or on a phone, which has none, the card. Opening it sets nothing.
    const tip = screen.getByRole('button', { name: 'More information' })
    fireEvent.click(tip)
    expect(tip).toHaveAccessibleDescription(onCard ? 'A new card opens on the screen by itself.' : 'The tray at the bottom of the page pops up when a new card comes in.')
    expect(auto).toHaveAttribute('aria-checked', String(by))
    expect(panel()).not.toBeNull()
    fireEvent.click(screen.getByRole('radio', { name: 'First' }))
    expect(stored()).toEqual({ newCards: 'first' })
    fireEvent.click(auto)
    expect(auto).toHaveAttribute('aria-checked', String(!by))
    expect(stored()).toEqual({ newCards: 'first', autoOpen: !by })
  })

  it.each([['{"newCards":"last","autoOpen":"no"}', { newCards: 'last' }], ['{"autoOpen":false}', { newCards: 'first', autoOpen: false }], ['nothing', { newCards: 'first' }], ['null', { newCards: 'first' }]])('reads %s as what it can of it', (raw, says) => {
    expect(parseTraySettings(raw)).toEqual(says)
  })

  it.each([['done'], ['cancel']] as const)('is gone at once as it closes, and its copy fades and goes (%s)', async how => {
    render(<Menu reduced={false} />)
    fireEvent.click(screen.getByTestId('decision-tray-settings'))
    fireEvent.click(screen.getByTestId('decision-tray-settings'))
    expect(panel()).toBeNull()
    expect(copies()).toHaveLength(1)
    const [copy] = copies()
    expect(copy.style.pointerEvents).toBe('none')
    // Nothing in the copy answers to a name, so it is never taken for the panel or its choices.
    expect(copy.querySelectorAll('[id], [name], [data-testid]')).toHaveLength(0)
    await act(async () => { end[how]() })
    expect(copies()).toHaveLength(0)
  })

  it('leaves no copy with reduced motion', () => {
    render(<Menu reduced />)
    fireEvent.click(screen.getByTestId('decision-tray-settings'))
    fireEvent.click(screen.getByTestId('decision-tray-settings'))
    expect(panel()).toBeNull()
    expect(copies()).toHaveLength(0)
  })

  it.each([['phone'], ['card']] as const)('under an open card (%s) it is that card\u2019s button', onCard => {
    render(<Menu reduced onCard={onCard} />)
    expect(screen.queryByTestId('decision-tray-settings')).toBeNull()
    fireEvent.click(screen.getByTestId('decision-card-settings'))
    expect(panel()).toHaveAttribute('data-tray-panel', onCard)
  })
})
