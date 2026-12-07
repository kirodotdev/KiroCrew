import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import BotSessionListSwitches from './BotSessionListSwitches'
import { ShowAllBotsSessionsRow } from '../settings/ShowAllBotsSessionsRow'

/** A bot's Sessions tab carries only that bot's own switch; the all-bots switch
 *  lives in Settings. While the Settings one is on, this bot's reads on, cannot
 *  be pressed, and its line names Settings; while it is off, this bot's decides. */

const mockApi = vi.hoisted(() => ({
  kirocrewConfig: vi.fn(),
  updateDashboardConfig: vi.fn(),
  updateKirocrewAgent: vi.fn(),
}))
vi.mock('../../api/client', () => ({ api: mockApi }))

const ALL = "Show every bot's sessions in Sessions"
const THIS = "Show Ada's sessions in Sessions"

function setup(everyone: boolean, own: boolean) {
  mockApi.kirocrewConfig.mockResolvedValue({ dashboard: { show_bot_sessions_in_list: everyone } })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <BotSessionListSwitches member={{ name: 'ada', show_sessions_in_list: own }} displayName="Ada" />
    </QueryClientProvider>,
  )
}

/** This bot's switch once the config read has landed and the global switch is
 *  off (Toggle marks a switch it ignores with aria-disabled). */
const loadedOwn = async () => {
  const sw = screen.getByRole('switch', { name: THIS })
  await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
  return sw
}

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.updateDashboardConfig.mockResolvedValue({ ok: true })
  mockApi.updateKirocrewAgent.mockResolvedValue({ ok: true })
})

describe('BotSessionListSwitches', () => {
  it("shows only this bot's switch, saying where its sessions show", async () => {
    setup(false, false)
    const own = await loadedOwn()
    expect(screen.queryByRole('switch', { name: ALL })).toBeNull()
    expect(screen.getAllByRole('switch')).toHaveLength(1)
    expect(own).toHaveAttribute('aria-checked', 'false')
    expect(own).toHaveAccessibleDescription('Sessions Ada opens for its work also show on the Sessions page, in the Ada folder.')
  })

  it("with the global switch off, this bot's switch saves on the bot", async () => {
    setup(false, false)
    fireEvent.click(await loadedOwn())
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('ada', { show_sessions_in_list: true }))
    expect(mockApi.updateDashboardConfig).not.toHaveBeenCalled()
  })

  it("marks this bot's switch as the find_ui location", async () => {
    setup(false, false)
    expect(await loadedOwn()).toHaveAttribute('data-ui-location', 'members.bot-sessions-switch')
  })

  it("with the global switch on, this bot's reads on, cannot be pressed, and names Settings", async () => {
    setup(true, false)
    const own = screen.getByRole('switch', { name: THIS })
    await waitFor(() => expect(own).toHaveAttribute('aria-checked', 'true'))
    expect(own).toHaveAttribute('aria-disabled', 'true')
    expect(own).toHaveAccessibleDescription(/^On for all bots in .+ > .+ > .+\.$/)
  })

  it('says a failed config read and retries it in place', async () => {
    mockApi.kirocrewConfig.mockRejectedValueOnce(new Error('down'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <BotSessionListSwitches member={{ name: 'ada', show_sessions_in_list: false }} displayName="Ada" />
      </QueryClientProvider>,
    )
    expect(await screen.findByTestId('bot-sessions-in-list-load-error')).toBeInTheDocument()
    mockApi.kirocrewConfig.mockResolvedValue({ dashboard: { show_bot_sessions_in_list: true } })
    fireEvent.click(screen.getByTestId('bot-sessions-in-list-retry'))
    await waitFor(() => expect(screen.queryByTestId('bot-sessions-in-list-load-error')).toBeNull())
    expect(screen.getByRole('switch', { name: THIS })).toHaveAttribute('aria-checked', 'true')
  })

  it("the Settings row turns every bot on: this bot's switch follows it, also after a refresh from another dashboard", async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ dashboard: { show_bot_sessions_in_list: false } })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ShowAllBotsSessionsRow />
        <BotSessionListSwitches member={{ name: 'ada', show_sessions_in_list: false }} displayName="Ada" />
      </QueryClientProvider>,
    )
    const all = screen.getByRole('switch', { name: ALL })
    await waitFor(() => expect(all).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(all)
    await waitFor(() => expect(mockApi.updateDashboardConfig).toHaveBeenCalledWith({ show_bot_sessions_in_list: true }))
    await waitFor(() => expect(screen.getByRole('switch', { name: THIS })).toHaveAttribute('aria-disabled', 'true'))
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
    // Another dashboard turned it off: its refresh frame re-reads the config query.
    mockApi.kirocrewConfig.mockResolvedValue({ dashboard: { show_bot_sessions_in_list: false } })
    await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    await waitFor(() => expect(screen.getByRole('switch', { name: ALL })).toHaveAttribute('aria-checked', 'false'))
    expect(screen.getByRole('switch', { name: THIS })).toHaveAttribute('aria-checked', 'false')
  })

  it('says a save failed', async () => {
    setup(false, false)
    mockApi.updateKirocrewAgent.mockRejectedValue(new Error('nope'))
    fireEvent.click(await loadedOwn())
    expect(await screen.findByTestId('bot-sessions-in-list-error')).toBeInTheDocument()
  })
})
