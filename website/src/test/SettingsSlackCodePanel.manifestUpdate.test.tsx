/**
 * Settings ▸ Slack ▸ Slack Code: the "Update your Slack app" panel and its
 * Check again, split from `SettingsSlackCodePanel.test.tsx`.
 *
 * Seams: the Slack config/manifest/status calls and the folder and agent lists
 * are spied on the real `api` object; the global fetch stub answers the schema
 * read the restart badges make.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import userEvent from '@testing-library/user-event'

import { api, type SlackManifestStatus } from '../api/client'
import { SlackPanel } from '../pages/settings/SlackPanel'
import { forgetSlackInstallReading, useInstallRecheckFailed } from '../pages/settings/SlackManifestUpdate'
import { CHAINED, config, editCommand, hydrated, saveBtn, seed, status } from './slackCodePanelFixtures'

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    json: async () => ({ entries: [
      { path: 'slack.code_channels', type: 'boolean', requiresRestart: true },
    ] }),
  })) as unknown as typeof fetch)
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

/** Every switch saved off, read under that set, and the install still holds a
 *  scope only Code channels needed. */
const LEFTOVER_ONLY = status({ extra_scopes: ['code_channels:manage'] }, { features: [] })

describe('Update your Slack app', () => {
  it('stays hidden while no switch is on and nothing is left over', async () => {
    seed({}, status({}, { features: [] }))
    await hydrated()
    await waitFor(() => expect(api.getSlackManifestStatus).toHaveBeenCalled())
    expect(screen.queryByTestId('slack-manifest-update')).toBeNull()
  })

  it('lists what code channels add, marks the missing scopes and gives the steps', async () => {
    seed({ code_channels: true }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'needs_update')
    expect(panel).toHaveTextContent('features.code_channels')
    expect(panel).toHaveTextContent('code_channels:manage· missing')
    expect(panel).toHaveTextContent('reinstall the app')
    expect(within(panel).getByTestId('slack-manifest-replace-warning')).toHaveTextContent('whole configuration')
    expect(within(panel).getByRole('link', { name: /Open App Manifest/ }))
      .toHaveAttribute('href', 'https://api.slack.com/apps/A0123ABCD/app-manifest')
  })

  it('reads Up to date after a reinstall, via Check again', async () => {
    const { getStatus } = seed({ code_channels: true }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockResolvedValue(status())
    const cfgCalls = () => vi.mocked(api.getSlackConfig).mock.calls.length
    const cfgBefore = cfgCalls()
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(getStatus).toHaveBeenLastCalledWith(true))
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'up_to_date'))
    expect(panel).toHaveTextContent('Slack does not report event subscriptions.')
    // Lines the install holds no longer read as additions.
    expect(panel).not.toHaveTextContent('+ code_channels:manage')
    expect(panel).toHaveTextContent('code_channels:manage')
    expect(screen.queryByTestId('slack-manifest-replace-warning')).toBeNull()
    // The capability lines (config query) are re-read after the check.
    await waitFor(() => expect(cfgCalls()).toBeGreaterThan(cfgBefore))
  })

  it('names a workspace that does not have code channels enabled', async () => {
    seed({ code_channels: true }, status({ status: 'feature_disabled', disabled_features: ['code_channels'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).getByTestId('slack-manifest-status')).toHaveTextContent('Workspace not enabled')
    expect(panel).toHaveTextContent('does not have Code channels enabled')
    expect(panel).toHaveTextContent('No app update is needed')
    // Reinstalling does not enable a workspace feature, so no update steps.
    expect(panel).not.toHaveTextContent('reinstall the app')
  })

  it('shows a rejected bot token as an error, with no update steps', async () => {
    seed({ code_channels: true }, status({ status: 'token_rejected', reason: 'invalid_auth' }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).getByTestId('slack-manifest-status')).toHaveTextContent('Bot token rejected')
    expect(within(panel).getByText(/Slack rejected the saved bot token/)).toBeInTheDocument()
    expect(panel).not.toHaveTextContent('reinstall the app')
  })

  it('says when Slack would not report the scopes', async () => {
    seed({ code_channels: true }, status({ status: 'unknown', reason: 'scopes_unreadable' }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).getByTestId('slack-manifest-status')).toHaveTextContent('Cannot check')
    // A scope Slack did not report is neither held nor to be added.
    expect(panel).not.toHaveTextContent('+ code_channels:manage')
    expect(panel).toHaveTextContent('code_channels:manage')
    expect(within(panel).queryByText(/could not be reached/)).toBeNull()
  })

  it('asks for no one-way step while it cannot tell whether one is needed', async () => {
    seed({ agent_sessions: true }, status({ status: 'unknown', reason: 'scopes_unreadable' }, { features: ['agent_sessions'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(panel).toHaveTextContent("can't tell whether it is current")
    // Check again first, and a test the user can run before any update.
    expect(within(panel).getByRole('button', { name: /Check again/ })).toBeInTheDocument()
    const next = within(panel).getByTestId('slack-manifest-unknown-next')
    expect(next).toHaveTextContent('Select Check again first. If it still cannot check and threads show no Stop button, your app needs the update.')
    // Nothing that performs or warns about the one-way step yet.
    expect(within(panel).queryByTestId('slack-manifest-agent-sessions-warning')).toBeNull()
    expect(within(panel).queryByRole('list')).toBeNull()
    expect(within(panel).queryByTestId('slack-manifest-replace-warning')).toBeNull()
    expect(within(panel).queryByRole('button', { name: 'Copy manifest' })).toBeNull()
    expect(within(panel).queryByRole('link', { name: /Open App Manifest/ })).toBeNull()

    // Asked for, the steps arrive with their warning, as for a reading that needs the update.
    fireEvent.click(within(next).getByRole('button', { name: 'Show update steps' }))
    expect(within(panel).queryByTestId('slack-manifest-unknown-next')).toBeNull()
    const warning = within(panel).getByTestId('slack-manifest-agent-sessions-warning')
    expect(warning).toHaveTextContent("can't be undone")
    expect(within(panel).getByRole('list')).toHaveTextContent('reinstall the app')
    expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: /Open App Manifest/ })).toBeInTheDocument()
  })

  it('shows a Slack call that failed as an error', async () => {
    seed({ code_channels: true }, status({ status: 'unknown', reason: 'ConnectionError' }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).getByText(/Slack could not be reached to check the app/)).toBeInTheDocument()
    expect(panel).not.toHaveTextContent('did not report which permissions')
    // Nothing to do but retry: no update steps or permanent-step warning yet.
    expect(within(panel).queryByRole('list')).toBeNull()
    expect(within(panel).queryByTestId('slack-manifest-agent-sessions-warning')).toBeNull()
    expect(within(panel).queryByTestId('slack-manifest-replace-warning')).toBeNull()
  })

  it('keeps the panel and its error when a re-check of leftover scopes fails', async () => {
    // Switched off, but the install still holds the scopes: the panel shows
    // only because of them. A failed re-check reports no leftovers, which is
    // "not known", so the error and the retry must stay on screen.
    const { getStatus } = seed({ code_channels: false }, LEFTOVER_ONLY)
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(panel).toHaveTextContent('code_channels:manage')
    getStatus.mockResolvedValue(status({ status: 'unknown', reason: 'ConnectionError' }, { features: [] }))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(getStatus).toHaveBeenLastCalledWith(true))
    const after = await screen.findByTestId('slack-manifest-update')
    expect(await within(after).findByText(/Slack could not be reached to check the app/)).toBeInTheDocument()
    expect(within(after).getByRole('button', { name: /Check again/ })).toBeInTheDocument()
    // The last known leftovers stay listed, so the panel says why it is there.
    expect(after).toHaveTextContent('code_channels:manage')
    // A successful reading with nothing left is what hides it.
    getStatus.mockResolvedValue(status())
    fireEvent.click(within(after).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(screen.queryByTestId('slack-manifest-update')).toBeNull())
  })

  it.each([
    ['a rejected token', { status: 'token_rejected', reason: 'invalid_auth' }, /Slack rejected the saved bot token/],
    ['unreadable scopes', { status: 'unknown', reason: 'scopes_unreadable' }, /Cannot check/],
  ] as const)('keeps the leftover-scopes panel when a re-check hits %s', async (_label, install, shown) => {
    const { getStatus } = seed({ code_channels: false }, LEFTOVER_ONLY)
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockResolvedValue(status(install, { features: [] }))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(getStatus).toHaveBeenLastCalledWith(true))
    const after = await screen.findByTestId('slack-manifest-update')
    expect(await within(after).findByText(shown)).toBeInTheDocument()
    expect(after).toHaveTextContent('code_channels:manage')
  })

  it('keeps the leftover-scopes panel when the re-check request itself fails', async () => {
    const { getStatus } = seed({ code_channels: false }, LEFTOVER_ONLY)
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockRejectedValue(new Error('down'))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(getStatus).toHaveBeenLastCalledWith(true))
    const after = await screen.findByTestId('slack-manifest-update')
    expect(await within(after).findByText(/Could not check the installed Slack app/)).toBeInTheDocument()
    expect(after).toHaveTextContent('code_channels:manage')
  })

  it('explains an unreadable-scopes reading that leftovers alone keep on screen', async () => {
    const { getStatus } = seed({ code_channels: false }, LEFTOVER_ONLY)
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockResolvedValue(status({ status: 'unknown', reason: 'scopes_unreadable' }, { features: [] }))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    expect(await screen.findByText(/did not report which permissions/)).toBeInTheDocument()
  })

  it('does not list a scope as leftover once the switch that needs it is saved on', async () => {
    const { getStatus } = seed({ code_channels: false }, LEFTOVER_ONLY)
    await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    // Saved on, and the status refetch under the new switch set fails: the
    // leftovers were read under "all off" and are not true any more.
    getStatus.mockResolvedValue(status({ status: 'unknown', reason: 'ConnectionError' }))
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    const after = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(await within(after).findByText(/Slack could not be reached to check the app/, {}, CHAINED)).toBeInTheDocument()
    expect(within(after).queryByText(/still holds permissions these switches no longer need/)).toBeNull()
  })

  it('does not call the old switch set\'s reading up to date after a save whose status refetch fails', async () => {
    // Read with every switch off: up to date, nothing left over.
    const { getStatus } = seed({ code_channels: false }, status({}, { features: [] }))
    await hydrated()
    getStatus.mockRejectedValue(new Error('down'))
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(await within(panel).findByText(/Could not check the installed Slack app/, {}, CHAINED)).toBeInTheDocument()
    // The cached reading was for "all off": it says nothing about the scopes
    // Code channels needs, so none reads as held and the steps stay offered.
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'unknown'))
    expect(panel).not.toHaveTextContent('Slack does not report event subscriptions.')
    expect(within(panel).getByRole('list')).toBeInTheDocument()
  })

  it('claims nothing about the install while the reading for a just-saved switch is still loading', async () => {
    // The install already holds the Code channels scope from an earlier time.
    const { getStatus } = seed({ code_channels: false }, LEFTOVER_ONLY)
    await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockReturnValue(new Promise(() => {}))
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    // The saved config lands; the status refetch for the new set does not.
    await screen.findByTestId('slack-code-dispatch', {}, CHAINED)
    const panel = screen.getByTestId('slack-manifest-update')
    await waitFor(() => expect(within(panel).queryByTestId('slack-manifest-status')).toBeNull(), CHAINED)
    expect(panel).not.toHaveTextContent('Slack does not report event subscriptions.')
    // The old set's leftover is a scope the new set needs: not "no longer needed".
    expect(panel).not.toHaveTextContent('still holds permissions these switches no longer need')
    expect(within(panel).queryByRole('list')).toBeNull()
  })

  it('shows the real status again once a refetch lands after a failed Check again', async () => {
    const { getStatus, queryClient } = seed({ code_channels: true })
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockRejectedValue(new Error('down'))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    expect(await within(panel).findByText(/Could not check the installed Slack app/)).toBeInTheDocument()
    getStatus.mockResolvedValue(status())
    await queryClient.invalidateQueries({ queryKey: ['slack-manifest-status'] })
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'up_to_date'))
    expect(within(panel).queryByText(/Could not check the installed Slack app/)).toBeNull()
  })

  it('still shows a failed re-check of leftover scopes after leaving and coming back', async () => {
    const { getStatus, rerender } = seed({ code_channels: false }, LEFTOVER_ONLY)
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockResolvedValue(status({ status: 'unknown', reason: 'ConnectionError' }, { features: [] }))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await screen.findByText(/Slack could not be reached to check the app/)
    // Same query client, fresh component: the cached failure is all the
    // install reading has, and the leftovers must not be forgotten.
    rerender(<div />)
    expect(screen.queryByTestId('slack-manifest-update')).toBeNull()
    rerender(<SlackPanel />)
    const back = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(back).getByText(/Slack could not be reached to check the app/)).toBeInTheDocument()
    expect(back).toHaveTextContent('code_channels:manage')
  })

  it('puts the hand-edited-app exception after the update steps, scoped in its first words', async () => {
    seed({ code_channels: true }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    const warning = within(panel).getByTestId('slack-manifest-replace-warning')
    const steps = within(panel).getByRole('list')
    expect(steps.compareDocumentPosition(warning) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(warning.textContent).toMatch(/^Only if you edited this app in Slack by hand:/)
  })

  it('still offers Copy and Open on an up-to-date app, since event subscriptions are unverified', async () => {
    // Up to date covers permissions only. An app missing agent_session_stopped
    // shows no Stop button, and the fix is this same manifest, so the panel
    // keeps it on offer and says why.
    seed({ agent_sessions: true }, status({ status: 'up_to_date' }, { features: ['agent_sessions'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'up_to_date'))
    expect(panel).toHaveTextContent('If threads show no Stop button, copy the manifest')
    expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: /Open App Manifest/ })).toBeInTheDocument()
  })

  it.each([
    ['the workspace lacks the feature', { status: 'feature_disabled', disabled_features: ['code_channels'] }],
  ] as const)('offers nothing to copy or open when %s', async (_label, install) => {
    seed({ code_channels: true }, status(install))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', install.status))
    expect(within(panel).queryByRole('button', { name: 'Copy manifest' })).toBeNull()
    expect(within(panel).queryByRole('link', { name: /Open App Manifest/ })).toBeNull()
  })

  it('still offers Copy and Open when the workspace lacks one feature but Slack tools is saved', async () => {
    // Code channels cannot be fixed by an update here, but the Slack tools lines
    // (PKCE, the redirect, user scopes) are never in a reading, so the manifest
    // must stay on offer for them.
    seed(
      { code_channels: true, slack_mcp: true, slack_mcp_card: true },
      status({ status: 'feature_disabled', disabled_features: ['code_channels'] }, { features: ['code_channels', 'slack_mcp'] }),
    )
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'feature_disabled'))
    expect(within(panel).getByTestId('slack-manifest-unconfirmable')).toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: /Open App Manifest/ })).toBeInTheDocument()
  })

  it('offers no manifest to copy while a flipped switch is still being saved', async () => {
    // The YAML on hand was rendered with Agent sessions on. Copied now, and
    // saved in Slack, it would make the one-way change the flip just turned off.
    const { save } = seed({ agent_sessions: true, code_channels: true }, status({ status: 'needs_update', missing_scopes: ['assistant:write'] }, { features: ['agent_sessions', 'code_channels'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeEnabled(), CHAINED)
    save.mockReturnValue(new Promise(() => {}))
    fireEvent.click(screen.getByRole('switch', { name: 'Agent sessions' }))
    await waitFor(() => expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeDisabled())
    for (const btn of screen.getAllByRole('button', { name: /^Copy manifest( YAML)?$/ })) expect(btn).toBeDisabled()
    expect(screen.getByRole('link', { name: /Create Slack app/ })).toHaveAttribute('aria-disabled', 'true')
  })

  it('neither marks nor stores a default picked before Code channels was turned off', async () => {
    const { save } = seed({ code_channels: true })
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await userEvent.click(within(card).getByLabelText('Default folder'))
    await userEvent.click(await screen.findByRole('option', { name: /Slack Code/ }))
    expect(screen.getAllByTestId('slack-unsaved').length).toBeGreaterThan(0)

    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channels: false })
    // The card is gone, so nothing on the page claims an unsaved change.
    await waitFor(() => expect(screen.queryByTestId('slack-code-defaults')).toBeNull())
    expect(screen.queryByTestId('slack-unsaved')).toBeNull()
    // Nothing waits for Save, and a later save of another field stores none of it.
    expect(saveBtn()).toBeDisabled()
    editCommand()
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ command: 'crew' })
  })

  it('shows no update panel for a switch whose flip did not save', async () => {
    // The panel speaks for the saved switches only. A flip the gateway refused
    // is taken back, so nothing of it is previewed or offered to copy.
    const { save } = seed({}, status({}, { features: [] }))
    await hydrated()
    save.mockRejectedValue(new Error(JSON.stringify({ error: 'config.json is corrupt' })))
    fireEvent.click(screen.getByRole('switch', { name: 'Agent sessions' }))
    expect(await screen.findByText('config.json is corrupt')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Agent sessions' })).not.toBeChecked())
    expect(screen.queryByTestId('slack-manifest-update')).toBeNull()
  })

  it('offers Copy and Open again when a re-check of an up-to-date app fails', async () => {
    const { getStatus } = seed({ code_channels: true })
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'up_to_date'))
    getStatus.mockRejectedValue(new Error('down'))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    expect(await within(panel).findByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
    // A failed check names no app, so the link is the Slack apps list.
    expect(within(panel).getByRole('link', { name: /Open your Slack apps/ })).toBeInTheDocument()
  })

  it('does not point at the previous app after a new bot token whose status read fails', async () => {
    // No stored token, so the field takes a paste directly (no Replace step).
    const { getStatus } = seed({ code_channels: true, bot_token_set: false }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).getByRole('link', { name: /Open App Manifest/ }))
      .toHaveAttribute('href', 'https://api.slack.com/apps/A0123ABCD/app-manifest')
    getStatus.mockRejectedValue(new Error('down'))
    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-not-a-real-value' } })
    fireEvent.click(saveBtn())
    const after = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(await within(after).findByText(/Could not check the installed Slack app/, {}, CHAINED)).toBeInTheDocument()
    expect(within(after).queryByRole('link', { name: /Open App Manifest/ })).toBeNull()
    expect(within(after).getByRole('link', { name: /Open your Slack apps/ })).toHaveAttribute('href', 'https://api.slack.com/apps')
  })

  it('shows nothing of the previous app while the new bot token\'s reading loads', async () => {
    const { getStatus } = seed({ code_channels: true, bot_token_set: false }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockReturnValue(new Promise(() => {}))
    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-not-a-real-value' } })
    fireEvent.click(saveBtn())
    await waitFor(() => expect(screen.queryByTestId('slack-manifest-update')).toBeNull(), CHAINED)
    expect(screen.queryByRole('link', { name: /Open App Manifest/ })).toBeNull()
  })

  it('forgets the previous app\'s leftover scopes when the bot token changes', async () => {
    const { getStatus } = seed({ code_channels: true, bot_token_set: false }, status({ status: 'up_to_date', extra_scopes: ['some:leftover'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(panel).toHaveTextContent('some:leftover'))
    getStatus.mockRejectedValue(new Error('down'))
    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-not-a-real-value' } })
    fireEvent.click(saveBtn())
    const after = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(await within(after).findByText(/Could not check the installed Slack app/, {}, CHAINED)).toBeInTheDocument()
    expect(after).not.toHaveTextContent('some:leftover')
  })

  it('forgets the previous app when the bot token is removed', async () => {
    const { getStatus } = seed({ code_channels: true }, status({ status: 'up_to_date', extra_scopes: ['some:leftover'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(panel).toHaveTextContent('some:leftover'))
    getStatus.mockRejectedValue(new Error('down'))
    // Bot token first in DOM order, app token second.
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove' })[0])
    fireEvent.click(saveBtn())
    const after = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(await within(after).findByText(/Could not check the installed Slack app/, {}, CHAINED)).toBeInTheDocument()
    expect(after).not.toHaveTextContent('some:leftover')
    expect(within(after).queryByRole('link', { name: /Open App Manifest/ })).toBeNull()
  })

  it('drops a Check again of the previous app that lands after the bot token changed', async () => {
    const { getStatus } = seed({ code_channels: true, bot_token_set: false }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    let landOld: (v: SlackManifestStatus) => void = () => {}
    getStatus.mockReturnValueOnce(new Promise<SlackManifestStatus>(r => { landOld = r }))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(getStatus).toHaveBeenLastCalledWith(true))
    // The new app's reading: Slack cannot be reached.
    getStatus.mockResolvedValue(status({ status: 'unknown', reason: 'ConnectionError' }))
    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-not-a-real-value' } })
    fireEvent.click(saveBtn())
    const after = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(await within(after).findByText(/Slack could not be reached to check the app/, {}, CHAINED)).toBeInTheDocument()
    // The old app's Check again lands now, claiming it is up to date.
    landOld(status())
    // The dropped check has ended once its button is enabled again.
    await waitFor(() => expect(within(screen.getByTestId('slack-manifest-update')).getByRole('button', { name: /Check again/ })).not.toBeDisabled(), CHAINED)
    const pill = within(screen.getByTestId('slack-manifest-update')).getByTestId('slack-manifest-status')
    expect(pill).not.toHaveAttribute('data-status', 'up_to_date')
    expect(screen.getByTestId('slack-manifest-update')).not.toHaveTextContent('Slack does not report event subscriptions.')
  })

  it('takes the app manifest link only from a check that did not fail', async () => {
    const { getStatus } = seed({ code_channels: true }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    getStatus.mockRejectedValue(new Error('down'))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    expect(await within(panel).findByRole('link', { name: /Open your Slack apps/ })).toHaveAttribute('href', 'https://api.slack.com/apps')
  })

  it('still offers Copy and Open on an up-to-date app that holds leftover scopes', async () => {
    seed({ code_channels: true }, status({ status: 'up_to_date', extra_scopes: ['some:leftover'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'up_to_date'))
    expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: /Open App Manifest/ })).toBeInTheDocument()
  })

  it('still offers Copy and Open when leftover scopes are the only reason for the panel', async () => {
    seed({ code_channels: false }, LEFTOVER_ONLY)
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: /Open App Manifest/ })).toBeInTheDocument()
  })

  it('gives the update steps right after a flip, with no save step in between', async () => {
    // The reading taken once the flip is stored: the switch is on, its scope is missing.
    const { save, getStatus } = seed({}, status({}, { features: [] }))
    await hydrated()
    getStatus.mockResolvedValue(status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'needs_update'), CHAINED)
    expect(within(panel).getByRole('list')).toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
    // The only Save button is the page's own.
    expect(screen.getAllByRole('button', { name: 'Save Slack settings' })).toHaveLength(1)
  })

  it('keeps a default set elsewhere after a background refetch, on an unrelated save', async () => {
    const { save } = seed({ code_channels: true })
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    // The CLI sets the default agent while the page is open; a refetch (here
    // the one Check again triggers) picks it up, and the picker shows it.
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({
      code_channels: true,
      code_channel_defaults: { folder: null, agent: 'builder', model: null, reasoning_effort: null },
    }))
    const cfgBefore = vi.mocked(api.getSlackConfig).mock.calls.length
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(vi.mocked(api.getSlackConfig).mock.calls.length).toBeGreaterThan(cfgBefore), CHAINED)
    await waitFor(() => expect(within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default agent')).toHaveTextContent('builder'))
    expect(screen.queryByTestId('slack-unsaved')).toBeNull()
    editCommand()
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    // Nobody here touched the defaults, so the save sends none of them.
    expect(save.mock.calls[0][0]).toEqual({ command: 'crew' })
  })
})

describe('a failed Check again', () => {
  function setup() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    const hook = renderHook(({ at }: { at: number }) => useInstallRecheckFailed(at), { wrapper, initialProps: { at: 0 } })
    return { qc, hook }
  }

  it('speaks until a newer reading lands', async () => {
    const { hook } = setup()
    act(() => hook.result.current[1](true))
    await waitFor(() => expect(hook.result.current[0]).toBe(true))
    hook.rerender({ at: 5 })
    expect(hook.result.current[0]).toBe(false)
  })

  it('is not carried over to the app a new token points at', async () => {
    const { qc, hook } = setup()
    act(() => hook.result.current[1](true)) // failed before any reading landed
    await waitFor(() => expect(hook.result.current[0]).toBe(true))
    hook.rerender({ at: 5 }) // a good reading
    vi.spyOn(api, 'getSlackManifestStatus').mockReturnValue(new Promise(() => {}))
    await act(async () => { void forgetSlackInstallReading(qc) })
    // The new app's first reading is still in flight (dataUpdatedAt back at 0):
    // the old failure must not match it.
    expect(qc.getQueryData(['slack-manifest-recheck-failed'])).toBeNull()
    hook.rerender({ at: 0 })
    await waitFor(() => expect(hook.result.current[0]).toBe(false))
  })
})
