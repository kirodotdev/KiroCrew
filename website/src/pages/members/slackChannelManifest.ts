/**
 * The Slack app a Bot's Slack channel server (`src/kirocrew_channel_slack/`) runs
 * as: the one owner of its scopes and events. The Connect dialog opens Slack's
 * "Create an app" page with it filled in, so the owner gets an app the server can
 * use. Socket Mode is on, since the server reads events over Socket Mode.
 *
 * Every string here is a value Slack matches, never copy: translating one makes
 * Slack refuse the manifest, so the i18n lint is off for this file.
 *
 * Only what the server calls and reads today: no `assistant:write` (agent
 * sessions are off for this server). Interactivity is on: the owner's permission
 * cards carry Save and Cancel buttons, whose presses Slack sends over Socket Mode
 * only to an app with interactivity enabled. An app made before this needs it
 * turned on in its settings (Interactivity & Shortcuts).
 * `test/channel_slack/test_app_manifest_scopes.py` reads these two lists from
 * this file and fails when the server calls a Slack method or handles an event
 * they do not cover, or when they ask for one the server does not use.
 */

/** Bot token scopes, sorted. */
export const SLACK_CHANNEL_BOT_SCOPES = [
  'app_mentions:read',
  'channels:history',
  'channels:read',
  'chat:write',
  'files:read',
  'files:write',
  'groups:history',
  'im:history',
  'im:read',
  'mpim:history',
  'reactions:read',
  'reactions:write',
  'users:read',
] as const

/** Bot events the server's Socket Mode feed handles, sorted. */
export const SLACK_CHANNEL_BOT_EVENTS = [
  'app_mention',
  'message.channels',
  'message.groups',
  'message.im',
  'message.mpim',
  'reaction_added',
] as const

/** Slack's limit on an app's name and its bot user's display name. */
const SLACK_NAME_MAX = 35

/** The manifest for a Bot named *name*. */
export function slackChannelManifest(name: string): Record<string, unknown> {
  const appName = name.trim().slice(0, SLACK_NAME_MAX) || 'Kiro Crew Bot'
  return {
    display_information: { name: appName },
    features: {
      app_home: { messages_tab_enabled: true, messages_tab_read_only_enabled: false },
      bot_user: { display_name: appName, always_online: true },
    },
    oauth_config: { scopes: { bot: [...SLACK_CHANNEL_BOT_SCOPES] } },
    settings: {
      event_subscriptions: { bot_events: [...SLACK_CHANNEL_BOT_EVENTS] },
      socket_mode_enabled: true,
      interactivity: { is_enabled: true },
      org_deploy_enabled: false,
      token_rotation_enabled: false,
    },
  }
}

/** Slack's "Create an app" page with the manifest for *name* filled in. */
export function slackChannelCreateAppUrl(name: string): string {
  return `https://api.slack.com/apps?new_app=1&manifest_json=${encodeURIComponent(JSON.stringify(slackChannelManifest(name)))}`
}
