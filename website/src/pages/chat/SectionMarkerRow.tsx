/**
 * A labelled chapter break in the transcript — the `section_marker` row.
 *
 * ONE component for BOTH transcript surfaces, which is load-bearing: their
 * unknown-role fallbacks differ (one draws an assistant bubble, the other draws
 * nothing), so sharing this keeps them from drifting once both claim the role.
 *
 * Prefers `meta.label`; `content` is only the older-client fallback. Every break also
 * draws the row's own time: a label repeats when one unit of work is marked twice.
 *
 * No dismiss affordance, deliberately: nothing in this transcript can be hidden or
 * deleted — there is no per-row delete route and no client action for one — so a
 * local-only hide would return on the next reload rather than dismissing anything.
 */
import { memo, useState, type ReactNode } from 'react'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { useChatSetting } from '../../hooks/useChatSetting'

/** How recent a row's own timestamp must be, when the row mounts, to count as
 *  arriving live rather than as part of a transcript being loaded. */
export const LIVE_ARRIVAL_WINDOW_MS = 15_000

/** True when a row stamped `at` is mounting within the live window of `now`. A
 *  transcript loaded from history holds older rows, so they mount still. */
export function arrivedLive(at: unknown, now: number): boolean {
  if (typeof at !== 'string') return false
  const t = Date.parse(at)
  return Number.isFinite(t) && now - t <= LIVE_ARRIVAL_WINDOW_MS
}

/** Asked before adding chrome around a row (unread divider, fork marker): the
 *  gate's element is non-null even while it draws nothing. */
export function isSectionMarkerRow(m: { role: string }): boolean {
  return m.role === 'section_marker'
}

/** Draws its children only while the Show section markers chat setting is on,
 *  and nothing at all, not even a wrapper, while it is off (the default). */
export function SectionMarkerGate({ children }: { children: ReactNode }) {
  return useChatSetting('showSectionMarkers') ? <>{children}</> : null
}

export default memo(function SectionMarkerRow({
  label,
  fallback = '',
  time,
  timeTitle,
  at,
}: {
  // `unknown`, not `string`: both call sites CAST these off a PERSISTED row, and a
  // cast erases nothing, so a number, object or array really can arrive here.
  label?: unknown
  fallback?: unknown
  time?: unknown
  timeTitle?: unknown
  /** The row's own timestamp, read once at mount to decide whether it animates in. */
  at?: unknown
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  // Frozen at mount: a re-render after the window passes must not change the class,
  // and a virtualized remount of an old row must not replay the entrance.
  const [live] = useState(() => arrivedLive(at, Date.now()))
  const raw = typeof label === 'string' ? label.trim() : ''
  const spare = typeof fallback === 'string' ? fallback.trim() : ''
  // `label === undefined` means an older client with no `meta`: the only case that
  // draws the raw English fallback. Otherwise an empty label gets a stand-in name.
  const caption = raw
    ? i18nT('pages.chat.sectionMarkerRow.end_of', { label: raw })
    : label === undefined && spare
      ? spare
      : i18nT('pages.chat.sectionMarkerRow.end_of', { label: i18nT('pages.chat.sectionMarkerRow.unnamed') })
  // Every break carries the time, labelled or not: a label repeats whenever the same
  // unit of work is marked twice, so the stamp alone separates them — hence equal weight.
  const stamp = typeof time === 'string' ? time.trim() : ''
  const stampTitle = typeof timeTitle === 'string' ? timeTitle.trim() : ''
  const name = [caption, stamp].filter(Boolean).join(' · ')
  return (
    <div
      className={`self-center w-full max-w-full min-w-0 flex items-center gap-2 py-1${live ? ' animate-scale-in' : ''}`}
      role="separator"
      // Named separator: without this the label is a floating text node beside
      // an unnamed rule. Absent when empty, so no nameless accessible name.
      aria-label={name || undefined}
      data-testid="section-marker-row"
    >
      <span className="flex-1 min-w-6 h-px bg-border" aria-hidden="true" />
      {caption && (
        // No `shrink-0`: a flex item that cannot shrink sizes to max-content, so the
        // two-line clamp would never get a constrained box. `title` keeps the full caption.
        <span
          className="min-w-0 break-words line-clamp-2 text-[11.5px] font-semibold text-muted"
          title={caption}
        >
          {caption}
        </span>
      )}
      {stamp && (
        <span
          className="shrink-0 text-[11.5px] font-semibold text-muted tabular-nums"
          data-testid="section-marker-time"
          title={stampTitle || undefined}
        >
          {stamp}
        </span>
      )}
      <span className="flex-1 min-w-6 h-px bg-border" aria-hidden="true" />
    </div>
  )
})
