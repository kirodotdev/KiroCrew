/* The page's ONE Bot list in its two modes (useRosterFloat): floating out of the
 * header chip over the chat, or pinned beside it. Each case drives the real
 * page, so the list a hover shows is the element a press pins. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { resetSidePanelCase } from '../../test/MembersPageSidePanelSetup'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { api } from '../../api/client'
import { PANE_READY, renderPage, rosterRow, row } from '../../test/MembersPageTestUtils'
import { botMessagingApi } from './botMessaging/botMessagingApi'
import { botMessagingView } from './botMessaging/useBotMessaging'
import { PREVIEW_BOT_MESSAGING } from '../../utils/previewFlags'
import { FLOAT_CLOSE_MS, FLOAT_OPEN_MS } from './useRosterFloat'

// A guide view a case can set: null is "no guide on this tab".
const guideState = vi.hoisted(() => ({ view: null as unknown }))
vi.mock('../../guide/GuideContext', async (orig) => ({
  ...(await orig<typeof import('../../guide/GuideContext')>()),
  useGuide: () => (guideState.view ? { view: guideState.view } : null),
}))

// The other crews' section needs a tunnel; here only where it is drawn matters.
vi.mock('./OtherCrewsBots', () => ({ default: ({ empty }: { empty?: React.ReactNode }) => empty ?? <li data-testid="other-crews-stub" /> }))

beforeEach(() => {
  resetSidePanelCase()
  vi.mocked(api.teams.list).mockReset().mockResolvedValue({ teams: [] })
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
    // Compact: the sidebar button, the search and the two ways to add a Bot.
    for (const id of ['member-roster-hide', 'member-search', 'member-compact-new', 'member-compact-import']) expect(card).toContainElement(screen.getByTestId(id))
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

  it('offers both add actions when the default Bot chat is open', async () => {
    await renderPage([row({ name: 'default', slug: 'default', bound: true, slot_key: 'member-default' })], 'kirocrew', { route: '/members?member=default' })
    fireEvent.keyDown(await screen.findByTestId('crewmate-switcher', undefined, PANE_READY), { key: 'ArrowDown' })
    expect(mode()).toBe('floating')
    for (const id of ['member-compact-new', 'member-compact-import']) expect(screen.getByTestId(id).closest('[inert]')).toBeNull()
    fireEvent.click(screen.getByTestId('member-roster-hide'))
    expect(mode()).toBe('pinned')
    expect(screen.getByTestId('member-add')).toBeVisible()
  })

  it('says the Bots are loading while the team read is open', async () => {
    let answer!: (v: { teams: [] }) => void
    vi.mocked(api.teams.list).mockReturnValueOnce(new Promise((ok) => { answer = ok }))
    await openChat()
    await hover()
    expect(screen.getByTestId('member-rows-loading')).toBeVisible()
    await act(async () => answer({ teams: [] }))
    await rosterRow('research')
    expect(screen.queryByTestId('member-rows-loading')).toBeNull()
  })

  it('a primary press before the hover reveal keeps the chip until release', async () => {
    await openChat({ shouldAdvanceTime: false })
    fireEvent.mouseEnter(chip())
    fireEvent.mouseDown(chip(), { button: 0 })
    await wait(FLOAT_OPEN_MS + 1)
    fireEvent.mouseUp(chip())
    expect(mode()).toBe('hidden')
    fireEvent.click(chip())
    expect(mode()).toBe('pinned')
  })

  it('Escape over the chip waits for the resting mouse to leave before reopening', async () => {
    await openChat({ shouldAdvanceTime: false })
    chip().getBoundingClientRect = () => new DOMRect(80, 40, 100, 42)
    fireEvent.mouseEnter(chip(), { clientX: 100, clientY: 50 })
    await wait(FLOAT_OPEN_MS + 1)
    expect(mode()).toBe('floating')
    fireEvent.keyDown(document.body, { key: 'Escape' })
    fireEvent.pointerMove(roster(), { pointerType: 'mouse', clientX: 102, clientY: 52 })
    await hover()
    expect(mode()).toBe('hidden')
    moveOut()
    await hover()
    expect(mode()).toBe('floating')
  })

  it('a pick where the chip comes back does not reopen the list under the resting mouse', async () => {
    await openChat({ shouldAdvanceTime: false })
    chip().getBoundingClientRect = () => new DOMRect(80, 40, 100, 42)
    fireEvent.mouseEnter(chip(), { clientX: 100, clientY: 50 })
    await wait(FLOAT_OPEN_MS + 1)
    fireEvent.click(screen.getByTestId('member-star-research').closest('li')!.querySelector('[data-member-row]')!, { detail: 1, clientX: 400 })
    expect(mode()).toBe('hidden')
    fireEvent.mouseEnter(chip(), { clientX: 100, clientY: 50 })
    await wait(FLOAT_OPEN_MS + 1)
    expect(mode()).toBe('hidden')
  })

  it('a typed query holds the list after the mouse focuses a result star', async () => {
    await openChat()
    fireEvent.keyDown(chip(), { key: 'ArrowDown' })
    fireEvent.change(screen.getByTestId('member-search'), { target: { value: 'res' } })
    const star = screen.getByTestId('member-star-research')
    // jsdom matches :focus-visible even for mouse focus.
    vi.spyOn(star, 'matches').mockImplementation(() => false)
    fireEvent.mouseDown(star)
    act(() => star.focus())
    fireEvent.mouseUp(star)
    moveOut()
    await wait(FLOAT_CLOSE_MS + 1)
    expect(mode()).toBe('floating')
    expect(screen.getByTestId('member-search')).toHaveValue('res')
  })

  it('picks move focus between the Bot and channel header chips', async () => {
    localStorage.setItem(PREVIEW_BOT_MESSAGING, '1')
    vi.spyOn(botMessagingApi, 'listConversations').mockResolvedValue([{ id: 'team', kind: 'channel', name: 'team', members: [], unread: 0, listen: {} }])
    vi.spyOn(botMessagingApi, 'listUsers').mockResolvedValue({ me: 'owner', users: {} })
    vi.spyOn(botMessagingApi, 'listMessages').mockResolvedValue([])
    vi.spyOn(botMessagingApi, 'subscribe').mockReturnValue(() => {})
    try {
      await openChat()
      await hover()
      const channel = await screen.findByTestId('bot-messaging-channel-row')
      act(() => channel.focus())
      fireEvent.keyDown(channel, { key: 'Enter' })
      const channelHeader = await screen.findByTestId('bot-messaging-conversation-header')
      expect(within(channelHeader).getByTestId('crewmate-switcher')).toHaveFocus()
      await hover()
      const bot = (await rosterRow('research')).closest('button')!
      act(() => bot.focus())
      fireEvent.click(bot, { detail: 1 })
      expect(within(screen.getByTestId('member-thread-header')).getByTestId('crewmate-switcher')).toHaveFocus()
    } finally {
      act(() => botMessagingView.close())
      localStorage.removeItem(PREVIEW_BOT_MESSAGING)
      vi.restoreAllMocks()
    }
  })

  it('a click on the chip that lands on the card just after it came out pins; later the same place is the search', async () => {
    await openChat()
    chip().getBoundingClientRect = () => new DOMRect(80, 40, 100, 42)
    await hover()
    const search = screen.getByTestId('member-search')
    // Outside the chip's place it is an ordinary click.
    fireEvent.click(search, { detail: 1, clientX: 300, clientY: 60 })
    expect(mode()).toBe('floating')
    await wait(500)
    fireEvent.click(search, { detail: 1, clientX: 120, clientY: 60 })
    expect(mode()).toBe('floating')
    fireEvent.mouseLeave(roster())
    await wait(FLOAT_CLOSE_MS + 20)
    await hover()
    fireEvent.click(search, { detail: 1, clientX: 120, clientY: 60 })
    expect(mode()).toBe('pinned')
    expect(localStorage.getItem('mc-members-roster-pinned')).toBe('1')
  })

  it('after a hide the mouse that rests on the chip is no hover until it has left once', async () => {
    await openChat()
    fireEvent.click(chip())
    expect(mode()).toBe('pinned')
    fireEvent.click(screen.getByTestId('member-roster-hide'), { detail: 1 })
    expect(mode()).toBe('hidden')
    await hover()
    fireEvent.pointerMove(chip(), { pointerType: 'mouse' })
    await hover()
    expect(mode()).toBe('hidden')
    moveOut()
    await hover()
    expect(mode()).toBe('floating')
  })

  it('New bot opens the dialog with the focus in it, the list still out behind it', async () => {
    await openChat()
    await hover()
    fireEvent.click(screen.getByTestId('member-compact-new'))
    const dialog = await screen.findByRole('dialog')
    await wait(300)
    expect(dialog).toContainElement(document.activeElement as HTMLElement)
    fireEvent.mouseLeave(roster())
    moveOut()
    await wait(1000)
    expect(mode()).toBe('floating')
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.getByTestId('member-compact-new')).toHaveFocus()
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

  it('a team header in the pinned list opens the team, whose column stands on its own', async () => {
    vi.mocked(api.teams.list).mockResolvedValue({ teams: [{ id: 'abc123abc123', name: 'Triage', members: ['oncall'] }] })
    await openChat()
    fireEvent.click(chip())
    fireEvent.click((await screen.findAllByTestId('team-group-header'))[0])
    await screen.findByTestId('team-view')
    expect(mode()).toBe('pinned')
  })
})

describe('the one Bot list, compact and full', () => {
  const TEAM = 'abc123abc123'
  const order = () => [...document.querySelectorAll<HTMLElement>('[data-member-row]')].map((el) => el.dataset.memberRow)
  /** What one density alone draws stays mounted in the other, folded and out of reach. */
  const reachable = (id: string) => { const el = screen.queryByTestId(id); return !!el && !el.closest('[inert]') }

  async function openTeams() {
    vi.mocked(api.teams.list).mockResolvedValue({ teams: [{ id: TEAM, name: 'Triage', members: ['research'] }] })
    await openChat()
    await screen.findAllByTestId('team-group')
  }

  it('hover draws the compact list, a pin the full one, on the same card and the same button', async () => {
    await openTeams()
    await hover()
    const [card, button, search] = [roster(), screen.getByTestId('member-roster-hide'), screen.getByTestId('member-search')]
    const compact = ['member-compact-new', 'member-compact-import']
    const full = ['member-add', 'bots-pause-menu', 'member-count', 'team-group-open']
    expect(screen.queryByTestId('member-filter-menu')).toBeNull()
    expect(compact.map(reachable)).toEqual([true, true])
    expect(full.map(reachable)).toEqual([false, false, false, false])
    fireEvent.click(button)
    expect(mode()).toBe('pinned')
    expect([roster(), screen.getByTestId('member-roster-hide'), screen.getByTestId('member-search')]).toEqual([card, button, search])
    expect(screen.getByTestId('member-filter-menu')).toBeVisible()
    expect(compact.map(reachable)).toEqual([false, false])
    expect(full.map(reachable)).toEqual([true, true, true, true])
    expect(screen.getByTestId('member-count')).toHaveTextContent('2 bots')
  })

  it('saved filters and folded teams hide no Bot on hover and are back on a pin; the order is the same', async () => {
    localStorage.setItem('mc-members-starred-only', '1')
    localStorage.setItem('mc-members-teams-collapsed', JSON.stringify([TEAM]))
    await openTeams()
    await hover()
    // The team's Bot leads, as its group does in the full list.
    expect(order()).toEqual(['research', 'oncall'])
    expect(screen.queryByTestId('member-filter-chips')).toBeNull()
    fireEvent.click(screen.getByTestId('member-roster-hide'))
    expect(order()).toEqual([])
    fireEvent.click(screen.getByTestId('member-filter-chip'))
    expect(order()).toEqual(['oncall'])
    fireEvent.click(screen.getByTestId('team-group-toggle'))
    expect(order()).toEqual(['research', 'oncall'])
  })

  it("the Bots on other crews are in the full list, and on hover only for a search", async () => {
    await openChat()
    await hover()
    expect(screen.queryByTestId('other-crews-stub')).toBeNull()
    fireEvent.change(screen.getByTestId('member-search'), { target: { value: 'res' } })
    expect(screen.getByTestId('other-crews-stub')).toBeInTheDocument()
    fireEvent.change(screen.getByTestId('member-search'), { target: { value: '' } })
    fireEvent.click(screen.getByTestId('member-roster-hide'))
    expect(screen.getByTestId('other-crews-stub')).toBeInTheDocument()
  })

  it('the card is as tall as its rows and the add rows, without what is folded away', async () => {
    await openChat()
    const card = roster()
    const list = card.querySelector('ul')!
    Object.defineProperty(list, 'offsetParent', { value: card })
    Object.defineProperties(list.lastElementChild!, { offsetTop: { value: 75 }, offsetHeight: { value: 30 } })
    Object.defineProperty(card.querySelector('[data-roster-part="compact"] > *')!, 'scrollHeight', { value: 90 })
    Object.defineProperty(within(card).getByTestId('member-count').closest('[data-roster-part="full"]')!, 'offsetHeight', { value: 42 })
    await hover()
    expect(card.style.getPropertyValue('--roster-need-h')).toBe('163px')
  })
})
