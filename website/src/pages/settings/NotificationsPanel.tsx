import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react'
import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query'
import { Trans } from 'react-i18next'
import { Lock, Check, RadioTower, Bell, Volume2, ListMusic, Music } from 'lucide-react'
import { SettingsSection, SettingsCard, SettingsToggle, SettingsSelect } from '../../components/settings'
import { SettingsSubNav, type SubNavItem } from '../../components/SettingsSubNav'
import { Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from '../../components/ui/select'
import SimpleSelect from '../../components/SimpleSelect'
import { Toggle } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { api } from '../../api/client'
import { isDeadlineError } from '../../api/queryClient'
import type { NotificationChannel } from '../../types'
import {
  SMART_SOUND, SOUND_PRESETS, SOUND_CATEGORIES, type SoundPreset, type SoundChoice, type SoundCategory, type SoundSettings, type ToneStep,
  type CustomTones, type CustomFiles, type CustomFileMeta, type StoredFileMeta, validateCustomTone, validateCustomFile, allCustomSounds,
  loadSoundSettings, saveSoundSettings, playPreset, presetForKind, customSoundId, fileSoundId, userSoundName, isTimedMuteRunning,
  type SoundHours, MINUTES_PER_DAY,
} from '../../hooks/useNotificationSound'
import { putSoundFile, getSoundFile, deleteSoundFile, newSoundFileKey } from '../../hooks/customSoundFiles'
import { CustomSoundsSection, type UndoResult } from './CustomSoundsSection'
import { PushSection } from './NotificationsPushSection'
import { AppSessionMuteSection } from './AppSessionMuteSection'
import { DeliverToControl, type BridgePatch } from './NotificationsBridgeRoute'
import { BatteryLevelSelect } from './NotificationsBatteryLevel'
import { CREW_API_CHANNEL } from '../../components/notifications/crewApiNote'
import { saveChatCompleteMinSeconds, saveChatCompleteNotify, useChatCompleteMinSeconds, useChatCompleteNotify } from '../../hooks/chatCompleteNotify'
import { saveQuietWorkerChats, useQuietWorkerChats } from '../../hooks/quietWorkerChats'
import { loadBannerEnabled, saveBannerEnabled } from '../../hooks/notificationBanner'
import { loadUnreadOnAttention, saveUnreadOnAttention } from '../../hooks/unreadOnAttention'
import {
  HAPTICS_PLUGIN_ORIGIN, identifyHapticsPlugin, isLoopbackHostname, loadMouseHapticsEnabled,
  MOUSE_HAPTICS_ENABLED_KEY, requestHapticsRecheck, saveMouseHapticsEnabled,
} from '../../hooks/useMouseHaptics'
import { useNotificationPermission } from '../../hooks/useNotificationPermission'
import {
  attachReport, recordError, recordTransportRejection, reportForError, type ErrorReport,
} from '../../utils/errorReport'

import { i18nT } from '../../i18n/t'
import { compareText, fmtTime, fmtUnit, fmtWeekday } from '../../i18n/format'
import { MUTE_CHOICES, MUTED_NOW, muteEnd, muteLabel, type MuteChoice } from './muteChoices'
import { DoNotDisturbRow } from './NotificationsDndRow'
import { SmartNotificationSetting } from './SmartNotificationSetting'
import { useSmartNotificationKept } from '../../utils/smartNotification'
const PRESET_OPTIONS: SoundPreset[] = ['none', ...SOUND_PRESETS]

/** localStorage key the sound settings persist under. Mirrors the private
 *  `STORAGE_KEY` in useNotificationSound.ts; kept as a local literal because
 *  the hook module does not export it and this change is scoped to this file.
 *  Used only to FILTER cross-window `storage` events — the actual read goes
 *  through `loadSoundSettings()` so validation/clamping is reused. */
const SOUND_STORAGE_KEY = 'mc-notification-sound'

/**
 * Catalog KEY for each sound preset's display label.
 *
 * Keys, not strings: this table is evaluated at module load, so an `i18nT()`
 * call here would freeze the boot language and never re-resolve on a language
 * switch. The lookup happens in `presetLabels()`, which runs during render.
 *
 * Shaped as a flat `Record` of full literal keys, indexed inline at the
 * `i18nT()` call, because that is the form `scripts/check-i18n-keys.mjs` can
 * resolve statically — a key it cannot resolve is a key it cannot verify exists.
 */
const PRESET_LABEL_KEY: Record<SoundPreset, string> = {
  none: 'pages.settings.notificationsPanel.preset_none',
  chime: 'pages.settings.notificationsPanel.preset_chime',
  ding: 'pages.settings.notificationsPanel.preset_ding',
  blip: 'pages.settings.notificationsPanel.preset_blip',
  pop: 'pages.settings.notificationsPanel.preset_pop',
  pulse: 'pages.settings.notificationsPanel.preset_pulse',
}
const DEFAULT_SENTINEL = 'default'

/** The per-category choices in one stored value, as written, for telling
 *  which categories a single write changed. Anything unreadable is empty. */
function rawPerCategory(raw: string | null): Record<string, unknown> {
  try {
    const p = raw ? (JSON.parse(raw) as { perCategory?: unknown }).perCategory : null
    return p && typeof p === 'object' && !Array.isArray(p) ? (p as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}

/** Bump the count of each category whose choice differs between two values. */
function countCategoryChanges(
  edits: Partial<Record<SoundCategory, number>>, before: Record<string, unknown>, after: Record<string, unknown>,
) {
  for (const cat of SOUND_CATEGORIES) {
    if (before[cat] !== after[cat]) edits[cat] = (edits[cat] ?? 0) + 1
  }
}
const OVERRIDE_OPTIONS: string[] = [DEFAULT_SENTINEL, ...PRESET_OPTIONS]

/** The user's custom sounds as picker options, after the built-ins: tone
 *  sounds, then sound files. */
const customOptions = (s: SoundSettings): SoundChoice[] => [
  ...Object.keys(s.customTones ?? {}).map(customSoundId),
  ...Object.keys(s.customFiles ?? {}).map(fileSoundId),
]

/** Localised preset labels, positionally aligned with `PRESET_OPTIONS` plus the
 *  custom options. A custom sound is labelled with the name the user gave it;
 *  `loadSoundSettings` drops any choice whose custom sound is gone, so every
 *  other id reaching this table is a built-in with an entry. */
const presetLabels = (s: SoundSettings): string[] => [
  ...PRESET_OPTIONS.map(p => i18nT(PRESET_LABEL_KEY[p])),
  ...customOptions(s).map(id => i18nT('pages.settings.notificationsPanel.custom_sound_option', { name: userSoundName(id) ?? id })),
]

/** …plus the leading "no sound of its own" row the per-category selects carry,
 *  aligned with `OVERRIDE_OPTIONS`. With Smart notification on that can be its
 *  sound, which is not the one the Default row shows, so the row says which. */
const overrideLabels = (s: SoundSettings, inherited: SoundChoice): string[] => [
  inherited === SMART_SOUND
    ? i18nT('pages.settings.notificationsPanel.smart_sound')
    : i18nT('pages.settings.notificationsPanel.use_default'),
  ...presetLabels(s),
]

/** Per-category sound rows, in display order. Ids only — the label and
 *  description are catalog keys below, resolved per render for the same reason
 *  `PRESET_LABEL_KEY` holds keys. */
const CATEGORY_ROWS: SoundCategory[] = [
  'all', 'turn', 'dictation', 'agent', 'cron', 'approval', 'hook', 'heartbeat', 'subagent', 'taskrunner', 'skills',
]
const CATEGORY_LABEL_KEY: Record<SoundCategory, string> = {
  all: 'pages.settings.notificationsPanel.category_all',
  turn: 'pages.settings.notificationsPanel.category_turn',
  dictation: 'pages.settings.notificationsPanel.category_dictation',
  agent: 'pages.settings.notificationsPanel.category_agent',
  cron: 'pages.settings.notificationsPanel.category_cron',
  approval: 'pages.settings.notificationsPanel.category_approval',
  hook: 'pages.settings.notificationsPanel.category_hook',
  heartbeat: 'pages.settings.notificationsPanel.category_heartbeat',
  subagent: 'pages.settings.notificationsPanel.category_subagent',
  taskrunner: 'pages.settings.notificationsPanel.category_taskrunner',
  skills: 'pages.settings.notificationsPanel.category_skills',
}
const CATEGORY_DESCRIPTION_KEY: Record<SoundCategory, string> = {
  all: 'pages.settings.notificationsPanel.category_all_description',
  turn: 'pages.settings.notificationsPanel.category_turn_description',
  dictation: 'pages.settings.notificationsPanel.category_dictation_description',
  agent: 'pages.settings.notificationsPanel.category_agent_description',
  cron: 'pages.settings.notificationsPanel.category_cron_description',
  approval: 'pages.settings.notificationsPanel.category_approval_description',
  hook: 'pages.settings.notificationsPanel.category_hook_description',
  heartbeat: 'pages.settings.notificationsPanel.category_heartbeat_description',
  subagent: 'pages.settings.notificationsPanel.category_subagent_description',
  taskrunner: 'pages.settings.notificationsPanel.category_taskrunner_description',
  skills: 'pages.settings.notificationsPanel.category_skills_description',
}

/** Sentinel for "this channel has no priority override". It is the select's
 *  COMPARED value, not its rendered text: the option renders
 *  `i18nT('…channel_default')` while `value` / `onValueChange` compare this
 *  string, so localising it in place would silently change what the handler
 *  matches on. Nothing persists it (choosing it PUTs `priority: null`) and the
 *  backend never emits it.
 *
 *  Left as the English phrase deliberately. Making it an opaque id is the right
 *  shape, but that rewrite lands on the same line the zero-tolerance
 *  `[added-lines]` i18n gate reads, and it is out of scope here — see the PR's
 *  follow-ups. */
const PRIORITY_SENTINEL = 'Channel default'
/** Catalog KEY for each priority level's label. The object keys are the wire
 *  values the backend stores and the select compares, so they never change;
 *  only the rendered text is translated. Keys, not strings, for the same
 *  module-load reason as the preset table: `priorityLabel()` resolves them
 *  during render. */
const PRIORITY_LABEL_KEYS: Record<string, string> = {
  critical: 'pages.settings.notificationsPanel.priority_critical',
  default: 'pages.settings.notificationsPanel.priority_default',
  passive: 'pages.settings.notificationsPanel.priority_passive',
}
const PRIORITY_OPTIONS = [PRIORITY_SENTINEL, ...Object.keys(PRIORITY_LABEL_KEYS)]

/** The user-facing label for a priority wire value. A value this build does
 *  not know (a newer backend) shows as-is rather than as a blank. */
function priorityLabel(priority: string): string {
  return Object.hasOwn(PRIORITY_LABEL_KEYS, priority) ? i18nT(PRIORITY_LABEL_KEYS[priority]) : priority
}

/** Hours a day gets when it is turned on, and what a schedule starts with:
 *  8:00 to 18:00 on weekdays, no sound at the weekend. */
const DEFAULT_SOUND_HOURS: SoundHours = { from: 8 * 60, to: 18 * 60 }
const DEFAULT_SOUND_DAYS: Array<SoundHours | null> = [...Array<SoundHours>(5).fill(DEFAULT_SOUND_HOURS), null, null]
const HOUR_STEP = 30

/** Times every half hour from `min` to `max` minutes after midnight, plus a
 *  saved `keep` off that grid, so the select never hides what is saved. */
function hourChoices(min: number, max: number, keep: number): number[] {
  const out: number[] = []
  for (let m = min; m <= max; m += HOUR_STEP) out.push(m)
  if (!out.includes(keep)) out.push(keep)
  return out.sort((a, b) => a - b)
}

/** A time of day in the app's locale. The end of the day is named, so a whole
 *  day does not read as 12:00 AM to 12:00 AM. */
const hourLabel = (minutes: number): string => minutes === MINUTES_PER_DAY
  ? i18nT('pages.settings.notificationsPanel.sound_hours_midnight')
  : fmtTime(new Date(2024, 0, 1, 0, minutes))

/** Shortest-turn choices for the toast, in seconds; `0` means every turn. A
 *  stored value outside this list is still offered, so the select never hides
 *  what is saved. */
const MIN_TURN_CHOICES = [0, 15, 60, 300] as const

const minTurnLabel = (seconds: number): string => {
  if (seconds === 0) return i18nT('pages.settings.notificationsPanel.notify_min_turn_every')
  const duration = seconds % 60 === 0
    ? fmtUnit(seconds / 60, 'minute', { unitDisplay: 'long' })
    : fmtUnit(seconds, 'second', { unitDisplay: 'long' })
  return i18nT('pages.settings.notificationsPanel.notify_min_turn_longer_than', { duration })
}

/** Shared style for the sound-preview buttons: the Sound card's "Test
 *  notification" button and the per-category "Test" buttons must stay
 *  visually identical, so both compose from this one string. */
const TEST_BTN_CLASS = 'px-3 py-1.5 rounded-md border border-border text-[12px] font-medium cursor-pointer bg-transparent text-muted hover:text-text hover:border-border-strong disabled:opacity-40 disabled:cursor-not-allowed transition-all font-body'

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

/** Catalog KEY for each system channel's "when does this fire?" tip, one entry
 *  per id in the backend's `SYSTEM_CHANNELS` (notifications/bus.py), pinned by
 *  test/test_notification_channel_tips.py. A channel with no entry (an app's,
 *  or a system channel this build does not know) shows no tip: a missing tip
 *  is better than a wrong one. Keys, not strings, for the same module-load
 *  reason as `PRESET_LABEL_KEY`. */
const CHANNEL_TIP_KEY: Record<string, string> = {
  'system.agent': 'pages.settings.notificationsPanel.channel_tip_agent',
  'system.approval': 'pages.settings.notificationsPanel.channel_tip_approval',
  'system.cron': 'pages.settings.notificationsPanel.channel_tip_cron',
  'system.heartbeat': 'pages.settings.notificationsPanel.channel_tip_heartbeat',
  'system.hook': 'pages.settings.notificationsPanel.channel_tip_hook',
  'system.monitor': 'pages.settings.notificationsPanel.channel_tip_monitor',
  'system.resources': 'pages.settings.notificationsPanel.channel_tip_resources',
  'system.safety_override': 'pages.settings.notificationsPanel.channel_tip_safety_override',
  'system.skills': 'pages.settings.notificationsPanel.channel_tip_skills',
  'system.subagent': 'pages.settings.notificationsPanel.channel_tip_subagent',
  'system.taskrunner': 'pages.settings.notificationsPanel.channel_tip_taskrunner',
  'system.terminal': 'pages.settings.notificationsPanel.channel_tip_terminal',
  'system.member': 'pages.settings.notificationsPanel.channel_tip_member',
  'system.apps': 'pages.settings.notificationsPanel.channel_tip_apps',
  'system.update': 'pages.settings.notificationsPanel.channel_tip_update',
  'system.turn': 'pages.settings.notificationsPanel.channel_tip_turn',
  'system.memory': 'pages.settings.notificationsPanel.channel_tip_memory',
  'system.relay': 'pages.settings.notificationsPanel.channel_tip_relay',
  'system.battery': 'pages.settings.notificationsPanel.channel_tip_battery',
  'system.crew_api': 'pages.settings.notificationsPanel.channel_tip_crew_api',
}

/** Human label for a channel within its group (drop the source prefix apps
 *  and system channels share with their group header). */
function channelLabel(c: NotificationChannel): string {
  const named = CHANNEL_LABELS[c.channel]
  if (named) return named()
  return c.channel.startsWith(`${c.source}.`) ? c.channel.slice(c.source.length + 1) : c.channel
}

/** `bridge_transports`: the chat apps the bridge has a sink for, the only ones a
 *  route may newly name. Absent from a gateway that predates it: nothing is offered. */
type ChannelsData = { channels?: NotificationChannel[]; bridge_transports?: string[] }
type ChannelPatch = { muted?: boolean; priority?: string | null } & BridgePatch
type ChannelField = 'muted' | 'priority' | 'deliver_to' | 'deliver_min_priority'
const CHANNELS_KEY = ['notification-channels'] as const
const CHANNEL_PATCH_KEY = ['notification-channel-patch'] as const

/** The stored settings fields a channel patch writes. An emptied route also
 *  drops the floor: the backend clears both together. */
function channelPatchFields(patch: ChannelPatch): ChannelField[] {
  const fields: ChannelField[] = []
  if (patch.muted !== undefined) fields.push('muted')
  if ('priority' in patch) fields.push('priority')
  if (patch.deliver_to !== undefined) fields.push('deliver_to')
  if (patch.deliver_min_priority !== undefined || patch.deliver_to?.length === 0) fields.push('deliver_min_priority')
  return fields
}

/** Per-channel notification settings: mute + priority override,
 *  grouped by source (System first, then apps). Protected channels render
 *  locked. Channels with stored settings but no live registration (app
 *  disabled) stay visible so mutes remain editable. */
function ChannelsSection({ patch }: { patch: (channel: string, settings: ChannelPatch) => void }) {
  const channelsQuery = useQuery<ChannelsData>({
    queryKey: CHANNELS_KEY,
    queryFn: api.notificationChannels,
  })
  const channels = channelsQuery.data?.channels
  const bridgeTransports = channelsQuery.data?.bridge_transports
  // Channels with a route save still in flight (its refetch included when
  // onSettled runs one: it awaits it). A route is written whole, so a later
  // save the server handled first would be undone by the earlier one; the
  // row holds new picks until then.
  const routeSaving = new Set(useMutationState({
    filters: { mutationKey: CHANNEL_PATCH_KEY, status: 'pending' },
    select: m => m.state.variables as { channel: string; settings: ChannelPatch } | undefined,
  }).filter(v => v && (v.settings.deliver_to !== undefined || v.settings.deliver_min_priority !== undefined)).map(v => v!.channel))

  if (channelsQuery.isError) {
    return (
      <SettingsSection title={i18nT('pages.settings.notificationsPanel.sources')}>
        {/* askAgent on: a failed list load — the page holds no draft. */}
        <ErrorNotice message={i18nT('pages.settings.notificationsPanel.failed_to_load_channels')} askAgent />
      </SettingsSection>
    )
  }
  // Never blank: the rail opens on this pane, so the loading gap and the
  // no-channels case each need a visible surface of their own.
  if (channels === undefined) {
    return (
      <SettingsSection title={i18nT('pages.settings.notificationsPanel.sources')}>
        <div aria-busy="true" className="flex flex-col gap-2">
          {[0, 1, 2].map(i => <div key={i} className="h-12 rounded-md bg-bg-elevated animate-pulse" />)}
        </div>
      </SettingsSection>
    )
  }
  if (channels.length === 0) {
    return (
      <SettingsSection title={i18nT('pages.settings.notificationsPanel.sources')}>
        <div className="text-[13px] text-muted py-3">{i18nT('pages.settings.notificationsPanel.no_channels')}</div>
      </SettingsSection>
    )
  }

  const sources = Array.from(new Set(channels.map(c => c.source)))
    .sort((a, b) => (a === 'system' ? -1 : b === 'system' ? 1 : compareText(a, b)))

  return (
    <SettingsSection title={i18nT('pages.settings.notificationsPanel.sources')} hint={i18nT('pages.settings.notificationsPanel.mute_notification_sources_or_override_their_prio')}>
      <div className="text-[12px] text-muted -mt-1 mb-2" data-setting-label={i18nT('pages.settings.notificationsPanel.sources')}>{i18nT('pages.settings.notificationsPanel.mute_notification_sources_or_override_their_prio_summary')}</div>
      {sources.map((source, i) => (
        <Fragment key={source}>
        {/* The source names its group, above the box like every group heading. */}
        <div className="flex items-center gap-1.5 mt-4 mb-2 text-[11px] font-semibold uppercase tracking-[.05em] text-muted">
          {source}
          {source !== 'system' && <span className="text-[10px] font-medium normal-case tracking-normal px-1.5 py-px rounded-full bg-accent-subtle text-accent">{i18nT('pages.settings.notificationsPanel.app')}</span>}
        </div>
        <SettingsCard index={i}>
          {channels.filter(c => c.source === source).map(c => {
            const muted = !!c.settings.muted
            const override = c.settings.priority
            return (
              <div key={c.channel} className={`flex flex-wrap items-center gap-2.5 py-1.5 ${muted || !c.registered ? 'opacity-60' : ''}`}>
                <div className="flex-1 min-w-0 basis-40">
                  <div className="text-[13px] text-text flex items-center gap-1.5">
                    {channelLabel(c)}
                    {c.protected && <Lock className="lucide-inline text-muted" aria-label={i18nT('pages.settings.notificationsPanel.protected_channel')} />}
                    {c.source === 'system' && Object.hasOwn(CHANNEL_TIP_KEY, c.channel) && <InfoTip text={i18nT(CHANNEL_TIP_KEY[c.channel])} placement="top" />}
                  </div>
                  <div className="text-[11px] text-muted">
                    {!c.registered
                      ? i18nT('pages.settings.notificationsPanel.channel_not_active_app_disabled_setting_retained')
                      : c.protected
                        ? i18nT('pages.settings.notificationsPanel.always_interrupts_cannot_be_muted_or_lowered')
                        : i18nT('pages.settings.notificationsPanel.default_priority', { priority: priorityLabel(c.default_priority || 'default') })}
                  </div>
                </div>
                {c.protected ? (
                  <span className="text-[11px] text-muted italic shrink-0">{i18nT('pages.settings.notificationsPanel.protected')}</span>
                ) : (
                  <>
                    {c.channel === 'system.battery' && <BatteryLevelSelect />}
                    <div className="shrink-0 w-full sm:w-48">
                      <Select
                        value={override ?? PRIORITY_SENTINEL}
                        onValueChange={v => patch(c.channel, { priority: v === PRIORITY_SENTINEL ? null : v })}
                      >
                        <SelectTrigger aria-label={i18nT('pages.settings.notificationsPanel.priority_for', { name: c.channel })}>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {PRIORITY_OPTIONS.map(opt => (
                            <SelectItem key={opt} value={opt}>
                              {opt === PRIORITY_SENTINEL
                                ? i18nT('pages.settings.notificationsPanel.channel_default')
                                : priorityLabel(opt)}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="shrink-0">
                      <Toggle
                        checked={!muted}
                        onChange={on => patch(c.channel, { muted: !on })}
                        label={i18nT('pages.settings.notificationsPanel.notifications_for', { name: c.channel })}
                      />
                    </div>
                  </>
                )}
                {/* Bell only (backend BELL_ONLY_CHANNELS): the bridge posts none of its notes. */}
                {c.channel !== CREW_API_CHANNEL && (
                  <DeliverToControl
                    channel={c.channel}
                    name={channelLabel(c)}
                    deliverTo={c.settings.deliver_to}
                    floor={c.settings.deliver_min_priority}
                    deliverable={bridgeTransports}
                    saving={routeSaving.has(c.channel)}
                    patch={patch}
                  />
                )}
              </div>
            )
          })}
        </SettingsCard>
        </Fragment>
      ))}
    </SettingsSection>
  )
}

/**
 * The OS-notification permission as one settings row. Three states, one
 * action: `default` offers the button (the click is the browser's required
 * user gesture), `granted` confirms, `denied` says where the browser keeps the
 * switch — this page cannot flip it, so it offers no button that would fail.
 * Unmounted entirely where the platform has no `Notification` at all, and in
 * an embedded instance pane, whose banners the hub window posts on its behalf
 * (`readNotificationPermission` reports `unsupported` there).
 */
function SystemNotificationsRow() {
  const { permission, request } = useNotificationPermission()
  if (permission === 'unsupported') return null
  const label = i18nT('pages.settings.notificationsPanel.system_notifications')
  return (
    <div data-setting-label={label} data-testid="system-notifications-row" className="flex items-center justify-between gap-4 py-1.5">
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-1.5">
          <div className="text-[13px] font-semibold text-text">{label}</div>
          <InfoTip text={i18nT('pages.settings.notificationsPanel.system_notifications_description')} placement="top" />
        </div>
        {permission === 'denied' && (
          <div className="text-[12px] text-muted mt-0.5">{i18nT('pages.settings.notificationsPanel.system_notifications_blocked')}</div>
        )}
      </div>
      {permission === 'granted' && (
        <span className="flex items-center gap-1 text-[12px] text-muted shrink-0"><Check className="lucide-inline text-ok" /> {i18nT('pages.settings.notificationsPanel.system_notifications_allowed')}</span>
      )}
      {permission === 'default' && (
        <button type="button" className={`${TEST_BTN_CLASS} whitespace-nowrap`} onClick={() => { void request() }}>
          {i18nT('pages.settings.notificationsPanel.allow_system_notifications')}
        </button>
      )}
    </div>
  )
}

/** One of a day's two times. */
function HourSelect({ value, choices, label, disabled, onChange }: {
  value: number; choices: number[]; label: string; disabled: boolean; onChange: (minutes: number) => void
}) {
  return (
    <div className="shrink-0 w-28">
      <SimpleSelect
        options={choices.map(String)}
        optionLabels={choices.map(hourLabel)}
        value={String(value)}
        onChange={v => onChange(Number(v))}
        disabled={disabled}
        aria-label={label}
        triggerFallback={hourLabel(value)}
      />
    </div>
  )
}

/** The weekly sound hours, Monday first: a switch per day and, while it is on,
 *  the times sound may play from and until. A later start pushes the end past
 *  it, so a day's hours are never empty. */
function SoundHoursRows({ days, disabled, onChange }: {
  days: Array<SoundHours | null>; disabled: boolean; onChange: (day: number, hours: SoundHours | null) => void
}) {
  return (
    <div className={`flex flex-col py-1.5 ${disabled ? 'opacity-40' : ''}`}>
      {days.map((hours, i) => {
        const day = fmtWeekday(i + 1, 'long')
        return (
          <div key={day} className="flex flex-wrap items-center gap-2.5 py-1">
            <span className="w-28 shrink-0 text-[13px] text-text">{day}</span>
            <Toggle
              checked={hours !== null}
              onChange={on => onChange(i, on ? DEFAULT_SOUND_HOURS : null)}
              disabled={disabled}
              label={i18nT('pages.settings.notificationsPanel.sound_hours_day', { day })}
            />
            {hours === null ? (
              <span className="text-[12px] text-muted">{i18nT('pages.settings.notificationsPanel.sound_hours_no_sound')}</span>
            ) : (
              // One unit, so a narrow screen wraps the whole range together.
              <div className="flex items-center gap-2.5">
                <HourSelect
                  value={hours.from}
                  choices={hourChoices(0, MINUTES_PER_DAY - HOUR_STEP, hours.from)}
                  label={i18nT('pages.settings.notificationsPanel.sound_hours_from', { day })}
                  disabled={disabled}
                  onChange={from => onChange(i, { from, to: Math.min(MINUTES_PER_DAY, Math.max(hours.to, from + HOUR_STEP)) })}
                />
                <span aria-hidden="true" className="text-muted">–</span>
                <HourSelect
                  value={hours.to}
                  choices={hourChoices((Math.floor(hours.from / HOUR_STEP) + 1) * HOUR_STEP, MINUTES_PER_DAY, hours.to)}
                  label={i18nT('pages.settings.notificationsPanel.sound_hours_to', { day })}
                  disabled={disabled}
                  onChange={to => onChange(i, { from: hours.from, to })}
                />
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

const MOUSE_HAPTICS_PLUGIN_KEY = ['mouse-haptics-plugin'] as const
const MOUSE_HAPTICS_STATUS_URL = `${HAPTICS_PLUGIN_ORIGIN}/v1/status`
const MOUSE_HAPTICS_SETUP_GUIDE = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/dashboard.md#mouse-haptics'
// A product name every language keeps verbatim, passed as a value because a catalog file cannot carry the inclusive-language marker this line needs.
const HAPTICS_MOUSE_MODEL = 'MX Master 4' // wokeignore:rule=master
const MOUSE_HAPTICS_PROBE_HTTP_ERROR = 'haptics_plugin_probe_http_error'
const MOUSE_HAPTICS_PROBE_NETWORK_ERROR = 'network'
const MOUSE_HAPTICS_PROBE_TIMEOUT = 'timeout'
const MOUSE_HAPTICS_SAVE_REFUSED = 'storage_write_refused'

type HapticsPluginProbeError = Error & { status?: number }

function hapticsPluginProbeReport(error: HapticsPluginProbeError, message: string): ErrorReport | undefined {
  if (error.status !== undefined) {
    return recordError({
      source: 'api',
      message,
      method: 'GET',
      endpoint: MOUSE_HAPTICS_STATUS_URL,
      status: error.status,
      code: MOUSE_HAPTICS_PROBE_HTTP_ERROR,
      detail: String(error),
    })
  }

  return recordTransportRejection({
    message,
    method: 'GET',
    endpoint: MOUSE_HAPTICS_STATUS_URL,
    code: isDeadlineError(error) ? MOUSE_HAPTICS_PROBE_TIMEOUT : MOUSE_HAPTICS_PROBE_NETWORK_ERROR,
  })
}

/**
 * What the dashboard can see of the Options+ plugin, shown under the Mouse
 * haptics switch. The plugin answers loopback pages only, so nothing is probed
 * from any other origin. The probe runs again when the window regains focus, so
 * a plugin installed in Options+ meanwhile shows up without a reload.
 */
function MouseHapticsPluginStatus() {
  const onLoopback = isLoopbackHostname(window.location.hostname)
  const pluginQuery = useQuery({
    queryKey: MOUSE_HAPTICS_PLUGIN_KEY,
    queryFn: async () => {
      try {
        const pluginFound = await identifyHapticsPlugin(window.fetch.bind(window))
        // The app-wide bridge may be waiting out its retry window after a failure; every probe that finds the plugin ends that wait.
        if (pluginFound) requestHapticsRecheck()
        return pluginFound
      } catch (error) {
        const probeError = error instanceof Error ? error as HapticsPluginProbeError : new Error(String(error))
        const message = i18nT('pages.settings.notificationsPanel.mouse_haptics_unreachable')
        const report = hapticsPluginProbeReport(probeError, message)
        throw report ? attachReport(probeError, report) : probeError
      }
    },
    enabled: onLoopback,
    // The plugin is on this computer, so the browser's offline flag says nothing about reaching it.
    networkMode: 'always',
    // A non-plugin answer is final, and a failed request is reported instead of retried.
    retry: false,
    staleTime: 0,
  })
  const pluginFound = pluginQuery.data === true
  const { refetch } = pluginQuery

  // React Query refetches on a visibility change only; a click back into a window left visible beside
  // Options+ fires `focus` alone, so probe again on it.
  useEffect(() => {
    if (!onLoopback) return
    const onFocus = () => { void refetch() }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [onLoopback, refetch])

  // Cached data can show connected before this mount's probe returns, so wake the bridge too.
  useEffect(() => {
    if (pluginFound) requestHapticsRecheck()
  }, [pluginFound])

  if (pluginQuery.isError) {
    return (
      <div data-testid="mouse-haptics-status" className="flex flex-col items-start gap-1 text-[12px] pb-1.5">
        <ErrorNotice
          message={i18nT('pages.settings.notificationsPanel.mouse_haptics_unreachable')}
          report={reportForError(pluginQuery.error)}
          variant="inline"
          askAgent
        />
        <span className="text-muted">
          <Trans
            i18nKey="pages.settings.notificationsPanel.mouse_haptics_install_guidance"
            components={{
              guide: (
                // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label -- <Trans> supplies this anchor's localized children from the <guide> run in the catalog value
                <a href={MOUSE_HAPTICS_SETUP_GUIDE} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" />
              ),
            }}
          />
        </span>
      </div>
    )
  }

  let status: ReactNode
  if (!onLoopback) {
    status = i18nT('pages.settings.notificationsPanel.mouse_haptics_loopback_only')
  } else if (pluginQuery.isPending) {
    status = i18nT('pages.settings.notificationsPanel.mouse_haptics_checking')
  } else if (pluginFound) {
    status = <><Check className="lucide-inline text-ok shrink-0" /> {i18nT('pages.settings.notificationsPanel.mouse_haptics_connected')}</>
  } else {
    // ONE key with the link interpolated as <guide>: two joined keys would pin every locale to English word order.
    status = (
      <Trans
        i18nKey="pages.settings.notificationsPanel.mouse_haptics_not_found"
        components={{
          guide: (
            // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label -- <Trans> substitutes this element for the <guide> run inside the `mouse_haptics_not_found` catalog value and supplies its children from that run, so the rendered anchor always carries the localized link text
            <a href={MOUSE_HAPTICS_SETUP_GUIDE} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" />
          ),
        }}
      />
    )
  }
  return (
    <div role="status" data-testid="mouse-haptics-status" className="flex items-center gap-1 text-[12px] text-muted pb-1.5">
      <span>{status}</span>
    </div>
  )
}

export function NotificationsPanel({ basePath }: { basePath?: string } = {}) {
  const [settings, setSettings] = useState(() => loadSoundSettings())
  const notifyChatComplete = useChatCompleteNotify()
  const minTurnSeconds = useChatCompleteMinSeconds()
  const quietWorkerChats = useQuietWorkerChats()
  const minTurnChoices = [...new Set<number>([...MIN_TURN_CHOICES, minTurnSeconds])].sort((a, b) => a - b)
  const [bannerEnabled, setBannerEnabled] = useState(() => loadBannerEnabled())
  const [unreadOnAttention, setUnreadOnAttention] = useState(() => loadUnreadOnAttention())
  const [mouseHapticsEnabled, setMouseHapticsEnabled] = useState(() => loadMouseHapticsEnabled())
  // A refused write (quota exhausted after reclaim, or storage blocked by policy) leaves the
  // switch where it was; this report says so under it and carries the key that was not written.
  const [mouseHapticsSaveFailed, setMouseHapticsSaveFailed] = useState<ErrorReport | null>(null)
  const changeMouseHaptics = (on: boolean) => {
    if (saveMouseHapticsEnabled(on)) {
      setMouseHapticsEnabled(on)
      setMouseHapticsSaveFailed(null)
      return
    }
    setMouseHapticsSaveFailed(recordError({
      source: 'system',
      message: i18nT('pages.settings.notificationsPanel.mouse_haptics_save_failed'),
      code: MOUSE_HAPTICS_SAVE_REFUSED,
      detail: MOUSE_HAPTICS_ENABLED_KEY,
    }))
  }

  // Cross-window sync: a settings write in ANOTHER tab (or the running session's
  // own useNotificationSound reacting to one) fires a DOM `storage` event here.
  // The same-window MC_SOUND_SETTINGS_CHANGED_EVENT never crosses tabs, so this
  // is the only way an open panel learns another window changed the sound
  // config. Reload through loadSoundSettings() (reusing its validation/clamping
  // and its adopt-DEFAULTS-on-clear behaviour where e.newValue is null) rather
  // than parsing e.newValue by hand.
  // How many times each category's choice has changed while this panel is
  // open, from this tab or another. Undo compares it with the count at the
  // delete, so it never puts back a category the user has touched since, even
  // one changed away and back to the same value.
  const categoryEdits = useRef<Partial<Record<SoundCategory, number>>>({})
  const lastPerCategory = useRef(settings.perCategory)
  const noteCategoryEdits = (next: SoundSettings['perCategory']) => {
    countCategoryChanges(categoryEdits.current, lastPerCategory.current, next)
    lastPerCategory.current = next
  }

  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      // Ignore writes to a different storageArea (e.g. sessionStorage in a
      // same-origin iframe). Guarded because a locked-down storageArea getter
      // can throw; on that failure fall through to the key filter alone.
      try {
        if (e.storageArea && e.storageArea !== localStorage) return
      } catch {
        /* locked-down storage: fall through to the key filter alone */
      }
      if (e.key === MOUSE_HAPTICS_ENABLED_KEY) {
        setMouseHapticsEnabled(loadMouseHapticsEnabled())
        return
      }
      // key === null is a whole-store clear() and must be honoured; otherwise
      // only our key matters.
      if (e.key !== null && e.key !== SOUND_STORAGE_KEY) return
      if (e.key === null) setMouseHapticsEnabled(loadMouseHapticsEnabled())
      const next = loadSoundSettings()
      if (e.key === SOUND_STORAGE_KEY) {
        // Count from this event's own before/after, not from a re-read:
        // events can queue, and by the time one runs storage may already hold
        // a later write that changed a category back.
        countCategoryChanges(categoryEdits.current, rawPerCategory(e.oldValue), rawPerCategory(e.newValue))
      } else {
        countCategoryChanges(categoryEdits.current, lastPerCategory.current, next.perCategory)
      }
      lastPerCategory.current = next.perCategory
      setSettings(next)
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])

  // Every write derives its next value from a FRESH persisted snapshot, not from
  // the `settings` React state, which can be stale relative to localStorage: a
  // cross-window write or the mutator function may have advanced a field the
  // panel's last render never saw. Merging `partial` onto the freshly loaded
  // snapshot means a local edit to one field can never silently clobber a newer
  // persisted value in another field.
  const applyUpdate = (mutate: (current: SoundSettings) => SoundSettings): boolean => {
    const next = mutate(loadSoundSettings())
    // Persist first; adopt into local state only if the write landed. On a
    // quota-dropped save, saveSoundSettings returns false and does NOT fire the
    // settings-changed event — so we keep the previous local state, leaving the
    // UI showing the persisted truth rather than a value that vanishes on
    // reload.
    if (!saveSoundSettings(next)) return false
    setSettings(next)
    return true
  }

  // A user's own category change: counted, unlike the clean-up a delete or an
  // undo does, so a later undo leaves it alone.
  const applyCategoryEdit = (mutate: (current: SoundSettings) => SoundSettings): boolean => {
    const ok = applySetting(mutate)
    if (ok) noteCategoryEdits(loadSoundSettings().perCategory)
    return ok
  }

  // A sound, volume or category change that could not be saved. The control
  // snaps back to the saved value, so this notice says why.
  const [soundSaveFailed, setSoundSaveFailed] = useState(false)
  const applySetting = (mutate: (current: SoundSettings) => SoundSettings): boolean => {
    const ok = applyUpdate(mutate)
    setSoundSaveFailed(!ok)
    return ok
  }

  const update = (partial: Partial<SoundSettings>) => {
    applySetting(current => ({ ...current, ...partial }))
  }

  // Re-render when a mute runs out, so the row reads Off again by itself.
  const [, setMuteExpired] = useState(0)
  useEffect(() => {
    const left = (settings.mutedUntil ?? 0) - Date.now()
    if (left <= 0) return
    const timer = window.setTimeout(() => setMuteExpired(n => n + 1), left)
    return () => window.clearTimeout(timer)
  }, [settings.mutedUntil])

  const setCategoryPreset = (cat: SoundCategory, preset: SoundChoice): boolean =>
    applyCategoryEdit(current => ({ ...current, perCategory: { ...current.perCategory, [cat]: preset } }))

  const clearCategoryOverride = (cat: SoundCategory): boolean =>
    applyCategoryEdit(current => {
      const { [cat]: _drop, ...rest } = current.perCategory
      void _drop
      return { ...current, perCategory: rest }
    })

  // Checked again against the sounds saved NOW, not the panel's last render:
  // another tab may have saved a sound since, and adding over it would
  // overwrite it. Returns the problems found (empty when saved), or null when
  // the save itself failed.
  const addCustomSound = (name: string, tones: ToneStep[]): string[] | null => {
    const next = loadSoundSettings()
    const problems = validateCustomTone(name, tones, allCustomSounds(next))
    if (problems.length > 0) return problems
    next.customTones = { ...(next.customTones ?? {}), [name]: tones }
    if (!saveSoundSettings(next)) return null
    setSettings(next)
    return []
  }

  // The bytes go to IndexedDB first, under a key made for this write, and the
  // record that makes the sound pickable second, so a saved record always has
  // bytes behind it. The record is checked twice against the sounds saved NOW:
  // before the bytes are written, and again after, because another tab may
  // have taken the name or the last slot while they were. Bytes whose record
  // is not saved are deleted; the key is this write's own, so that clean-up
  // can never touch another sound's bytes.
  const addCustomFile = async (name: string, file: Blob, meta: CustomFileMeta): Promise<string[] | null> => {
    const first = validateCustomFile(name, meta, allCustomSounds(loadSoundSettings()))
    if (first.length > 0) return first
    const key = newSoundFileKey()
    if (!(await putSoundFile(key, file))) return null
    const next = loadSoundSettings()
    const problems = validateCustomFile(name, meta, allCustomSounds(next))
    if (problems.length > 0) {
      await deleteSoundFile(key)
      return problems
    }
    const record: StoredFileMeta = { bytes: meta.bytes, seconds: meta.seconds, key }
    next.customFiles = Object.assign(Object.create(null) as CustomFiles, next.customFiles, { [name]: record })
    if (!saveSoundSettings(next)) {
      await deleteSoundFile(key)
      return null
    }
    setSettings(next)
    return []
  }

  // Deleting a sound also clears every category that was set to it, so no
  // picker is left pointing at a sound that no longer exists. A sound file's
  // bytes stay in IndexedDB, under its key, so Undo can restore it.
  const removeCustomSound = (name: string): (() => UndoResult | Promise<UndoResult>) | null => {
    const before = loadSoundSettings()
    const isFile = !Object.hasOwn(before.customTones ?? {}, name) && Object.hasOwn(before.customFiles ?? {}, name)
    const id: SoundChoice = isFile ? fileSoundId(name) : customSoundId(name)
    const tones = isFile ? undefined : before.customTones?.[name]
    const meta = isFile ? before.customFiles?.[name] : undefined
    const usedBy = (Object.entries(before.perCategory) as Array<[SoundCategory, SoundChoice]>)
      .filter(([, v]) => v === id).map(([cat]) => cat)
    const ok = applyUpdate(current => {
      const { [name]: _gone, ...rest } = (isFile ? current.customFiles : current.customTones) ?? {}
      void _gone
      const perCategory = Object.fromEntries(
        Object.entries(current.perCategory).filter(([cat, v]) => v !== id || cat === 'all'),
      ) as SoundSettings['perCategory']
      if (perCategory.all === id) perCategory.all = 'chime'
      return isFile
        ? { ...current, customFiles: rest as CustomFiles, perCategory }
        : { ...current, customTones: rest as CustomTones, perCategory }
    })
    if (!ok || !(tones || meta)) return ok ? () => 'ok' : null
    // The delete's own clean-up is not a user edit: take it in silently, then
    // remember each category's count as of now.
    lastPerCategory.current = loadSoundSettings().perCategory
    const editsAtDelete = { ...categoryEdits.current }
    // Undo puts back this one sound, and each category that used it unless
    // the user has set that category to something else since. It merges into
    // the settings as they are now, so nothing saved after the delete is lost.
    const restore = (): UndoResult => {
      let result: UndoResult = 'ok'
      const saved = applyUpdate(current => {
        // The same checks as adding it, always: a sound restored past the
        // limit, or over one the user has since saved under that name, would
        // be dropped on load or would replace the newer sound.
        const problems = isFile
          ? validateCustomFile(name, meta, allCustomSounds(current))
          : validateCustomTone(name, tones, allCustomSounds(current))
        if (problems.includes('too_many')) result = 'full'
        else if (problems.length > 0) result = 'taken'
        if (result !== 'ok') return current
        const perCategory = { ...current.perCategory }
        for (const cat of usedBy) {
          const untouched = (categoryEdits.current[cat] ?? 0) === (editsAtDelete[cat] ?? 0)
            && (cat === 'all' ? perCategory.all === 'chime' : perCategory[cat] === undefined)
          if (untouched) perCategory[cat] = id
        }
        // No prototype, as on load: a sound named `__proto__` must be
        // restored as its own entry, not hit Object.prototype's setter.
        if (isFile) {
          const customFiles: CustomFiles = Object.assign(Object.create(null) as CustomFiles, current.customFiles)
          customFiles[name] = meta as StoredFileMeta
          return { ...current, customFiles, perCategory }
        }
        const customTones: CustomTones = Object.assign(Object.create(null) as CustomTones, current.customTones)
        customTones[name] = tones as ToneStep[]
        return { ...current, customTones, perCategory }
      })
      if (saved) lastPerCategory.current = loadSoundSettings().perCategory
      return result !== 'ok' ? result : saved ? 'ok' : 'failed'
    }
    if (!isFile) return restore
    // A sound file's bytes can be gone by the time Undo is pressed: another
    // tab opening this pane collects bytes no record points at. Restoring the
    // record then would bring back a sound that plays nothing, so Undo says
    // the file is gone instead.
    const key = (meta as StoredFileMeta).key
    return async () => ((await getSoundFile(key)) ? restore() : 'gone')
  }

  // Sound files whose bytes are not in this browser are forgotten, with the
  // categories set to them, like a delete with no Undo. Records are matched by
  // their storage key, not their name, so a sound saved again under the same
  // name since the check began is left alone. This is clean-up, not a user
  // edit, so the category counts Undo reads are moved past it.
  const dropMissingFiles = (missingKeys: ReadonlySet<string>) => {
    let dropped = false
    const ok = applyUpdate(current => {
      const customFiles: CustomFiles = Object.assign(Object.create(null) as CustomFiles, current.customFiles)
      const ids = new Set<string>()
      for (const [n, m] of Object.entries(customFiles)) {
        if (missingKeys.has(m.key)) { delete customFiles[n]; ids.add(fileSoundId(n)) }
      }
      if (ids.size === 0) return current
      dropped = true
      const perCategory = Object.fromEntries(
        Object.entries(current.perCategory).filter(([cat, v]) => !ids.has(v as string) || cat === 'all'),
      ) as SoundSettings['perCategory']
      if (perCategory.all && ids.has(perCategory.all)) perCategory.all = 'chime'
      return { ...current, customFiles, perCategory }
    })
    if (ok && dropped) lastPerCategory.current = loadSoundSettings().perCategory
  }

  const fallback = settings.perCategory.all ?? 'chime'
  const smartOn = useSmartNotificationKept()
  // What a notification with no sound of its own plays: `fallback`, or Smart notification's.
  const usual = presetForKind(undefined, settings)
  const now = Date.now()
  const muted = isTimedMuteRunning(settings, now)

  // The channel save lives here, not in ChannelsSection: the rail unmounts the
  // Sources pane on switch, so an in-pane failure notice would vanish silently
  // while onError rolled the value back. The notice renders in the SubNav
  // banner slot instead, which stays mounted across rail switches.
  const qc = useQueryClient()
  // The value the server last confirmed for each channel field that has a
  // patch in flight, keyed `channel` + field. A rollback restores this, not
  // the value its own patch replaced: when two patches to one field overlap,
  // the second one's "before" is the first one's optimistic value, which the
  // server may never have held.
  const persistedRef = useRef(new Map<string, { value: unknown; pending: number }>())
  const fieldKey = (channel: string, k: string) => JSON.stringify([channel, k])
  // Each channel's latest save and its PUT. A channel's saves go out one at a
  // time, each once the one before it answered, so the server handles the
  // later click last and keeps it; other channels' saves do not wait.
  const lastSave = useRef(new Map<string, { vars: object; put: Promise<unknown> }>())
  const patchMut = useMutation({
    mutationKey: CHANNEL_PATCH_KEY,
    mutationFn: (vars: { channel: string; settings: ChannelPatch }) => {
      const put = (lastSave.current.get(vars.channel)?.put ?? Promise.resolve())
        .catch(() => undefined)
        .then(() => api.updateNotificationChannelSettings(vars.channel, vars.settings))
      lastSave.current.set(vars.channel, { vars, put })
      return put
    },
    // Optimistic update; the PUT is authoritative — a failure rolls back the
    // fields this patch set and the refetch below re-syncs with the server.
    onMutate: ({ channel, settings }) => {
      const touched = channelPatchFields(settings)
      const before = qc.getQueryData<ChannelsData>(CHANNELS_KEY)?.channels?.find(c => c.channel === channel)?.settings
      const applied = { ...before }
      if (settings.muted !== undefined) { if (settings.muted) applied.muted = true; else delete applied.muted }
      if ('priority' in settings) { if (settings.priority) applied.priority = settings.priority; else delete applied.priority }
      if (settings.deliver_to !== undefined) {
        if (settings.deliver_to.length) applied.deliver_to = settings.deliver_to
        else { delete applied.deliver_to; delete applied.deliver_min_priority }
      }
      if (settings.deliver_min_priority !== undefined) applied.deliver_min_priority = settings.deliver_min_priority
      qc.setQueryData<ChannelsData>(CHANNELS_KEY, prev => prev && {
        ...prev,
        channels: prev.channels?.map(c => {
          if (c.channel !== channel) return c
          const next = { ...c.settings }
          for (const k of touched) { if (applied[k] === undefined) delete next[k]; else Object.assign(next, { [k]: applied[k] }) }
          return { ...c, settings: next }
        }),
      })
      for (const k of touched) {
        const key = fieldKey(channel, k)
        const entry = persistedRef.current.get(key) ?? { value: before?.[k], pending: 0 }
        entry.pending += 1
        persistedRef.current.set(key, entry)
      }
      return { touched, applied }
    },
    onSuccess: (_data, { channel }, ctx) => {
      for (const k of ctx.touched) {
        const entry = persistedRef.current.get(fieldKey(channel, k))
        if (entry) entry.value = ctx.applied[k]
      }
    },
    // Field-scoped compare-and-set, NOT a whole-list snapshot restore: a
    // snapshot taken before this patch would also undo every LATER patch that
    // landed meanwhile (another channel, or the other field of this one).
    // Restore only the fields this patch set, only where the cache still holds
    // this patch's own value, and to the value the server last confirmed. Same
    // rule as chat-sidebar/folders.ts.
    onError: (_err, { channel }, ctx) => {
      if (!ctx) return
      qc.setQueryData<ChannelsData>(CHANNELS_KEY, prev => prev && {
        ...prev,
        channels: prev.channels?.map(c => {
          if (c.channel !== channel) return c
          const next = { ...c.settings }
          for (const k of ctx.touched) {
            // By value: the cache holds its own copy of a route array
            // (setQueryData's structural sharing), never `applied`'s reference.
            if (JSON.stringify(next[k]) !== JSON.stringify(ctx.applied[k])) continue
            const persisted = persistedRef.current.get(fieldKey(channel, k))?.value
            if (persisted === undefined) delete next[k]
            else Object.assign(next, { [k]: persisted })
          }
          return { ...c, settings: next }
        }),
      })
    },
    onSettled: (_data, _err, vars, ctx) => {
      const { channel } = vars
      for (const k of ctx?.touched ?? []) {
        const key = fieldKey(channel, k)
        const entry = persistedRef.current.get(key)
        if (entry && --entry.pending <= 0) persistedRef.current.delete(key)
      }
      // Only the channel's latest save re-reads the list. A read now, with a
      // later save of this channel still to land, would show the earlier
      // click again; that later save re-reads when it settles.
      if (lastSave.current.get(channel)?.vars !== vars) return
      return qc.invalidateQueries({ queryKey: CHANNELS_KEY })
    },
  })
  const patchChannel = (channel: string, settings: ChannelPatch) => patchMut.mutate({ channel, settings })

  // askAgent on: mute/priority are toggle-only and the optimistic value was
  // already rolled back to the persisted one, so nothing is left to lose.
  const banner = patchMut.isError ? (
    <ErrorNotice
      className="mb-2 animate-rise"
      message={i18nT('pages.settings.notificationsPanel.failed_to_save_channel_setting')}
      onDismiss={() => patchMut.reset()}
      askAgent
    />
  ) : soundSaveFailed ? (
    // No hand-off: a hand-off leaves the page, and the Custom sounds add form
    // (CustomSoundsSection below) may hold an unsaved draft name and tone rows
    // that would be lost.
    <ErrorNotice
      className="mb-2 animate-rise"
      message={i18nT('pages.settings.notificationsPanel.sound_save_failed')}
      onDismiss={() => setSoundSaveFailed(false)}
    />
  ) : null

  const railItems: SubNavItem[] = [
    { key: 'sources', label: i18nT('pages.settings.notificationsPanel.sources'), icon: <RadioTower size={16} /> },
    { key: 'alerts', label: i18nT('pages.settings.notificationsPanel.desktop_alerts'), icon: <Bell size={16} /> },
    { key: 'sound', label: i18nT('pages.settings.notificationsPanel.sound'), icon: <Volume2 size={16} /> },
    { key: 'percategory', label: i18nT('pages.settings.notificationsPanel.per_category_sounds'), icon: <ListMusic size={16} /> },
    { key: 'custom', label: i18nT('pages.settings.notificationsPanel.custom_sounds'), icon: <Music size={16} /> },
  ]

  return (
    <SettingsSubNav
      items={railItems}
      basePath={basePath}
      guideTargetPrefix="settings.sub.notifications."
      railWidth={220}
      listLabel={i18nT('settings.tabs.notifications.label')}
      banner={banner}
    >
      {(active, select) => {
        switch (active) {

        case 'sources':
          return (
            <>
              <SmartNotificationSetting />
              <ChannelsSection patch={patchChannel} />
              <AppSessionMuteSection />
            </>
          )

        case 'alerts':
          return (
      <>
      <SettingsSection title={i18nT('pages.settings.notificationsPanel.desktop_alerts')}>
        <SettingsCard>
          <DoNotDisturbRow />
          <SystemNotificationsRow />
          {/* Adopted into local state only when the write lands, so the switch
              never shows a value that vanishes on reload. */}
          <SettingsToggle
            label={i18nT('pages.settings.notificationsPanel.show_banner_for_new_notifications')}
            hint={i18nT('pages.settings.notificationsPanel.show_banner_for_new_notifications_description')}
            checked={bannerEnabled}
            onChange={v => { if (saveBannerEnabled(v)) setBannerEnabled(v) }}
          />
          {/* Writing through `saveChatCompleteNotify` rather than `safeSetItem`
              is what makes the toggle work at all: enabling it is a user
              gesture the OS permission prompt accepts, alongside the explicit
              "Allow" row above. */}
          <SettingsToggle
            label={i18nT('pages.settings.notificationsPanel.notify_when_a_background_chat_finishes')}
            hint={i18nT('pages.settings.notificationsPanel.notify_when_a_background_chat_finishes_description')}
            checked={notifyChatComplete}
            onChange={saveChatCompleteNotify}
          />
          <SettingsSelect
            label={i18nT('pages.settings.notificationsPanel.notify_min_turn')}
            hint={i18nT('pages.settings.notificationsPanel.notify_min_turn_description')}
            value={String(minTurnSeconds)}
            options={minTurnChoices.map(String)}
            optionLabels={minTurnChoices.map(minTurnLabel)}
            onChange={v => saveChatCompleteMinSeconds(Number(v))}
            disabled={!notifyChatComplete}
          />
          <SettingsToggle
            /* no-config-key: browser-local preference */
            label={i18nT('pages.settings.notificationsPanel.quiet_worker_chats')}
            description={i18nT('pages.settings.notificationsPanel.quiet_worker_chats_description')}
            checked={quietWorkerChats}
            onChange={saveQuietWorkerChats}
          />
          <SettingsToggle
            label={i18nT('pages.settings.notificationsPanel.unread_only_when_done_or_waiting')}
            hint={i18nT('pages.settings.notificationsPanel.unread_only_when_done_or_waiting_description')}
            checked={unreadOnAttention}
            onChange={v => { if (saveUnreadOnAttention(v)) setUnreadOnAttention(v) }}
          />
        </SettingsCard>
      </SettingsSection>
      <PushSection />
      </>
          )

        case 'sound':
          return (
      <SettingsSection title={i18nT('pages.settings.notificationsPanel.sound')}>
        <SettingsCard>
          <SettingsToggle
            label={i18nT('pages.settings.notificationsPanel.play_sound_on_new_notifications')}
            checked={settings.enabled}
            onChange={v => update({ enabled: v })}
          />
          <SettingsSelect
            label={i18nT('pages.settings.notificationsPanel.mute_sounds')}
            hint={i18nT('pages.settings.notificationsPanel.mute_sounds_description')}
            value={muted ? MUTED_NOW : 'off'}
            options={[...(muted ? [MUTED_NOW] : []), ...MUTE_CHOICES]}
            optionLabels={[
              ...(muted ? [i18nT('pages.settings.notificationsPanel.muted_until', { time: fmtTime(settings.mutedUntil) })] : []),
              ...MUTE_CHOICES.map(c => muteLabel(c, now)),
            ]}
            onChange={v => {
              if (v === 'off') update({ mutedUntil: undefined })
              else update({ mutedUntil: muteEnd(v as Exclude<MuteChoice, 'off'>, Date.now()) })
            }}
            disabled={!settings.enabled}
          />
          <SettingsToggle
            label={i18nT('pages.settings.notificationsPanel.sound_hours')}
            hint={i18nT('pages.settings.notificationsPanel.sound_hours_description')}
            checked={settings.schedule?.on ?? false}
            onChange={on => applySetting(current => ({ ...current, schedule: { on, days: current.schedule?.days ?? DEFAULT_SOUND_DAYS } }))}
            disabled={!settings.enabled}
          />
          {settings.schedule?.on && (
            <SoundHoursRows
              days={settings.schedule.days}
              disabled={!settings.enabled}
              onChange={(day, hours) => applySetting(current => ({
                ...current,
                schedule: { on: true, days: (current.schedule?.days ?? DEFAULT_SOUND_DAYS).map((d, j) => (j === day ? hours : d)) },
              }))}
            />
          )}
          <div className="flex flex-col gap-1.5 py-1.5" data-setting-label={i18nT('pages.settings.notificationsPanel.volume')}>
            {/* Slider is correctly associated via htmlFor+id (a range input can't be nested); label-has-for's nesting requirement is a false positive here. */}
            <label htmlFor="mc-volume-slider" className="text-[13px] font-semibold text-text">{i18nT('pages.settings.notificationsPanel.volume')}</label>
            <div className="text-[12px] text-muted">{Math.round(settings.volume * 100)}%</div>
            <input
              id="mc-volume-slider"
              aria-label={i18nT('pages.settings.notificationsPanel.volume')}
              type="range" min={0} max={100} step={5}
              value={Math.round(settings.volume * 100)}
              onChange={e => update({ volume: Number(e.target.value) / 100 })}
              disabled={!settings.enabled}
              className="w-full accent-[var(--accent)]"
            />
          </div>
          {/* Plays, at the current volume, the same sample a real notification
              with no category override would play (`usual`),
              so the user can dial in volume without triggering a real event.
              Labelled "Test sound", not "Test notification": no notification is
              created or delivered, and a user debugging missing notifications
              must not conclude delivery works because a tone played. Disabled
              conditions mirror the per-category Test buttons below: sound off,
              fallback set to none, or volume at zero all mean a click would be
              a silent no-op. The Default (all categories) row below keeps its
              own trailing Test button even though it runs the same action:
              that one serves in-place audition while choosing sounds in the
              per-category grid, this one serves volume dialing next to the
              slider — removing either forces a scroll across cards mid-task
              (maintainer decision on PR review). */}
          <div className="py-1.5">
            <button
              type="button"
              onClick={() => playPreset(usual, settings.volume)}
              disabled={!settings.enabled || usual === 'none' || settings.volume === 0}
              className={TEST_BTN_CLASS}
            >
              {i18nT('pages.settings.notificationsPanel.test_sound')}
            </button>
          </div>
        </SettingsCard>
        <SettingsCard index={1}>
          {/* The row names the mouse and the plugin the switch needs, so the setup cost shows before it is turned on.
              A buzz goes out only with an audible chime, so the switch does nothing while sound is off.
              The row says so while it is disabled: a greyed switch alone gives no reason. */}
          <SettingsToggle
            /* no-config-key: browser-local preference */
            label={i18nT('pages.settings.notificationsPanel.mouse_haptics')}
            hint={i18nT('pages.settings.notificationsPanel.mouse_haptics_description')}
            description={(
              <>
                <div>{i18nT('pages.settings.notificationsPanel.mouse_haptics_requirement', { mouseModel: HAPTICS_MOUSE_MODEL })}</div>
                {!settings.enabled && <div>{i18nT('pages.settings.notificationsPanel.mouse_haptics_needs_sound')}</div>}
              </>
            )}
            checked={mouseHapticsEnabled}
            onChange={changeMouseHaptics}
            disabled={!settings.enabled}
          />
          {/* askAgent on: every control on this sub-page persists as it changes, so the hand-off loses nothing. */}
          {mouseHapticsSaveFailed && (
            <ErrorNotice
              variant="inline"
              className="pb-1.5"
              message={mouseHapticsSaveFailed.message}
              report={mouseHapticsSaveFailed}
              askAgent
              onDismiss={() => setMouseHapticsSaveFailed(null)}
              testId="mouse-haptics-save-failed"
            />
          )}
          {mouseHapticsEnabled && settings.enabled && <MouseHapticsPluginStatus />}
        </SettingsCard>
      </SettingsSection>
          )

        case 'percategory':
          return (
      <SettingsSection title={i18nT('pages.settings.notificationsPanel.per_category_sounds')}>
        <SettingsCard>
          {CATEGORY_ROWS.map(cat => {
            const hasOverride = cat !== 'all' && settings.perCategory[cat] !== undefined
            // Preview EXACTLY what runtime would play: presetForKind applies the
            // built-in category default (approval -> pulse) and the global
            // all='none' silence rule. A naive `perCategory[cat] ?? fallback`
            // diverged from playback for approval (showed the fallback, played
            // pulse). 'all' has no kind, so it previews the fallback directly.
            const effective: SoundChoice = cat === 'all'
              ? fallback
              : presetForKind(cat, settings)
            // What the row plays with no sound of its own.
            const inherited = presetForKind(cat, { ...settings, perCategory: { ...settings.perCategory, [cat]: undefined } })
            const selectValue: string = cat === 'all'
              ? fallback
              : (hasOverride ? (settings.perCategory[cat] as SoundChoice) : DEFAULT_SENTINEL)
            const opts = [...(cat === 'all' ? PRESET_OPTIONS : OVERRIDE_OPTIONS), ...customOptions(settings)]
            const optLabels = cat === 'all' ? presetLabels(settings) : overrideLabels(settings, inherited)
            return (
              <div key={cat} className="flex flex-wrap items-end gap-x-2">
                <div className="flex-1 min-w-0">
                  <SettingsSelect
                    label={i18nT(CATEGORY_LABEL_KEY[cat])}
                    hint={i18nT(CATEGORY_DESCRIPTION_KEY[cat])}
                    value={selectValue}
                    options={opts}
                    optionLabels={optLabels}
                    onChange={v => {
                      if (v === DEFAULT_SENTINEL) {
                        if (clearCategoryOverride(cat) && inherited !== 'none') playPreset(inherited, settings.volume)
                      } else if (setCategoryPreset(cat, v as SoundChoice) && v !== 'none') {
                        playPreset(v as SoundChoice, settings.volume)
                      }
                    }}
                    disabled={!settings.enabled}
                  />
                </div>
                <button
                  type="button"
                  onClick={() => playPreset(effective, settings.volume)}
                  disabled={!settings.enabled || effective === 'none' || settings.volume === 0}
                  className={`mb-2 ${TEST_BTN_CLASS}`}
                >
                  {i18nT('pages.settings.notificationsPanel.test')}
                </button>
                {cat === 'all' && smartOn && (
                  <p className="basis-full text-[12px] text-muted pb-2">{i18nT('pages.settings.notificationsPanel.category_all_smart_note')}</p>
                )}
              </div>
            )
          })}
        </SettingsCard>
      </SettingsSection>
          )

        case 'custom':
          return (
            <CustomSoundsSection
              customTones={settings.customTones ?? {}}
              customFiles={settings.customFiles ?? {}}
              volume={settings.volume}
              enabled={settings.enabled}
              onAdd={addCustomSound}
              onAddFile={addCustomFile}
              onRemove={removeCustomSound}
              onMissingFiles={dropMissingFiles}
              onChooseWhereItPlays={() => select('percategory')}
            />
          )

        default:
          return null
        }
      }}
    </SettingsSubNav>
  )
}
