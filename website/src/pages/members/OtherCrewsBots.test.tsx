// The Bots page's section for the bots on the user's other crews (#39808): one
// group per remote crew the switcher has a tab for, under the crew's name; a
// notice for a crew that could not be read or whose tunnel failed, and its tab's
// state for one otherwise not connected; a count of the bots past the row cap;
// the page's search box narrows the rows; a click opens that crew's window and
// queues that bot's page for its pane; the local read failing is one notice for
// the section.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import OtherCrewsBots from './OtherCrewsBots'
import { api, type InstanceView } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { ERROR_HANDOFF_KEY } from '../../utils/errorReport'
import { namedCeiling } from '../../test/namedCeiling'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return {
    ...mod,
    api: { ...mod.api, listInstances: vi.fn(), instancesBots: vi.fn() },
  }
})

const listInstances = vi.mocked(api.listInstances)
const instancesBots = vi.mocked(api.instancesBots)

// The section sits behind a real chain: the ['instances'] read resolves, the
// section finds a crew tab, and only then does the instancesBots read start and
// answer. On a loaded worker that is more than Testing Library's default second,
// so each wait on it carries this ceiling.
const OPEN_KEY = 'mc-members-other-crews-open'

const BOTS_CHAIN = () => namedCeiling('OTHER_CREWS_BOTS_READY', 5000)

function crew(id: string, name: string, state: InstanceView['status']['state']): InstanceView {
  return {
    id, name, ssh_host: id, remote_port: 0, local_port: 0, ttl: '', remote_bin: '',
    connection_method: 'ssh', ssm_target: '', aws_profile: '', aws_region: '', ssm_run_as: '',
    was_connected: true, status: { instance_id: id, state },
  }
}

// `onlyLab` leaves just crew `a`, read in full, so the roster's total is known.
const onOpened = vi.fn()
function setup(search = '', botsFail = false, omitted = 0, opened = true, onlyLab = false) {
  if (opened) localStorage.setItem(OPEN_KEY, '1')
  listInstances.mockResolvedValue({
    active: true,
    instances: onlyLab ? [crew('a', 'Lab box', 'connected')] : [
      crew('a', 'Lab box', 'connected'), crew('b', 'Cloud box', 'connected'),
      { ...crew('c', 'Old box', 'error'), status: { instance_id: 'c', state: 'error', error: 'ssh: connection refused' } },
      crew('d', 'Spare box', 'disconnected'),
    ],
    warm_set_cap: 0,
    sso: {} as Awaited<ReturnType<typeof api.listInstances>>['sso'],
  })
  if (botsFail) instancesBots.mockRejectedValue(new Error('gateway restarting'))
  else instancesBots.mockResolvedValue({
    crews: [
      { id: 'a', bots: [{ name: 'scout', display_name: 'Scout' }, { name: 'ledger', display_name: '' }], error: '', omitted },
      ...(onlyLab ? [] : [{ id: 'b', bots: [], error: 'capability_unreachable', omitted: 0 }]),
    ],
  })
  // A warm pane for `a`, so the click switches to it without a reconnect.
  const store = createTestStore({
    instances: { ...createTestStore().getState().instances, warm: { a: { port: 1, token: 't' } } },
  })
  const view = renderWithProviders(<ul><OtherCrewsBots search={search} onOpened={onOpened} /></ul>, { store })
  return { store, ...view }
}

