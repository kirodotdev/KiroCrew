/**
 * The overnight update switch (`overnight_update`) as Settings → About reads
 * and writes it. (Developer → Config's raw config editor
 * keeps its own plain toggle.)
 *
 * - `checked`: a save in flight, else the saved value from the shared
 *   `['kirocrewConfig']` entry (which a refresh frame re-reads), else the
 *   value the latest successful save reported (kept across a later failed
 *   save), else the schema default, off. `held` only while the first read is
 *   in flight; after a failed read the switch stays usable.
 * - `set`: an optimistic write through `useOptimisticConfigPaths`. Saves run
 *   one at a time in click order, since the gateway keeps whichever write
 *   arrives last. Only the latest of overlapping saves settles the cache; it
 *   writes the value the response accepted, then the config is re-read either
 *   way, since a write can persist even when its response is lost.
 * - `overlayPinned`: config.local.json sets the key, as the latest answer that
 *   reports it said: the pin's own read (`GET /api/update/auto`, made on every
 *   mount and window focus), a save, a refusal or a check. A pinned switch is
 *   held, so it cannot offer a click the gateway will refuse; the next read
 *   after the overlay is removed is what clears it. A read that fails leaves
 *   the last known answer, and with none the switch stays usable.
 * - `overlayPolicy`: set when that answer said the entry is a policy an edition
 *   enforces (`overlay_source: 'policy'`), with the label and detail line it
 *   gave. The note then names the policy rather than advising a removal the
 *   edition writes back (`autoUpdatePinNote`).
 * - `readFailed` / `refreshFailed` / `saveError`: what the row reports, each
 *   describing the position `checked` shows (no read notice while a click is
 *   in flight, since the switch shows the click). A save
 *   failure is cleared for good once a read made after it shows the value it
 *   asked for: that write landed, and only its answer was lost.
 */
