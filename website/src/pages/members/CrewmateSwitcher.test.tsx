import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent, within, waitFor, act } from '@testing-library/react'
import { HOVER_CLOSE_MS, HOVER_OPEN_MS } from '../../hooks/useHoverIntent'
import type { MemberRosterRow } from '../../api/client'
import type { MemberSignals } from './rosterFilter'
import { installInitialResizeObserver } from '../../test/initialResizeObserver'

/* The crewmate switcher (crewmate-panel IA): the roster column folded into one
 * header chip. Closed it stacks the first faces and a chevron, the roster's
 * name sliding in on hover; open it is a searchable list of every crewmate
 * with the current one marked, and a "New crewmate" footer. It only REPORTS a
 * pick — the page owns the URL — so these cases pin the chip's reading, the
 * search, the pick, and the create door — and, since the folded roster is the
 * desktop norm, the live signals the column used to carry: each row's working
 * / needs-you / unread cue, the chip's own needs-you dot for a crewmate other
 * than the open one, and `CrewmateUnreadColumn` (issue #19045) -- the page
 * draws it under the chip: one pill per unread crewmate, capped, each opening
 * that thread, the "+N" pill asking the page to open the chip's list.
 */

vi.mock('../../components/CrewStateAvatar', () => ({
  default: ({ seed }: { seed: string }) => <span data-testid="avatar-stub">{seed}</span>,
}))
// The import dialog reads the card store; its own suite covers it.
vi.mock('./CrewmateImportDialog', () => ({
  default: () => <div data-testid="import-dialog-stub" />,
}))

// The bot messaging rows read the gateway's config through React Query; their own
// view covers them, and bot messaging is off here.
vi.mock('./botMessaging/BotMessagingRosterChannels', () => ({ SwitcherChannelRows: () => null, RosterChannelRows: () => null }))
// No channel is open here; the real hook asks the owner check, which needs a QueryClient.
vi.mock('./botMessaging/useBotMessaging', async (orig) => ({ ...(await orig<typeof import('./botMessaging/useBotMessaging')>()), useOpenChannel: () => null }))
// A guide view the tests can set: null is "no guide on this tab".
const guideState = vi.hoisted(() => ({ view: null as unknown }))
vi.mock('../../guide/GuideContext', async (orig) => ({
  ...(await orig<typeof import('../../guide/GuideContext')>()),
  useGuide: () => (guideState.view ? { view: guideState.view } : null),
}))
import CrewmateSwitcher, { CrewmateUnreadColumn, unreadOthers } from './CrewmateSwitcher'

const row = (name: string, overrides: Partial<MemberRosterRow> = {}): MemberRosterRow => ({
  name, slug: name.toLowerCase().replace(/\s+/g, '-'), bound: true, slot_key: `member-${name}`, running: false,
  kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', model: '',
  ...overrides,
} as MemberRosterRow)

const MEMBERS = [
  row('oncall', { kiro_agent: 'kirocrew-oncall' }),
  row('scribe', { running: true }),
  row('Radar One', { display_name: 'Radar One', kiro_agent: 'radar-template', last_message: 'Swept the board' } as Partial<MemberRosterRow>),
  row('fixer'),
]

function setup(props: Partial<Parameters<typeof CrewmateSwitcher>[0]> = {}) {
  const onPick = vi.fn()
  const onCreate = vi.fn()
  render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={onPick} onCreate={onCreate} {...props} />)
  return { onPick, onCreate }
}

const chip = () => screen.getByTestId('crewmate-switcher')
const open = async () => {
  fireEvent.click(chip())
  return await screen.findByTestId('crewmate-switcher-list')
}
const options = (list: HTMLElement) => within(list).getAllByRole('option')

