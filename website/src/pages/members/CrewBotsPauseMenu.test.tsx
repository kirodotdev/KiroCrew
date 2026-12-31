/**
 * The Bots page count line's Pause bots… / Resume bots… menu: shown to the owner
 * only, its checklist built from a fresh roster read of the listed Bots, and a
 * run of the profile card's own calls one Bot at a time, whose result names each
 * Bot by outcome. The dialog cannot be closed while the run goes.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api, type MemberRosterRow } from '../../api/client'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'
import { crewWorkersQueryKey } from '../chat/command-center/CrewWorkerList'
import CrewBotsPauseMenu from './CrewBotsPauseMenu'

const bot = (name: string, extra: Partial<MemberRosterRow> = {}): MemberRosterRow =>
  ({ name, slug: name.toLowerCase(), slot_key: `member-${name.toLowerCase()}`, running: false, ...extra })

function show(members: MemberRosterRow[]) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const invalidate = vi.spyOn(qc, 'invalidateQueries')
  const view = render(<QueryClientProvider client={qc}><CrewBotsPauseMenu members={members} /></QueryClientProvider>)
  const rerender = (next: MemberRosterRow[], hidden: boolean) =>
    view.rerender(<QueryClientProvider client={qc}><CrewBotsPauseMenu members={next} hidden={hidden} /></QueryClientProvider>)
  return { invalidate, qc, rerender }
}

async function openMenu() {
  const trigger = await screen.findByTestId('bots-pause-menu')
  act(() => { fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
  return screen.findByRole('menu')
}

async function openDialog(which: 'pause' | 'resume') {
  const menu = await openMenu()
  fireEvent.click(within(menu).getByTestId(which === 'pause' ? 'bots-pause-open' : 'bots-resume-open'))
  return screen.findByTestId('bots-pause-dialog')
}

const rowNames = (dialog: HTMLElement) =>
  within(dialog).queryAllByTestId(/^bots-pause-row-/).map(r => r.textContent)
const tick = (dialog: HTMLElement, slug: string) =>
  fireEvent.click(within(within(dialog).getByTestId(`bots-pause-row-${slug}`)).getByRole('checkbox'))

describe('CrewBotsPauseMenu', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    vi.spyOn(api, 'members').mockResolvedValue({ members: [bot('Ada'), bot('Ben')] } as Awaited<ReturnType<typeof api.members>>)
    vi.spyOn(api, 'memberThread').mockImplementation(async (slug: string) => ({ slug, member: slug[0].toUpperCase() + slug.slice(1), slot_key: `member-${slug}.s2` }))
    vi.spyOn(api, 'crewPause').mockResolvedValue({ ok: true, paused: true, stopped: [], not_stopped: [] })
    vi.spyOn(api, 'crewResume').mockResolvedValue({ ok: true, paused: false, resumed: {} })
  })

  it.each([
    ['while the owner check loads', () => new Promise<boolean>(() => {})],
    ['for a non-owner', () => Promise.resolve(false)],
    ['when the owner check failed', () => Promise.reject(new Error('down'))],
  ])('draws no trigger %s', async (_case, answer) => {
    vi.mocked(api.viewerOwnerOk).mockImplementation(answer)
    show([bot('Ada')])
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    // The owner check is the last read to answer; give it a turn to land.
    await act(async () => { await Promise.resolve() })
    expect(screen.queryByTestId('bots-pause-menu')).toBeNull()
  })

  it('draws the trigger for the owner only while a Bot is listed', async () => {
    show([])
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    await act(async () => { await Promise.resolve() })
    expect(screen.queryByTestId('bots-pause-menu')).toBeNull()
    show([bot('Ada')])
    const trigger = await screen.findByRole('button', { name: 'Pause or resume bots' })
    expect(trigger).toHaveTextContent('Pause or resume bots')
    // The name is the visible text: no aria-label over it, and the text is not screen-reader-only.
    expect(trigger).not.toHaveAttribute('aria-label')
    expect(within(trigger).getByText('Pause or resume bots')).not.toHaveClass('sr-only')
    expect(trigger).toBe(screen.getByTestId('bots-pause-menu'))
  })

  it.each([
    ['nothing is paused', [bot('Ada'), bot('Ben')], ['Pause bots…']],
    ['some are paused', [bot('Ada'), bot('Ben', { paused: true })], ['Pause bots…', 'Resume bots…']],
    ['every one is paused', [bot('Ada', { paused: true })], ['Resume bots…']],
  ])('offers each item only while a listed Bot is in its state: %s', async (_case, members, items) => {
    show(members)
    const menu = await openMenu()
    expect(within(menu).getAllByRole('menuitem').map(i => i.textContent)).toEqual(items)
  })

  it('lists the listed Bots in that state from a fresh roster read, nothing ticked', async () => {
    vi.mocked(api.members).mockResolvedValue({
      members: [bot('Ada'), bot('Ben', { paused: true }), bot('Cy'), bot('Dee')],
    } as Awaited<ReturnType<typeof api.members>>)
    // The page lists Ada, Ben and Dee; Cy is a Bot it does not list.
    show([bot('Ada'), bot('Ben'), bot('Dee')])
    const dialog = await openDialog('pause')
    expect(api.members).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(rowNames(dialog)).toEqual(['Ada', 'Dee']))
    expect(within(dialog).getAllByRole('checkbox').every(c => !(c as HTMLInputElement).checked)).toBe(true)
    expect(within(dialog).getByTestId('bots-pause-run')).toHaveTextContent('Pause 0 bots')
    expect(within(dialog).getByTestId('bots-pause-run')).toBeDisabled()
    expect(within(dialog).getByTestId('bots-pause-lines')).toHaveTextContent(
      "The ticked bots' current turns and running workers stop now. A turn waiting on you is left as it is."
      + 'Until you resume a bot, it starts no work on its own: messages wait, and its Heartbeat, check-ins and own schedules skip.'
      + 'Not held: a scheduled run already going, a schedule that runs several agents in turn, and chats that run these bots elsewhere.',
    )
  })

  it('lists the Bots and runs them in the page’s order, not the read’s', async () => {
    vi.mocked(api.members).mockResolvedValue({
      members: [bot('Bot'), bot('Ada'), bot('Ben'), bot('Cy')],
    } as Awaited<ReturnType<typeof api.members>>)
    show([bot('Ben'), bot('Ada'), bot('Bot'), bot('Cy')])
    const dialog = await openDialog('pause')
    await waitFor(() => expect(rowNames(dialog)).toEqual(['Ben', 'Ada', 'Bot', 'Cy']))
    fireEvent.click(within(dialog).getByTestId('bots-pause-select-all'))
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    await within(dialog).findByTestId('bots-pause-result-done')
    expect(vi.mocked(api.memberThread).mock.calls.map(c => c[0])).toEqual(['ben', 'ada', 'bot', 'cy'])
    expect(vi.mocked(api.crewPause).mock.calls.map(c => c[0])).toEqual(['member-ben.s2', 'member-ada.s2', 'member-bot.s2', 'member-cy.s2'])
  })

  it('says the list is loading while the read is out, with the action disabled', async () => {
    vi.mocked(api.members).mockReturnValue(new Promise(() => {}))
    show([bot('Ada')])
    const dialog = await openDialog('pause')
    expect(within(dialog).getByTestId('bots-pause-loading')).toHaveTextContent('Reading the bots…')
    expect(within(dialog).getByTestId('bots-pause-run')).toBeDisabled()
  })

  it('says the Bots could not be read and offers only Cancel', async () => {
    vi.mocked(api.members).mockRejectedValue(new Error('down'))
    show([bot('Ada')])
    const dialog = await openDialog('pause')
    expect(await within(dialog).findByTestId('bots-pause-read-error')).toHaveTextContent('Could not read the bots.')
    expect(within(dialog).queryByTestId('bots-pause-run')).toBeNull()
    expect(within(dialog).getByTestId('bots-pause-cancel')).toHaveTextContent('Cancel')
  })

  it('says so and offers only Close when no listed Bot is left in that state', async () => {
    vi.mocked(api.members).mockResolvedValue({ members: [bot('Ada', { paused: true })] } as Awaited<ReturnType<typeof api.members>>)
    show([bot('Ada')])
    const dialog = await openDialog('pause')
    expect(await within(dialog).findByTestId('bots-pause-empty')).toHaveTextContent('Every listed bot is already paused.')
    expect(within(dialog.querySelector('.border-t') as HTMLElement).getAllByRole('button').map(b => b.textContent)).toEqual(['Close'])
  })

  it('ticks every Bot with Select all, and none with a second press', async () => {
    show([bot('Ada'), bot('Ben')])
    const dialog = await openDialog('pause')
    const all = await within(dialog).findByTestId('bots-pause-select-all')
    fireEvent.click(all)
    expect(within(dialog).getByTestId('bots-pause-run')).toHaveTextContent('Pause 2 bots')
    expect(within(dialog).getByTestId('bots-pause-run')).toBeEnabled()
    fireEvent.click(all)
    expect(within(dialog).getByTestId('bots-pause-run')).toHaveTextContent('Pause 0 bots')
  })

  it('opens every ticked Bot’s thread first, saved key or not, and pauses the key it answers', async () => {
    const calls: string[] = []
    vi.mocked(api.memberThread).mockImplementation(async (slug: string) => {
      calls.push(`thread ${slug}`)
      return { slug, member: slug === 'ada' ? 'Ada' : 'Ben', slot_key: `member-${slug}.s2` }
    })
    vi.mocked(api.crewPause).mockImplementation(async (key: string) => { calls.push(`pause ${key}`); return { ok: true, paused: true, stopped: [], not_stopped: [] } })
    vi.mocked(api.members).mockResolvedValue({ members: [bot('Ada'), bot('Ben', { slot_key: '' })] } as Awaited<ReturnType<typeof api.members>>)
    const { invalidate } = show([bot('Ada'), bot('Ben')])
    const dialog = await openDialog('pause')
    fireEvent.click(await within(dialog).findByTestId('bots-pause-select-all'))
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    expect(await within(dialog).findByTestId('bots-pause-result-done')).toHaveTextContent('Paused: Ada and Ben')
    expect(calls).toEqual(['thread ada', 'pause member-ada.s2', 'thread ben', 'pause member-ben.s2'])
    expect(within(dialog.querySelector('.border-t') as HTMLElement).getAllByRole('button').map(b => b.textContent)).toEqual(['Close'])
    expect(invalidate).toHaveBeenCalledWith({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: crewWorkersQueryKey('member-ada.s2') })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: crewWorkersQueryKey('member-ben.s2') })
  })

  it('pauses no Bot whose slug’s thread belongs to another Bot, and names it under could not', async () => {
    vi.mocked(api.memberThread).mockImplementation(async (slug: string) =>
      ({ slug, member: slug === 'ben' ? 'BEN' : 'Ada', slot_key: `member-${slug}.s2` }))
    show([bot('Ada'), bot('Ben')])
    const dialog = await openDialog('pause')
    fireEvent.click(await within(dialog).findByTestId('bots-pause-select-all'))
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    expect(await within(dialog).findByTestId('bots-pause-result-failed')).toHaveTextContent('Could not pause: Ben')
    expect(within(dialog).getByTestId('bots-pause-result-done')).toHaveTextContent('Paused: Ada')
    expect(api.crewPause).toHaveBeenCalledTimes(1)
    expect(api.crewPause).toHaveBeenCalledWith('member-ada.s2')
  })

  it('names the Bots it could not pause through the error notice, outside the status lines', async () => {
    vi.mocked(api.crewPause).mockRejectedValue(new Error('boom'))
    show([bot('Ada')])
    const dialog = await openDialog('pause')
    tick(await waitFor(() => { expect(rowNames(dialog)).toEqual(['Ada']); return dialog }), 'ada')
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    const failed = await within(dialog).findByTestId('bots-pause-result-failed')
    expect(failed).toHaveTextContent('Could not pause: Ada')
    expect(failed).toHaveAttribute('role', 'alert')
    expect(within(dialog).getByTestId('bots-pause-result')).not.toContainElement(failed)
  })

  it('names a Bot whose turn the stop could not end as still finishing', async () => {
    vi.mocked(api.crewPause).mockResolvedValue({ ok: true, paused: true, stopped: [], not_stopped: ['member-ada.s2'] })
    show([bot('Ada')])
    const dialog = await openDialog('pause')
    tick(await waitFor(() => { expect(rowNames(dialog)).toEqual(['Ada']); return dialog }), 'ada')
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    expect(await within(dialog).findByTestId('bots-pause-result-finishing')).toHaveTextContent('Paused, still finishing: Ada')
    expect(within(dialog).queryByTestId('bots-pause-result-done')).toBeNull()
  })

  it('goes on past one Bot’s failure and names each group', async () => {
    vi.mocked(api.members).mockResolvedValue({ members: [bot('Ada'), bot('Ben'), bot('Cy')] } as Awaited<ReturnType<typeof api.members>>)
    vi.mocked(api.memberThread).mockImplementation(async (slug: string) =>
      ({ slug, member: { ada: 'Ada', ben: 'Ben', cy: 'Cy' }[slug] ?? '', slot_key: `member-${slug}.s2` }))
    vi.mocked(api.crewPause).mockImplementation(async (key: string) => {
      if (key === 'member-ada.s2') throw new Error('boom')
      return { ok: true, paused: true, stopped: [], not_stopped: key === 'member-cy.s2' ? ['w1'] : [] }
    })
    show([bot('Ada'), bot('Ben'), bot('Cy')])
    const dialog = await openDialog('pause')
    fireEvent.click(await within(dialog).findByTestId('bots-pause-select-all'))
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    expect(await within(dialog).findByTestId('bots-pause-result-done')).toHaveTextContent('Paused: Ben')
    expect(within(dialog).getByTestId('bots-pause-result-finishing')).toHaveTextContent('Paused, still finishing: Cy')
    expect(within(dialog).getByTestId('bots-pause-result-failed')).toHaveTextContent('Could not pause: Ada')
    expect(api.crewPause).toHaveBeenCalledTimes(3)
  })

  it('resumes each ticked paused Bot’s thread key and names a failed, refused or still paused one under could not', async () => {
    vi.mocked(api.members).mockResolvedValue({
      members: [bot('Ada', { paused: true }), bot('Ben', { paused: true }), bot('Cy', { paused: true }), bot('Dee'), bot('Eve', { paused: true })],
    } as Awaited<ReturnType<typeof api.members>>)
    vi.mocked(api.crewResume).mockImplementation(async (key: string) => {
      if (key === 'member-cy') throw Object.assign(new Error('not_paused'), { status: 409 })
      // Eve's stopped turn outlived the hand-back: nothing failed, and the answer still says paused.
      if (key === 'member-eve') return { ok: true, paused: true, resumed: {}, failed: [] }
      return { ok: true, paused: false, resumed: {}, ...(key === 'member-ben' ? { failed: ['w1'] } : {}) }
    })
    show([bot('Ada', { paused: true }), bot('Ben', { paused: true }), bot('Cy', { paused: true }), bot('Dee'), bot('Eve', { paused: true })])
    const dialog = await openDialog('resume')
    await waitFor(() => expect(rowNames(dialog)).toEqual(['Ada', 'Ben', 'Cy', 'Eve']))
    expect(within(dialog).getByTestId('bots-pause-lines')).toHaveTextContent('Each bot continues what its pause stopped and sends what waited.')
    fireEvent.click(within(dialog).getByTestId('bots-pause-select-all'))
    expect(within(dialog).getByTestId('bots-pause-run')).toHaveTextContent('Resume 4 bots')
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    expect(await within(dialog).findByTestId('bots-pause-result-done')).toHaveTextContent('Resumed: Ada')
    expect(within(dialog).getByTestId('bots-pause-result-done')).not.toHaveTextContent('Eve')
    expect(within(dialog).getByTestId('bots-pause-result-failed')).toHaveTextContent('Could not resume: Ben, Cy, and Eve')
    expect(vi.mocked(api.crewResume).mock.calls.map(c => c[0])).toEqual(['member-ada', 'member-ben', 'member-cy', 'member-eve'])
    expect(api.memberThread).not.toHaveBeenCalled()
  })

  it('keeps the list and the result it started with when the Bots are re-read during the run', async () => {
    let answer!: (v: Awaited<ReturnType<typeof api.crewPause>>) => void
    vi.mocked(api.crewPause).mockReturnValue(new Promise(r => { answer = r }))
    const { qc } = show([bot('Ada')])
    const dialog = await openDialog('pause')
    tick(await waitFor(() => { expect(rowNames(dialog)).toEqual(['Ada']); return dialog }), 'ada')
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    await waitFor(() => expect(api.crewPause).toHaveBeenCalled())
    // A re-read lands mid-run (a reconnect): Ada now reads paused, Ben is new.
    vi.mocked(api.members).mockResolvedValue({ members: [bot('Ada', { paused: true }), bot('Ben')] } as Awaited<ReturnType<typeof api.members>>)
    await act(async () => { await qc.invalidateQueries() })
    expect(within(dialog).getByTestId('bots-pause-row-ada')).toHaveAttribute('aria-busy', 'true')
    expect(within(dialog).queryByTestId('bots-pause-row-ben')).toBeNull()
    expect(within(dialog).getByTestId('bots-pause-cancel')).toBeDisabled()
    await act(async () => { answer({ ok: true, paused: true, stopped: [], not_stopped: [] }) })
    expect(await within(dialog).findByTestId('bots-pause-result-done')).toHaveTextContent('Paused: Ada')
  })

  it('stays open to its result when the page stops listing the Bots or hides the trigger during the run', async () => {
    let answer!: (v: Awaited<ReturnType<typeof api.crewPause>>) => void
    vi.mocked(api.crewPause).mockReturnValue(new Promise(r => { answer = r }))
    const { rerender } = show([bot('Ada')])
    const dialog = await openDialog('pause')
    tick(await waitFor(() => { expect(rowNames(dialog)).toEqual(['Ada']); return dialog }), 'ada')
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    await waitFor(() => expect(api.crewPause).toHaveBeenCalled())
    // The page's count line goes to its dash and its list empties mid-run.
    rerender([], true)
    expect(screen.queryByTestId('bots-pause-menu')).toBeNull()
    expect(within(screen.getByTestId('bots-pause-dialog')).getByTestId('bots-pause-row-ada')).toHaveAttribute('aria-busy', 'true')
    await act(async () => { answer({ ok: true, paused: true, stopped: [], not_stopped: [] }) })
    expect(await within(screen.getByTestId('bots-pause-dialog')).findByTestId('bots-pause-result-done')).toHaveTextContent('Paused: Ada')
  })

  it('cannot be closed while the run goes: not by its X, Escape, an outside press or Cancel', async () => {
    let answer!: (v: Awaited<ReturnType<typeof api.crewPause>>) => void
    vi.mocked(api.crewPause).mockReturnValue(new Promise(r => { answer = r }))
    show([bot('Ada')])
    const dialog = await openDialog('pause')
    tick(await waitFor(() => { expect(rowNames(dialog)).toEqual(['Ada']); return dialog }), 'ada')
    fireEvent.click(within(dialog).getByTestId('bots-pause-run'))
    await waitFor(() => expect(api.crewPause).toHaveBeenCalled())
    expect(within(dialog).getByTestId('bots-pause-row-ada')).toHaveAttribute('aria-busy', 'true')
    expect(within(dialog).getByTestId('bots-pause-row-ada')).toHaveTextContent('Pausing…')
    expect(within(dialog).getByTestId('bots-pause-cancel')).toBeDisabled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    fireEvent.keyDown(dialog, { key: 'Escape' })
    fireEvent.pointerDown(document.body)
    fireEvent.click(within(dialog).getByTestId('bots-pause-cancel'))
    expect(screen.getByTestId('bots-pause-dialog')).toBe(dialog)
    await act(async () => { answer({ ok: true, paused: true, stopped: [], not_stopped: [] }) })
    expect(await within(dialog).findByTestId('bots-pause-result-done')).toHaveTextContent('Paused: Ada')
    fireEvent.click(within(dialog).getByTestId('bots-pause-close'))
    await waitFor(() => expect(screen.queryByTestId('bots-pause-dialog')).toBeNull())
  })
})
