/**
 * A bot's own switch that keeps its sessions in the person's Sessions list, and
 * the hook behind the global one.
 *
 * Two settings, one rule (`crew_mode.mate_lists_sessions`): the global
 * `dashboard.show_bot_sessions_in_list` lists every bot's sessions, and while it
 * is on no bot's own switch applies; while it is off, each bot's own
 * `show_sessions_in_list` (off by default) decides for that bot.
 *
 * Only the bot's own switch sits at the top of its Sessions list, in the Profile
 * card and the bot page side panel; the global one lives in Settings > Chat >
 * Sessions (`ShowAllBotsSessionsRow`). While the global one is on, the bot's
 * switch reads on, cannot be pressed, and its line says the Settings switch is why.
 * Both read the full config query (`['kirocrewConfig']`), which every refresh
 * frame re-reads, and the gateway sends one when either setting is saved, so every
 * list and switch follows.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import { List } from 'lucide-react'
import { api, type MemberRosterRow } from '../../api/client'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, Toggle } from '../../components/ui'
import { uiLocation } from '../../uiLocations/uiLocation'
import { RowGroup, RowStatic } from './profileRow'

/** The full config read (`GET /api/config/kirocrew`): any refresh frame re-reads it. */
const CONFIG_QUERY_KEY = ['kirocrewConfig'] as const

interface ListingConfig { dashboard?: { show_bot_sessions_in_list?: boolean } }

/** The global switch: its saved value, the shown value while a save runs, and the
 *  config read's own state, shared by every place that offers it. */
export function useAllBotsSessionsSwitch() {
  const queryClient = useQueryClient()
  const cfg = useQuery<ListingConfig>({ queryKey: CONFIG_QUERY_KEY, queryFn: () => api.kirocrewConfig() })
  const flip = useMutation({
    mutationFn: (want: boolean) => api.updateDashboardConfig({ show_bot_sessions_in_list: want }),
    onSuccess: (_data, want) => {
      queryClient.setQueryData<ListingConfig>(CONFIG_QUERY_KEY, (old) =>
        old ? { ...old, dashboard: { ...old.dashboard, show_bot_sessions_in_list: want } } : old)
      void queryClient.invalidateQueries({ queryKey: ['dashboardConfig'] })
    },
  })
  const saved = cfg.data?.dashboard?.show_bot_sessions_in_list === true
  return {
    cfg,
    on: flip.isPending ? (flip.variables ?? saved) : saved,
    set: (want: boolean) => flip.mutate(want),
    pending: flip.isPending,
    saveFailed: flip.isError && !flip.isPending,
  }
}

/** The config read failed with nothing cached: the switches cannot show a value,
 *  so say so with an in-place retry. */
export function AllBotsConfigLoadNotice({ cfg }: { cfg: ReturnType<typeof useAllBotsSessionsSwitch>['cfg'] }) {
  const { t } = useTranslation()
  if (!cfg.isError || cfg.data) return null
  return (
    /* No hand-off: the bots page may hold an unsent draft, and in Settings the
       ChatPanel's `localRoleOther` / `localBudget` / `localKeepChars` drafts stay
       mounted; "Ask the agent" would navigate away and discard them. */
    <ErrorNotice
      message={t('pages.settings.crewmatesSection.failed_to_load')}
      testId="bot-sessions-in-list-load-error"
      footer={
        <Btn onClick={() => { void cfg.refetch() }} disabled={cfg.isFetching} data-testid="bot-sessions-in-list-retry">
          {t('pages.settings.crewmatesSection.retry')}
        </Btn>
      }
    />
  )
}

export interface BotSessionListSwitchesProps {
  member: Pick<MemberRosterRow, 'name' | 'show_sessions_in_list'>
  /** The bot's name as the page shows it. */
  displayName: string
}

export default function BotSessionListSwitches({ member, displayName }: BotSessionListSwitchesProps) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const all = useAllBotsSessionsSwitch()
  const botFlip = useMutation({
    mutationFn: (want: boolean) => api.updateKirocrewAgent(member.name, { show_sessions_in_list: want }),
    onSuccess: (_data, want) => {
      queryClient.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
        rows?.map((r) => (r.name === member.name ? { ...r, show_sessions_in_list: want } : r)))
    },
  })

  const botSaved = member.show_sessions_in_list === true
  const botOn = botFlip.isPending ? (botFlip.variables ?? botSaved) : botSaved
  const botLabel = t('pages.membersPage.bot_sessions_this_switch', { name: displayName })
  // While the Settings switch lists every bot, this one cannot change anything,
  // so its line names that switch instead of saying what this one does.
  const settingsPlace = [t('nav.settings'), t('settings.tabs.chat.label'), t('pages.settings.chatPanel.sessions')].join(' > ')
  const sub = all.on
    ? t('pages.membersPage.bot_sessions_this_switch_all_on', { place: settingsPlace })
    : t('pages.membersPage.bot_sessions_this_switch_desc', { name: displayName })
  const failed = all.saveFailed || (botFlip.isError && !botFlip.isPending)
  const loaded = !!all.cfg.data
  const subId = useId()

  return (
    <div className="flex flex-col gap-2" data-testid="bot-session-list-switches">
      <RowGroup>
        <RowStatic icon={<List size={16} />} tone="accent" label={botLabel} sub={sub} subId={subId} testId="bot-sessions-in-list-this" wrap>
          <Toggle checked={all.on || botOn} onChange={(v) => botFlip.mutate(v)} busy={botFlip.isPending} disabled={all.on || !loaded} label={botLabel} describedBy={subId} {...uiLocation('members.bot-sessions-switch')} />
        </RowStatic>
      </RowGroup>
      <AllBotsConfigLoadNotice cfg={all.cfg} />
      {/* No hand-off: the bots page may hold an unsent draft, and "Ask the agent"
          would navigate away and discard it. */}
      <ErrorNotice message={failed ? t('pages.settings.crewmatesSection.failed_to_save') : null} testId="bot-sessions-in-list-error" />
    </div>
  )
}
