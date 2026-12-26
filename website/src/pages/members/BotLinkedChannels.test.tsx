// A Bot's own chat has no session menu, so its channel link needs a control
// of its own on the Bot thread header (#34978): the session menu's channel
// rows, under a chip that shows while the Bot's slot has a link or a channel
// it can connect to (how an Unlink is undone), and the header's Search button
// in its place while there is neither.
import { act, screen, fireEvent, waitFor } from '@testing-library/react'
import { useQuery } from '@tanstack/react-query'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import BotLinkedChannels from './BotLinkedChannels'
import { sseSlots } from '../../store/dashboardSlice'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import type { ChatSlot, SessionLink } from '../../types'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      channelTargets: vi.fn(),
      pauseSlack: vi.fn(),
      unlinkMirror: vi.fn(),
    },
  }
})

/**
 * happy-dom cannot drive a real Radix menu open (no PointerEvent), so the menu
 * shell collapses to plain elements: the content renders inline and each item
 * is a button. What is under test is the wiring, not Radix itself.
 */
// The menu shell's open-change and close-autofocus handlers, captured so a
// test can drive them the way Radix does.
const menuHooks = vi.hoisted(() => ({
  onOpenChange: undefined as ((open: boolean) => void) | undefined,
  open: undefined as boolean | undefined,
  onCloseAutoFocus: undefined as ((e: Event) => void) | undefined,
}))

vi.mock('../../components/ui/dropdown-menu', async importOriginal => {
  const mod = await importOriginal<Record<string, unknown>>()
  const Item = ({ children, onSelect }: { children?: React.ReactNode; onSelect?: (e: Event) => void }) => (
    <button type="button" onClick={() => onSelect?.(new Event('select', { cancelable: true }))}>{children}</button>
  )
  return {
    ...mod,
    DropdownMenu: ({ children, open, onOpenChange }: { children?: React.ReactNode; open?: boolean; onOpenChange?: (open: boolean) => void }) => {
      menuHooks.onOpenChange = onOpenChange
      menuHooks.open = open
      return <>{children}</>
    },
    DropdownMenuTrigger: ({ children }: { children?: React.ReactNode }) => <>{children}</>,
    DropdownMenuContent: ({ children, onCloseAutoFocus }: { children?: React.ReactNode; onCloseAutoFocus?: (e: Event) => void }) => {
      menuHooks.onCloseAutoFocus = onCloseAutoFocus
      return <div role="menu">{children}</div>
    },
    DropdownMenuItem: Item,
    DropdownMenuSeparator: () => <hr data-testid="menu-separator" />,
  }
})

const channelTargets = vi.mocked(api.channelTargets)
const unlinkMirror = vi.mocked(api.unlinkMirror)

const BOT_SLOT = 'member-mate.memory-member-mate-zzq'

function slackLink(): SessionLink {
  return {
    channel: 'slack', label: 'Slack', target: 'D1', binding: 'b-1', direction: 'out', drives_session: true, live: true,
  }
}

function storeWith(links: SessionLink[]) {
  const store = createTestStore()
  store.dispatch(sseSlots([{ key: BOT_SLOT, messages: 0, running: false, links } as ChatSlot]))
  return store
}

/** Renders once the shared channel-target read has answered: an observer on
 *  the same query is notified in the same batch as the component's. */
function TargetsAnswered() {
  const { data } = useQuery({ queryKey: ['channel-targets'], queryFn: () => [], enabled: false })
  return data ? <i data-testid="zzq-targets-answered" /> : null
}

const row = (k: string, vars?: Record<string, unknown>) => i18nT(`components.linkedSurfacesSection.${k}`, vars)

