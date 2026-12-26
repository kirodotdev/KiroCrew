/**
 * The Discord panel's Message Content check (GET /api/discord/intents).
 *
 * Off with a server thread or channel saved is a warning that says where the
 * switch is and links to the app's Bot page. Off on a DM-only install is a
 * plain note, on is one line, a check that failed (Discord gave no answer, or
 * the request itself failed) is an ErrorNotice with the reason, and with no
 * token saved nothing is asked.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { focusManager } from '@tanstack/react-query'
import { renderWithProviders } from '../../test/helpers'

const { getDiscordConfig, saveDiscordConfig, getDiscordIntents } = vi.hoisted(() => ({
  getDiscordConfig: vi.fn(),
  saveDiscordConfig: vi.fn(),
  getDiscordIntents: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  api: { getDiscordConfig, saveDiscordConfig, getDiscordIntents },
}))

import { DiscordPanel } from './DiscordPanel'

const APP_ID = '123456789012345678'

/**
 * The line waits on two queries in a row: the config read, then the intents
 * read that the config's `bot_token_set` enables. Testing Library's default 1s
 * would cover both stages together, which is tight on a loaded runner.
 */
const CHAINED_QUERIES = { timeout: 5000 }

function config(extra: Record<string, unknown> = {}) {
  return {
    connected: true,
    connect_error: '',
    configured: true,
    read_only: false,
    bot_token_set: true,
    bot_token_preview: 'MTA5…GhIj',
    enabled: true,
    allowed_user_ids: ['42'],
    allowed_thread_ids: [],
    allowed_channel_ids: [],
    auto_thread: true,
    reactions_enabled: true,
    show_thinking: false,
    soft_threshold_pct: 80,
    session_folder: '',
    ...extra,
  }
}

function intents(message_content: string, extra: Record<string, unknown> = {}) {
  return { message_content, application_id: APP_ID, error: '', ...extra }
}

afterEach(() => {
  // focusManager is a process singleton: hand focus back to the browser's own state.
  focusManager.setFocused(undefined)
})

beforeEach(() => {
  getDiscordConfig.mockReset()
  saveDiscordConfig.mockReset()
  getDiscordIntents.mockReset()
})

