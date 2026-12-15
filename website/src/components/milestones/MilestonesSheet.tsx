import { useEffect, useRef, useState } from 'react'
import { useLocation, useNavigationType } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { motion, useReducedMotion } from 'framer-motion'
import { CalendarCheck, Check, Circle, MessageSquare, Sparkles, TrendingUp, X, type LucideIcon } from 'lucide-react'
import { OverlayPortal, useCloseWhenCrewHidden } from '../overlayRoot'
import Glass from '../Glass'
import { Btn, IconButton } from '../ui'
import { Progress } from '../ui/progress'
import ErrorNotice from '../ErrorNotice'
import { useIsMobile } from '../../hooks/useIsMobile'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { escapeFromAnotherDialog } from '../chat-input/escapeOwners'
import { i18nT } from '../../i18n/t'
import { fmtDate, fmtNumber } from '../../i18n/format'
import { errMessage } from '../../utils/thunkError'
import type { MilestoneFeatureItem, MilestoneUsageItem } from '../../api/client/featureDiscovery'
import { FEATURE_COPY, GETTING_STARTED_TITLE, QUICK_ROWS, USAGE_COPY } from './copy'
import ExploreIntroVideo from './ExploreIntroVideo'
import { MilestoneRing } from './MilestonesIndicator'
import {
  closeMilestonesPanel, earnedBadges, featureItems, featureProgress, gettingStarted, milestonesLoadFailed, refreshMilestones, tryToday, useMilestoneActions,
  useFailedArrival, useMilestones, useMilestonesPanel, useRunStarter, useTryTodayArrival, usageItem, type EarnedBadge,
} from './useMilestones'

/** One section of the panel body. Sections are divided by a rule, not drawn as
 *  separate panes, so everything reads as inside the one Explore panel. */
const SECTION = 'px-4 py-3'
const SECTION_TITLE = 'flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted'
/** The intro clip's inset: a nested card, so its own close reads as closing only the clip. */
const INSET = 'block rounded-xl border border-border bg-bg-hover/40 px-3 py-2'

/** Line icons per badge row. No trophies, no medals. */
const BADGE_ICON: Readonly<Record<string, LucideIcon>> = {
  'chats-opened': MessageSquare,
  'streak-best': CalendarCheck,
}

