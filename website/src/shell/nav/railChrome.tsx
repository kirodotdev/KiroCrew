import { useEffect, useId, useState, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { ArrowLeftToLine, ChevronRight, Flag, PanelLeft } from 'lucide-react'
import { GithubIcon, DiscordIcon } from '../../components/BrandIcon'
import type { getThemeBranding } from '../../themeBranding'
import { i18nT } from '../../i18n/t'
import { uiLocation } from '../../uiLocations/uiLocation'
import { useGuideRevealScope } from '../../guide/GuideRevealScope'
import { OverlayPortal } from '../../components/overlayRoot'
import { useNavTip } from './navTip'
import { useViewportSegments } from '../../hooks/useViewportSegments'
import { useSessionsListClosable } from '../../hooks/useSessionsListOnScreen'
import { leadingEdge } from '../../lib/layoutFormTransition'
import { PackLoaderImage } from '../../pages/chat/PackLoaderImage'

/** Glyph inside the nav-rail header's expand/collapse button — the same
 *  load-proof contract as MobileNavGlyph, with the rail's own geometry. When
 *  the rail is collapsed the logo is the button's ONLY visible content (the
 *  bot name is unmounted), so a 404 on the avatar asset, a blocked request or
 *  a hung fetch used to leave an invisible control that still toggled the
 *  rail when clicked. A PanelLeft glyph therefore fills the box by default,
 *  the swap to the logo happens only on the logo's own `load` event, and
 *  `error` reverts it. `loadedSrc` records WHICH src loaded so a branding or
 *  theme swap falls back until the new asset proves itself. `boxClass` is the
 *  theme-overridable size (`branding.logoClass`, else w-9 collapsed / w-7
 *  expanded) and is applied to BOTH the fallback and the logo so the swap never
 *  moves the button's geometry; the hover tilt and `transition-all` classes
 *  live on the logo. The logo stays mounted (display:none) while hidden so
 *  the browser still fetches it. It renders through PackLoaderImage, so an
 *  animated pack logo holds its first frame under reduced motion. A sibling
 *  rather than a generalisation of MobileNavGlyph: that component's literal
 *  `w-6 h-6` box is pinned by narrowFirstBaseline.test.ts, while this box is a
 *  runtime expression. */
export function RailHeaderGlyph({ avatar, boxClass, iconSize }: { avatar: string; boxClass: string; iconSize: number }) {
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null)
  const showLogo = !!avatar && loadedSrc === avatar
  return (
    <>
      {!showLogo && (
        <span data-testid="rail-header-fallback" className={`${boxClass} flex items-center justify-center shrink-0 transition-all duration-300 group-hover:rotate-[-8deg]`} aria-hidden="true">
          <PanelLeft size={iconSize} />
        </span>
      )}
      {!!avatar && (
        <PackLoaderImage src={avatar} onLoad={() => setLoadedSrc(avatar)} onError={() => setLoadedSrc(null)} className={`${boxClass} rounded-md shrink-0 object-contain transition-all duration-300 group-hover:rotate-[-8deg] ${showLogo ? '' : 'hidden'}`} />
      )}
    </>
  )
}

/** How long a press on the locked toggle shows its reason. */
const LOCK_NOTE_MS = 2000

