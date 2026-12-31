/**
 * Settings -> Security: the card for Bots that went missing from the settings.
 *
 * The card is a VIEW over `/api/security/bots-missing` (backend rules live in
 * test/test_bots_missing.py). What a UI can get wrong here: not saying that keys
 * come back and that later changes are undone, offering Put back when the earlier
 * settings are gone, not echoing the loss and the version it showed, or leaving a
 * stale card after the settings moved again.
 */
import { useState } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'

import { renderWithProviders } from '../../test/helpers'
import type { BotsMissingData, BotsMissingLoss } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { fmtDateTime } from '../../i18n/format'
import { i18nT } from '../../i18n/t'

vi.mock('../../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../../api/apiError')>('../../api/apiError')).ApiError,
  api: { botsMissing: vi.fn(), putBackBots: vi.fn(), undoPutBackBots: vi.fn(), keepBotsMissing: vi.fn() },
}))

import { api } from '../../api/client'
import { BOTS_MISSING_QUERY_KEY } from './botsMissingQuery'
import { BotsMissingCards, type BotsRestored } from './SecurityPanelBotsMissing'

/** Holds the answer the way the Security page does. */
function Page() {
  const [restored, setRestored] = useState<BotsRestored | null>(null)
  return <BotsMissingCards restored={restored} onRestored={setRestored} />
}

const mocked = (f: unknown) => f as ReturnType<typeof vi.fn>
const LOSS: BotsMissingLoss = {
  at: '2026-01-02T03:04:05+00:00', before: 14, now: 2, since: '2026-01-01T14:03:00+00:00', over: 'v2', changed_since: false, can_undo: true,
}
const NONE: BotsMissingData = { loss: null }
const refusal = (status: number, code: string) => new ApiError(status, code, JSON.stringify({ error: code, code }))
const key = (name: string, params?: Record<string, unknown>) => i18nT(`pages.settings.securityPanel.botsMissing.${name}`, params)
const button = (name: string) => screen.queryByRole('button', { name: key(name, { count: LOSS.now }) })

async function renderCard(loss: Partial<BotsMissingLoss> = {}) {
  mocked(api.botsMissing).mockResolvedValue({ loss: { ...LOSS, ...loss } })
  renderWithProviders(<Page />, { queryDefaults: { retryDelay: 0 } })
  return screen.findByTestId('bots-missing-card')
}

