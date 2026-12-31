// Connect on Slack opens the setup dialog. Its first step creates the Slack app
// from the manifest the gateway generates, so the user types nothing there (RFC
// rfc-crew-oauth-sign-in-redesign.md section 2). The link and the text come from
// GET /api/connections/app-manifests, which only the owner may read.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, waitFor, within } from '@testing-library/react'

const mcpServers = vi.fn()
const mcpProbe = vi.fn()
const connectionsStatus = vi.fn()
const connectionsMintState = vi.fn()
const connectionsAppManifests = vi.fn()
const connectionsOAuthClients = vi.fn()

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
  api: {
    mcpServers: (...a: unknown[]) => mcpServers(...a),
    mcpProbe: (...a: unknown[]) => mcpProbe(...a),
    connectionsStatus: (...a: unknown[]) => connectionsStatus(...a),
    connectionsMintState: (...a: unknown[]) => connectionsMintState(...a),
    connectionsPremint: () => Promise.resolve({ ok: true, preminting: [] }),
    connectionsAppManifests: (...a: unknown[]) => connectionsAppManifests(...a),
    connectionsOAuthClients: (...a: unknown[]) => connectionsOAuthClients(...a),
  },
}))

vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn(() => Promise.resolve(true)),
}))

import type { QueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import { card, dialog, mount } from './ConnectionsPage.coverageTestUtils'

// Two reads stand behind the first step; every wait on them gets this ceiling
// instead of Testing Library's 1 s default.
const CHAIN_WAIT = { timeout: 5000 }
const CREATE_URL = 'https://api.slack.com/apps?new_app=1&manifest_yaml=display_information%3A'
const LOAD_FAILED = 'Copy these values instead. The filled-in form did not load.'
const MANIFEST = 'display_information:\n  name: test-app\n'

function slackClient(configured: boolean) {
  return {
    slug: 'slack', confidential: true, redirect_uri: 'http://localhost:48106/callback',
    registration_guide: 'oauth-app-registration/slack.md', client_id: configured ? 'id' : null,
    client_id_source: configured ? 'config' : null, client_secret_set: configured,
    client_secret_source: configured ? 'vault' : null, configured,
  }
}

function slackStatus(flags: Record<string, boolean>) {
  connectionsStatus.mockResolvedValue({
    schema_version: 1,
    connections: [{ slug: 'slack', status: 'not_connected', grantPresent: false, ...flags }],
  })
}

async function openSlackSetup(): Promise<HTMLElement> {
  await waitFor(() => expect(card('slack')).toHaveAttribute('data-state', 'needs-configuration'))
  fireEvent.click(within(card('slack')).getByRole('button', { name: 'Connect Slack' }))
  return dialog()
}

beforeEach(() => {
  mcpServers.mockReset().mockResolvedValue([])
  mcpProbe.mockReset().mockResolvedValue([])
  connectionsMintState.mockReset().mockResolvedValue({})
  connectionsStatus.mockReset()
  connectionsAppManifests.mockReset().mockResolvedValue({
    schema_version: 1, apps: { slack: { create_url: CREATE_URL, manifest: MANIFEST } },
  })
  connectionsOAuthClients.mockReset().mockResolvedValue({ schema_version: 1, clients: [slackClient(false)] })
  ;(copyToClipboard as unknown as ReturnType<typeof vi.fn>).mockClear()
})

describe('Connect Slack', () => {
  it('opens Slack with the form filled in, and asks for its keys next', async () => {
    slackStatus({ needsClientConfig: true })
    mount()

    const setup = await openSlackSetup()
    const open = await within(setup).findByRole('link', { name: 'Open Slack' }, CHAIN_WAIT)
    expect(open).toHaveAttribute('href', CREATE_URL)
    expect(open).toHaveAttribute('target', '_blank')
    expect(open.getAttribute('rel')).toContain('noopener')
    expect(within(setup).getAllByRole('heading', { level: 3 }).map(item => item.textContent)).toEqual([
      'Create a Slack app', 'Paste its keys',
    ])
    // Nothing to copy by hand: the form is already filled in.
    expect(within(setup).queryByText('Redirect URL')).toBeNull()
  })

  it('copies the same manifest text the link carries', async () => {
    slackStatus({ needsClientConfig: true })
    mount()

    const setup = await openSlackSetup()
    fireEvent.click(await within(setup).findByRole('button', { name: 'Copy manifest' }, CHAIN_WAIT))
    await waitFor(() => expect(copyToClipboard).toHaveBeenCalledWith(MANIFEST), CHAIN_WAIT)
    expect(await within(setup).findByText('Copied', undefined, CHAIN_WAIT)).toBeInTheDocument()
  })

  it('asks for no app and no keys once they are saved, only to keep the sign-in', async () => {
    connectionsOAuthClients.mockResolvedValue({ schema_version: 1, clients: [slackClient(true)] })
    slackStatus({ needsCrewSignIn: true })
    mount()

    const setup = await openSlackSetup()
    expect(await within(setup).findByRole('link', { name: 'Open Kiro Crew sign-in setting' }, CHAIN_WAIT)).toBeInTheDocument()
    expect(within(setup).queryByRole('link', { name: 'Open Slack' })).toBeNull()
    expect(within(setup).queryByLabelText('Client ID')).toBeNull()
  })

  it.each([
    ['the owner gate refuses the manifest', 403, false],
    ['the manifest fails to load', 500, true],
  ])('falls back to the values to copy when %s', async (_name, status, says) => {
    connectionsAppManifests.mockRejectedValue(new ApiError(status, 'no manifest'))
    slackStatus({ needsClientConfig: true })
    mount()

    const setup = await openSlackSetup()
    expect(await within(setup).findByText('http://localhost:48106/callback', undefined, CHAIN_WAIT)).toBeInTheDocument()
    expect(within(setup).getByRole('link', { name: 'Open Slack' })).toHaveAttribute('href', 'https://api.slack.com/apps')
    if (says) await waitFor(() => expect(setup).toHaveTextContent(LOAD_FAILED), CHAIN_WAIT)
    else expect(setup).not.toHaveTextContent(LOAD_FAILED)
  })

  it('says so when the saved keys cannot be read', async () => {
    connectionsOAuthClients.mockRejectedValue(new ApiError(500, 'vault unreadable'))
    slackStatus({ needsClientConfig: true })
    mount()

    const setup = await openSlackSetup()
    await waitFor(() => expect(within(setup).getByRole('alert')).toHaveTextContent('vault unreadable'), CHAIN_WAIT)
    expect(within(setup).queryByLabelText('Client ID')).toBeNull()
  })

  it('reads a malformed saved-keys answer as no answer instead of crashing', async () => {
    connectionsOAuthClients.mockResolvedValue([])
    slackStatus({ needsClientConfig: true })
    mount()

    const setup = await openSlackSetup()
    await waitFor(() => expect(within(setup).getByRole('alert')).toBeInTheDocument(), CHAIN_WAIT)
  })

  it('withdraws a filled-in form that a refetch could not confirm', async () => {
    slackStatus({ needsClientConfig: true })
    const { queryClient }: { queryClient: QueryClient } = mount()
    const setup = await openSlackSetup()
    await within(setup).findByRole('button', { name: 'Copy manifest' }, CHAIN_WAIT)

    connectionsAppManifests.mockRejectedValue(new ApiError(500, 'manifest template missing'))
    await queryClient.invalidateQueries({ queryKey: ['slack-manifest'] })
    await waitFor(() => expect(setup).toHaveTextContent(LOAD_FAILED), CHAIN_WAIT)
    expect(document.querySelector('a[href*="manifest_yaml"]')).toBeNull()
  })

  it('refreshes the form when a Slack manifest save invalidates it', async () => {
    slackStatus({ needsClientConfig: true })
    const { queryClient }: { queryClient: QueryClient } = mount()
    await waitFor(() => expect(connectionsAppManifests).toHaveBeenCalledTimes(1), CHAIN_WAIT)

    await queryClient.invalidateQueries({ queryKey: ['slack-manifest'] })
    await waitFor(() => expect(connectionsAppManifests).toHaveBeenCalledTimes(2), CHAIN_WAIT)
  })

  it('never follows a create link that is not https', async () => {
    connectionsAppManifests.mockResolvedValue({
      schema_version: 1, apps: { slack: { create_url: 'javascript:alert(1)', manifest: MANIFEST } },
    })
    slackStatus({ needsClientConfig: true })
    mount()

    const setup = await openSlackSetup()
    await within(setup).findByRole('button', { name: 'Copy manifest' }, CHAIN_WAIT)
    expect(within(setup).getByRole('link', { name: 'Open Slack' })).toHaveAttribute('href', 'https://api.slack.com/apps')
  })
})