/** The rail header: the brand mark that is also the collapse toggle. */
export function RailBrandToggle({ effectiveCollapsed, locked = false, keepsCompact = false, toggleNav, avatar, branding, botName }: {
  effectiveCollapsed: boolean
  /** A reported fold holds the rail compact; a press asks to close the sessions list. */
  locked?: boolean
  /** The rail is collapsed by choice: freeing it leaves it compact, so the press only hides the list. */
  keepsCompact?: boolean
  /** False when the press could not free the rail. */
  toggleNav: () => boolean | void
  avatar: string
  branding: ReturnType<typeof getThemeBranding>
  botName: string
}) {
  // The rail's guide scope (`shell.nav-rail`): open while it shows labels.
  useGuideRevealScope('shell.nav-rail', !effectiveCollapsed)
  // Collapsed, the logo is the only expand control and carries no text, so it
  // gets the same instant hover/focus label as the collapsed nav rows (#25743).
  const { tip, tipOn, rowRef, showTip, hideTip, dismissTip, pointerProps } = useNavTip<HTMLButtonElement>(effectiveCollapsed)
  // A locked toggle's name says why the rail is held; its press frees it.
  // While the list can close, the press frees the rail, so the name says that
  // action; only a press that cannot widen it keeps the held name. Neither state shows a padlock (it read as forbidden).
  const listClosable = useSessionsListClosable()
  const frees = locked && listClosable
  const held = locked && !listClosable
  const label = frees ? (keepsCompact ? i18nT('pages.chatPage.hide_sessions_sidebar') : i18nT('app.sidebar_hide_list_to_widen')) : held ? i18nT('app.sidebar_compact_while_folded') : effectiveCollapsed ? i18nT('app.expand_sidebar') : i18nT('app.collapse_sidebar')
  // A tap or a key press on the locked toggle shows why, below the mark, for
  // LOCK_NOTE_MS: on touch the hover tip never shows, so the press is the only
  // moment to say it. Cleared on blur and when the lock lifts.
  const [lockNote, setLockNote] = useState(0)
  const freesHintId = useId()
  useEffect(() => {
    if (!lockNote) return
    const t = setTimeout(() => setLockNote(0), LOCK_NOTE_MS)
    return () => clearTimeout(t)
  }, [lockNote])
  useEffect(() => { if (!locked) setLockNote(0) }, [locked])
  // Where the press's reason sits: the row's box, read when the press lands.
  // The note ends at the fold: its width is bounded by the leading segment's
  // right edge (the hinge), and it wraps rather than crossing it.
  const segments = useViewportSegments()
  // shortcut: the bound assumes a left-to-right layout (the rail on the left,
  // the leading segment first); upgrade with sidebarWidth's leadingSegment when
  // a right-to-left locale ships.
  const foldEdge = segments && leadingEdge() === 'left' ? segments[0].x + segments[0].width : null
  const [noteAt, setNoteAt] = useState<{ top: number; left: number; width: number; height: number } | null>(null)
  useEffect(() => {
    if (!locked || !lockNote || !rowRef.current) { setNoteAt(null); return }
    const r = rowRef.current.getBoundingClientRect()
    setNoteAt({ top: r.top, left: r.left, width: r.width, height: r.height })
  }, [locked, lockNote, rowRef])
  /*
   * mb-1.5 (6px) + the container's gap-0.5 (2px) = 8px between the
   * header and the first nav item, without widening the 2px item gaps.
   */
  return (
    <div className="relative flex items-center mb-1.5">
      {/* One persistent click target that toggles the rail. The logo
          never unmounts, so there is no swap across collapse/expand; its
          size (w-7 ↔ w-9) and collapsed nudge (mt-1) both animate over
          duration-300, so the mark glides between states rather than
          jumping. Only the brand text + collapse arrow
          animate — fading in on expand and out on collapse via
          AnimatePresence. No hover tint on the row; on hover only the
          logo rotates (group-hover). */}
      {/* No overflow-hidden here: the logo's hover-rotate paints a few
          px past its box, and clipping it looked cut off. Rotation is a
          transform so it doesn't affect the header's layout height
          (row height tracks the logo, collapse-icon alignment
          unchanged); horizontal spill on collapse is still clipped by
          the rail (motion.nav) and the brand text clips itself via
          `truncate`.
          Logo is DUAL-SIZE: w-7 (28px) expanded — 1px card border +
          pt-2 + 14 puts the header row's center on the 23px shared
          control baseline — and w-9 (36px) collapsed, centered in the
          icon strip and nudged down (mt-1) so both its symmetric inset
          and its top clear the rail's rounded-xl corner, which clips
          anything that reaches it; the mt-1 animates (transition-[margin]
          duration-300) in lockstep with the glyph's size transition so
          the flip is a glide, not a jump (a branding logoClass overrides
          both). The collapse arrow pins to top-[6px] rather than centering
          in the row — so its center stays on the
          23px shared control baseline (chat title row, its sessions
          toggle, and the activity strip icons) while the two-line
          brand block makes the row taller. */}
      <button
        type="button"
        // A locked press is not a no-op: toggleNav closes the sessions list,
        // which frees the rail, then expands it. The description says so while
        // the list can close.
        aria-describedby={frees ? freesHintId : undefined}
        className="group relative flex items-center gap-2 w-full p-0 bg-transparent border-none cursor-pointer text-left"
        // The note says why the rail is held, so it shows only when the press did not free it.
        onClick={() => { dismissTip(); if (toggleNav() === false && locked) setLockNote(n => n + 1) }}
        {...pointerProps}
        onMouseEnter={showTip}
        onMouseLeave={hideTip}
        onFocus={showTip}
        onBlur={() => { hideTip(); setLockNote(0) }}
        title={label}
        // Spelled out (same keys and condition as `label`): the ui-index reader registers literals and catalog keys only.
        aria-label={frees ? (keepsCompact ? i18nT('pages.chatPage.hide_sessions_sidebar') : i18nT('app.sidebar_hide_list_to_widen')) : held ? i18nT('app.sidebar_compact_while_folded') : effectiveCollapsed ? i18nT('app.expand_sidebar') : i18nT('app.collapse_sidebar')}
        aria-expanded={!effectiveCollapsed}
        {...uiLocation('shell.nav-toggle', rowRef)}
      >
        {frees && <span id={freesHintId} className="sr-only">{i18nT('app.sidebar_locked_frees_hint')}</span>}
        <span className={`flex items-center gap-2.5 min-w-0 transition-[margin] duration-300 ${effectiveCollapsed ? 'mt-1 ml-0.5' : ''}`}>
          <RailHeaderGlyph avatar={avatar} boxClass={branding?.logoClass ?? (effectiveCollapsed ? 'w-9 h-9' : 'w-7 h-7')} iconSize={effectiveCollapsed ? 24 : 18} />
          <AnimatePresence initial={false}>
            {!effectiveCollapsed && (
              <motion.span
                key="brand-text"
                initial={{ opacity: 0, x: -6 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: -6, transition: { duration: 0.12, ease: 'easeIn' } }}
                transition={{ duration: 0.2, ease: 'easeOut' }}
                className="text-[13px] font-bold tracking-[.14em] uppercase whitespace-nowrap truncate min-w-0"
              >
                {/* Last word of the bot name carries the accent (KIRO
                    CREW: muted brand, accent product); single-word names
                    render all-muted. */}
                {botName.includes(' ') ? (
                  <>
                    <span className="text-muted">{botName.slice(0, botName.lastIndexOf(' ') + 1)}</span>
                    <span className="text-accent/90">{botName.slice(botName.lastIndexOf(' ') + 1)}</span>
                  </>
                ) : (
                  <span className="text-muted">{botName}</span>
                )}
              </motion.span>
            )}
          </AnimatePresence>
        </span>
        {/* Arrow is ABSOLUTE (out of flex flow), pinned to the right.
            If it were a flex child it would reserve ~16px on the right
            from frame 1 of expand — but the rail is still at collapsed
            width (74px) for that frame, so logo + gap + arrow overflowed
            and the logo got crammed/clipped against the arrow (the
            "blink"). Absolute-positioning removes that reserved space, so
            the logo stays put and the arrow just fades in at the edge. */}
        <AnimatePresence initial={false}>
          {!effectiveCollapsed && (
            <motion.span
              key="collapse-arrow"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1, transition: { duration: 0.18, ease: 'easeOut', delay: 0.12 } }}
              exit={{ opacity: 0, transition: { duration: 0.12, ease: 'easeIn' } }}
              className="absolute right-0 top-[6px] h-4 flex items-center text-muted pointer-events-none"
            >
              {/* Arrow-to-edge, not a hide-panel glyph: the rail
                  collapses to an icon rail rather than hiding. */}
              <ArrowLeftToLine size={15} />
            </motion.span>
          )}
        </AnimatePresence>
        {/* One label by the mark, in the overlay root so the rail cannot clip
            it: the hover/focus tip beside the mark, or the reason a press on
            the locked toggle shows (lockNote) below it, positioned from the row
            since the touch press never set `tip`. */}
        {effectiveCollapsed && (tip || noteAt) && <OverlayPortal>
          <div
            data-testid={noteAt ? 'rail-lock-note' : 'rail-expand-tip'}
            aria-hidden={noteAt ? 'true' : undefined}
            className={`fixed flex items-center px-3 rounded-md bg-card border border-border shadow-lg text-text text-sm font-medium z-[9999] pointer-events-none ${locked ? 'py-1.5 whitespace-normal' : 'whitespace-nowrap'} transition-opacity duration-150 ${tipOn || noteAt ? 'opacity-100' : 'opacity-0'}`}
            style={(() => {
              const at = noteAt ?? tip!
              // Locked (a fold is reported), the label sits below the mark and
              // ends at the fold, for the press note and the hover/focus tip
              // alike: beside the mark it covered the sessions header's New
              // button and crossed the hinge.
              return locked
                ? { top: at.top + at.height + 6, left: at.left, maxWidth: foldEdge !== null ? Math.max(0, foldEdge - at.left - 8) : undefined }
                : { top: at.top, left: at.left + at.width + 4, height: at.height }
            })()}
          >
            {label}
          </div>
        </OverlayPortal>}
      </button>
    </div>
  )
}

