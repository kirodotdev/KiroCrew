import { useEffect, useId } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { apiErrorCode, saveFailureText } from '../../api/apiError'
import { SettingsField } from '../../components/settings'
import SimpleSelect from '../../components/SimpleSelect'
import { APPROVAL_SEGMENTS, segmentLine, segmentText } from '../../components/ApprovalModePicker'
import ErrorNotice, { HiddenWhileWaiting } from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { GuideTrustRootRegion } from '../../guide/trustRoot'
import { useAppSelector } from '../../store'
import { i18nT } from '../../i18n/t'

/** `computer_use.desktop_agent.start_mode`, the strictest first. */
const MODES = ['normal', 'trust_reads', 'approve_for_me'] as const
type StartMode = typeof MODES[number]
type StartModeConfig = {
  computer_use?: { desktop_agent?: { start_mode?: string } }
  dashboard?: { default_approval_mode?: string }
}

function modeIcon(mode: StartMode) {
  const segment = APPROVAL_SEGMENTS.find(s => s.key === mode)
  return <span className={segment?.color}>{segment?.icon}</span>
}

/** Where `config.local.json` holds the mode, the gateway's answer names the file to change. */
const saveError = (err: Error): string => apiErrorCode(err) === 'config_overlay_owned'
  ? err.message
  : saveFailureText(err, i18nT('desktopAgent.card.save_failed'))

/** The approval mode a new chat of the panel starts on: the stored one, or the stricter one that
 *  is set for all chats, or Normal where the policy disables that. Like Default Approval Mode it
 *  does not say where the engine or a profile rules a mode out, which the guide does. A mode the
 *  policy disables is not offered. What a mode lets through, or why it cannot be picked now, is
 *  one line under its name, in the open list alone. */
export default function DesktopAgentStartModeRow() {
  const queryClient = useQueryClient()
  const controlId = useId()
  // No push says that another window or the CLI saved a mode: read again on each open and return.
  const config = useQuery<StartModeConfig>({
    queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig(), refetchOnMount: 'always',
  })
  // The window's own `focus`: the query's listens to `visibilitychange`, which two windows
  // side by side never fire.
  const { refetch } = config
  useEffect(() => {
    const onFocus = () => { void refetch() }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [refetch])
  const status = useAppSelector(s => s.dashboard.status)
  const disabledModes = status?.disabled_approval_modes ?? []
  const save = useMutation({
    mutationFn: (mode: StartMode) => api.patchConfig('computer_use.desktop_agent.start_mode', mode),
    // The answer is the whole config in effect, which an overlay can hold on another mode.
    onSuccess: (answer: StartModeConfig) => {
      queryClient.setQueryData<StartModeConfig>(['kirocrewConfig'], prev => prev && ({ ...prev, ...answer }))
    },
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: ['kirocrewConfig'] }) },
  })
  const options = MODES.filter(mode => mode === 'normal' || !disabledModes.includes(mode))
  const saved = save.isPending ? save.variables : config.data?.computer_use?.desktop_agent?.start_mode
  // Until the config and the first status frame are read, no mode is claimed.
  const known = config.data !== undefined && status != null
  const everyChat = config.data?.dashboard?.default_approval_mode
  const cap = everyChat === 'normal_all_chats' ? 'normal' : everyChat === 'trust_reads' ? 'trust_reads' : 'approve_for_me'
  const capped = (mode: StartMode) => MODES.indexOf(mode) > MODES.indexOf(cap)
  const wanted = MODES.find(mode => mode === saved) ?? 'normal'
  const start = options.find(mode => mode === (capped(wanted) ? cap : wanted)) ?? 'normal'
  const picked = start === saved ? start : undefined
  // With none picked the select holds this name, no option's value: a pick is then a change, and is stored.
  const name = known ? segmentText(start).label : undefined
  const label = i18nT('desktopAgent.card.start_mode')
  const unread = i18nT('pages.settings.notificationsLearnedRules.switch_load_failed')
  // A gateway from before the setting names no mode, starts chats as it always did and refuses a save.
  if (config.data && saved === undefined) return null
  return (
    <>
      {/* A trust root, as the chat's picker is: no guide resolves or points at a grant. */}
      <GuideTrustRootRegion>
        <SettingsField label={label} controlId={controlId} layout="inline-fixed" configKey="computer_use.desktop_agent.start_mode">
          <SimpleSelect
            id={controlId}
            aria-label={label}
            title={name}
            value={name === undefined ? '' : picked ?? name}
            options={[...options]}
            optionLabels={options.map(mode => segmentText(mode).label)}
            optionIcons={options.map(modeIcon)}
            optionSublines={options.map(mode => capped(mode)
              ? i18nT('desktopAgent.card.start_mode_capped', { setting: i18nT('settings.chat.defaultApprovalMode.label') })
              : segmentLine(mode))}
            optionDisabled={options.map(capped)}
            wrapSublines
            contentClassName="min-w-[min(20rem,calc(100vw-2rem))]"
            triggerContent={name}
            triggerFallback={name}
            onChange={mode => save.mutate(mode as StartMode)}
            disabled={!known}
            busy={save.isPending}
          />
        </SettingsField>
      </GuideTrustRootRegion>
      {/* No hand-off: the limit fields under More on this page hold drafts that commit on blur. */}
      {config.isError && (
        // The page's own read: while the connection banner shows, both step aside for it.
        <div className="flex flex-wrap items-center gap-2">
          <ErrorNotice variant="inline" read message={unread} testId="desktop-agent-start-mode-unread" className="min-w-0 pb-1" />
          <HiddenWhileWaiting read message={unread}>
            <Btn onClick={() => { void config.refetch() }} disabled={config.isFetching} busy={config.isFetching} data-testid="desktop-agent-start-mode-retry">
              {i18nT('pages.settings.computerUsePanel.retry')}
            </Btn>
          </HiddenWhileWaiting>
        </div>
      )}
      <ErrorNotice variant="inline" message={save.isError ? saveError(save.error) : null} testId="desktop-agent-start-mode-error" className="pb-1" />
    </>
  )
}