describe('CrewmateSwitcher closed chip', () => {
  it('stacks the OTHER mates\' faces in roster order; no count, the roster word folded until hover', () => {
    setup()
    const faces = within(chip()).getAllByTestId('avatar-stub').map((f) => f.textContent)
    // Three faces at most, none of them the open crewmate: the identity pill
    // beside the chip already shows that face, and a copy here read as a
    // duplicate rather than as "the rest of the crew".
    expect(faces).toEqual(['oncall', 'Radar One', 'fixer'])
    // No roster count: how big the crew is was not what a reader came to
    // this corner for (issue #19045).
    expect(screen.queryByTestId('crewmate-switcher-count')).toBeNull()
    // The roster word is in the DOM but folded to a zero-width column at
    // rest; it slides open on hover, focus or while the list is open. The
    // button is named by aria-label, so the fold changes nothing spoken.
    const label = screen.getByTestId('crewmate-switcher-label')
    expect(label).toHaveTextContent('Bots')
    expect(label.className).toContain('grid-cols-[0fr]')
    expect(label.className).toContain('group-hover:grid-cols-[1fr]')
    expect(label.className).toContain('group-focus-visible:grid-cols-[1fr]')
    expect(label.className).toContain('group-data-[state=open]:grid-cols-[1fr]')
    expect(label.className).toContain('motion-reduce:transition-none')
    expect((label.firstElementChild as HTMLElement).className).toContain('overflow-hidden')
    expect(chip()).toHaveAccessibleName('Bots')
    expect(chip()).toHaveAttribute('title', 'Switch bot')
    expect(chip()).toHaveAttribute('aria-expanded', 'false')
  })

  it('falls back to the open mate\'s own face when it is the whole roster', () => {
    setup({ members: [MEMBERS[1]] })
    const faces = within(chip()).getAllByTestId('avatar-stub').map((f) => f.textContent)
    expect(faces).toEqual(['scribe'])
  })

  // The first Mate's entrance (#23207): while Mate's face is centre stage the
  // folded roster is the only roster on screen, so its stack holds Mate's
  // face unpainted, box kept, exactly as the pill's slot and a roster row do.
  it('holds the face of the mate on stage unpainted, keeping its place in the stack', () => {
    setup({ members: [MEMBERS[1]], faceOnStageFor: 'scribe' })
    const face = within(chip()).getByTestId('crewmate-switcher-face')
    expect(face).toHaveAttribute('data-entrance-empty', '')
    expect(face).toHaveStyle({ visibility: 'hidden' })
    expect(within(face).getByTestId('avatar-stub')).toHaveTextContent('scribe')
  })

  it('leaves every face painted when no mate is on stage', () => {
    setup()
    for (const face of within(chip()).getAllByTestId('crewmate-switcher-face')) {
      expect(face).not.toHaveAttribute('data-entrance-empty')
      expect(face).not.toHaveStyle({ visibility: 'hidden' })
    }
  })
})

describe('CrewmateSwitcher roster action', () => {
  // With `onShowRoster` a click opens the roster, so the list opens from the keyboard.
  const openByKey = async () => {
    fireEvent.keyDown(chip(), { key: 'ArrowDown' })
    return await screen.findByTestId('crewmate-switcher-list')
  }

  it('offers to show the full roster and closes the list on pick', async () => {
    const onShowRoster = vi.fn()
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={onShowRoster} />)
    const list = await openByKey()
    const action = within(list).getByTestId('crewmate-switcher-roster')
    expect(action).toHaveTextContent('Show the full roster')
    fireEvent.click(action)
    expect(onShowRoster).toHaveBeenCalledTimes(1)
    // Picking the action closes the list, like every other footer action.
    await waitFor(() => expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull())
  })

  it('draws no roster action when the page passes no handler', async () => {
    setup()
    const list = await open()
    expect(within(list).queryByTestId('crewmate-switcher-roster')).toBeNull()
  })

  it('a click on the chip opens the roster, not the list (issue #56353)', async () => {
    const onShowRoster = vi.fn()
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={onShowRoster} />)
    fireEvent.click(chip())
    expect(onShowRoster).toHaveBeenCalledTimes(1)
    await act(async () => {})
    expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull()
  })

  it('hovering the chip shows the list without taking focus; leaving closes it', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={vi.fn()} />)
    fireEvent.mouseEnter(chip())
    await act(async () => { vi.advanceTimersByTime(HOVER_OPEN_MS) })
    const list = screen.getByTestId('crewmate-switcher-list')
    expect(options(list).length).toBeGreaterThan(0)
    expect(screen.getByTestId('crewmate-switcher-search')).not.toHaveFocus()
    fireEvent.mouseLeave(chip())
    await act(async () => { vi.advanceTimersByTime(HOVER_CLOSE_MS) })
    expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull()
  })

  it('tabbing onto the chip shows the list without moving focus', async () => {
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={vi.fn()} />)
    chip().focus()
    fireEvent.keyUp(chip(), { key: 'Tab' })
    expect(await screen.findByTestId('crewmate-switcher-list')).toBeInTheDocument()
    expect(chip()).toHaveFocus()
  })

  it('ArrowDown moves focus into a list that Tab already showed', async () => {
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={vi.fn()} />)
    chip().focus()
    fireEvent.keyUp(chip(), { key: 'Tab' })
    await screen.findByTestId('crewmate-switcher-list')
    expect(chip()).toHaveFocus()
    fireEvent.keyDown(chip(), { key: 'ArrowDown' })
    await waitFor(() => expect(screen.getByTestId('crewmate-switcher-search')).toHaveFocus())
  })

  it('a click with no list up does not stop a later list handing focus back on Escape', async () => {
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={vi.fn()} />)
    fireEvent.click(chip())
    await openByKey()
    await waitFor(() => expect(screen.getByTestId('crewmate-switcher-search')).toHaveFocus())
    fireEvent.keyDown(screen.getByTestId('crewmate-switcher-search'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull())
    await waitFor(() => expect(chip()).toHaveFocus())
  })

  it('while a guide step waits for this list, a click opens the list, not the roster', async () => {
    guideState.view = { ownedHere: true, step: { complete: { kind: 'reach', targets: [], scope: 'menu:members.switcher' } } }
    onTestFinished(() => { guideState.view = null })
    const onShowRoster = vi.fn()
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={onShowRoster} />)
    fireEvent.click(chip())
    expect(await screen.findByTestId('crewmate-switcher-list')).toBeInTheDocument()
    expect(onShowRoster).not.toHaveBeenCalled()
  })

  it('during that guide step, hover shows nothing: only the press opens the list', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers(); guideState.view = null })
    guideState.view = { ownedHere: true, step: { complete: { kind: 'reach', targets: [], scope: 'menu:members.switcher' } } }
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={vi.fn()} />)
    fireEvent.mouseEnter(chip())
    await act(async () => { vi.advanceTimersByTime(HOVER_OPEN_MS) })
    expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull()
    fireEvent.click(chip())
    await act(async () => { vi.advanceTimersByTime(HOVER_CLOSE_MS) })
    expect(screen.getByTestId('crewmate-switcher-list')).toBeInTheDocument()
  })

  it('without a roster to open, a press on a Tab-shown list holds it and focuses its search', async () => {
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} />)
    chip().focus()
    fireEvent.keyUp(chip(), { key: 'Tab' })
    await screen.findByTestId('crewmate-switcher-list')
    fireEvent.click(chip())
    await waitFor(() => expect(screen.getByTestId('crewmate-switcher-search')).toHaveFocus())
    expect(screen.getByTestId('crewmate-switcher-list')).toBeInTheDocument()
  })

  it('opening the roster from the chip forgets the search typed in the list', async () => {
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={vi.fn()} />)
    await openByKey()
    fireEvent.change(screen.getByTestId('crewmate-switcher-search'), { target: { value: 'zzz' } })
    fireEvent.click(chip())
    await waitFor(() => expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull())
    await openByKey()
    expect(screen.getByTestId('crewmate-switcher-search')).toHaveValue('')
  })

  it('ArrowDown opens the list with focus in its search', async () => {
    render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} onShowRoster={vi.fn()} />)
    await openByKey()
    await waitFor(() => expect(screen.getByTestId('crewmate-switcher-search')).toHaveFocus())
  })
})

