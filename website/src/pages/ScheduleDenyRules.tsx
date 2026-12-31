/**
 * The deny rules the owner allowed for one cron job, in the job's dialog.
 *
 * A run a deny rule refused raises a note that links here with the rule named
 * (`?job=<id>&denyRule=<rule>`). The dialog then offers, for that rule: allow it
 * for this job, allow it once and run the job now, or dismiss. Below that, every
 * rule the job already allows, each with Remove. The gateway sends
 * `deny_rule_allows` only to the owner (null for anyone else), so nobody else
 * sees anything to act on, and the route refuses them anyway.
 */
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ShieldAlert, X } from 'lucide-react'
import { api } from '../api/client'
import { useAppSelector } from '../store'
import { Btn, IconButton } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import type { CronJob, Notification } from '../types'
import { i18nT } from '../i18n/t'

const DENY_ANSWER = 'border-border-strong bg-bg-elevated max-w-full whitespace-normal break-words text-left'

type Action = 'allow' | 'remove' | 'once'

/** The refused command and what the rule guards against, from the newest
 *  refusal note for *jobId* and *rule*, or null. Read from the bell list the
 *  gateway wrote, never from the link, so a crafted link cannot put words in
 *  the owner's mouth. */
export function refusalOf(notes: readonly Notification[], jobId: string, rule: string): { command: string; about: string } | null {
  for (let i = notes.length - 1; i >= 0; i--) {
    const n = notes[i]
    if ((n as { deny_job?: unknown }).deny_job !== jobId || n.i18n?.id !== 'cron_deny_refused_offer') continue
    const named = (n.actions || []).some(a => {
      const q = new URLSearchParams((a.url || '').split('?')[1] || '')
      return q.get('job') === jobId && q.get('denyRule') === rule
    })
    const command = n.i18n.params?.command
    const about = n.i18n.params?.about
    if (named && typeof command === 'string' && command) return { command, about: typeof about === 'string' ? about : '' }
  }
  return null
}

export default function ScheduleDenyRules({ job, offerRule, onDismissOffer, onSaved }: {
  job: CronJob
  /** The rule a refusal note named, or null when the dialog was not opened from one. */
  offerRule: string | null
  onDismissOffer: () => void
  onSaved: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  // The version of the job on screen when the dialog opened: an allow is for what
  // the owner reviewed, never for an edit that landed while the dialog was open.
  const [seenWork] = useState(job.deny_rule_work ?? '')
  const notes = useAppSelector(s => s.notifications.items)
  const change = useMutation({
    // An allow carries the version of the job shown, so it never lands on a job changed since.
    mutationFn: ({ action, rule }: { action: Action; rule: string }) =>
      api.cronDenyRule(job.id, action, rule, action === 'remove' ? undefined : seenWork),
    onMutate: () => setError(null),
    onSuccess: (_res, { action }) => { if (action !== 'remove') onDismissOffer(); onSaved() },
    onError: (e: unknown) => setError(e instanceof Error ? e.message : i18nT('pages.schedulePage.failed')),
  })
  const allowed = job.deny_rule_allows
  if (allowed == null) return null
  // Offered only for a refusal the gateway's own note records, never a link alone.
  const named = offerRule && !allowed.some(a => a.rule === offerRule || a.label === offerRule) ? offerRule : null
  const refusal = named ? refusalOf(notes, job.id, named) : null
  const offered = refusal ? named : null
  if (!offered && allowed.length === 0) return null
  const busy = change.isPending
  // The job changed since the dialog opened: the prompt on screen is not what would run.
  const changed = (job.deny_rule_work ?? '') !== seenWork
  const command = refusal?.command
  return (
    <div className="flex flex-col gap-1.5" data-testid="schedule-deny-rules">
      {offered && (
        <div className="flex flex-col gap-2 px-3 py-2.5 rounded-lg bg-warn-subtle text-warn-text" role="note" data-testid="schedule-deny-offer">
          {/* Dismiss sits in the header, apart from the two answers below. */}
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold min-w-0 break-words">
              <ShieldAlert size={14} className="lucide-inline shrink-0" aria-hidden="true" />
              {i18nT('pages.schedulePage.deny_offer_text_command', { rule: offered, command })}
            </div>
            <IconButton className="shrink-0" aria-label={i18nT('pages.schedulePage.deny_offer_dismiss')} onClick={onDismissOffer}>
              <X size={14} aria-hidden="true" />
            </IconButton>
          </div>
          {/* What the rule guards against, so the owner knows what an allow lets through:
              its description or note, else what it matches. */}
          <div className="text-[12px] break-words" data-testid="schedule-deny-about">
            {refusal?.about
              ? i18nT('pages.schedulePage.deny_offer_about', { about: refusal.about })
              : i18nT('pages.schedulePage.deny_offer_about_pattern', { rule: offered })}
          </div>
          {changed ? (
            <div className="text-[12px]" data-testid="schedule-deny-changed">{i18nT('pages.schedulePage.deny_offer_changed')}</div>
          ) : (
          <>
          {/* Wraps, and the long label breaks, so a long rule never pushes an answer out of a narrow dialog. */}
          <div className="flex flex-wrap gap-2 min-w-0">
            {/* Both answers in the warn tone of the chat's override control, never filled:
                each lets a refused command run, so neither looks like the default next step. */}
            <Btn disabled={busy} className={DENY_ANSWER} onClick={() => change.mutate({ action: 'once', rule: offered })}>
              <ShieldAlert size={12} className="shrink-0 text-warn" />
              {i18nT('components.notifications.systemNote.cron_deny_allow_once_action')}
            </Btn>
            {/* The standing answer names the rule it allows for good. */}
            <Btn disabled={busy} className={DENY_ANSWER} onClick={() => change.mutate({ action: 'allow', rule: offered })}>
              <ShieldAlert size={12} className="shrink-0 text-warn" />
              {i18nT('pages.schedulePage.deny_offer_allow_job', { rule: offered })}
            </Btn>
          </div>
          <div className="text-[12px]">{i18nT('pages.schedulePage.deny_offer_hint')}</div>
          </>
          )}
        </div>
      )}
      {allowed.length > 0 && (
        <>
          <div className="text-[12px] text-muted font-medium">{i18nT('pages.schedulePage.deny_rules_heading')}</div>
          <ul className="flex flex-col gap-1">
            {allowed.map(a => (
              <li key={a.rule} className="flex items-center justify-between gap-2 min-w-0">
                <code className="text-[12px] font-mono break-all text-text min-w-0">{a.label}</code>
                {/* Removing restores the rule, so it is not drawn as a danger action. */}
                <Btn disabled={busy} onClick={() => change.mutate({ action: 'remove', rule: a.rule })}>
                  {i18nT('pages.schedulePage.deny_rule_remove')}
                </Btn>
              </li>
            ))}
          </ul>
        </>
      )}
      {/* No hand-off: this sits in the job dialog above the JobForm, whose unsaved draft a hand-off's navigation would drop. */}
      <ErrorNotice message={error} testId="schedule-deny-rules-error" />
    </div>
  )
}
