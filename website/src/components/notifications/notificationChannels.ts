import { i18nT } from '../../i18n/t'
import type { NotificationChannel } from '../../types'

/** Channels whose bare id is not a word a user would look for. A crewmate's
 *  messages arrive on `system.member`, but the product calls them crewmates. */
const CHANNEL_LABELS: Record<string, () => string> = {
  'system.member': () => i18nT('pages.settings.notificationsPanel.channel_member'),
  // The bare id is "apps", which reads as "every app's notifications" -- the
  // opposite of what muting it does, which is silence only the gateway's
  // "a newer version is published" notes.
  'system.apps': () => i18nT('pages.settings.notificationsPanel.channel_apps'),
  // The bare id "update" reads as a button; this channel carries the product's
  // own update notices, from the gateway and from an agent asking to update.
  'system.update': () => i18nT('pages.settings.notificationsPanel.channel_update'),
  // The bare id is "turn", which reads as the "turn" sound category (conversation
  // handoffs) and is jargon besides -- this channel carries the bell entry a chat
  // raises when it STOPS with an error, so it is labelled in task language.
  'system.turn': () => i18nT('pages.settings.notificationsPanel.channel_turn'),
  // The bare id is "memory", which reads as memory in general; this channel
  // carries only the opt-in weekly note that tool failures keep coming back.
  'system.memory': () => i18nT('pages.settings.notificationsPanel.channel_memory'),
  // The bare id is "relay", which names the transport; this channel carries only
  // the note that a team Crew can now be opened, so it is named for that list.
  'system.relay': () => i18nT('components.relayCrews.group_team_crews'),
  // The bare id is "battery", which reads as the phone's own battery; this
  // channel carries only the note that the computer running the gateway is low.
  'system.battery': () => i18nT('pages.settings.notificationsPanel.channel_battery'),
  // The bare id is "crew_api", the API's name; this channel carries the notes apps
  // connected through it send, so it is named for those apps.
  'system.crew_api': () => i18nT('pages.settings.notificationsPanel.channel_crew_api'),
}

/** Human label for a channel within its group (drop the source prefix apps
 *  and system channels share with their group header). */
export function channelLabel(c: Pick<NotificationChannel, 'channel' | 'source'>): string {
  const named = CHANNEL_LABELS[c.channel]
  if (named) return named()
  return c.channel.startsWith(`${c.source}.`) ? c.channel.slice(c.source.length + 1) : c.channel
}

/** The label for a bare channel id outside its group (a learned rule names
 *  only the channel): a system channel as it reads under the System group,
 *  any other channel by its whole id. */
export function channelIdLabel(channel: string): string {
  return channelLabel({ channel, source: channel.startsWith('system.') ? 'system' : '' })
}