describe('CrewmateSwitcher open list', () => {
  it('lists every mate, the open one pinned first and selected, the rest in roster order', async () => {
    setup()
    const list = await open()
    expect(chip()).toHaveAttribute('aria-expanded', 'true')
    const opts = options(list)
    expect(opts.map((o) => within(o).getByTestId('avatar-stub').textContent)).toEqual(['scribe', 'oncall', 'Radar One', 'fixer'])
    expect(opts.map((o) => o.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false', 'false'])
    expect(opts[0]).toHaveAttribute('data-active', 'true')
    // The second line is the roster row's: the last-message preview, never the
    // agent template or a Working word (presence rides the avatar dot).
    expect(opts[2]).toHaveTextContent('Swept the board')
    expect(opts[1]).not.toHaveTextContent('kirocrew-oncall')
    // Working is spoken, not shown: the dot carries it visibly.
    expect(within(opts[0]).getByTestId('crewmate-switcher-row-working-label')).toHaveClass('sr-only')
    expect(opts[0]).toHaveAccessibleName(/scribe.*Working/)
  })

  it('filters by display name, slug-ish name, and agent template; says when nothing matches', async () => {
    setup()
    const list = await open()
    const search = screen.getByTestId('crewmate-switcher-search')
    // Same words as the roster column's search over the same roster (#24448).
    expect(search).toHaveAccessibleName('Search bots…')
    expect(search).toHaveAttribute('placeholder', 'Search bots…')

    fireEvent.change(search, { target: { value: 'radar' } })
    // Matches the display name AND the agent template ("radar-template").
    expect(options(list).map((o) => within(o).getByTestId('avatar-stub').textContent)).toEqual(['Radar One'])

    fireEvent.change(search, { target: { value: 'FIX' } })
    expect(options(list).map((o) => within(o).getByTestId('avatar-stub').textContent)).toEqual(['fixer'])

    fireEvent.change(search, { target: { value: 'nobody' } })
    expect(within(list).queryAllByRole('option')).toHaveLength(0)
    expect(screen.getByTestId('crewmate-switcher-empty')).toHaveTextContent('No bot matches')
    // The create door is still offered under an empty result.
    expect(screen.getByTestId('crewmate-switcher-create')).toBeInTheDocument()
  })

  it('runs the column\'s hide rule: an unchatted app row is neither listed nor counted, and the search still reaches it', async () => {
    // `has_dm_message: false` + `dashboard_created: false` is exactly what the
    // column hides -- a row created by sync or an app that nobody has chatted
    // with. The chip used to list it, so the two disagreed about the crew.
    const hidden = row('ghostwriter', { kiro_agent: 'kirocrew-ghost', has_dm_message: false, dashboard_created: false } as Partial<MemberRosterRow>)
    setup({ members: [...MEMBERS, hidden] })
    const list = await open()
    expect(options(list).map((o) => within(o).getByTestId('avatar-stub').textContent)).toEqual(['scribe', 'oncall', 'Radar One', 'fixer'])

    fireEvent.change(screen.getByTestId('crewmate-switcher-search'), { target: { value: 'ghost' } })
    expect(options(list).map((o) => within(o).getByTestId('avatar-stub').textContent)).toEqual(['ghostwriter'])
  })

  it('keeps the OPEN mate listed even when the hide rule would drop it', async () => {
    const hidden = row('ghostwriter', { has_dm_message: false, dashboard_created: false } as Partial<MemberRosterRow>)
    setup({ members: [...MEMBERS, hidden], activeName: 'ghostwriter' })
    const list = await open()
    const opts = options(list)
    // Listed AND pinned first, like any open crewmate.
    expect(opts.map((o) => within(o).getByTestId('avatar-stub').textContent)).toEqual(['ghostwriter', 'oncall', 'scribe', 'Radar One', 'fixer'])
    expect(opts[0]).toHaveAttribute('aria-selected', 'true')
  })

  it('reports a pick by name and closes; picking the current mate reports nothing', async () => {
    const { onPick } = setup()
    let list = await open()
    fireEvent.click(options(list)[0]) // scribe, already open (pinned first)
    expect(onPick).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull())

    list = await open()
    fireEvent.click(options(list)[3])
    expect(onPick).toHaveBeenCalledWith('fixer')
    await waitFor(() => expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull())
    expect(chip()).toHaveAttribute('aria-expanded', 'false')
  })

  it('forgets the search when the list closes and reopens', async () => {
    setup()
    let list = await open()
    fireEvent.change(screen.getByTestId('crewmate-switcher-search'), { target: { value: 'fix' } })
    expect(options(list)).toHaveLength(1)
    fireEvent.click(options(list)[0])
    await waitFor(() => expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull())
    list = await open()
    expect(screen.getByTestId('crewmate-switcher-search')).toHaveValue('')
    expect(options(list)).toHaveLength(4)
  })

  it('the New mate footer opens the create dialog and closes the list', async () => {
    const { onCreate, onPick } = setup()
    await open()
    fireEvent.click(screen.getByTestId('crewmate-switcher-create'))
    expect(onCreate).toHaveBeenCalledTimes(1)
    expect(onPick).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull())
  })

  it('offers no create door while creation is held', async () => {
    setup({ onCreate: undefined })
    await open()
    expect(screen.queryByTestId('crewmate-switcher-create')).toBeNull()
    expect(screen.queryByTestId('crewmate-switcher-import')).toBeNull()
  })

  it('Import from file sits under New mate and opens the import dialog', async () => {
    const { onCreate } = setup()
    const list = await open()
    const items = within(list).getAllByRole('button').map(b => b.getAttribute('data-testid'))
    expect(items.indexOf('crewmate-switcher-import')).toBe(items.indexOf('crewmate-switcher-create') + 1)
    expect(screen.queryByTestId('import-dialog-stub')).toBeNull()
    fireEvent.click(screen.getByTestId('crewmate-switcher-import'))
    expect(await screen.findByTestId('import-dialog-stub')).toBeTruthy()
    expect(onCreate).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull())
  })
})