import { useEffect, useState } from 'react'
import { skipToken, useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { failedWithNoData } from '../api/queryState'
import { setConfigPathValue, useOptimisticConfigPaths } from '../pages/settings/useOptimisticConfigPaths'
import { i18nT } from '../i18n/t'
import { errMessage } from '../utils/thunkError'
import { useWindowFocusRefetch } from './useWindowFocusRefetch'
import { parseErrorCode } from '../utils/errorReport'

const AUTO_UPDATE_PATH = 'overnight_update'
const CONFIG_KEY = ['kirocrewConfig'] as const
/** Whether config.local.json sets `overnight_update`, and whose entry it is: read, and also set by every answer that reports it. */
const AUTO_UPDATE_OVERLAY_KEY = ['update.overnight_update.overlay'] as const
/**
 * The value the latest successful save reported the gateway holds:
 * client-held, never fetched. Read only while the config entry has no data,
 * and shared by every copy of the switch.
 */
const AUTO_UPDATE_ANSWER_KEY = ['update.overnight_update.answered'] as const

type KirocrewConfigAutoUpdate = { overnight_update?: unknown }
/** A server answer that may carry the effective value and the overlay pin. */
type AutoUpdateAnswer = {
  overnight_update?: unknown
  overlay_override?: unknown
  overlay_source?: unknown
  overlay_policy?: unknown
  /** Whether the overnight update can bring an update in here (`update_overnight.applies`). */
  overnight_update_applies?: unknown
}

/** The last `overnight_update_applies` a read of the switch answered; client-held. */
const AUTO_UPDATE_APPLIES_KEY = ['update.overnight_update.applies'] as const

/** The policy an edition says keeps config.local.json's `overnight_update` entry in place. */
export type OverlayPolicy = { label: string; detail: string }
/** Whether config.local.json sets `overnight_update`, and, for an edition's policy, which one. */
type OverlayPin = { pinned: boolean; policy: OverlayPolicy | null }

const UNPINNED: OverlayPin = { pinned: false, policy: null }

/**
 * The pin an answer reports, or `undefined` when it reports none. A pin with no
 * usable policy (an older gateway, or `overlay_source: 'user'`) is the person's
 * own entry.
 */
function pinOf(answer: AutoUpdateAnswer | undefined): OverlayPin | undefined {
  if (typeof answer?.overlay_override !== 'boolean') return undefined
  if (!answer.overlay_override) return UNPINNED
  const raw = answer.overlay_policy as { label?: unknown; detail?: unknown } | null | undefined
  const label = answer.overlay_source === 'policy' && typeof raw?.label === 'string' ? raw.label.trim() : ''
  if (!label) return { pinned: true, policy: null }
  return { pinned: true, policy: { label, detail: typeof raw?.detail === 'string' ? raw.detail.trim() : '' } }
}

/** The pin a 409 refusal carries; a body that names none still means pinned. */
function refusalPin(err: ApiError): OverlayPin {
  try {
    return pinOf(JSON.parse(err.body) as AutoUpdateAnswer) ?? { pinned: true, policy: null }
  } catch {
    return { pinned: true, policy: null }
  }
}

/**
 * What the switch's note says about a config.local.json pin: the edition's
 * policy by name when one owns the entry, else how to remove the person's own.
 */
export function autoUpdatePinNote(policy: OverlayPolicy | null): string {
  return policy
    ? i18nT('pages.settings.aboutPanel.auto_update_pinned_policy', { label: policy.label, detail: policy.detail }).trim()
    : i18nT('pages.settings.aboutPanel.auto_update_pinned_user')
}

export type SwitchState = {
  /** The position the switch shows. */
  checked: boolean
  /** The first read has not answered, so the switch is held at its default. */
  held: boolean
  /** No read has answered and no value is otherwise known: `checked` is the default. */
  readFailed: boolean
  /**
   * The notice to show when `checked` is a known value the latest read could
   * not confirm (the last value read, or the value a save answered with).
   */
  refreshFailed: string | null
  /**
   * The failed read behind `readFailed` / `refreshFailed`, when it was an HTTP
   * request: both notices are worded from the catalog, so "Ask the agent"
   * needs its report handed over explicitly.
   */
  readError?: unknown
  set: (next: boolean) => void
  saveError: string | null
}

/** The switch's 409 refusal: config.local.json owns the key. */
function isOverlayRefusal(err: unknown): err is ApiError {
  return err instanceof ApiError && err.status === 409 && parseErrorCode(err.body) === 'auto_update_overlay_owned'
}

function storeOverlayPin(qc: QueryClient, answer: AutoUpdateAnswer | undefined): void {
  const pin = pinOf(answer)
  if (pin) qc.setQueryData(AUTO_UPDATE_OVERLAY_KEY, pin)
  if (typeof answer?.overnight_update_applies === 'boolean') {
    qc.setQueryData(AUTO_UPDATE_APPLIES_KEY, answer.overnight_update_applies)
  }
}

/**
 * How many times the config entry's data has been set (a read or a write), so
 * a later answer can tell whether the entry moved after it was asked for.
 */
export function configReads(qc: QueryClient): number {
  return qc.getQueryState(CONFIG_KEY)?.dataUpdateCount ?? 0
}

/**
 * Take the saved value and the overlay pin from a check's answer. The value
 * only when the config entry has not moved since the check was sent
 * (`readsWhenSent`, from `configReads`): otherwise the check may have read it
 * before a save that has landed since. A save still in flight settles after
 * this and writes over it either way.
 */
export function adoptCheckedAutoUpdate(qc: QueryClient, answer: AutoUpdateAnswer | undefined, readsWhenSent: number | undefined): void {
  storeOverlayPin(qc, answer)
  const value = answer?.overnight_update
  if (typeof value !== 'boolean') return
  if (configReads(qc) !== readsWhenSent) return
  qc.setQueryData(CONFIG_KEY, (old: unknown) => (old === undefined ? old : setConfigPathValue(old, AUTO_UPDATE_PATH, value)))
}

export function useGatewayAutoUpdate(
  /** `true` re-reads the saved value on every mount (the What's-new modal); otherwise a value over 30 s old. */
  { readOnMount = false }: { readOnMount?: boolean } = {},
): SwitchState & { overlayPinned: boolean; overlayPolicy: OverlayPolicy | null; applies: boolean } {
  const qc = useQueryClient()
  const q = useQuery<KirocrewConfigAutoUpdate, Error, boolean>({
    queryKey: CONFIG_KEY,
    queryFn: () => api.kirocrewConfig(),
    // Absent means the schema default, which is off.
    select: c => c?.overnight_update === true,
    ...(readOnMount ? { refetchOnMount: 'always' as const } : { staleTime: 30_000, refetchOnWindowFocus: false }),
  })
  // Read on every mount and focus: the overlay is edited by hand outside the
  // dashboard, and no frame says when, so a stale "pinned" would hold the
  // switch after the entry is gone. 'always' for both, because the dashboard
  // client never marks a query stale on its own (staleTime: Infinity).
  const pin = useQuery<OverlayPin>({
    queryKey: AUTO_UPDATE_OVERLAY_KEY,
    queryFn: async () => {
      const answer: AutoUpdateAnswer = await api.autoUpdatePin()
      // The same read says whether the overnight update can act here.
      if (typeof answer?.overnight_update_applies === 'boolean') {
        qc.setQueryData(AUTO_UPDATE_APPLIES_KEY, answer.overnight_update_applies)
      }
      return pinOf(answer) ?? UNPINNED
    },
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  })
  useWindowFocusRefetch(pin.refetch)
  const applies = useQuery<boolean>({ queryKey: AUTO_UPDATE_APPLIES_KEY, queryFn: skipToken, staleTime: Infinity, gcTime: Infinity })
  const answer = useQuery<boolean>({ queryKey: AUTO_UPDATE_ANSWER_KEY, queryFn: skipToken, staleTime: Infinity, gcTime: Infinity })

  const { shown, mutationOpts } = useOptimisticConfigPaths(qc)
  // `reads`: how many reads the config entry had taken when the save failed.
  const [failure, setFailure] = useState<{ err: unknown; requested: boolean; reads: number } | null>(null)
  const opts = mutationOpts<boolean, AutoUpdateAnswer>({
    queryKey: CONFIG_KEY,
    mutationFn: next => api.setAutoUpdate(next),
    path: () => AUTO_UPDATE_PATH,
    displayValue: next => next,
    applyToCache: (cached, next, data) =>
      setConfigPathValue(cached, AUTO_UPDATE_PATH, typeof data?.overnight_update === 'boolean' ? data.overnight_update : next),
    onFailure: (err, requested) => setFailure({ err, requested, reads: configReads(qc) }),
    onSupersede: () => setFailure(null),
  })
  const save = useMutation({
    ...opts,
    scope: { id: 'update.overnight_update' },
    onSuccess: (data: AutoUpdateAnswer, next: boolean, token: number) => {
      storeOverlayPin(qc, data)
      // Saves run in click order, so the last success is what the gateway
      // holds; a later failed save leaves it standing.
      const saved = typeof data?.overnight_update === 'boolean' ? data.overnight_update : next
      qc.setQueryData(AUTO_UPDATE_ANSWER_KEY, saved)
      // The desktop app keeps a copy of the switch for its quit-time install;
      // tell it now, so an OFF holds for a quit before its next read. Best-effort:
      // the app re-reads the switch on its own schedule too.
      void window.updateAPI?.setAutoDownload?.(saved)?.catch(() => {})
      return opts.onSuccess(data, next, token)
    },
    onError: (err: unknown, next: boolean, token: number | undefined) => {
      if (isOverlayRefusal(err)) qc.setQueryData(AUTO_UPDATE_OVERLAY_KEY, refusalPin(err))
      opts.onError(err, next, token)
    },
  })
  // A read made after the failure that shows the requested value means the
  // write landed. One from before it (still cached at the time) proves nothing.
  useEffect(() => {
    if (failure && configReads(qc) > failure.reads && q.data === failure.requested) setFailure(null)
  }, [failure, q.data, q.dataUpdatedAt, qc])

  const neverRead = failedWithNoData(q)
  // With nothing read, the last successful save's answer is the best known value.
  const saved = q.data ?? answer.data
  // A save in flight: the switch shows the click, so no read notice applies.
  const clicked = shown<boolean | undefined>(AUTO_UPDATE_PATH, undefined)
  const refused = !!failure && isOverlayRefusal(failure.err)
  const overlayPolicy = pin.data?.pinned ? pin.data.policy : null
  return {
    checked: clicked ?? saved ?? false,
    held: saved === undefined && !neverRead,
    readFailed: neverRead && saved === undefined && clicked === undefined,
    refreshFailed: clicked !== undefined
      ? null
      : q.isError && q.data !== undefined
        ? i18nT('pages.settings.aboutPanel.auto_update_refresh_failed')
        : neverRead && saved !== undefined
          ? i18nT('pages.settings.aboutPanel.auto_update_save_answer_shown')
          : null,
    readError: q.error ?? undefined,
    overlayPinned: pin.data?.pinned === true,
    overlayPolicy,
    applies: applies.data === true,
    set: next => save.mutate(next),
    saveError: !failure
      ? null
      : refused
        ? autoUpdatePinNote(overlayPolicy)
        : errMessage(failure.err) || i18nT('pages.settings.aboutPanel.auto_update_save_failed'),
  }
}
