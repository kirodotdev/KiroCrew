import { useId, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { api, type KiroUsageRefreshResponse } from '../api/client'
import { isUsagePausePercent, parseKiroUsagePayload, USAGE_PAUSE_MAX_PERCENT, USAGE_PAUSE_MIN_PERCENT } from '../api/kiroUsage'
import type { KiroUsagePause } from '../api/kiroUsageTypes'
import { useSecondClock } from '../hooks/useSecondClock'
import { fmtPercent } from '../i18n/format'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'
import InfoTip from './InfoTip'
import { fmtResetTime } from './KiroUsageWindows'
import { Btn, Input } from './ui'

const ENABLED_PATH = 'agent.usage_pause_enabled'
const PERCENT_PATH = 'agent.usage_pause_percent'

interface PauseWrite {
  percent?: number
  enabled?: boolean
  /** Read usage now, so the gateway judges the rule on a fresh reading. */
  refresh?: boolean
}

interface PauseWritten {
  /** The refresh's answer, when one was asked for and came back. */
  reading?: KiroUsageRefreshResponse
  /** The refresh asked for failed: the rule is saved, but judged on the reading held. */
  readFailed: boolean
}

/** Write the rule, then, when asked, refresh the reading. A refresh the gateway is already
 *  running (409) is no failure: its reading lands in the usage query's re-read. */
async function writePause(next: PauseWrite): Promise<PauseWritten> {
  if (next.percent !== undefined) await api.patchConfig(PERCENT_PATH, next.percent)
  if (next.enabled !== undefined) await api.patchConfig(ENABLED_PATH, next.enabled)
  if (!next.refresh) return { readFailed: false }
  try {
    return { reading: await api.sessionsUsageRefresh(), readFailed: false }
  } catch (err) {
    const status = (err as { status?: unknown } | null)?.status
    return { readFailed: status !== 409 }
  }
}

/**
 * The usage pause under the window bars: the share of a usage window used at which
 * scheduled agent jobs and background work wait for that window's reset. **Enable now**
 * saves the share, arms the rule and refreshes the reading, so a window already past it
 * pauses at once. Armed and paused are the gateway's answer (`usage_pause`); a pause
 * whose reset passes on an open page reads as armed again.
 *
 * `readAt` is when the modal's Refresh last brought a fresh reading. A failed read here
 * stays shown until then, because its copy tells the user to press Refresh.
 */
export function UsagePauseControl({
  pause,
  readAt,
  handoff,
  onHandoff,
}: {
  pause: KiroUsagePause
  readAt: Date | null
  handoff: boolean
  onHandoff: () => void
}) {
  const queryClient = useQueryClient()
  const fieldId = useId()
  const hintId = useId()
  const errorId = useId()
  // A new saved share, from this control or from anywhere else, drops the draft. The control
  // is not re-keyed on the share, which would also drop a read failure.
  const [edit, setEdit] = useState<string | null>(null)
  const [savedPercent, setSavedPercent] = useState(pause.percent)
  if (savedPercent !== pause.percent) {
    setSavedPercent(pause.percent)
    setEdit(null)
  }
  const draft = edit ?? String(pause.percent)
  const [failed, setFailed] = useState<{ kind: 'save' | 'read'; readAt: Date | null } | null>(null)
  const failure = failed && (failed.kind === 'save' || failed.readAt === readAt) ? failed.kind : null
  const typed = draft.trim() === '' ? Number.NaN : Number(draft)
  const valid = isUsagePausePercent(typed)
  const pausedNow = useSecondClock(nowMs => pause.pausedUntil !== undefined && pause.pausedUntil > nowMs)
  const mutation = useMutation({
    mutationFn: writePause,
    onMutate: () => setFailed(null),
    onSuccess: ({ reading, readFailed }) => {
      if (reading) queryClient.setQueryData(['kiro-usage'], parseKiroUsagePayload(reading))
      void queryClient.invalidateQueries({ queryKey: ['kiro-usage'] })
      if (readFailed) setFailed({ kind: 'read', readAt })
    },
    onError: () => setFailed({ kind: 'save', readAt }),
  })
  const busy = mutation.isPending
  const hasUnsavedDraft = edit !== null && typed !== pause.percent
  const save = (next: PauseWrite) => {
    if (!valid) return
    mutation.mutate(next.percent === pause.percent ? { ...next, percent: undefined } : next)
  }
  const error = failure === 'save'
    ? i18nT('components.usagePause.save_failed')
    : failure === 'read' ? i18nT('components.usagePause.read_failed') : null
  const describedBy = [!valid ? hintId : '', error ? errorId : ''].filter(Boolean).join(' ')
  const status = pause.enabled && pausedNow && pause.pausedUntil !== undefined
    ? i18nT(pause.window ? 'components.usagePause.paused' : 'components.usagePause.paused_no_name', {
        time: fmtResetTime(pause.pausedUntil),
        name: pause.window ?? '',
        percent: fmtPercent(pause.percent / 100),
      })
    : null
  return (
    <div className="flex flex-col gap-2 border-t border-border pt-3" data-testid="kiro-usage-pause">
      <div className="flex items-center gap-1.5">
        <label htmlFor={fieldId} className="text-[13px] font-medium text-text">
          {i18nT('components.usagePause.label')}
        </label>
        <InfoTip text={i18nT('components.usagePause.hint')} placement="top" />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex items-center gap-1.5">
          <Input
            id={fieldId}
            type="number"
            inputMode="numeric"
            min={USAGE_PAUSE_MIN_PERCENT}
            max={USAGE_PAUSE_MAX_PERCENT}
            step={1}
            value={draft}
            onChange={e => setEdit(e.target.value)}
            onKeyDown={e => {
              if (e.key !== 'Enter') return
              e.preventDefault()
              save(pause.enabled ? { percent: typed } : { percent: typed, enabled: true, refresh: true })
            }}
            aria-invalid={!valid}
            aria-describedby={describedBy || undefined}
            disabled={busy}
            className="w-20 tabular-nums"
            data-testid="kiro-usage-pause-percent"
          />
          <span className="text-[13px] text-muted">{i18nT('components.usagePause.unit')}</span>
        </div>
        {!pause.enabled && (
          <Btn
            primary
            busy={busy}
            disabled={busy || !valid}
            onClick={() => save({ percent: typed, enabled: true, refresh: true })}
            data-testid="kiro-usage-pause-enable"
          >
            {i18nT('components.usagePause.enable_now')}
          </Btn>
        )}
        {pause.enabled && valid && typed !== pause.percent && (
          <Btn busy={busy} disabled={busy} onClick={() => save({ percent: typed })} data-testid="kiro-usage-pause-save">
            {i18nT('components.usagePause.save')}
          </Btn>
        )}
        {pause.enabled && (
          <Btn
            busy={busy}
            disabled={busy}
            onClick={() => mutation.mutate({ enabled: false })}
            data-testid="kiro-usage-pause-off"
          >
            {i18nT('components.usagePause.turn_off')}
          </Btn>
        )}
      </div>
      {!valid && (
        <p id={hintId} className="text-[12px] text-muted" data-testid="kiro-usage-pause-invalid">
          {i18nT('components.usagePause.invalid', { min: USAGE_PAUSE_MIN_PERCENT, max: USAGE_PAUSE_MAX_PERCENT })}
        </p>
      )}
      {/* No hand-off while the typed share is an unsaved draft: leaving for the chat
          would discard it. The host can also disable hand-off for its whole surface. */}
      <ErrorNotice
        id={errorId}
        variant="inline"
        message={error}
        askAgent={handoff && !hasUnsavedDraft}
        onHandoff={handoff && !hasUnsavedDraft ? onHandoff : undefined}
      />
      {status && (
        <div
          role="status"
          className={pausedNow
            ? 'rounded-lg border border-warn bg-warn-subtle px-3 py-2 text-[13px] text-text'
            : 'text-[13px] text-text'}
          data-testid="kiro-usage-pause-status"
          data-state={pausedNow ? 'paused' : 'armed'}
        >
          {status}
        </div>
      )}
    </div>
  )
}