// Issue #30935: the folded roster carries the column's star, through the
// page's own toggle, so starring works without opening the full roster.
describe('CrewmateSwitcher star', () => {
  it('draws no star when the page passes no toggle', async () => {
    setup()
    const list = await open()
    expect(within(list).queryByTestId('crewmate-switcher-star-fixer')).toBeNull()
  })

  it('stars a row through the page toggle, without picking it or closing the list', async () => {
    const onToggleStar = vi.fn()
    const { onPick } = setup({ onToggleStar, members: [MEMBERS[1], row('fixer', { starred: true })] })
    const list = await open()
    const scribeStar = within(list).getByTestId('crewmate-switcher-star-scribe')
    expect(scribeStar).toHaveAccessibleName('Star scribe')
    expect(scribeStar).toHaveAttribute('aria-pressed', 'false')
    // The star is the row button's sibling, never inside the option.
    expect(within(list).getAllByRole('option')[0]).not.toContainElement(scribeStar)
    const fixerStar = within(list).getByTestId('crewmate-switcher-star-fixer')
    expect(fixerStar).toHaveAccessibleName('Unstar fixer')
    expect(fixerStar).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(fixerStar)
    expect(onToggleStar).toHaveBeenCalledTimes(1)
    expect(onToggleStar.mock.calls[0][0].name).toBe('fixer')
    expect(onPick).not.toHaveBeenCalled()
    expect(screen.getByTestId('crewmate-switcher-list')).toBeInTheDocument()
  })

  it('holds the star while its write is in flight', async () => {
    setup({ onToggleStar: vi.fn(), starPending: new Set(['fixer']) })
    const list = await open()
    // Held with aria-disabled, so a focused star keeps its focus.
    expect(within(list).getByTestId('crewmate-switcher-star-fixer')).toHaveAttribute('aria-disabled', 'true')
    expect(within(list).getByTestId('crewmate-switcher-star-oncall')).not.toHaveAttribute('aria-disabled')
  })
})

