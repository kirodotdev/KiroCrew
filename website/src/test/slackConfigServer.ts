/**
 * A stand-in for the gateway's Slack config in a test: its GET answers what the
 * PUTs before it stored, as the real one does. The Slack settings page shows
 * what GET answers, so a fixed GET would show every save undone.
 */
import type { SlackConfigData, SlackConfigSave } from '../api/client'

/** The config keys a PUT stores under the same name. */
const SAME_NAME = [
  'owner_id', 'command', 'allowed_enterprise_ids', 'reactions_enabled', 'show_thinking',
  'session_folder', 'auto_link_sessions', 'show_in_session_list',
  'agent_sessions', 'code_channels', 'slack_mcp', 'code_channel_dispatch', 'conductor_mode',
] as const

/** *current* as GET reads it back after a PUT of *body*. */
export function slackConfigAfterSave(current: SlackConfigData, body: Partial<SlackConfigSave>): SlackConfigData {
  const next: Record<string, unknown> = { ...current }
  for (const k of SAME_NAME) if (body[k] !== undefined) next[k] = body[k]
  if (body.code_channel_defaults || body.conductor_mode !== undefined) {
    next.code_channel_defaults = {
      ...current.code_channel_defaults,
      ...body.code_channel_defaults,
      // What a new code channel reads: the switch once it is chosen.
      ...(body.conductor_mode !== undefined ? { conductor_mode: body.conductor_mode } : {}),
    }
  }
  if (body.tracking_channels_add || body.tracking_channels_remove) {
    next.tracking_channels = [
      ...(current.tracking_channels ?? []).filter(c => !body.tracking_channels_remove?.includes(c)),
      ...(body.tracking_channels_add ?? []),
    ]
  }
  return next as unknown as SlackConfigData
}

/** GET and PUT handlers over one stored config, for `mockImplementation`. */
export function slackConfigServer<R>(initial: SlackConfigData, answer: R) {
  let stored = initial
  return {
    get: async () => stored,
    put: async (body: Partial<SlackConfigSave>): Promise<R> => {
      stored = slackConfigAfterSave(stored, body)
      return answer
    },
  }
}