describe('BotLinkedChannels', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    channelTargets.mockResolvedValue([] as never)
    unlinkMirror.mockResolvedValue({ ok: true, was_linked: true } as never)
  })

  it('with no link and nothing to connect to, the header keeps Search before and after the read answers, on desktop and phone', async () => {
    // The read is answered by hand, and a probe on the same query shows when
    // the answer reached the components, so "after" is a signal, not a wait.
    let answer: (targets: never) => void = () => {}
    channelTargets.mockReturnValue(new Promise(resolve => { answer = resolve }) as never)
    renderWithProviders(
      <>
        <div data-testid="zzq-desk"><BotLinkedChannels slotKey={BOT_SLOT} inBar={false} onOpenSearch={vi.fn()} searchFallback={<span data-testid="search-fallback" />} /></div>
        <div data-testid="zzq-bar"><BotLinkedChannels slotKey={BOT_SLOT} inBar onOpenSearch={vi.fn()} searchFallback={<span data-testid="search-fallback" />} /></div>
        <TargetsAnswered />
      </>,
      { store: storeWith([]) },
    )
    expect(screen.getAllByTestId('search-fallback')).toHaveLength(2)
    await waitFor(() => expect(channelTargets).toHaveBeenCalled())
    act(() => { answer([] as never) })
    await screen.findByTestId('zzq-targets-answered')
    // Both copies, and nothing else: no chip and no other button.
    for (const id of ['zzq-desk', 'zzq-bar']) {
      const cell = screen.getByTestId(id)
      expect(cell.children).toHaveLength(1)
      expect(cell.firstElementChild).toHaveAttribute('data-testid', 'search-fallback')
    }
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.queryByTestId('member-linked-channels')).toBeNull()
  })

  it('an unlinked Bot chat with a channel to connect to keeps the chip, and its menu offers the connect', async () => {
    // How an Unlink is undone: the chip stays, and its rows offer the connect.
    channelTargets.mockResolvedValue([{
      channel_type: 'slack', target_id: 'zzq-dm', label: 'Slack DM', available: true, unavailable_reason: '',
    }] as never)
    renderWithProviders(<BotLinkedChannels slotKey={BOT_SLOT} inBar={false} />, { store: storeWith([]) })
    expect(await screen.findByRole('button', { name: i18nT('pages.membersPage.connect_channel') })).toBeInTheDocument()
    expect(await screen.findByText(row('connect_to', { label: 'Slack DM' }))).toBeInTheDocument()
  })

  it('a failed read of what can be connected keeps the chip, so its menu can say so', async () => {
    channelTargets.mockRejectedValue(new Error('zzq-down'))
    renderWithProviders(<BotLinkedChannels slotKey={BOT_SLOT} inBar={false} />, { store: storeWith([]) })
    expect(await screen.findByRole('button', { name: i18nT('pages.membersPage.connect_channel') })).toBeInTheDocument()
    expect(await screen.findByText(row('targets_load_failed'))).toBeInTheDocument()
    // The chip and its rows share one query: showing the rows must not hide
    // the chip again and refetch in a loop.
    expect(channelTargets.mock.calls.length).toBeLessThan(5)
  })

  it('with a link, the chip keeps its label and Search is the first row of its menu', () => {
    const onOpenSearch = vi.fn()
    renderWithProviders(
      <BotLinkedChannels slotKey={BOT_SLOT} inBar={false} onOpenSearch={onOpenSearch} searchFallback={<span data-testid="search-fallback" />} />,
      { store: storeWith([slackLink()]) },
    )
    // The header's two peers: this chip (its label still names the link) and
    // the panel opener, so Search is not a third button.
    expect(screen.getByRole('button', { name: i18nT('pages.membersPage.linked_to', { label: 'Slack' }) })).toBeInTheDocument()
    expect(screen.queryByTestId('search-fallback')).toBeNull()
    const menu = screen.getByRole('menu')
    const first = menu.firstElementChild as HTMLElement
    expect(first).toHaveTextContent('Search')
    expect(first).toHaveTextContent('Ctrl+F')
    expect(first.nextElementSibling).toBe(screen.getByTestId('menu-separator'))
    fireEvent.click(first)
    expect(onOpenSearch).toHaveBeenCalledTimes(1)
  })

  it('with a link, a lead row (a Bot\'s Working transcript) is the menu\'s first row in Search\'s place', () => {
    const onLead = vi.fn()
    renderWithProviders(
      <BotLinkedChannels slotKey={BOT_SLOT} inBar={false} searchFallback={<span data-testid="search-fallback" />} leadRow={<button type="button" onClick={onLead}>Working transcript</button>} />,
      { store: storeWith([slackLink()]) },
    )
    const first = screen.getByRole('menu').firstElementChild as HTMLElement
    expect(first).toHaveTextContent('Working transcript')
    expect(first.nextElementSibling).toBe(screen.getByTestId('menu-separator'))
    expect(screen.queryByTestId('member-header-search')).toBeNull()
    fireEvent.click(first)
    expect(onLead).toHaveBeenCalledTimes(1)
  })

  it('with no chip, the header gets the Search button in its place', () => {
    renderWithProviders(
      <BotLinkedChannels slotKey={BOT_SLOT} inBar={false} onOpenSearch={vi.fn()} searchFallback={<span data-testid="search-fallback" />} />,
      { store: storeWith([]) },
    )
    expect(screen.getByTestId('search-fallback')).toBeInTheDocument()
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('a paused link reads as paused with the menu closed', () => {
    renderWithProviders(<BotLinkedChannels slotKey={BOT_SLOT} inBar={false} />, {
      store: storeWith([{ ...slackLink(), paused: true }]),
    })
    expect(screen.getByRole('button', { name: i18nT('pages.membersPage.linked_to_paused', { label: 'Slack' }) })).toBeInTheDocument()
    expect(screen.getByTestId('member-linked-channels-paused')).toBeInTheDocument()
  })

  it('a Slack-linked Bot chat gets the channel rows, and Unlink unlinks it', async () => {
    renderWithProviders(<BotLinkedChannels slotKey={BOT_SLOT} inBar={false} />, {
      store: storeWith([slackLink()]),
    })
    expect(screen.getByRole('button', { name: i18nT('pages.membersPage.linked_to', { label: 'Slack' }) })).toBeInTheDocument()
    const menu = await screen.findByRole('menu')
    expect(menu).toHaveTextContent(row('disconnect_from', { label: 'Slack' }))
    // A Bot chat has no session menu, so the Unlink row must not send the
    // reader to one to reconnect (#35044): it says what stops instead.
    expect(menu).toHaveTextContent(row('unlink_outcome_here', { label: 'Slack' }))
    expect(menu).not.toHaveTextContent(row('unlink_outcome', { label: 'Slack' }))
    fireEvent.click(screen.getByText(row('unlink_from', { label: 'Slack' })))
    await waitFor(() => expect(unlinkMirror).toHaveBeenCalledWith(BOT_SLOT, { channel_type: 'slack', binding: 'b-1' }))
  })

  it('a one-way link gets the one-way Unlink line, also without the session-menu sentence', async () => {
    renderWithProviders(<BotLinkedChannels slotKey={BOT_SLOT} inBar={false} />, {
      store: storeWith([{ ...slackLink(), channel: 'discord', label: 'zzq-guild', drives_session: false }]),
    })
    const menu = await screen.findByRole('menu')
    expect(menu).toHaveTextContent(row('unlink_outcome_out_here', { label: 'zzq-guild' }))
    expect(menu).not.toHaveTextContent(row('unlink_outcome_out', { label: 'zzq-guild' }))
  })

  it('an Unlink that removes the chip hands focus to the identity pill, not the page body', () => {
    const store = storeWith([slackLink()])
    renderWithProviders(
      <>
        <button type="button" data-testid="member-identity-pill">pill</button>
        <BotLinkedChannels slotKey={BOT_SLOT} inBar={false} />
      </>,
      { store },
    )
    // Opening the menu is a state change the component owns (it drops the tip).
    act(() => { menuHooks.onOpenChange?.(true) })
    expect(screen.getByRole('menu')).toBeInTheDocument()
    // Closed with the chip still there: Radix restores focus itself.
    const kept = new Event('close', { cancelable: true })
    act(() => { menuHooks.onCloseAutoFocus?.(kept) })
    expect(kept.defaultPrevented).toBe(false)
    // The last link goes: the chip leaves, and the close hands focus on.
    const close = menuHooks.onCloseAutoFocus
    act(() => { store.dispatch(sseSlots([{ key: BOT_SLOT, messages: 0, running: false, links: [] } as ChatSlot])) })
    expect(screen.queryByTestId('member-linked-channels')).toBeNull()
    const gone = new Event('close', { cancelable: true })
    act(() => { close?.(gone) })
    expect(gone.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(screen.getByTestId('member-identity-pill'))
    // A link that comes back brings the chip back closed, not its menu open.
    act(() => { store.dispatch(sseSlots([{ key: BOT_SLOT, messages: 0, running: false, links: [slackLink()] } as ChatSlot])) })
    expect(screen.getByTestId('member-linked-channels')).toBeInTheDocument()
    expect(menuHooks.open).toBe(false)
  })
})
