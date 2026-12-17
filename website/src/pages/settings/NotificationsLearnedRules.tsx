/**
 * Settings → Notifications → Sources → Learned rules: the switch for "Learn when
 * to ping from my answers" (`dashboard.note_feedback`), then every rule two
 * matching answers made, grouped by Bot, one row per Bot and channel.
 *
 * This is the one list of rules. A rule whose Bot is gone stays listed, under
 * its slug, until it is undone. Undo is the machine owner's only, as the
 * gateway's DELETE is; a Shared Crew teammate reads the list, as with the
 * channel settings. Undo works with the switch off too, which keeps the rules
 * for when it is turned on again.
 */
import { useEffect, useId, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { api } from '../../api/client'
import { saveFailureText } from '../../api/apiError'
import { notificationBotRulesQuery } from '../../api/noteFeedback'
import ErrorNotice from '../../components/ErrorNotice'
import { useNoteFeedbackGate, useUndoRule } from '../../components/notifications/NoteFeedback'
import { channelIdLabel } from '../../components/notifications/notificationChannels'
import { SettingsCard, SettingsSection, SettingsToggle } from '../../components/settings'
import { Btn } from '../../components/ui'
import { compareText } from '../../i18n/format'
import type { NoteLearnedRule, NotificationBotRule } from '../../types'
import { setConfigPathValue } from './useOptimisticConfigPaths'

const NOTE_FEEDBACK_PATH = 'dashboard.note_feedback'

const RULE_LABEL_KEY: Record<NoteLearnedRule, string> = {
  now: 'pages.settings.notificationsLearnedRules.rule_now',
  digest: 'pages.settings.notificationsLearnedRules.rule_digest',
  silent: 'pages.settings.notificationsLearnedRules.rule_silent',
}

function RuleRow({ rule, canUndo, onUndone }: { rule: NotificationBotRule; canUndo: boolean; onUndone: () => void }) {
  const { t } = useTranslation()
  const undo = useUndoRule(onUndone)
  const nameId = useId()
  return (
    <div className="flex flex-wrap items-center gap-2.5 py-1.5" data-testid="learned-rule-row">
      <div id={nameId} className="flex-1 min-w-0 basis-40">
        <div className="text-[13px] text-text">{channelIdLabel(rule.source)}</div>
        <div className="text-[12px] text-muted">{t(RULE_LABEL_KEY[rule.rule])}</div>
      </div>
      {canUndo && (
        <Btn className="shrink-0" aria-describedby={nameId} busy={undo.isPending} onClick={() => undo.mutate(rule)}>
          {t('components.notifications.noteFeedback.undo')}
        </Btn>
      )}
      {/* askAgent on: the Sources pane holds no draft, and a failed Undo removed nothing. */}
      <ErrorNotice
        variant="inline"
        className="basis-full"
        testId="learned-rule-undo-error"
        message={undo.isError ? t('components.notifications.noteFeedback.undo_failed') : null}
        askAgent
      />
    </div>
  )
}

export function LearnedRulesSection() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const gate = useNoteFeedbackGate()
  const configQ = useQuery<{ dashboard?: { note_feedback?: unknown } }>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const save = useMutation({
    mutationFn: (value: boolean) => api.patchConfig(NOTE_FEEDBACK_PATH, value),
    onSuccess: (_data, value) => {
      if (qc.getQueryData(['kirocrewConfig']) !== undefined) {
        qc.setQueryData(['kirocrewConfig'], (cfg: unknown) => setConfigPathValue(cfg, NOTE_FEEDBACK_PATH, value))
      }
    },
    // A failed request may still have been applied, so the server says which
    // value stands either way.
    onSettled: () => qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }),
  })
  const rulesQ = useQuery(notificationBotRulesQuery)

  // Undo takes its row (and its button) away; focus lands on the list rather
  // than on the page, unless the reader has moved on.
  const listRef = useRef<HTMLDivElement>(null)
  const refocus = useRef(false)
  useEffect(() => {
    if (!refocus.current) return
    refocus.current = false
    const active = document.activeElement
    if (!active || active === document.body) listRef.current?.focus()
  }, [rulesQ.data])

  const checked = save.isPending ? save.variables : configQ.data?.dashboard?.note_feedback === true
  const ownerError = gate.owner.failed ? t('pages.settings.notificationsLearnedRules.owner_check_failed') : null
  const switchError = save.isError
    ? saveFailureText(save.error, t('pages.settings.notificationsLearnedRules.save_failed'))
    : configQ.isError ? t('pages.settings.notificationsLearnedRules.switch_load_failed') : null

  const groups = new Map<string, { label: string; rules: NotificationBotRule[] }>()
  for (const rule of rulesQ.data ?? []) {
    const group = groups.get(rule.bot)
    if (group) group.rules.push(rule)
    else groups.set(rule.bot, { label: rule.name || rule.bot, rules: [rule] })
  }
  const sorted = [...groups.entries()].sort(([, a], [, b]) => compareText(a.label, b.label))

  return (
    <SettingsSection title={t('pages.settings.notificationsLearnedRules.title')}>
      {/* askAgent on: the Sources pane holds no draft, and a refused switch rolls back. */}
      <ErrorNotice variant="inline" className="mb-2" message={switchError} testId="learned-rules-switch-error" askAgent />
      <SettingsCard>
        <SettingsToggle
          configKey="dashboard.note_feedback"
          label={t('pages.settings.notificationsLearnedRules.toggle_label')}
          hint={t('pages.settings.notificationsLearnedRules.toggle_hint')}
          checked={checked === true}
          onChange={value => save.mutate(value)}
          disabled={!configQ.isSuccess}
          busy={save.isPending}
        />
      </SettingsCard>
      {/* askAgent on: the Sources pane holds no draft. */}
      <ErrorNotice variant="inline" impact="partial" className="mt-2" message={ownerError} testId="learned-rules-owner-error" askAgent />
      <div ref={listRef} tabIndex={-1} className="focus:outline-none" data-testid="learned-rules-list">
        {rulesQ.isError ? (
          // askAgent on: a failed list load, and the page holds no draft.
          <ErrorNotice message={t('pages.settings.notificationsLearnedRules.load_failed')} askAgent testId="learned-rules-load-error" />
        ) : rulesQ.data === undefined ? (
          <div aria-busy="true" className="h-12 rounded-md bg-bg-elevated animate-pulse" />
        ) : sorted.length === 0 ? (
          <div className="text-[13px] text-muted py-2" data-testid="learned-rules-empty">{t('pages.settings.notificationsLearnedRules.empty')}</div>
        ) : sorted.map(([bot, group], i) => (
          <div key={bot} data-testid="learned-rules-group">
            <div className="mt-4 mb-2 text-[12px] font-semibold text-muted truncate">{group.label}</div>
            <SettingsCard index={i + 1}>
              {[...group.rules]
                .sort((a, b) => compareText(channelIdLabel(a.source), channelIdLabel(b.source)))
                .map(rule => (
                  <RuleRow key={rule.source} rule={rule} canUndo={gate.canUndo} onUndone={() => { refocus.current = true }} />
                ))}
            </SettingsCard>
          </div>
        ))}
      </div>
    </SettingsSection>
  )
}
