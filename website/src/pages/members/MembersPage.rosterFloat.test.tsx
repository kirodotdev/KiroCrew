/* The page's ONE Bot list in its two modes (useRosterFloat): floating out of the
 * header chip over the chat, or pinned beside it. Each case drives the real
 * page, so the list a hover shows is the element a press pins. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetSidePanelCase } from '../../test/MembersPageSidePanelSetup'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { api } from '../../api/client'
import { PANE_READY, renderPage, rosterRow, row } from '../../test/MembersPageTestUtils'
import { FLOAT_CLOSE_MS, FLOAT_OPEN_MS } from './useRosterFloat'

// A guide view a case can set: null is "no guide on this tab".
const guideState = vi.hoisted(() => ({ view: null as unknown }))
vi.mock('../../guide/GuideContext', async (orig) => ({
  ...(await orig<typeof import('../../guide/GuideContext')>()),
  useGuide: () => (guideState.view ? { view: guideState.view } : null),
}))

beforeEach(() => {
  resetSidePanelCase()
  vi.mocked(api.teams.list).mockResolvedValue({ teams: [] })
  guideState.view = null
})
afterEach(() => { vi.useRealTimers() })

const roster = () => screen.getByTestId('member-roster')
const mode = () => roster().dataset.mode
const chip = () => screen.getByTestId('crewmate-switcher')
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

async function openChat({ shouldAdvanceTime = true } = {}) {
  await renderPage([
    row({ name: 'oncall', slug: 'oncall', bound: true, slot_key: 'member-oncall' }),
    row({ name: 'research', slug: 'research', bound: true, slot_key: 'member-research' }),
  ], 'kirocrew', { route: '/members?member=oncall' })
  await screen.findByTestId('member-identity-pill', undefined, PANE_READY)
  vi.useFakeTimers({ shouldAdvanceTime })
}
async function hover() {
  fireEvent.mouseEnter(chip())
  await wait(FLOAT_OPEN_MS + 20)
}
const moveOut = () => fireEvent.pointerMove(document.body, { pointerType: 'mouse' })

describe('the one Bot list, floating', () => {
  it('a hover floats the roster itself, not a second list; leaving puts it back', async () => {
    await openChat({ shouldAdvanceTime: false })
    const card = roster()
    expect(mode()).toBe('hidden')
    fireEvent.mouseEnter(chip())
    await wait(FLOAT_OPEN_MS - 40)
    // A pointer on its way past opens nothing.
    expect(mode()).toBe('hidden')
    await wait(60)
    expect(mode()).toBe('floating')
    expect(roster()).toBe(card)
    expect(card).not.toHaveAttribute('inert')
    expect(chip()).toHaveAttribute('aria-expanded', 'true')
    // All the roster has is there: filters, the add menu, the sidebar button.
    for (const id of ['member-filter-menu', 'member-add', 'member-roster-hide', 'member-search']) expect(card).toContainElement(screen.getByTestId(id))
    expect(screen.getAllByTestId('member-search')).toHaveLength(1)
    // The hover takes no focus from the chat.
    expect(card).not.toContainElement(document.activeElement as HTMLElement)

    fireEvent.mouseLeave(chip())
    fireEvent.mouseEnter(card)
    await wait(FLOAT_CLOSE_MS + 50)
    expect(mode()).toBe('floating')
    fireEvent.mouseLeave(card)
    await wait(FLOAT_CLOSE_MS + 20)
    expect(mode()).toBe('hidden')
    expect(card).toHaveAttribute('inert')
  })

  it('a press that lands after the card came out still pins it, and the pin is kept', async () => {
    await openChat()
    await hover()
    // jsdom targets the element directly; the browser hit-tests the button’s overlay.
    fireEvent.click(screen.getByRole('heading', { name: 'Bots' }))
    expect(mode()).toBe('floating')
    expect(screen.getByTestId('member-roster-hide')).toHaveClass('after:absolute', 'after:inset-0')
    fireEvent.click(screen.getByTestId('member-roster-hide'))
    expect(mode()).toBe('pinned')
    expect(localStorage.getItem('mc-members-roster-pinned')).toBe('1')
    // Pinned, the title is a title.
    fireEvent.click(screen.getByRole('heading', { name: 'Bots' }))
    expect(mode()).toBe('pinned')
  })

  it('an open menu holds it under a pointer that wandered off; once the menu is gone the pointer decides', async () => {
    await openChat()
    await hover()
    fireEvent.pointerDown(screen.getByTestId('member-filter-menu'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const menu = await screen.findByTestId('member-filters')
    await waitFor(() => expect(menu).toHaveFocus())
    fireEvent.mouseLeave(roster())
    moveOut()
    await wait(1000)
    expect(mode()).toBe('floating')
    // Escape is the menu's first.
    fireEvent.keyDown(menu, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('member-filters')).toBeNull())
    expect(mode()).toBe('floating')
    act(() => { (document.activeElement as HTMLElement).blur() })
    moveOut()
    await wait(FLOAT_CLOSE_MS + 20)
    expect(mode()).toBe('hidden')
  })

  it('New bot from its + menu opens the dialog with the focus in it, the list still out behind it', async () => {
    await openChat()
    await hover()
    fireEvent.pointerDown(screen.getByTestId('member-add'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByTestId('member-add-crewmate'))
    const dialog = await screen.findByRole('dialog')
    await wait(300)
    expect(dialog).toContainElement(document.activeElement as HTMLElement)
    fireEvent.mouseLeave(roster())
    moveOut()
    await wait(1000)
    expect(mode()).toBe('floating')
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.getByTestId('member-add')).toHaveFocus()
  })

  it('a row dragged out of the card keeps it', async () => {
    await openChat()
    await hover()
    fireEvent.mouseLeave(roster(), { buttons: 1 })
    fireEvent.pointerMove(document.body, { pointerType: 'mouse', buttons: 1 })
    await wait(1000)
    expect(mode()).toBe('floating')
    fireEvent.pointerUp(document.body, { pointerType: 'mouse', buttons: 0 })
    await wait(FLOAT_CLOSE_MS + 20)
    expect(mode()).toBe('hidden')
  })

  it('a search typed holds it, and ends with it', async () => {
    await openChat()
    fireEvent.keyDown(chip(), { key: 'ArrowDown' })
    await waitFor(() => expect(screen.getByTestId('member-search')).toHaveFocus())
    fireEvent.change(screen.getByTestId('member-search'), { target: { value: 'res' } })
    moveOut()
    await wait(1000)
    expect(mode()).toBe('floating')
    fireEvent.pointerDown(screen.getByTestId('chat-pane-stub'))
    await waitFor(() => expect(mode()).toBe('hidden'))
    expect(screen.getByTestId('member-search')).toHaveValue('')
  })

  it('Escape puts it away and gives the focus back to the chip', async () => {
    await openChat()
    fireEvent.keyDown(chip(), { key: 'ArrowDown' })
    await waitFor(() => expect(screen.getByTestId('member-search')).toHaveFocus())
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    await waitFor(() => expect(mode()).toBe('hidden'))
    expect(chip()).toHaveFocus()
  })

  it('Tab onto the chip floats it without moving the focus, and the card wears the ring the chip cannot show', async () => {
    await openChat()
    act(() => chip().focus())
    fireEvent.keyUp(chip(), { key: 'Tab' })
    await waitFor(() => expect(mode()).toBe('floating'))
    expect(chip()).toHaveFocus()
    expect(roster()).toHaveClass('md:outline-2')
    fireEvent.blur(chip(), { relatedTarget: screen.getByTestId('member-identity-pill') })
    await wait(FLOAT_CLOSE_MS + 20)
    expect(mode()).toBe('hidden')
  })

  it('leaving the held card through the chip puts it away', async () => {
    await openChat()
    fireEvent.keyDown(chip(), { key: 'ArrowDown' })
    await waitFor(() => expect(screen.getByTestId('member-search')).toHaveFocus())
    act(() => chip().focus())
    expect(mode()).toBe('floating')
    fireEvent.blur(chip(), { relatedTarget: screen.getByTestId('member-identity-pill') })
    await wait(FLOAT_CLOSE_MS + 20)
    expect(mode()).toBe('hidden')
  })

  it('sizes the list to the last laid-out row and names an empty search', async () => {
    await openChat()
    const list = roster().querySelector('ul')!
    Object.defineProperty(list, 'offsetParent', { value: roster() })
    const last = list.lastElementChild!
    Object.defineProperties(last, { offsetTop: { value: 75 }, offsetHeight: { value: 30 } })
    const marker = document.createElement('li')
    marker.hidden = true
    list.append(marker)
    await hover()
    expect(roster().style.getPropertyValue('--roster-need-h')).toBe('115px')
    marker.remove()
    fireEvent.change(screen.getByTestId('member-search'), { target: { value: 'absent' } })
    expect(screen.getByText('No bots match your filter')).toBeVisible()
    await waitFor(() => expect(roster().style.getPropertyValue('--roster-need-h')).toBe('10px'))
  })

  it('the open row stays out and a keyboard switch hands focus to the chip', async () => {
    await openChat()
    await hover()
    const current = await rosterRow('oncall')
    fireEvent.click(current, { detail: 1 })
    expect(mode()).toBe('floating')
    const next = (await rosterRow('research')).closest('button')!
    act(() => next.focus())
    fireEvent.click(next, { detail: 0 })
    expect(mode()).toBe('hidden')
    expect(chip()).toHaveFocus()
  })

  it('picking a Bot opens it and puts the list away', async () => {
    await openChat()
    await hover()
    fireEvent.click(await rosterRow('research'))
    await waitFor(() => expect(screen.getByTestId('member-identity-pill')).toHaveTextContent('research'))
    expect(mode()).toBe('hidden')
  })

  it('while a guide waits for the roster, only the press brings it, and it pins', async () => {
    await openChat()
    guideState.view = { ownedHere: true, step: { complete: { kind: 'reach', scope: 'members.roster' } } }
    fireEvent.keyUp(chip(), { key: 'Shift' })
    fireEvent.click(await rosterRow('research'))
    await waitFor(() => expect(screen.getByTestId('member-identity-pill')).toHaveTextContent('research'))
    await hover()
    expect(mode()).toBe('hidden')
    fireEvent.keyDown(chip(), { key: 'ArrowDown' })
    expect(mode()).toBe('hidden')
    fireEvent.click(chip())
    expect(mode()).toBe('pinned')
  })

  it('the team header opens the team, whose column stands on its own', async () => {
    vi.mocked(api.teams.list).mockResolvedValue({ teams: [{ id: 'abc123abc123', name: 'Triage', members: ['oncall'] }] })
    await openChat()
    await hover()
    fireEvent.click((await screen.findAllByTestId('team-group-header'))[0])
    await screen.findByTestId('team-view')
    expect(mode()).toBe('pinned')
  })
})