describe('SecurityPanel - Bots missing from the settings', () => {
  beforeEach(() => {
    cleanup()
    vi.resetAllMocks()
  })

  it('shows nothing while no Bots are missing', async () => {
    mocked(api.botsMissing).mockResolvedValue(NONE)
    const { queryClient } = renderWithProviders(<Page />)
    await waitFor(() => expect(queryClient.getQueryState(BOTS_MISSING_QUERY_KEY)?.status).toBe('success'))
    expect(screen.queryByTestId('bots-missing-card')).toBeNull()
  })

  it('a refusal by design shows nothing, and any other failed read says so', async () => {
    mocked(api.botsMissing).mockRejectedValue(refusal(403, 'owner_only'))
    const { queryClient } = renderWithProviders(<Page />, { queryDefaults: { retryDelay: 0 } })
    await waitFor(() => expect(queryClient.getQueryState(BOTS_MISSING_QUERY_KEY)?.status).toBe('error'))
    expect(api.botsMissing).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('bots-missing-read-error')).toBeNull()
    mocked(api.botsMissing).mockRejectedValue(refusal(500, 'internal'))
    await act(() => queryClient.invalidateQueries({ queryKey: BOTS_MISSING_QUERY_KEY }))
    expect(await screen.findByTestId('bots-missing-read-error')).toHaveTextContent(key('read_failed'))
  })

  it('says which settings come back, in the time the browser shows, and carries the highlight id', async () => {
    const card = await renderCard()
    expect(card).toHaveAttribute('data-setting-id', 'security.bots-missing')
    expect(card).toHaveTextContent(key('version', { count: 14, time: fmtDateTime(LOSS.since) }))
    expect(screen.queryByTestId('bots-missing-changed-since')).toBeNull()
  })

  it('says that later changes are undone too, before the owner presses', async () => {
    await renderCard({ changed_since: true })
    expect(screen.getByTestId('bots-missing-changed-since')).toHaveTextContent(key('changed_since'))
  })

  it('Put back names what the card showed, and the same card then says how many Bots are back', async () => {
    const card = await renderCard()
    mocked(api.putBackBots).mockResolvedValue(NONE)
    mocked(api.botsMissing).mockResolvedValue(NONE)
    fireEvent.click(button('put_back')!)
    expect(await screen.findByTestId('bots-missing-restored')).toHaveTextContent(key('restored', { count: LOSS.before }))
    expect(api.putBackBots).toHaveBeenCalledWith(LOSS.at, LOSS.over)
    expect(screen.getByTestId('bots-missing-card')).toBe(card)
    expect(button('put_back')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
    await waitFor(() => expect(screen.queryByTestId('bots-missing-card')).toBeNull())
  })

  it('says that the settings now are saved first only when a put back can be undone', async () => {
    await renderCard()
    expect(screen.getByTestId('bots-missing-saved-first')).toHaveTextContent(key('saved_first'))
    cleanup()
    await renderCard({ can_undo: false })
    expect(screen.queryByTestId('bots-missing-saved-first')).toBeNull()
  })

  it('names what Keep leaves, and says that the earlier settings are not thrown away', async () => {
    const card = await renderCard({ now: 1 })
    expect(screen.getByRole('button', { name: 'Keep 1 Bot' })).toBeInTheDocument()
    expect(card).toHaveTextContent(key('kept_anyway'))
    cleanup()
    await renderCard({ now: 0 })
    expect(screen.getByRole('button', { name: key('keep_none') })).toBeInTheDocument()
  })

  async function putBack(undo: boolean) {
    await renderCard()
    mocked(api.putBackBots).mockResolvedValue({ ...NONE, undo })
    mocked(api.botsMissing).mockResolvedValue(NONE)
    fireEvent.click(button('put_back')!)
    await screen.findByTestId('bots-missing-restored')
  }

  it('Undo names the loss and opens the question again', async () => {
    await putBack(true)
    mocked(api.undoPutBackBots).mockResolvedValue({ loss: LOSS })
    fireEvent.click(button('undo')!)
    await waitFor(() => expect(button('put_back')).not.toBeNull())
    expect(api.undoPutBackBots).toHaveBeenCalledWith(LOSS.at)
    expect(screen.queryByTestId('bots-missing-restored')).toBeNull()
  })

  it('offers no Undo when the gateway cannot undo it', async () => {
    await putBack(false)
    expect(button('undo')).toBeNull()
  })

  it('an Undo that comes too late says so and goes away, and any other failure can be tried again', async () => {
    await putBack(true)
    mocked(api.undoPutBackBots).mockRejectedValue(refusal(500, 'write_failed'))
    fireEvent.click(button('undo')!)
    expect(await screen.findByText(/write_failed/)).toBeInTheDocument()
    mocked(api.undoPutBackBots).mockRejectedValue(refusal(409, 'settings_changed'))
    fireEvent.click(button('undo')!)
    expect(await screen.findByText(key('undo_moved'))).toBeInTheDocument()
    expect(button('undo')).toBeNull()
    expect(screen.getByTestId('bots-missing-restored')).toBeInTheDocument()
  })

  it('Keep names what the card showed, and the card goes away with no success line', async () => {
    await renderCard()
    mocked(api.keepBotsMissing).mockResolvedValue(NONE)
    mocked(api.botsMissing).mockResolvedValue(NONE)
    fireEvent.click(button('keep')!)
    await waitFor(() => expect(screen.queryByTestId('bots-missing-card')).toBeNull())
    expect(api.keepBotsMissing).toHaveBeenCalledWith(LOSS.at)
    expect(screen.queryByTestId('bots-missing-restored')).toBeNull()
  })

  it('a new loss replaces the success line, and keeping that change does not bring it back', async () => {
    mocked(api.botsMissing).mockResolvedValue({ loss: LOSS })
    const { queryClient } = renderWithProviders(<Page />)
    await screen.findByTestId('bots-missing-card')
    mocked(api.putBackBots).mockResolvedValue(NONE)
    mocked(api.botsMissing).mockResolvedValue(NONE)
    fireEvent.click(button('put_back')!)
    await screen.findByTestId('bots-missing-restored')
    mocked(api.botsMissing).mockResolvedValue({ loss: { ...LOSS, at: '2026-01-03T00:00:00+00:00' } })
    await act(() => queryClient.invalidateQueries({ queryKey: BOTS_MISSING_QUERY_KEY }))
    expect(await screen.findByRole('button', { name: key('keep', { count: LOSS.now }) })).toBeInTheDocument()
    expect(screen.queryByTestId('bots-missing-restored')).toBeNull()
    mocked(api.keepBotsMissing).mockResolvedValue(NONE)
    mocked(api.botsMissing).mockResolvedValue(NONE)
    fireEvent.click(button('keep')!)
    await waitFor(() => expect(screen.queryByTestId('bots-missing-card')).toBeNull())
  })

  it('offers only Keep when the earlier settings are gone', async () => {
    const card = await renderCard({ since: null, changed_since: true })
    expect(card).toHaveTextContent(key('version_gone'))
    expect(button('put_back')).toBeNull()
    expect(screen.queryByTestId('bots-missing-changed-since')).toBeNull()
    expect(screen.queryByTestId('bots-missing-kept-anyway')).toBeNull()
    expect(button('keep')).not.toBeNull()
  })

  it('reads again when the settings moved, and says that nothing was put back', async () => {
    await renderCard()
    mocked(api.putBackBots).mockRejectedValue(refusal(409, 'settings_changed'))
    mocked(api.botsMissing).mockResolvedValue({ loss: { ...LOSS, over: 'v3', changed_since: true } })
    fireEvent.click(button('put_back')!)
    expect(await screen.findByText(key('settings_changed'))).toBeInTheDocument()
    expect(await screen.findByTestId('bots-missing-changed-since')).toBeInTheDocument()
    mocked(api.putBackBots).mockResolvedValue(NONE)
    fireEvent.click(button('put_back')!)
    await waitFor(() => expect(api.putBackBots).toHaveBeenLastCalledWith(LOSS.at, 'v3'))
  })
})