describe('OtherCrewsBots', () => {
  beforeEach(() => { vi.clearAllMocks(); localStorage.removeItem(OPEN_KEY) })

  it('shows loading then failure, never no matches, while discovering other crews', async () => {
    let reject!: (error: Error) => void
    listInstances.mockReturnValue(new Promise((_, no) => { reject = no }))
    renderWithProviders(<ul><OtherCrewsBots search="scout" empty={<li>No matches</li>} /></ul>)
    expect(screen.getByText(i18nT('pages.membersPage.other_crews_loading'))).toBeVisible()
    expect(screen.queryByText('No matches')).toBeNull()
    reject(new Error('instances unavailable'))
    expect(await screen.findByTestId('other-crews-error', undefined, BOTS_CHAIN())).toBeVisible()
    expect(screen.queryByText('No matches')).toBeNull()
  })

  it('lists each crew under its name, says which could not be read, and opens the bot in its crew on a click', async () => {
    const { store } = setup()

    await screen.findByText('Scout', undefined, BOTS_CHAIN())
    expect(screen.getByText('ledger')).toBeInTheDocument()
    expect(screen.getByText('Lab box')).toBeInTheDocument()
    expect(screen.getByText('Cloud box')).toBeInTheDocument()
    // `b`'s read failed and `c`'s tab is in the error state (it is not in the
    // reply): each gets one short notice with no cause on screen (#61357);
    // its hand-off carries the crew and the cause. `d`, disconnected, shows
    // its tab's state as text.
    expect(screen.getByText('Old box')).toBeInTheDocument()
    const notices = screen.getAllByTestId('other-crew-error')
    expect(notices).toHaveLength(2)
    const ask = i18nT('components.askAgent.ask_the_agent')
    for (const n of notices) {
      expect(n).toHaveAttribute('role', 'status')
      expect(n).toHaveTextContent(new RegExp(`^${i18nT('pages.membersPage.other_crews_unreachable')}${ask}$`))
    }
    expect(screen.queryByText(/capability_unreachable/)).not.toBeInTheDocument()
    expect(screen.queryByText(/ssh: connection refused/)).not.toBeInTheDocument()
    for (const [i, cause] of [[0, /Cloud box: capability_unreachable/], [1, /Old box: ssh: connection refused/]] as const) {
      sessionStorage.removeItem(ERROR_HANDOFF_KEY)
      fireEvent.click(within(notices[i]).getByText(ask))
      expect(sessionStorage.getItem(ERROR_HANDOFF_KEY) || '').toMatch(cause)
    }
    expect(screen.queryByText(i18nT('pages.chatSidebar.crew_status_error'))).not.toBeInTheDocument()
    expect(screen.getByText('Spare box')).toBeInTheDocument()
    expect(screen.getByTestId('other-crew-status')).toHaveTextContent(i18nT('pages.chatSidebar.crew_status_offline'))
    expect(screen.queryByTestId('other-crew-omitted')).not.toBeInTheDocument()

    const row = screen.getByText('Scout').closest('button')!
    expect(within(row).getByTestId('other-crew-bot-open')).toHaveTextContent(i18nT('pages.membersPage.other_crews_open', { crew: 'Lab box' }))
    fireEvent.click(row)
    expect(store.getState().instances.activeId).toBe('a')
    expect(onOpened).toHaveBeenCalledOnce()
    // By its roster name, not its label; the warm, connected pane reloads for nothing.
    expect(store.getState().instances.pendingPaneSlot).toEqual({ id: 'a', member: 'scout', staleToken: undefined })
  })

  it('starts folded, shows the bot count, and opens and closes on a click', async () => {
    setup('', false, 0, false, true)

    const toggle = await screen.findByRole('button', { name: new RegExp(i18nT('pages.membersPage.other_crews_heading')) }, BOTS_CHAIN())
    await screen.findByTestId('other-crews-count', undefined, BOTS_CHAIN())
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(document.getElementById(toggle.getAttribute('aria-controls')!)).not.toBeNull()
    expect(screen.getByTestId('other-crews-count')).toHaveTextContent('2')
    expect(screen.queryByText('Scout')).not.toBeInTheDocument()
    expect(screen.queryByTestId('other-crew-group')).not.toBeInTheDocument()
    expect(screen.queryByTestId('other-crew-error')).not.toBeInTheDocument()

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Scout')).toBeInTheDocument()

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Scout')).not.toBeInTheDocument()
  })

  it('remembers the open choice across a remount', async () => {
    const first = setup('', false, 0, false)
    fireEvent.click(await screen.findByRole('button', { name: /./ }, BOTS_CHAIN()))
    await screen.findByText('Scout', undefined, BOTS_CHAIN())
    expect(localStorage.getItem(OPEN_KEY)).toBe('1')
    first.unmount()

    setup('', false, 0, false)
    expect(await screen.findByText('Scout', undefined, BOTS_CHAIN())).toBeInTheDocument()
  })

  it('opens by itself for a search that matches here, without remembering it', async () => {
    setup('scou', false, 0, false)

    expect(await screen.findByText('Scout', undefined, BOTS_CHAIN())).toBeInTheDocument()
    expect(localStorage.getItem(OPEN_KEY)).toBe('0')
  })

  it('folds and opens on a click during a search without changing the saved choice', async () => {
    setup('scou')

    await screen.findByText('Scout', undefined, BOTS_CHAIN())
    const toggle = screen.getByRole('button', { name: new RegExp(i18nT('pages.membersPage.other_crews_heading')) })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Scout')).not.toBeInTheDocument()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Scout')).toBeInTheDocument()
    expect(localStorage.getItem(OPEN_KEY)).toBe('1')
  })

  it('opens again for a search typed again after a click folded it', async () => {
    const { rerender } = setup('scou', false, 0, false)

    await screen.findByText('Scout', undefined, BOTS_CHAIN())
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.membersPage.other_crews_heading')) }))
    expect(screen.queryByText('Scout')).not.toBeInTheDocument()
    rerender(<ul><OtherCrewsBots search="" /></ul>)
    rerender(<ul><OtherCrewsBots search="scou" /></ul>)
    expect(screen.getByText('Scout')).toBeInTheDocument()
  })

  it('shows a failed read during a search even while folded', async () => {
    setup('scou', true, 0, false)

    expect(await screen.findByTestId('other-crews-error', undefined, BOTS_CHAIN())).toHaveTextContent(i18nT('pages.membersPage.other_crews_load_failed'))
    expect(localStorage.getItem(OPEN_KEY)).toBe('0')
  })

  it('counts the bots past the row cap in the folded total', async () => {
    setup('', false, 3, false, true)

    expect(await screen.findByTestId('other-crews-count', undefined, BOTS_CHAIN())).toHaveTextContent('5')
  })

  it('shows no total while a crew could not be read, and counts the matches under a search', async () => {
    // Open, so the rows say the read has answered before the count is checked.
    const first = setup()
    await screen.findByText('Scout', undefined, BOTS_CHAIN())
    expect(screen.queryByTestId('other-crews-count')).not.toBeInTheDocument()
    first.unmount()

    setup('scou', false, 0, false)
    expect(await screen.findByTestId('other-crews-count', undefined, BOTS_CHAIN())).toHaveTextContent('1')
  })

  it('narrows the rows by the page search', async () => {
    setup('scou')

    await screen.findByText('Scout', undefined, BOTS_CHAIN())
    expect(screen.queryByText('ledger')).not.toBeInTheDocument()
  })

  it('counts the bots past the row cap, even under a search none of the listed rows match', async () => {
    setup('zzz', false, 3)

    expect(await screen.findByTestId('other-crew-omitted', undefined, BOTS_CHAIN())).toHaveTextContent(i18nT('pages.membersPage.hidden_more_count', { count: 3 }))
    expect(screen.getByText('Lab box')).toBeInTheDocument()
    expect(screen.queryByText('Scout')).not.toBeInTheDocument()
  })

  it('says once that the read failed, not that every crew is unreachable', async () => {
    setup('', true)

    expect(await screen.findByTestId('other-crews-error', undefined, BOTS_CHAIN())).toHaveTextContent(i18nT('pages.membersPage.other_crews_load_failed'))
    expect(screen.queryByTestId('other-crew-group')).not.toBeInTheDocument()
  })

  it('renders nothing and reads no bots without another crew', async () => {
    listInstances.mockResolvedValue({
      active: true, instances: [], warm_set_cap: 0,
      sso: {} as Awaited<ReturnType<typeof api.listInstances>>['sso'],
    })
    renderWithProviders(<ul><OtherCrewsBots search="" /></ul>)

    await waitFor(() => expect(listInstances).toHaveBeenCalled())
    expect(screen.queryByTestId('other-crews-bots')).not.toBeInTheDocument()
    expect(instancesBots).not.toHaveBeenCalled()
  })
})
