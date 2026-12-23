/**
 * The portal's illustrated surfaces, drawn with the dashboard's own art: the
 * ghost icon avatars (`CrewAvatar` over the avatar poses and tile palette) the
 * dashboard draws on its roster and its empty Bots hero, `StatCard` for the
 * numbers at the top of a page, and `PageHeader` for the title row.
 *
 * Each page has its own pose and tile (`ART`), so the rail's destinations read
 * as places.
 */
import type { CSSProperties, ReactNode } from 'react'
import { motion } from 'framer-motion'
import CrewAvatar from '../components/CrewAvatar'
import { BRAND_PURPLE, TILES } from '../lib/kiroGhostAvatar'
import { PageHeader, StatCard } from '../components/ui'

export interface Art { pose: string; bg: string }

/** One ghost per destination: a pose and a tile from the dashboard's avatar palette. */
export const ART = {
  crews: { pose: 'pose-1', bg: BRAND_PURPLE },
  keys: { pose: 'pose-6', bg: TILES[11] },
  secrets: { pose: 'pose-7', bg: TILES[5] },
  members: { pose: 'pose-3', bg: TILES[2] },
  runners: { pose: 'pose-8', bg: TILES[6] },
  machines: { pose: 'pose-5', bg: TILES[8] },
  pools: { pose: 'pose-9', bg: TILES[10] },
  monitoring: { pose: 'pose-10', bg: TILES[1] },
  audit: { pose: 'pose-10', bg: TILES[4] },
  settings: { pose: 'pose-4', bg: TILES[3] },
  signIn: { pose: 'pose-2', bg: TILES[9] },
  users: { pose: 'pose-5', bg: TILES[2] },
  sandboxes: { pose: 'pose-9', bg: TILES[6] },
  runAs: { pose: 'pose-11', bg: TILES[4] },
  limits: { pose: 'pose-4', bg: TILES[7] },
  server: { pose: 'pose-8', bg: TILES[9] },
} satisfies Record<string, Art>

/** The page's ghost. */
export function ArtMark({ art, size = 40, state }: {
  art: Art
  size?: number
  state?: 'idle' | 'working'
}) {
  return (
    <span aria-hidden="true" className="inline-flex shrink-0" data-testid="art-mark">
      <CrewAvatar seed={art.pose} avatar={{ kind: 'icon', ...art }} size={size} state={state} working={state === 'working' ? 'subtle' : undefined} />
    </span>
  )
}

/** The dashboard's `PageHeader`, its title led by the page's ghost. */
export function PortalPageHeader({ art, title, subtitle, actions }: {
  art: Art
  title: string
  subtitle?: string
  actions?: ReactNode
}) {
  return (
    <PageHeader
      title={(
        <h1 className="flex min-w-0 items-center gap-3 text-2xl font-bold tracking-tight text-text-strong">
          <ArtMark art={art} size={40} />
          <span className="min-w-0 truncate">{title}</span>
        </h1>
      )}
      subtitle={subtitle}
      actions={actions}
    />
  )
}

export interface Stat { label: string; value: string | number | null | undefined; accent?: boolean; tone?: 'ok' | 'warn' | 'danger'; hint?: string }

/**
 * Colour on a number means "look at this": only a warning or a fault gets one.
 * `accent` and `ok` stay in the type so callers can say what a number is, but
 * they draw plain, since a purple or green count on a calm page meant nothing.
 */
const TONE: Partial<Record<NonNullable<Stat['tone']>, string>> = { warn: 'text-warn', danger: 'text-danger-ink' }