const QUIET: MemberSignals = { running: false, needsYou: false, unread: false, patrolling: false, goal: false }
/** The page's resolver, as a map by name: anyone not listed is quiet. */
const signalsBy = (by: Record<string, Partial<MemberSignals>>) => (m: MemberRosterRow): MemberSignals => ({ ...QUIET, ...by[m.name] })

describe('CrewmateSwitcher live signals', () => {
  it('each row carries the roster cues — presence while working, a named needs-you dot, a named unread dot', async () => {
    setup({ signals: signalsBy({ oncall: { needsYou: true }, scribe: { running: true }, fixer: { unread: true } }) })
    const list = await open()
    // scribe is the open crewmate, so it is pinned first.
    const [scribe, oncall, radar, fixer] = options(list)

    // Needs-you: a warn dot on the right edge, spoken in the row's name, with
    // the state WRITTEN beside it — colour alone is not a state a reader can be
    // sure of. The word is decorative (the named dot already carries the fuller
    // sentence), so the name says it once.
    expect(within(oncall).getByTestId('crewmate-switcher-row-needs-you-dot')).toHaveAccessibleName('Needs your approval or answer')
    expect(within(oncall).getByTestId('crewmate-switcher-row-needs-you')).toHaveTextContent('Needs you')
    expect(oncall).toHaveAccessibleName(/oncall.*Needs your approval or answer/)
    expect(oncall).not.toHaveAccessibleName(/Needs you\b.*Needs you/)
    expect(within(oncall).queryByTestId('crewmate-switcher-row-unread-dot')).toBeNull()
    expect(within(oncall).queryByTestId('crewmate-switcher-row-presence-dot')).toBeNull()

    // Working: the presence dot on the face, the word for the screen reader
    // only (the dot is aria-hidden), no right-edge marker.
    expect(within(scribe).getByTestId('crewmate-switcher-row-presence-dot')).toBeInTheDocument()
    expect(within(scribe).getByTestId('crewmate-switcher-row-working-label')).toHaveClass('sr-only')
    expect(scribe).toHaveAccessibleName(/scribe.*Working/)
    expect(within(scribe).queryByTestId('crewmate-switcher-row-needs-you-dot')).toBeNull()

    // Unread: the named status dot, as on the roster row.
    expect(within(fixer).getByTestId('crewmate-switcher-row-unread-dot')).toHaveAccessibleName('Unread message')
    expect(fixer).toHaveAccessibleName(/fixer.*Unread message/)
    expect(fixer).not.toHaveAccessibleName(/Unread.*Unread/)

    // A quiet crewmate shows no marker at all — idle is the resting state.
    expect(within(radar).queryByTestId('crewmate-switcher-row-presence-dot')).toBeNull()
    expect(within(radar).queryByTestId('crewmate-switcher-row-needs-you-dot')).toBeNull()
    expect(within(radar).queryByTestId('crewmate-switcher-row-unread-dot')).toBeNull()
    expect(within(radar).queryByTestId('crewmate-switcher-row-goal-mark')).toBeNull()
    expect(within(radar).queryByTestId('crewmate-switcher-row-loop-label')).toBeNull()
  })

  it('the face wrapper is a flex box, so no text line box grows it below the face and pulls it off the text centre', async () => {
    // jsdom has no layout, so this pins the structure Chromium measured: a
    // BLOCK wrapper around the inline-flex avatar opened a line box whose
    // strut descent made the box 38.7px for a 32px face, and the row's
    // `items-center` then left the face 3.3px above the name + status block.
    setup({ signals: signalsBy({ scribe: { running: true } }) })
    const list = await open()
    for (const option of options(list)) {
      const face = within(option).getByTestId('crewmate-switcher-row-face')
      expect(face).toHaveClass('flex')
      expect(face.firstElementChild).toHaveClass('inline-flex')
    }
  })

  it('a row parked on you AND unread shows both markers, needs-you first', async () => {
    setup({ signals: signalsBy({ fixer: { needsYou: true, unread: true } }) })
    const list = await open()
    const fixer = options(list)[3]
    const marks = within(fixer).getAllByRole('img').map((el) => el.getAttribute('data-testid'))
    expect(marks).toEqual(['crewmate-switcher-row-needs-you-dot', 'crewmate-switcher-row-unread-dot'])
  })

  it('a read row keeps the unread dot’s box, so the preview width does not change when the dot comes and goes', async () => {
    // jsdom has no layout, so this pins the structure: a read row holds an
    // empty, hidden box with the dot's size classes in the dot's place.
    setup({ signals: signalsBy({ fixer: { unread: true } }) })
    const list = await open()
    const [, , radar, fixer] = options(list)
    const space = within(radar).getByTestId('crewmate-switcher-row-unread-space')
    expect(space).toHaveAttribute('aria-hidden', 'true')
    expect(space).toBeEmptyDOMElement()
    const dot = within(fixer).getByTestId('crewmate-switcher-row-unread-dot')
    for (const cls of ['w-2', 'h-2', 'shrink-0']) {
      expect(space).toHaveClass(cls)
      expect(dot).toHaveClass(cls)
    }
    expect(within(fixer).queryByTestId('crewmate-switcher-row-unread-space')).toBeNull()
    expect(radar).not.toHaveAccessibleName(/Unread/)
  })

  it('a mate with a goal carries the named goal mark on its name line; on watch is spoken, not written', async () => {
    setup({ signals: signalsBy({ oncall: { goal: true, patrolling: true }, fixer: { goal: true } }) })
    const list = await open()
    const [, oncall, radar, fixer] = options(list)
    expect(within(oncall).getByTestId('crewmate-switcher-row-goal-mark')).toHaveAccessibleName('Has a goal')
    expect(within(fixer).getByTestId('crewmate-switcher-row-goal-mark')).toHaveAccessibleName('Has a goal')
    expect(within(radar).queryByTestId('crewmate-switcher-row-goal-mark')).toBeNull()
    // The on-watch word is for the screen reader only; the ring on the face is the visible mark.
    expect(within(oncall).getByTestId('crewmate-switcher-row-loop-label')).toHaveClass('sr-only')
    expect(oncall).toHaveAccessibleName(/oncall.*Has a goal.*On watch/)
    expect(within(oncall).getByTestId('crewmate-switcher-row-loop-indicator')).toBeInTheDocument()
    expect(within(fixer).queryByTestId('crewmate-switcher-row-loop-indicator')).toBeNull()
  })

  it('the row signals come from the resolver, not the roster row: a stale running flag defers to it', async () => {
    // The roster row says scribe is running; the live resolver says it is not.
    setup({ signals: signalsBy({}) })
    const list = await open()
    const scribe = options(list)[0]
    expect(within(scribe).queryByTestId('crewmate-switcher-row-presence-dot')).toBeNull()
    expect(within(scribe).queryByTestId('crewmate-switcher-row-working-label')).toBeNull()
  })

  it('without a resolver a row falls back to its own running flag', async () => {
    setup()
    const list = await open()
    expect(within(options(list)[0]).getByTestId('crewmate-switcher-row-presence-dot')).toBeInTheDocument()
    expect(chip()).toHaveAccessibleName('Bots')
    expect(screen.queryByTestId('crewmate-switcher-needs-you')).toBeNull()
  })

  it('the closed chip shows a needs-you dot, and says so, only when a mate OTHER than the open one needs you', () => {
    const { unmount } = render(
      <CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} signals={signalsBy({ oncall: { needsYou: true } })} />,
    )
    expect(screen.getByTestId('crewmate-switcher-needs-you')).toBeInTheDocument()
    expect(chip()).toHaveAttribute('data-needs-you', 'true')
    expect(chip()).toHaveAccessibleName('Bots, Needs your approval or answer')
    unmount()

    // Only the OPEN crewmate needs you: its thread is on screen, so the chip
    // stays quiet.
    render(
      <CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} signals={signalsBy({ scribe: { needsYou: true } })} />,
    )
    expect(screen.queryByTestId('crewmate-switcher-needs-you')).toBeNull()
    expect(chip()).not.toHaveAttribute('data-needs-you')
    expect(chip()).toHaveAccessibleName('Bots')
  })

  it('working and unread elsewhere do not light the chip — only needs-you does', () => {
    render(
      <CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} signals={signalsBy({ oncall: { running: true, unread: true } })} />,
    )
    expect(screen.queryByTestId('crewmate-switcher-needs-you')).toBeNull()
    expect(chip()).toHaveAccessibleName('Bots')
  })
})