/** A rail section's header (the Bots and Apps sections) as its own disclosure.
 *  It ends with the glyph the sessions sidebar's "Older Sessions" header ends
 *  with, a chevron that rotates rather than swapping for a second one. Written
 *  out here: that sidebar's DisclosureChevron is one of its owners, which
 *  nothing outside the sidebar imports. The name is the label alone, as on
 *  `NavToggle`, so a mark beside it never changes what the header is called;
 *  the mark and any count are its description instead, which a screen reader
 *  still reads although a button's own content is not exposed. */
export function RailSectionToggle({ label, open, onToggle, testId, title, marked = false, badge }: {
  label: string
  open: boolean
  onToggle: () => void
  testId: string
  /** The full label, for a locale whose label the header clips. */
  title?: string
  /** A row the section has put away carries an update or attention mark. */
  marked?: boolean
  /** A count a put-away row would show, such as Discover's updates count. */
  badge?: ReactNode
}) {
  const marksId = useId()
  const hasMarks = marked || badge !== undefined
  return (
    <button
      type="button"
      data-testid={testId}
      onClick={onToggle}
      aria-expanded={open}
      aria-label={label}
      aria-describedby={hasMarks ? marksId : undefined}
      className="nav-section flex items-center justify-between gap-1 w-full pl-3 pr-1 pt-3 pb-1 bg-transparent border-none cursor-pointer"
    >
      <span title={title} className="text-[13px] font-medium text-muted whitespace-nowrap overflow-hidden">
        {label}
      </span>
      {hasMarks && (
        <span id={marksId} className="ml-auto flex items-center gap-1.5 shrink-0">
          {marked && (
            <span
              role="status"
              aria-label={i18nT('app.app_rail_hidden_marks')}
              title={i18nT('app.app_rail_hidden_marks')}
              data-testid={`${testId}-hidden-marks`}
              className="shrink-0 w-2 h-2 rounded-full bg-accent"
            />
          )}
          {badge}
        </span>
      )}
      <ChevronRight size={14} className={`shrink-0 text-muted transition-transform duration-200 ${open ? 'rotate-90' : ''}`} />
    </button>
  )
}