/** A row of the dashboard's `StatCard`s, rising in one after another. */
export function StatRow({ stats, testId = 'stat-row' }: { stats: Stat[]; testId?: string }) {
  return (
    // All of them in one row once the page column has room. Narrower than
    // that (a phone), the cards become one wrapping line of counts: four cards
    // in a 2x2 block filled the first screen before the page's own content.
    <div className="@container/stats mb-5" data-testid={testId}>
      <div
        className="hidden gap-2.5 @[36rem]/stats:grid @[36rem]/stats:[grid-template-columns:repeat(var(--stat-cols),minmax(0,1fr))]"
        style={{ '--stat-cols': stats.length } as CSSProperties}
        data-testid={`${testId}-grid`}
      >
        {stats.map((s, i) => (
          <StatCard
            key={s.label}
            label={s.label}
            value={s.value ?? null}
            colorClass={s.tone ? TONE[s.tone] : undefined}
            title={s.hint}
            delay={i * 60}
            // A two-column row on a 320px screen leaves a card about 105px for
            // its label, and ADMINISTRATORS at the card's own size needs 114px:
            // the smaller step keeps a one-word label on one line until the row
            // has room for the full size.
            labelClassName="text-[11px] @[22rem]/stats:text-[13px]"
          />
        ))}
      </div>
      <dl className="m-0 flex flex-wrap gap-x-4 gap-y-1 rounded-md border border-border bg-card px-3 py-2 @[36rem]/stats:hidden" data-testid={`${testId}-compact`}>
        {stats.map(s => (
          <div key={s.label} className="flex items-baseline gap-1.5">
            <dt className="text-[12px] text-muted">{s.label}</dt>
            <dd className={`m-0 text-[14px] font-semibold text-text-strong ${s.tone ? TONE[s.tone] ?? '' : ''}`}>{s.value ?? '—'}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

/**
 * An intentionally empty page: one hero, one call to action, the dashboard's
 * empty-roster hero (`CrewmateEmptyHero`): a full-strength ghost, a 17px title,
 * a line, the action.
 */
export function PortalEmpty({ art, title, body, action, testId = 'empty-state' }: {
  art: Art
  title: string
  body?: string
  action?: ReactNode
  testId?: string
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-3 px-6 py-10 text-center animate-rise" data-testid={testId}>
      <motion.div
        className="mb-1 opacity-90"
        animate={{ y: [0, -5, 0] }}
        transition={{ duration: 3.2, repeat: Infinity, ease: 'easeInOut' }}
      >
        <CrewAvatar seed={art.pose} avatar={{ kind: 'icon', ...art }} size={72} />
      </motion.div>
      <div className="text-[17px] font-semibold text-text-strong" data-testid={`${testId}-title`}>{title}</div>
      {body && <p className="m-0 max-w-[400px] text-[13.5px] leading-relaxed text-muted" data-testid={`${testId}-subtitle`}>{body}</p>}
      {action && <div className="mt-2" data-testid={`${testId}-action`}>{action}</div>}
    </div>
  )
}

/** A card-shaped loading placeholder, for pages whose content is a card grid or list. */
export function CardSkeletons({ count = 3, grid = false }: { count?: number; grid?: boolean }) {
  return (
    <div
      className={grid ? 'grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(300px,1fr))]' : 'flex flex-col gap-2.5'}
      data-testid="card-skeletons"
      aria-hidden="true"
    >
      {Array.from({ length: count }).map((_, i) => (
        <div key={i} className="flex flex-col gap-3 rounded-lg border border-border bg-card p-3.5">
          <div className="flex items-center gap-3">
            <div className="skeleton h-10 w-10 shrink-0 rounded-full" />
            <div className="flex flex-1 flex-col gap-1.5">
              <div className="skeleton h-3.5 w-2/5 rounded" />
              <div className="skeleton h-3 w-1/4 rounded" />
            </div>
            <div className="skeleton h-5 w-16 rounded-full" />
          </div>
          {grid && (
            <>
              <div className="grid grid-cols-2 gap-3 border-t border-border pt-3">
                <div className="skeleton h-8 rounded" />
                <div className="skeleton h-8 rounded" />
              </div>
              <div className="flex gap-2 border-t border-border pt-3">
                <div className="skeleton h-8 w-20 rounded-md" />
                <div className="skeleton h-8 w-20 rounded-md" />
              </div>
            </>
          )}
        </div>
      ))}
    </div>
  )
}
