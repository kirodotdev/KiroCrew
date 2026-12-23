/**
 * The pieces every Home section is drawn from: a section title with its count,
 * a card of rows, and a row's leading icon tile.
 */
import type { ReactNode } from 'react'
import { PanelSectionHeader } from '../../components/ui'
import { fmtNumber } from '../../i18n/format'

export const TAP = 'mc-touch-hit'

export function SectionTitle({ label, count, trailing, first = false }: {
  label: string
  count?: number
  trailing?: ReactNode
  first?: boolean
}) {
  return (
    <PanelSectionHeader
      label={label}
      count={count === undefined ? undefined : fmtNumber(count)}
      trailing={trailing}
      className={first ? 'mb-2' : 'mb-2 mt-6'}
    />
  )
}

/** A bordered card whose children are rows split by hairlines. */
export function RowCard({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <div className="overflow-hidden rounded-xl border border-border bg-card [&>*]:px-4 [&>*]:py-3 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border" data-testid={testId}>
      {children}
    </div>
  )
}

/** A row's icon tile: accented while the thing it stands for is live. */
export function RowIcon({ live, children }: { live: boolean; children: ReactNode }) {
  return (
    <span className={`inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${live ? 'bg-accent-subtle text-accent' : 'bg-bg-elevated text-muted'}`}>
      {children}
    </span>
  )
}

/** A dashed one-line note for a section with nothing in it. */
export function EmptyLine({ children, testId }: { children: string; testId?: string }) {
  return <p className="m-0 rounded-lg border border-dashed border-border px-4 py-3 text-[13px] text-muted" data-testid={testId}>{children}</p>
}