describe('CrewmateSwitcher opens on an outside request', () => {
  it('a bumped openRequest opens the list; the mount value does not', async () => {
    const { rerender } = render(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} openRequest={3} />)
    expect(screen.queryByTestId('crewmate-switcher-list')).toBeNull()
    rerender(<CrewmateSwitcher members={MEMBERS} activeName="scribe" onPick={vi.fn()} openRequest={4} />)
    expect(await screen.findByTestId('crewmate-switcher-list')).toBeInTheDocument()
  })
})

describe('CrewmateSwitcher list scroll cue', () => {
  // The listbox caps its height and the scrollbar shows only while scrolling,
  // so the bottom mask fade is the one cue at rest that more rows sit below. jsdom does no layout: the scroller's geometry is stubbed on the
  // prototype, keyed by test id, and `scrollTop` is set on the node itself.
  const MASK_CLASS = '[mask-image:'
  const LIST = 'crewmate-switcher-listbox'
  const proto = HTMLElement.prototype
  const saved = {
    scrollHeight: Object.getOwnPropertyDescriptor(proto, 'scrollHeight'),
    clientHeight: Object.getOwnPropertyDescriptor(proto, 'clientHeight'),
  }
  let hiddenBelow = 0

  beforeEach(() => {
    hiddenBelow = 0
    // The list's edges are first measured on the observer's first delivery.
    installInitialResizeObserver()
    Object.defineProperty(proto, 'clientHeight', { configurable: true, get() { return 200 } })
    Object.defineProperty(proto, 'scrollHeight', {
      configurable: true,
      get(this: HTMLElement) { return this.dataset.testid === LIST ? 200 + hiddenBelow : 200 },
    })
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    for (const [k, d] of Object.entries(saved)) {
      if (d) Object.defineProperty(proto, k, d)
      else delete (proto as unknown as Record<string, unknown>)[k]
    }
  })

  const manyMembers = Array.from({ length: 12 }, (_, i) => row(`mate${i}`))

  it('fades the bottom while rows sit below the fold', async () => {
    hiddenBelow = 160
    setup({ members: manyMembers, activeName: 'mate0' })
    await open()
    const list = screen.getByTestId(LIST)
    await waitFor(() => expect(list.className).toContain(MASK_CLASS))
    // The cue is paint only: the listbox and its options read the same.
    expect(list).toHaveAttribute('role', 'listbox')
    expect(options(list)).toHaveLength(12)
  })

  it('shows no fade when the list fits', async () => {
    setup({ members: manyMembers, activeName: 'mate0' })
    await open()
    const list = screen.getByTestId(LIST)
    expect(list.className).not.toContain(MASK_CLASS)
  })

  it('lifts the fade once the list is scrolled to the bottom', async () => {
    hiddenBelow = 160
    setup({ members: manyMembers, activeName: 'mate0' })
    await open()
    const list = screen.getByTestId(LIST)
    await waitFor(() => expect(list.className).toContain(MASK_CLASS))
    list.scrollTop = 160
    fireEvent.scroll(list)
    await waitFor(() => expect(list.className).not.toContain(MASK_CLASS))
  })

  it('drops the fade when a search leaves only rows that fit', async () => {
    hiddenBelow = 160
    setup({ members: manyMembers, activeName: 'mate0' })
    await open()
    const list = screen.getByTestId(LIST)
    await waitFor(() => expect(list.className).toContain(MASK_CLASS))
    // The filtered list fits; the box did not resize, so only the remeasure
    // on the row change can clear the cue.
    hiddenBelow = 0
    fireEvent.change(screen.getByTestId('crewmate-switcher-search'), { target: { value: 'mate1' } })
    await waitFor(() => expect(list.className).not.toContain(MASK_CLASS))
  })
})

