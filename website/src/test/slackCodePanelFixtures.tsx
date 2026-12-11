/**
 * Shared fixtures for the Settings ▸ Slack ▸ Slack Code tests
 * (`SettingsSlackCodePanel.test.tsx` and
 * `SettingsSlackCodePanel.manifestUpdate.test.tsx`): the Slack config and
 * manifest-status shapes, `seed` that spies the Slack, folder and tag calls on
 * the real `api` object and mounts the panel, and the finders both files use.
 */
import { vi } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import { api, type SlackConfigData, type SlackManifestStatus } from '../api/client'
import { SlackPanel } from '../pages/settings/SlackPanel'
import { slackConfigServer } from './slackConfigServer'

export const FOLDERS = [
  { id: 'aaaaaaaaaaaa', name: 'Dev', order: 0, project_dir: '/repo/app' },
  { id: 'bbbbbbbbbbbb', name: 'Slack Code', order: 1, parent_id: 'aaaaaaaaaaaa', default_agent: 'builder' },
]

const NO_CHANGE = {
  added_scopes: [], removed_scopes: [], added_events: [], removed_events: [], added_features: [], removed_features: [],
  added_user_scopes: [], removed_user_scopes: [], added_settings: [],
}
export const MCP_SETTINGS = ['oauth_config.pkce_enabled: true', 'oauth_config.redirect_urls: http://localhost:48106/callback', 'settings.is_mcp_enabled: true']
const CHANGES = {
  code_channels: { ...NO_CHANGE, added_features: ['code_channels'], added_scopes: ['canvases:write', 'chat:write.customize', 'code_channels:manage'], added_events: ['agent_session_stopped'] },
  slack_mcp: { ...NO_CHANGE, added_user_scopes: ['channels:history', 'search:read.public'], removed_user_scopes: ['search:read'], added_settings: MCP_SETTINGS },
}

export function status(install: Partial<SlackManifestStatus['install']> = {}, over: Partial<SlackManifestStatus> = {}): SlackManifestStatus {
  return {
    features: ['code_channels'],
    required_scopes: [],
    required_events: [],
    required_features: [],
    feature_changes: CHANGES,
    install: { status: 'up_to_date', missing_scopes: [], extra_scopes: [], disabled_features: [], app_id: 'A0123ABCD', team_id: 'T1', reason: '', ...install },
    app_manifest_url: 'https://api.slack.com/apps/A0123ABCD/app-manifest',
    ...over,
  }
}

export function config(over: Partial<SlackConfigData> = {}): SlackConfigData {
  return {
    connected: true, connect_error: '', configured: true, read_only: false,
    bot_token_set: true, app_token_set: true, bot_token_preview: 'xoxb-••••', app_token_preview: 'xapp-••••',
    owner_id: 'U000OWNER', command: 'kirocrew', allowed_enterprise_ids: [],
    reactions_enabled: true, show_thinking: true,
    agent_sessions: false,
    code_channels: false,
    code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null },
    code_channel_effective: {
      folder: null, agent: 'kirocrew', agent_source: 'slack', model: null, reasoning_effort: null,
      project_dir: null, project_source: '', slack_agent: 'kirocrew',
    },
    code_channel_warnings: [],
    code_channel_auto_folder: { name: 'Code channels', legacy_agent: 'kirocrew-conductor', id: null },
    code_channel_conductor_agent: 'kirocrew-conductor',
    code_channel_agents: ['builder', 'reviewer'],
    ...over,
  }
}

export function seed(cfg: Partial<SlackConfigData> = {}, st: SlackManifestStatus = status(), folders: unknown[] = FOLDERS) {
  // GET answers what the saves stored, as the gateway does: the page shows it.
  const server = slackConfigServer(config(cfg), { ok: true, restart_required: true, verify_warning: '' })
  vi.spyOn(api, 'getSlackConfig').mockImplementation(server.get)
  vi.spyOn(api, 'getSlackManifest').mockResolvedValue({ alias: 'kirocrew', manifest: 'display_information: {}\n', create_url: 'https://example.invalid/new' })
  const getStatus = vi.spyOn(api, 'getSlackManifestStatus').mockResolvedValue(st)
  vi.spyOn(api, 'chatFolders').mockResolvedValue(folders as never)
  vi.spyOn(api, 'chatTags').mockResolvedValue([] as never)
  const save = vi.spyOn(api, 'saveSlackConfig').mockImplementation(server.put)
  const { rerender, queryClient } = renderWithProviders(<SlackPanel />)
  return { save, getStatus, rerender, queryClient }
}

export const hydrated = () => screen.findByRole('heading', { name: 'Slack', level: 3 })
/** The page's own save at the bottom (the pending note offers the same save inline). */
export const saveBtn = () => screen.getAllByRole('button', { name: 'Save Slack settings' }).at(-1)!
/** Type a slash command: an unrelated field, so the Save button has one to store. */
export const editCommand = () => fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: 'crew' } })
/** The manifest panel and the capability lines appear only after a chain of
 *  queries: the Slack config, the effect that seeds the draft from it, then the
 *  manifest-status query. A loaded coverage runner can take longer than the
 *  implicit one-second find deadline over that chain, so the waits on it name
 *  their own. The code-channel defaults card ('slack-code-defaults') is its own
 *  React.lazy chunk (pages/settings/SlackCodePanel.tsx) that loads once per file,
 *  after the switches above it render, so a test waits for that card before it
 *  reads or rules out anything inside it. */
export const CHAINED = { timeout: 5000 }
