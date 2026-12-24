/**
 * An administrator's next steps on a new server: the card at the top of the
 * Machines page that walks them from a fresh install to a first runner people
 * can use.
 *
 * Each step reads the server as it is (sign-in providers, members, runner
 * pools and their runners), so a step ticks itself once it is done wherever it
 * was done from, and the card leaves for good once every step is done or the
 * administrator dismisses it on this browser.
 *
 * Sign-in is done once a provider is connected or a second member exists (a
 * local account added with a password, or someone who signed in), and the
 * administrator can mark it done themselves on this browser: a server that
 * keeps only local accounts has nothing more to set up.
 */
import { useQuery } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { useState } from 'react'
import { Check, ChevronRight, X } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { FirstRunConfetti } from '../../components/FirstRunConfetti'
import { Btn, IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { portalApi } from '../api'
import { QK, useServerInfo } from '../queries'
import { POOLS_PATH, settingsPath } from '../routes'
import { ART, ArtMark } from '../art'

export const SETUP_DISMISSED_KEY = 'pcs-setup-dismissed'
/** Set when the administrator marks the sign-in step done on this browser. */
export const SIGN_IN_MARKED_DONE_KEY = 'pcs-setup-sign-in-done'

interface Step {
  id: string
  label: string
  hint: string
  done: boolean
  action: string
  go: () => void
  /** Ticks the step by hand, for a step the server's state cannot prove. */
  markDone?: () => void
}

/** The steps still to take, or null while the server's state is loading. */
export function useSetupSteps(enabled: boolean): Step[] | null {
  const navigate = useNavigate()
  const info = useServerInfo()
  const pools = useQuery({ queryKey: QK.pools, queryFn: portalApi.listPoolsAdmin, enabled, staleTime: 15_000 })
  const members = useQuery({ queryKey: QK.members, queryFn: portalApi.listMembers, enabled, staleTime: 15_000 })
  const [signInMarked, setSignInMarked] = useState(() => safeGetItem(SIGN_IN_MARKED_DONE_KEY) === '1')
  if (!enabled || !info.data || !pools.data || !members.data) return null
  return [
    {
      id: 'sign-in',
      label: i18nT('kiroCrewServer.setupSteps.sign_in'),
      hint: i18nT('kiroCrewServer.setupSteps.sign_in_hint'),
      done: signInMarked || info.data.providers.length > 0 || members.data.length > 1,
      action: i18nT('kiroCrewServer.setupSteps.sign_in_action'),
      go: () => navigate(settingsPath('sign_in')),
      markDone: () => {
        safeSetItem(SIGN_IN_MARKED_DONE_KEY, '1')
        setSignInMarked(true)
      },
    },
    {
      id: 'pool',
      label: i18nT('kiroCrewServer.setupSteps.pool'),
      hint: i18nT('kiroCrewServer.setupSteps.pool_hint'),
      done: pools.data.length > 0,
      action: i18nT('kiroCrewServer.setupSteps.pool_action'),
      go: () => navigate(POOLS_PATH),
    },
    {
      id: 'runner',
      label: i18nT('kiroCrewServer.setupSteps.runner'),
      hint: i18nT('kiroCrewServer.setupSteps.runner_hint'),
      // A sandbox service starts a runner only once a chat needs one.
      done: pools.data.some(p => p.runners_online > 0 || !!p.cloud_provider),
      action: i18nT('kiroCrewServer.setupSteps.runner_action'),
      go: () => navigate(POOLS_PATH),
    },
  ]
}

export function SetupChecklist({ steps, celebrate, onDismiss }: { steps: Step[]; celebrate: boolean; onDismiss: () => void }) {
  const next = steps.find(s => !s.done)
  const done = steps.filter(s => s.done).length
  return (
    <motion.section
      initial={{ opacity: 0, y: -8 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -8 }}
      className="relative mb-5 rounded-xl border border-accent-subtle bg-card p-4"
      aria-labelledby="pcs-setup-title"
      data-testid="setup-checklist"
    >
      {celebrate && <div className="mb-2 flex justify-center"><FirstRunConfetti /></div>}
      <div className="flex items-start gap-3">
        {!celebrate && <ArtMark art={ART.settings} size={44} />}
        <div className="min-w-0 flex-1">
          <h2 id="pcs-setup-title" className="m-0 text-base font-semibold text-text-strong">
            {celebrate ? i18nT('kiroCrewServer.setupSteps.welcome_title') : i18nT('kiroCrewServer.setupSteps.title')}
          </h2>
          <p className="m-0 mt-0.5 text-[13px] text-muted">
            {i18nT('kiroCrewServer.setupSteps.progress', { done, total: steps.length })}
          </p>
        </div>
        <IconButton aria-label={i18nT('kiroCrewServer.common.dismiss')} onClick={onDismiss} data-testid="setup-dismiss" className="mc-touch-hit"><X size={14} /></IconButton>
      </div>
      <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-bg-hover" aria-hidden="true">
        <motion.div
          className="h-full rounded-full bg-accent"
          initial={{ width: 0 }}
          animate={{ width: `${(done / steps.length) * 100}%` }}
          transition={{ duration: 0.6, ease: 'easeOut' }}
        />
      </div>
      {/* A step's action sits beside its text where the card has room and under
          it, on the text's edge, where it does not: beside it on a phone it left
          the text a column a word or two wide. Gated on the card, not the screen. */}
      <ol className="@container/steps m-0 mt-3 flex list-none flex-col gap-1 p-0">
        {steps.map((s, i) => (
          <li
            key={s.id}
            className={`grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 gap-y-2 rounded-lg px-2 py-2 @[30rem]/steps:grid-cols-[auto_minmax(0,1fr)_auto] ${s === next ? 'bg-accent-subtle' : ''}`}
            data-testid={`setup-step-${s.id}`}
            data-done={s.done ? 'true' : 'false'}
          >
            <span
              aria-hidden="true"
              className={`inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[12px] font-semibold ${
                s.done ? 'bg-ok text-ok-fg' : s === next ? 'bg-accent text-accent-fg' : 'border border-border text-muted'
              }`}
            >
              {s.done ? <Check size={13} /> : i + 1}
            </span>
            <div className="min-w-0 flex-1">
              <div className={`text-[13.5px] font-medium ${s.done ? 'text-muted line-through' : 'text-text-strong'}`}>
                {s.label}
                {s.done && <span className="sr-only"> {i18nT('kiroCrewServer.setupSteps.done')}</span>}
              </div>
              {!s.done && <div className="text-[12.5px] text-muted">{s.hint}</div>}
            </div>
            {!s.done && (
              <div className="col-start-2 flex flex-wrap items-center gap-2 justify-self-start @[30rem]/steps:col-start-3" data-testid={`setup-actions-${s.id}`}>
                {s.markDone && (
                  <Btn onClick={s.markDone} data-testid={`setup-mark-done-${s.id}`} className="whitespace-nowrap">
                    <Check className="lucide-inline" aria-hidden="true" />
                    {i18nT('kiroCrewServer.setupSteps.mark_done')}
                  </Btn>
                )}
                <Btn primary={s === next} onClick={s.go} data-testid={`setup-go-${s.id}`} className="whitespace-nowrap">
                  {s.action}
                  <ChevronRight className="lucide-inline" aria-hidden="true" />
                </Btn>
              </div>
            )}
          </li>
        ))}
      </ol>
    </motion.section>
  )
}