describe('CrewmateUnreadColumn', () => {
  it('unreadOthers lists the rows the unread column draws', () => {
    const signals = signalsBy({ scribe: { unread: true }, fixer: { unread: true }, oncall: { unread: true } })
    const rows = unreadOthers(MEMBERS, 'scribe', signals)
    expect(rows.map((m) => m.name)).toEqual(['oncall', 'fixer'])
    render(<CrewmateUnreadColumn members={MEMBERS} activeName="scribe" onPick={vi.fn()} onMore={vi.fn()} signals={signals} />)
    expect(screen.getByTestId('crewmate-switcher-unread-column')).toHaveAttribute('data-count', String(rows.length))
  })

  it('unreadOthers lists nothing when no signals are given', () => {
    expect(unreadOthers(MEMBERS, 'scribe')).toEqual([])
  })

  const pills = () => screen.queryAllByTestId('crewmate-switcher-unread-pill')
  const column = (props: Partial<Parameters<typeof CrewmateUnreadColumn>[0]> = {}) => {
    const onPick = vi.fn()
    const onMore = vi.fn()
    const view = render(<CrewmateUnreadColumn members={MEMBERS} activeName="scribe" onPick={onPick} onMore={onMore} {...props} />)
    return { onPick, onMore, ...view }
  }

  it('one named pill per unread mate other than the open one, in roster order; a click picks it', () => {
    const { onPick } = column({ signals: signalsBy({ fixer: { unread: true }, oncall: { unread: true } }) })
    expect(screen.getByTestId('crewmate-switcher-unread-column')).toHaveAttribute('data-count', '2')
    expect(pills().map((p) => p.getAttribute('data-member'))).toEqual(['oncall', 'fixer'])
    // The pill IS the unread signal, so its name says who and why.
    expect(pills()[0]).toHaveAccessibleName('oncall, Unread message')
    expect(pills()[0]).toHaveAttribute('title', 'Unread message')
    expect(pills()[0]).toHaveTextContent('oncall')
    fireEvent.click(pills()[1])
    expect(onPick).toHaveBeenCalledWith('fixer')
    // No "+N" pill: every unread crewmate got its own.
    expect(screen.queryByTestId('crewmate-switcher-unread-more')).toBeNull()
  })

  it('draws nothing when nothing is unread, nor for the OPEN mate alone', () => {
    const { unmount } = column()
    expect(pills()).toHaveLength(0)
    expect(screen.getByTestId('crewmate-switcher-unread-column')).toHaveAttribute('data-count', '0')
    unmount()
    // The open crewmate's thread is on screen: its unread is being read.
    column({ signals: signalsBy({ scribe: { unread: true } }) })
    expect(pills()).toHaveLength(0)
  })

  it('a hidden row (the column\'s hide rule) gets no pill even when unread', () => {
    const hidden = row('ghostwriter', { has_dm_message: false, dashboard_created: false } as Partial<MemberRosterRow>)
    column({ members: [...MEMBERS, hidden], signals: signalsBy({ ghostwriter: { unread: true } }) })
    expect(pills()).toHaveLength(0)
  })

  it('past four pills the rest fold into one "+N" pill that asks for the list', () => {
    const many = ['a', 'b', 'c', 'd', 'e', 'f'].map((n) => row(n))
    const unread = Object.fromEntries(many.map((m) => [m.name, { unread: true }]))
    const { onMore } = column({ members: [MEMBERS[1], ...many], signals: signalsBy(unread) })
    expect(pills().map((p) => p.getAttribute('data-member'))).toEqual(['a', 'b', 'c', 'd'])
    const more = screen.getByTestId('crewmate-switcher-unread-more')
    expect(more).toHaveTextContent('+2 more')
    fireEvent.click(more)
    expect(onMore).toHaveBeenCalledTimes(1)
  })

  it('each pill sits in its own animated row, so it grows in and shrinks out', () => {
    column({ signals: signalsBy({ fixer: { unread: true } }) })
    const rows = screen.getAllByTestId('crewmate-switcher-unread-row')
    expect(rows).toHaveLength(1)
    // The row clips its content while its height animates; the gap above the
    // pill rides inside the row so it animates with it. The clip box is padded
    // by the focus ring's reach (and pulled back by a matching negative
    // margin), so a keyboard focus ring on the pill is not cut off.
    expect(rows[0].className).toContain('overflow-hidden')
    expect(rows[0].className).toContain('px-[3px]')
    expect(rows[0].className).toContain('-mx-[3px]')
    expect(pills()[0].className).toContain('mt-1.5')
  })
})

describe('CrewmateSwitcher focus ring', () => {
  it('draws each row\'s focus ring inside the row, where the scrolling list cannot clip it', async () => {
    setup()
    const list = await open()
    // The rows sit in the scrolling listbox, which clips anything drawn past them.
    expect(screen.getByTestId('crewmate-switcher-listbox').className).toContain('overflow-y-auto')
    for (const o of options(list)) expect(o).toHaveClass('focus-visible:outline-offset-[-2px]')
  })
})