describe('DiscordPanel Message Content check', () => {
  it('warns and links the Bot page when it is off and a thread is allowed', async () => {
    getDiscordConfig.mockResolvedValue(config({ allowed_thread_ids: ['555'] }))
    getDiscordIntents.mockResolvedValue(intents('disabled'))
    renderWithProviders(<DiscordPanel />)
    const line = await screen.findByText(/reads nothing in the server threads and channels you allowed/, undefined, CHAINED_QUERIES)
    expect(line).toHaveTextContent(/Privileged Gateway Intents/)
    expect(line).toHaveTextContent(/save these settings again/)
    const link = screen.getByRole('link', { name: /Open the Bot page/ })
    expect(link).toHaveAttribute('href', `https://discord.com/developers/applications/${APP_ID}/bot`)
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('counts an allowed channel as needing it too', async () => {
    getDiscordConfig.mockResolvedValue(config({ allowed_channel_ids: ['777'] }))
    getDiscordIntents.mockResolvedValue(intents('disabled'))
    renderWithProviders(<DiscordPanel />)
    expect(await screen.findByText(/reads nothing in the server threads and channels you allowed/, undefined, CHAINED_QUERIES)).toBeInTheDocument()
  })

  it('is a plain note on a DM-only install', async () => {
    getDiscordConfig.mockResolvedValue(config())
    getDiscordIntents.mockResolvedValue(intents('disabled'))
    renderWithProviders(<DiscordPanel />)
    expect(await screen.findByText(/DMs work without it/, undefined, CHAINED_QUERIES)).toBeInTheDocument()
    expect(screen.queryByText(/reads nothing/)).not.toBeInTheDocument()
  })

  it.each(['enabled', 'limited'])('says it is on when Discord reports %s', async state => {
    getDiscordConfig.mockResolvedValue(config({ allowed_thread_ids: ['555'] }))
    getDiscordIntents.mockResolvedValue(intents(state))
    renderWithProviders(<DiscordPanel />)
    expect(await screen.findByTestId('discord-message-content', undefined, CHAINED_QUERIES)).toHaveTextContent('Message Content Intent is on.')
    expect(screen.queryByRole('link', { name: /Open the Bot page/ })).not.toBeInTheDocument()
  })

  it('shows an unanswered check as an error notice with its reason', async () => {
    getDiscordConfig.mockResolvedValue(config({ allowed_thread_ids: ['555'] }))
    getDiscordIntents.mockResolvedValue(intents('unknown', { application_id: '', error: 'HTTP 503' }))
    renderWithProviders(<DiscordPanel />)
    const status = await screen.findByTestId('discord-message-content', undefined, CHAINED_QUERIES)
    expect(status.querySelector('[role="alert"], [role="status"]')).toHaveTextContent(/Couldn't check Message Content Intent \(HTTP 503\)/)
    expect(screen.getByRole('link', { name: /Open the Bot page/ })).toHaveAttribute('href', 'https://discord.com/developers/applications')
  })

  it('shows a failed request as an error notice too', async () => {
    getDiscordConfig.mockResolvedValue(config({ allowed_thread_ids: ['555'] }))
    getDiscordIntents.mockRejectedValue(new Error('500 Internal Server Error'))
    renderWithProviders(<DiscordPanel />)
    const status = await screen.findByTestId('discord-message-content', undefined, CHAINED_QUERIES)
    expect(status.querySelector('[role="alert"], [role="status"]')).toHaveTextContent(/Couldn't check Message Content Intent \(500 Internal Server Error\)/)
  })

  it('shows a failed re-check as an error notice, not the earlier answer', async () => {
    getDiscordConfig.mockResolvedValue(config({ allowed_thread_ids: ['555'] }))
    getDiscordIntents.mockResolvedValueOnce(intents('enabled'))
    getDiscordIntents.mockRejectedValue(new Error('502 Bad Gateway'))
    renderWithProviders(<DiscordPanel />)
    expect(await screen.findByTestId('discord-message-content', undefined, CHAINED_QUERIES)).toHaveTextContent('Message Content Intent is on.')
    // The tab regains focus: the re-check `staleTime: 0` turns on.
    act(() => {
      focusManager.setFocused(false)
      focusManager.setFocused(true)
    })
    await waitFor(() => expect(getDiscordIntents).toHaveBeenCalledTimes(2), CHAINED_QUERIES)
    const status = await screen.findByText(/Couldn't check Message Content Intent \(502 Bad Gateway\)/, undefined, CHAINED_QUERIES)
    expect(status).toBeInTheDocument()
    expect(screen.queryByText('Message Content Intent is on.')).not.toBeInTheDocument()
  })

  it('links the general portal page for an id that is not a snowflake', async () => {
    getDiscordConfig.mockResolvedValue(config({ allowed_thread_ids: ['555'] }))
    getDiscordIntents.mockResolvedValue(intents('disabled', { application_id: '1/../../evil' }))
    renderWithProviders(<DiscordPanel />)
    const link = await screen.findByRole('link', { name: /Open the Bot page/ }, CHAINED_QUERIES)
    expect(link).toHaveAttribute('href', 'https://discord.com/developers/applications')
  })

  it('asks nothing when no token is saved', async () => {
    getDiscordConfig.mockResolvedValue(config({ bot_token_set: false, bot_token_preview: '' }))
    renderWithProviders(<DiscordPanel />)
    await screen.findByTestId('discord-invite-links', undefined, CHAINED_QUERIES)
    expect(getDiscordIntents).not.toHaveBeenCalled()
    expect(screen.queryByTestId('discord-message-content')).not.toBeInTheDocument()
  })
})