/** The rows under a `RailSectionToggle`. Opening, they fade in only once their
 *  space is open, so nothing needs a clip and a focus ring is never cut at
 *  rest; folding, they are clipped while they shrink. */
export function RailSectionRows({ open, className, children }: { open: boolean; className: string; children: ReactNode }) {
  return (
    <AnimatePresence initial={false}>
      {open && (
        <motion.div
          key="rows"
          initial={{ height: 0, opacity: 0 }}
          animate={{
            height: 'auto',
            opacity: 1,
            overflow: 'visible',
            transition: {
              height: { duration: 0.15, ease: [0.16, 1, 0.3, 1] },
              opacity: { duration: 0.1, delay: 0.1 },
            },
          }}
          exit={{ height: 0, opacity: 0, overflow: 'hidden', transition: { duration: 0.15, ease: [0.16, 1, 0.3, 1] } }}
          className={className}
        >
          {children}
        </motion.div>
      )}
    </AnimatePresence>
  )
}

export function RailCommunityLinks({ effectiveCollapsed, locked = false, setReportProblemOpen }: {
  effectiveCollapsed: boolean
  /** A reported fold holds the rail compact (RailBrandToggle's `locked`). */
  locked?: boolean
  setReportProblemOpen: (open: boolean) => void
}) {
  // A fold that holds the rail compact with no sessions: the toggle cannot
  // widen the rail, so the row below would keep Report issue inert. It moves
  // out of that row to a compact icon button in the narrow rail, the one copy
  // of its target (`shell.report-problem`), with the same name and action.
  const listClosable = useSessionsListClosable()
  const reportOutside = effectiveCollapsed && locked && !listClosable
  const compactIcon = 'flex items-center justify-center w-8 h-8 rounded-md text-muted hover:text-text hover:bg-bg-hover transition-colors'
  const reportButton = (
    <button type="button" onClick={() => setReportProblemOpen(true)} title={i18nT('app.report_a_problem_with_diagnostics')} aria-label={i18nT('app.report_a_problem_with_diagnostics')} {...uiLocation('shell.report-problem')}
      className={reportOutside
        ? `${compactIcon} cursor-pointer bg-transparent border-0 p-0`
        : 'min-w-0 overflow-hidden text-ellipsis rounded text-muted hover:text-text transition-colors cursor-pointer bg-transparent border-0 p-0 text-[12px]'}>
      {reportOutside ? <Flag size={15} aria-hidden /> : i18nT('app.report_issue')}
    </button>
  )
  /*
   * Community row — a leading GitHub mark, then two links on ONE
   * line separated by a middot, then the icon-only Discord link.
   *
   * This line is tight by construction, and the numbers are
   * MEASURED against real font advance widths, not estimated.
   * The rail is 236px, which leaves a 143px text group after the
   * mark, the Discord icon and padding; the middot plus its gaps
   * costs ~10-15px depending on family.
   *
   * CRITICAL: size this against the WIDEST font the user can pick,
   * not the default. `useZoom` lets them set --font-body to sans
   * (Space Grotesk), mono (JetBrains Mono) or system (-apple-system),
   * and mono is ~20% wider. A 12px row measured only against Space
   * Grotesk truncates for every mono user.
   *
   * "Star us · Report issue" at 12px, measured:
   * Space Grotesk   114.0px against a 132.8px budget — 18.7 spare
   * JetBrains Mono  136.8px against a 127.8px budget — 9.0 OVER
   * Rather than shrink the type for everyone or drop the Discord
   * link, mono alone is tightened to -0.05em, which brings it to
   * 125.4px (+3.0 spare). That rule lives in index.css keyed on
   * html[data-font-family="mono"] via the `rail-community-links`
   * class, and its measurement table is there. Mono's margin is only
   * ~3px, so ANY copy growth here must be re-measured IN MONO first.
   *
   * The separator is a middot because " / " is wider, and the row's
   * right padding is trimmed for the same budget reason.
   *
   * The mark sits 2px from the text (ml-0.5) while the middot keeps
   * 4px gaps. That asymmetry is an OPTICAL correction, not an
   * oversight: github-mark.svg is a circle filling its whole 16x16
   * viewBox (no internal padding), and a circle beside a capital "S"
   * curves away from it, so an equal metric gap reads as a wider
   * one. Matching the middot's 4px here looked detached. Font and
   * letter-spacing are deliberately NOT overridden — the row
   * inherits --font-body and letter-spacing:normal from body, so it
   * follows the user's own font choice like everything else.
   *
   * Order of yielding under pressure is deliberate: "Star us" and
   * the middot are shrink-0, so a longer locale (Spanish's "Informar
   * de un problema") ellipsizes the TAIL of the second link rather
   * than mangling both. Both links keep a title tooltip, so a
   * clipped label is still readable on hover.
   *
   * One mark for two links is correct — both destinations ARE
   * GitHub. It is decorative (BrandGlyph is aria-hidden) and each
   * link carries its own descriptive aria-label, since "Star us"
   * alone names no target. Hidden while the rail is collapsed (folds
   * away via max-height so the collapse stays smooth).
   */
  const starLink = (
    <a href="https://github.com/kirodotdev/KiroCrew" target="_blank" rel="noopener noreferrer" title={i18nT('app.star_kirocrew_on_github')} aria-label={i18nT('app.star_kirocrew_on_github')}
      className={reportOutside ? compactIcon : 'shrink-0 rounded text-muted hover:text-text transition-colors'}>
      {reportOutside ? <GithubIcon size={15} /> : i18nT('app.star_us')}
    </a>
  )
  const discordLink = (
    <a href="https://kiro.dev/discord/" target="_blank" rel="noopener noreferrer" title={i18nT('app.discord_community')} aria-label={i18nT('app.kiro_discord_community')}
      className={reportOutside ? compactIcon : 'flex items-center justify-center ml-1 w-6 h-6 rounded-md text-muted hover:text-text hover:bg-bg-hover transition-colors shrink-0'}><DiscordIcon size={15} /></a>
  )
  // The held narrow rail with no sessions: the row's three actions as icons in
  // a column, each the one copy of itself, and no inert row behind them.
  if (reportOutside) {
    return (
      <div className="flex flex-col items-center gap-0.5 mt-1 border-t border-border pt-1.5">
        {starLink}
        {reportButton}
        {discordLink}
      </div>
    )
  }
  return (
    <div {...(effectiveCollapsed ? { inert: '' } : {})} className={`overflow-hidden transition-all duration-200 ${effectiveCollapsed ? 'max-h-0 opacity-0' : 'max-h-16 opacity-100 mt-1'}`}>
      <div className="flex items-center border-t border-border pl-3 pr-0.5 pt-2.5 pb-0.5 whitespace-nowrap">
        {/* pl-3 puts the mark on the same 12px x-offset as the
            nav-item icons above. No `gap` on this row ON PURPOSE: a row
            gap applies between ALL THREE children (mark, links,
            Discord), so pairing it with ml-0.5 would silently double
            the mark-to-text distance to 6px and cost 4px the budget
            below never accounts for. Spacing is explicit per child instead. */}
        <span className="flex items-center shrink-0 text-muted"><GithubIcon size={15} /></span>
        {/* `flex-wrap`: in a locale where "Star us" and "Report issue" together
            outrun the rail (the pseudolocale does, and so will any long-word
            language), the second link drops to its own line with the full
            row width instead of truncating to a third of itself. */}
        <div className="rail-community-links flex flex-wrap items-center gap-x-[5px] gap-y-0.5 flex-1 min-w-0 ml-1.5 text-[12px]">
          {starLink}
          <span aria-hidden="true" className="shrink-0 opacity-40">·</span>
          {/* "Report issue" opens the SAME diagnostics flow as Settings ›
              About › Support rather than linking to the bare issue list.
              A user who reaches for this link is reporting a failure, and
              an empty issue form loses exactly what triage needs (logs +
              crash reports); the collector scrubs secrets, zips them, and
              still ends at a pre-filled GitHub issue, so the old
              destination is reachable WITH evidence attached. A <button>
              (not an <a>) because it no longer navigates — styled to match
              its sibling link so the row's width budget above is unchanged. */}
          {reportButton}
        </div>
        {discordLink}
      </div>
    </div>
  )
}
