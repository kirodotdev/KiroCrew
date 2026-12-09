/**
 * Settings > Notifications > Desktop alerts > Do not disturb: one select that
 * starts or ends the gateway's Do Not Disturb, for a time (the Mute sounds
 * choices) or until someone picks Off. Saved to the gateway, so it applies to
 * every device, every person on the install and chat app deliveries, unlike the
 * Sound pane's per-browser "Mute sounds".
 */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { SettingsSelect } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'
import { fmtTime } from '../../i18n/format'
import { NOTIFICATION_DND_KEY, useNotificationDnd } from '../../hooks/useNotificationDnd'
import { MUTE_CHOICES, MUTED_NOW, muteEnd, muteLabel, type MuteChoice } from './muteChoices'

/** The select's only value while the setting cannot be read: never a guessed Off. */
const UNKNOWN = 'unknown'
/** The choice that turns it on with no end time. */
const MANUAL = 'manual'
const DND_CHOICES = [...MUTE_CHOICES, MANUAL] as const

type DndSave = { until: number | null } | { manual: true }

function dndChoiceLabel(choice: typeof DND_CHOICES[number], now: number): string {
  return choice === MANUAL
    ? i18nT('pages.settings.notificationsPanel.dnd_until_off')
    : muteLabel(choice, now)
}

/** What the select shows while Do Not Disturb runs: its end time, or that it waits for Off. */
function dndOnLabel(endMs: number | null): string {
  return endMs === null
    ? i18nT('pages.settings.notificationsPanel.dnd_on_manual')
    : i18nT('pages.settings.notificationsPanel.dnd_on_until', { time: fmtTime(endMs) })
}

export function DoNotDisturbRow() {
  const qc = useQueryClient()
  const { endMs, manual, loadFailed } = useNotificationDnd()
  const save = useMutation({
    mutationFn: (body: DndSave) => api.setNotificationDnd(body),
    // Re-read rather than cache the answer, which can land after a newer frame.
    // The cancel is for a first read, which invalidating alone would join.
    onSuccess: () => {
      void qc.cancelQueries({ queryKey: NOTIFICATION_DND_KEY })
      return qc.invalidateQueries({ queryKey: NOTIFICATION_DND_KEY })
    },
  })
  const now = Date.now()
  const on = manual || endMs !== null
  return (
    <>
      {/* Disabled when the read failed: "Off" would be a guess, not the gateway's state. */}
      <SettingsSelect
        label={i18nT('pages.settings.notificationsPanel.do_not_disturb')}
        description={i18nT('pages.settings.notificationsPanel.do_not_disturb_exceptions')}
        hint={i18nT('pages.settings.notificationsPanel.do_not_disturb_description')}
        value={loadFailed ? UNKNOWN : on ? MUTED_NOW : 'off'}
        options={loadFailed ? [UNKNOWN] : [...(on ? [MUTED_NOW] : []), ...DND_CHOICES]}
        optionLabels={loadFailed ? [i18nT('pages.settings.notificationsPanel.dnd_state_unknown')] : [
          ...(on ? [dndOnLabel(endMs)] : []),
          ...DND_CHOICES.map(c => dndChoiceLabel(c, now)),
        ]}
        onChange={v => {
          if (v === MUTED_NOW || v === UNKNOWN) return
          if (v === MANUAL) save.mutate({ manual: true })
          else if (v === 'off') save.mutate({ until: null })
          else save.mutate({ until: muteEnd(v as Exclude<MuteChoice, 'off'>, Date.now()) / 1000 })
        }}
        busy={save.isPending}
        disabled={loadFailed}
      />
      {/* askAgent on for both notices: the select holds no draft, and a failed
          read or save leaves the gateway's state as it was, so leaving loses nothing. */}
      {loadFailed && (
        <ErrorNotice
          className="mt-1"
          message={i18nT('pages.settings.notificationsPanel.dnd_load_failed')}
          report={reportForError(qc.getQueryState(NOTIFICATION_DND_KEY)?.error)}
          askAgent
        />
      )}
      {save.isError && (
        <ErrorNotice
          className="mt-1"
          message={i18nT('pages.settings.notificationsPanel.dnd_save_failed')}
          report={reportForError(save.error)}
          onDismiss={() => save.reset()}
          askAgent
        />
      )}
    </>
  )
}
