// A bot lists one Connect offer per destination (one for each Slack room it has
// joined), so several offers share one channel type. Each offer's spinner and failure
// notice belong to the offer that was clicked, not to every offer on the channel.
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import LinkedSurfacesSection from '../components/LinkedSurfacesSection'
import { addSlotOptimistic } from '../store/dashboardSlice'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import type { ChatSlot, ConfiguredChannelTarget } from '../types'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: { ...mod.api, channelTargets: vi.fn(), slackLink: vi.fn(), linkMirror: vi.fn() },
  }
})

// happy-dom cannot drive a real Radix menu open, so the menu items collapse to
// plain buttons that keep the attributes this file reads.
function stubItem(prefix: string) {
  const Item = ({ children, onSelect, ...rest }: {
    children?: React.ReactNode
    onSelect?: (e: Event) => void
    'aria-busy'?: boolean
    'aria-describedby'?: string
  }) => (
    <button
      type="button"
      aria-busy={rest['aria-busy']}
      aria-describedby={rest['aria-describedby']}
      onClick={() => onSelect?.(new Event('select', { cancelable: true }))}
    >
      {children}
    </button>
  )
  return { [`${prefix}Item`]: Item }
}
vi.mock('../components/ui/dropdown-menu', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ...stubItem('DropdownMenu'),
}))
vi.mock('../components/ui/context-menu', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ...stubItem('ContextMenu'),
}))

const channelTargets = vi.mocked(api.channelTargets)
const slackLink = vi.mocked(api.slackLink)
const linkMirror = vi.mocked(api.linkMirror)

const SLOT = 'zzq-slot'
const NOTICES = '[data-testid^="linked-surfaces-error-"]'

function offer(over: Partial<ConfiguredChannelTarget>): ConfiguredChannelTarget {
  return {
    channel_type: 'slack',
    target_id: 'C-a',
    label: 'Slack · #alpha',
    available: true,
    unavailable_reason: '',
    ...over,
  }
}

const slackOffers = () => [
  offer({ target_id: 'C-a', label: 'Slack · #alpha' }),
  offer({ target_id: 'C-b', label: 'Slack · #beta' }),
]

async function mountOffers(verb: string) {
  const store = createTestStore()
  store.dispatch(addSlotOptimistic({ key: SLOT, messages: 0, running: false } as ChatSlot))
  renderWithProviders(<LinkedSurfacesSection slotKey={SLOT} variant="dropdown" />, { store })
  const buttons = (await screen.findAllByText(verb)).map(el => el.closest('button')!)
  expect(buttons).toHaveLength(2)
  return buttons
}

const connectSlackVerb = i18nT('components.linkedSurfacesSection.connect_to', { label: 'Slack' })
const connectDiscordVerb = i18nT('components.linkedSurfacesSection.connect_to', { label: 'Discord' })

describe('LinkedSurfacesSection offers on one channel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows a failed connect under the clicked offer only', async () => {
    channelTargets.mockResolvedValue(slackOffers() as never)
    slackLink.mockRejectedValue(new Error('zzq-refused'))
    const [alpha] = await mountOffers(connectSlackVerb)
    expect(alpha).toHaveTextContent('#alpha')
    fireEvent.click(alpha)
    await waitFor(() => expect(slackLink).toHaveBeenCalledWith(SLOT, 'C-a'))
    await waitFor(() => expect(document.querySelectorAll(NOTICES)).toHaveLength(1))
    const notice = screen.getByTestId('linked-surfaces-error-slack:C-a')
    expect(notice).toHaveTextContent('zzq-refused')
    // The agent hand-off item under the notice points at that notice's id.
    const described = document.querySelectorAll('[aria-describedby]')
    expect(described).toHaveLength(1)
    expect(described[0].getAttribute('aria-describedby')).toBe(notice.id)
  })

  it('puts the spinner on the clicked offer only', async () => {
    channelTargets.mockResolvedValue(slackOffers() as never)
    slackLink.mockReturnValue(new Promise(() => {}) as never)
    const [alpha, beta] = await mountOffers(connectSlackVerb)
    fireEvent.click(alpha)
    await waitFor(() => expect(slackLink).toHaveBeenCalledWith(SLOT, 'C-a'))
    await waitFor(() => expect(alpha).toHaveAttribute('aria-busy', 'true'))
    expect(beta).not.toHaveAttribute('aria-busy', 'true')
    expect(document.querySelectorAll('button[aria-busy="true"]')).toHaveLength(1)
  })

  it('keeps one offer\'s failure when another offer on the channel is clicked and fails', async () => {
    channelTargets.mockResolvedValue(slackOffers() as never)
    slackLink.mockRejectedValueOnce(new Error('zzq-refused-a')).mockRejectedValueOnce(new Error('zzq-refused-b'))
    const [alpha, beta] = await mountOffers(connectSlackVerb)
    fireEvent.click(alpha)
    await waitFor(() => expect(screen.getByTestId('linked-surfaces-error-slack:C-a')).toBeInTheDocument())
    fireEvent.click(beta)
    await waitFor(() => expect(screen.getByTestId('linked-surfaces-error-slack:C-b')).toBeInTheDocument())
    expect(document.querySelectorAll(NOTICES)).toHaveLength(2)
    expect(screen.getByTestId('linked-surfaces-error-slack:C-a')).toHaveTextContent('zzq-refused-a')
    expect(screen.getByTestId('linked-surfaces-error-slack:C-b')).toHaveTextContent('zzq-refused-b')
    // Each notice has its own element id, and each hand-off item points at its own.
    const ids = [
      screen.getByTestId('linked-surfaces-error-slack:C-a').id,
      screen.getByTestId('linked-surfaces-error-slack:C-b').id,
    ]
    expect(new Set(ids).size).toBe(2)
    const pointed = Array.from(document.querySelectorAll('[aria-describedby]'))
      .map(el => el.getAttribute('aria-describedby'))
    expect(pointed).toEqual(ids)
  })

  it('shows a failed mirror connect under the clicked offer only', async () => {
    channelTargets.mockResolvedValue([
      offer({ channel_type: 'discord', target_id: 'C-1', label: 'Discord · #one' }),
      offer({ channel_type: 'discord', target_id: 'C-2', label: 'Discord · #two' }),
    ] as never)
    linkMirror.mockRejectedValue(new Error('zzq-mirror-refused'))
    const [first] = await mountOffers(connectDiscordVerb)
    fireEvent.click(first)
    await waitFor(() => expect(linkMirror).toHaveBeenCalledWith(SLOT, 'discord', 'C-1'))
    await waitFor(() => expect(document.querySelectorAll(NOTICES)).toHaveLength(1))
    expect(screen.getByTestId('linked-surfaces-error-discord:C-1')).toHaveTextContent('zzq-mirror-refused')
  })
})