/** The badge wall: one quiet badge per finished tier, colored for an advanced one. No motion. */
function BadgeWall({ badges }: { badges: EarnedBadge[] }) {
  if (badges.length === 0) return null
  return (
    <div data-testid="milestones-badges">
      <div className="text-[12px] text-muted mb-1.5">{i18nT('milestones.badges')}</div>
      <ul className="list-none m-0 p-0 flex flex-wrap gap-1.5">
        {badges.map(b => {
          const Icon = BADGE_ICON[b.rowId] ?? MessageSquare
          const label = i18nT(USAGE_COPY[b.rowId].tier, { count: b.tier })
          return (
            <li
              key={`${b.rowId}:${b.tier}`}
              data-testid={`milestone-badge-${b.rowId}-${b.tier}`}
              data-kind={b.kind}
              title={fmtDate(b.at * 1000)}
              // Every badge here is earned, so none may look locked: all share the
              // earned border and text. An advanced one adds the colored fill.
              className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-full border border-accent/40 text-[12px] tabular-nums ${b.kind === 'advanced' ? 'bg-accent-subtle text-accent' : 'text-text'}`}
            >
              <Icon size={13} strokeWidth={1.75} className={b.kind === 'advanced' ? 'text-accent' : 'text-text'} aria-hidden="true" />
              <span>{label}</span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/** Scroll a row into view when a notice opened the panel at it. */
function useScrollWhenFocused<T extends HTMLElement>(focused: boolean) {
  const ref = useRef<T>(null)
  useEffect(() => { if (focused) ref.current?.scrollIntoView({ block: 'nearest' }) }, [focused])
  return ref
}

/** An achievement: its value against the next tier, as a progress bar, using
 *  the server's thresholds. Past the last tier the bar stays full. No nudging text. */
function AchievementRow({ item, focused = false }: { item: MilestoneUsageItem; focused?: boolean }) {
  const copy = USAGE_COPY[item.id]
  const ref = useScrollWhenFocused<HTMLDivElement>(focused)
  if (!copy) return null
  const next = item.tiers.find(t => t > item.value) ?? item.tiers[item.tiers.length - 1]
  const pct = next > 0 ? Math.min(100, (item.value / next) * 100) : 0
  const title = i18nT(copy.title)
  return (
    <div ref={ref} data-testid={`milestone-usage-${item.id}`}>
      <div className="flex items-baseline justify-between gap-2 text-[13px]">
        <span className="text-text">{title}</span>
        <span className="tabular-nums text-muted" data-testid={`milestone-next-${item.id}`}>{fmtNumber(item.value)} / {fmtNumber(next)}</span>
      </div>
      <Progress value={pct} className="mt-1.5" aria-label={title} />
    </div>
  )
}

/**
 * One feature row. In Try today (`completesOnArrival`) "Try it" is the whole
 * action: getting where it leads marks the row done, so the row has no "Mark
 * as done". Elsewhere the row is done when the feature really happens, and
 * "Mark as done" stays for a user who already knows it.
 */
function FeatureRow({ item, focused, onError, title, completesOnArrival = false }: { item: MilestoneFeatureItem; focused: boolean; onError: (m: string) => void; title?: string; completesOnArrival?: boolean }) {
  const copy = FEATURE_COPY[item.id]
  const runStarter = useRunStarter()
  const { markDone } = useMilestoneActions()
  const ref = useScrollWhenFocused<HTMLLIElement>(focused)
  // A done row (only in Getting started) keeps its place with a check and no buttons.
  const done = item.state === 'done'
  return (
    <li ref={ref} data-testid={`milestone-row-${item.id}`} data-state={item.state} className={`flex items-start gap-2.5 py-2 ${focused ? 'rounded-lg bg-bg-hover px-1.5 -mx-1.5' : ''}`}>
      {done
        ? <Check size={16} className="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
        : <Circle size={16} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />}
      {/* Text and actions share one wrapping row: the text keeps at least
          10rem, so when a narrow panel or a long translation leaves less, the
          actions drop below the text instead of squeezing it to nothing. */}
      <div className="flex-1 min-w-0 flex flex-wrap items-start gap-x-2 gap-y-1.5">
      <div className="flex-1 min-w-[10rem]" data-testid="milestone-row-text">
        {/* A row still to try is named by what to do; the past-tense title is for notices. */}
        {/* A finished row is struck through, except the one a notice opened
            Explore at: that row is being celebrated, not crossed off. */}
        <div className={`text-[13px] ${done && !focused ? 'text-muted line-through decoration-muted/50' : 'text-text'}`}>{title ?? i18nT(copy.action)}</div>
        <div className="text-[12px] text-muted">{i18nT(copy.blurb)}</div>
      </div>
      {/* "Try it" leads and "Mark as done" sits under it as the quieter
          choice. Try today's pick is the panel's main action, so it is filled. */}
      {!done && <div className="shrink-0 flex flex-col items-end gap-1" data-testid="milestone-row-actions">
        {item.starter && (
          <Btn primary={completesOnArrival} className="text-[12px] px-2.5 py-0.5" onClick={() => { onError(''); runStarter(item, { completeOnArrival: completesOnArrival }).then(closeMilestonesPanel, e => onError(errMessage(e) || i18nT('pages.chatPage.unknown_error'))) }}>
            {i18nT('milestones.try_it')}
          </Btn>
        )}
        {!(completesOnArrival && item.starter) && (
          <button type="button" className="text-[11px] text-muted hover:text-text bg-transparent border-none cursor-pointer p-0" onClick={() => { markDone(item.id).catch(e => onError(errMessage(e))) }}>
            {i18nT('milestones.mark_as_done')}
          </button>
        )}
      </div>}
      </div>
    </li>
  )
}

/**
 * Explore. One glass panel that slides in from the right edge under the top
 * bar, full screen on a phone. Its header bar holds the title and the close for
 * the whole panel and stays put while the body scrolls. The body's sections
 * are divided by rules inside that panel, so no close in the body can be read
 * as closing Explore. Top to bottom: the "Kiro Crew in 15 seconds" inset,
 * "Try today" (up to three untried features, `tryToday`), and "Your progress": the Getting started pair
 * in the first days, the streak, a bar per achievement toward its next tier,
 * and the badge wall. Fixed layout and i18n text only.
 */
export default function MilestonesSheet() {
  const { open, focusId } = useMilestonesPanel()
  const isMobile = useIsMobile()
  const reduceMotion = useReducedMotion()
  const queryClient = useQueryClient()
  const { data, isError, error: loadError } = useMilestones()
  const [error, setError] = useState('')
  // The load failure has no state of its own to clear, so dismissing it is
  // remembered here until Explore opens again.
  const [loadDismissed, setLoadDismissed] = useState(false)
  const sheetRef = useRef<HTMLDivElement>(null)
  const location = useLocation()
  const lastPath = useRef(location.pathname)
  // Mounted with the panel, open or not: a Try it closes Explore as it leaves.
  useTryTodayArrival()
  const { failed: failedArrival, retry: retryArrival, dismiss: dismissArrival } = useFailedArrival()

  useCloseWhenCrewHidden(open, closeMilestonesPanel)
  useEffect(() => {
    if (open) refreshMilestones(queryClient)
    else { setError(''); setLoadDismissed(false) }
  }, [open, queryClient])
  // Closes when the user goes to another page. A REPLACE is a page rewriting
  // its own address (the start page landing on a session), so it leaves the
  // sheet open, as the bell's sheet does.
  const navigationType = useNavigationType()
  useEffect(() => {
    if (location.pathname !== lastPath.current) {
      lastPath.current = location.pathname
      if (navigationType !== 'REPLACE') closeMilestonesPanel()
    }
  }, [location.pathname, navigationType])
  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => {
      const t = e.target as Element | null
      if (!t || sheetRef.current?.contains(t) || t.closest('[data-milestones-trigger]')) return
      closeMilestonesPanel()
    }
    document.addEventListener('pointerdown', onDown)
    return () => document.removeEventListener('pointerdown', onDown)
  }, [open])
  // Escape closes the sheet through the page-wide Escape stack (#25202), so one
  // press closes only the sheet when a flyout or menu is open underneath. The
  // sheet is non-modal: a flyout can still hover open beside it, so it ranks
  // with the flyouts, and the newer of the two closes first. A press from
  // inside another dialog in front (the command bar) is that dialog's.
  useEscapeLayer(open, e => {
    if (e.isComposing || escapeFromAnotherDialog(e, sheetRef.current)) return 'yield'
    closeMilestonesPanel()
    return 'take'
  }, ESCAPE_PRIORITY.flyout)

  const loadFailed = milestonesLoadFailed(isError, loadError)
  if (!open || (!data?.enabled && !loadFailed)) return null
  const today = tryToday(data)
  const starting = gettingStarted(data)
  // Open rows Try today never picks, shown once it has nothing left.
  const startingIds = new Set(starting.map(item => item.id))
  const more = today.length === 0
    ? featureItems(data).filter(item => item.state === 'open' && !!item.starter && !QUICK_ROWS.has(item.id) && !startingIds.has(item.id))
    : []
  // The finished feature row a notice opened Explore at, when no section lists it.
  const listed = new Set([...today, ...starting, ...more].map(item => item.id))
  const reached = focusId && !listed.has(focusId)
    ? featureItems(data).find(item => item.id === focusId && item.state === 'done') ?? null
    : null
  const streakItem = usageItem(data, 'streak')
  const sessions = usageItem(data, 'sessions')
  const streak = data?.streak ?? { current: 0, best: 0 }
  // The same count the top-bar ring shows, repeated so the panel says where it stands.
  const progress = featureProgress(data)

  return (
    <OverlayPortal>
      <div className={`fixed z-[60] pointer-events-none top-safe-offset-[48px] bottom-safe ${isMobile ? 'left-safe right-safe' : 'right-safe left-safe-or-3'}`}>
        <motion.div
          ref={sheetRef}
          role="dialog"
          aria-label={i18nT('milestones.title')}
          data-testid="milestones-sheet"
          initial={reduceMotion ? false : { x: 24, opacity: 0 }}
          animate={{ x: 0, opacity: 1 }}
          transition={{ duration: reduceMotion ? 0 : 0.2, ease: 'easeOut' }}
          className={`absolute pointer-events-auto flex flex-col ${isMobile ? 'inset-0' : 'top-2 right-3 w-[400px] max-h-[calc(100%-16px)]'}`}
        >
          <Glass
            variant="panel"
            radius={isMobile ? 0 : 16}
            className={`notif-material glass-shadow flex flex-col min-h-0 overflow-hidden ${isMobile ? 'h-full bg-bg' : 'rounded-2xl'}`}
          >
          <div className="flex items-center gap-2.5 px-4 py-3 border-b border-border shrink-0" data-testid="milestones-header">
            {data?.enabled && <MilestoneRing done={progress.done} total={progress.total} size={18} />}
            <div className="flex-1 min-w-0">
              <h2 className="m-0 text-[15px] leading-tight font-bold text-text-strong">{i18nT('milestones.title')}</h2>
              {data?.enabled && progress.total > 0 && (
                <div className="text-[12px] text-muted tabular-nums" data-testid="milestones-header-progress">
                  {i18nT('milestones.header_progress', { done: progress.done, total: progress.total })}
                </div>
              )}
            </div>
            <IconButton aria-label={i18nT('milestones.close')} onClick={closeMilestonesPanel}><X size={16} /></IconButton>
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto pb-1 [&>section+section]:border-t [&>section+section]:border-border" data-testid="milestones-body">
          {/* Wrappers that render nothing collapse, so no empty gap tops the body.
              The panel holds no draft, so handing the error to the agent loses nothing. */}
          <div className="px-4 pt-3 flex flex-col gap-2 empty:hidden">
          <ErrorNotice
            message={error || (loadFailed && !loadDismissed ? i18nT('milestones.load_failed') : null)}
            variant="inline"
            askAgent
            onDismiss={() => { if (error) setError(''); else setLoadDismissed(true) }}
          />

          {failedArrival && (
            <ErrorNotice
              message={i18nT('milestones.arrival_failed')}
              askAgent
              onDismiss={dismissArrival}
              footer={<Btn className="text-[12px] px-2 py-0.5" data-testid="milestones-arrival-retry" onClick={() => { void retryArrival() }}>{i18nT('milestones.retry')}</Btn>}
            />
          )}
          </div>
          {data?.enabled && (<>
          {/* The intro's wrapper collapses when the clip has retired. */}
          <div className="px-4 pt-3 empty:hidden"><ExploreIntroVideo className={INSET} /></div>
          {/* A notice for a finished feature opens here at that row: read-only,
              with its check, and only while it is the row asked for, so Try
              today never takes a finished feature back. */}
          {reached && (
            <section className={SECTION}>
              <ul className="list-none m-0 p-0" data-testid="milestones-reached">
                <FeatureRow item={reached} title={i18nT(FEATURE_COPY[reached.id].title)} focused onError={setError} />
              </ul>
            </section>
          )}
          <section className={SECTION}>
            <h3 className={`m-0 ${SECTION_TITLE}`}><Sparkles size={12} aria-hidden="true" />{i18nT('milestones.try_today')}</h3>
            {today.length > 0 ? (<>
              <div className="text-[12px] text-muted" data-testid="milestones-try-today-hint">{i18nT('milestones.try_today_hint')}</div>
              <ul className="list-none m-0 p-0" data-testid="milestones-try-today">
                {today.map(item => <FeatureRow key={item.id} item={item} focused={focusId === item.id} onError={setError} completesOnArrival />)}
              </ul>
            </>) : more.length > 0 ? (
              // No quick row is left, but a longer one is (PR watch, conductor
              // mode): never a Try today pick (RFC 8.3), still listed here.
              <div data-testid="milestones-more">
                <div className="text-[12px] text-muted mt-1">{i18nT('milestones.more_to_try')}</div>
                <ul className="list-none m-0 p-0">
                  {more.map(item => <FeatureRow key={item.id} item={item} focused={focusId === item.id} onError={setError} />)}
                </ul>
              </div>
            ) : starting.some(item => item.state === 'open') ? (
              // Only the Getting started pair is left: it is below, so this says nothing false.
              <div className="text-[13px] text-muted mt-1" data-testid="milestones-try-today-none">{i18nT('milestones.try_today_none')}</div>
            ) : (
              <div className="text-[13px] text-muted mt-1" data-testid="milestones-all-tried">{i18nT('milestones.all_tried')}</div>
            )}
          </section>

          <section className={`${SECTION} flex flex-col gap-3`}>
            <h3 className={`m-0 ${SECTION_TITLE}`}><TrendingUp size={12} aria-hidden="true" />{i18nT('milestones.your_progress')}</h3>
            {starting.length > 0 && (
              <div data-testid="milestones-getting-started">
                <div className="text-[12px] text-muted">{i18nT('milestones.getting_started')}</div>
                <ul className="list-none m-0 p-0">
                  {starting.map(item => (
                    <FeatureRow key={item.id} item={item} title={i18nT(GETTING_STARTED_TITLE[item.id])} focused={focusId === item.id} onError={setError} />
                  ))}
                </ul>
              </div>
            )}
            <div className="flex items-baseline justify-between gap-2 text-[13px]">
              <span className="text-text">{i18nT('milestones.group_streak')}</span>
              <span className="tabular-nums text-muted" data-testid="milestones-streak-line">
                {i18nT('milestones.streak_days', { count: streak.current, best: streak.best })}
              </span>
            </div>
            {sessions && <AchievementRow item={sessions} focused={focusId === sessions.id} />}
            {streakItem && <AchievementRow item={streakItem} focused={focusId === streakItem.id} />}
            <BadgeWall badges={earnedBadges(data)} />
          </section>
          </>)}
          </div>
          </Glass>
        </motion.div>
      </div>
    </OverlayPortal>
  )
}
