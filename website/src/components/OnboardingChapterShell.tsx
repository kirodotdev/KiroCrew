import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from 'react'
import { createPortal } from 'react-dom'
import { OverlayPortal } from './overlayRoot'
import { motion, useReducedMotion } from 'framer-motion'
import { ArrowRight } from 'lucide-react'
import { KiroGhost } from './KiroGhost'

import { i18nT } from '../i18n/t'

// Floating decorative mascot — the same treatment as the Kiro CLI setup gate
// (KiroPrerequisiteGate's FloatingGhost) and the Import setup panel: staggered
// fade + spring scale entrance and an infinite easeInOut bob. Honors the OS
// reduce-motion setting.
function FloatingGhost({
  className,
  delay,
  rotate = 0,
}: {
  className: string
  delay: number
  rotate?: number
}) {
  const reduceMotion = useReducedMotion()
  return (
    <motion.div
      aria-hidden="true"
      className={`pointer-events-none absolute z-0 text-white drop-shadow-[0_12px_20px_rgba(24,20,38,0.26)] ${className}`}
      initial={reduceMotion ? false : { opacity: 0, scale: 0.72 }}
      animate={{
        opacity: 1,
        scale: 1,
        y: reduceMotion ? 0 : [-5, 5, -5],
        rotate,
      }}
      transition={{
        opacity: { delay, duration: 0.35 },
        scale: { delay, duration: 0.45, type: 'spring', bounce: 0.45 },
        y: { delay, duration: 3.8, ease: 'easeInOut', repeat: Infinity },
      }}
    >
      <KiroGhost size={160} className="h-full w-full" />
    </motion.div>
  )
}

// The accent left panel — brand lockup + floating mascots + the flow's copy.
// Factored out so the persistent HOST and the standalone shell render the exact
// same aside; when it lives in the host it is mounted ONCE and only its copy
// text changes between flows, so the mascots never re-run their entrance.
// Exported so the Kiro CLI setup gate (KiroPrerequisiteGate) renders the SAME
// panel — identical size, identical mascot positions — instead of a look-alike
// copy that drifts.
export function ShellAside({ copy, compact = false }: { copy: ShellAsideCopy; compact?: boolean }) {
  return (
    <aside className={`relative flex ${compact ? 'min-h-[160px] sm:w-[36%] xl:w-[415px]' : 'min-h-[248px] sm:w-[36%]'} w-full shrink-0 overflow-hidden bg-accent text-accent-fg sm:min-h-0`}>
      <FloatingGhost className={`-left-8 top-[24%] hidden h-24 w-20 rotate-90 ${compact ? 'xl:block xl:-left-3 xl:h-28 xl:w-24' : 'sm:block lg:h-28 lg:w-24'}`} delay={0.15} rotate={90} />
      <FloatingGhost className={`-right-5 top-5 hidden h-28 w-20 -rotate-12 ${compact ? 'xl:block xl:h-36 xl:w-28' : 'sm:block lg:h-36 lg:w-28'}`} delay={0.35} rotate={-12} />
      {/* Peeks in 2rem from the panel edge: the mascot is near-white and the
          copy column paints in near-white too, so any overlap renders text
          white-on-white. The visible sliver stays inside the panel's own
          padding gutter, so no text in any of the shell's consumers can run
          under it, at any width or copy length. */}
      {/* Embedded: the page's own navigation narrows this aside well below the
          modal's. The original four-mascot set needs its 415px aside, reached
          from xl; a narrower aside would run mascots over the brand and copy. */}
      <FloatingGhost className={`bottom-[-6.5rem] right-[-10rem] hidden h-64 w-48 ${compact ? 'xl:block xl:bottom-[-4rem] xl:right-[-4.5rem]' : 'lg:block'}`} delay={0.55} />
      <FloatingGhost className={`-top-20 left-[40%] hidden h-48 w-36 rotate-180 ${compact ? 'xl:block xl:-top-10' : 'lg:block'}`} delay={0.75} rotate={180} />
      <div className={`relative z-10 flex w-full flex-col ${compact ? 'p-5' : 'p-7'} sm:p-10`}>
        <div className="flex items-center gap-3">
          <KiroGhost size={28} className="h-8 w-7" />
          <span className="text-[15px] font-semibold tracking-wide">{i18nT('components.onboardingChapterShell.kiro_crew')}</span>
        </div>
        <div className="mt-auto max-w-[290px]">
          <h1 className={`${compact ? 'mt-4 text-2xl sm:mt-0' : 'text-4xl'} font-semibold leading-[1.05] tracking-[-0.02em] sm:text-[clamp(2.2rem,4vw,3.5rem)]`}>
            {copy.panelHeadline}
          </h1>
          <p className={`${compact ? 'hidden sm:block' : ''} mt-5 max-w-[270px] text-sm leading-relaxed text-accent-fg/80`}>
            {copy.panelBody}
          </p>
        </div>
        {copy.panelFootnote && <p className="mt-8 text-[12px] font-medium text-accent-fg/75">{copy.panelFootnote}</p>}
      </div>
    </aside>
  )
}

// Shared class strings so the host-owned <section> slot and the standalone
// shell's <section> are byte-identical (same flex layout / min-heights).
// Exported for the Kiro CLI setup gate, which composes the same three pieces
// (scrim + panel + section) around its own non-chapter content.
//
// Narrow viewports stack the aside above the section and the SCRIM scrolls, so
// the heights use `svh` (the viewport with the URL bar showing) rather than
// `100vh`, which on iOS Safari is the LARGE viewport and pushed the footer below
// the toolbar. `self-start` lets the panel grow with its content: stretched, it would
// end at the scrim's bottom and clip the rest, which no scroll reaches. `min-h-full`
// keeps a short one as tall as the scrim, which outgrows `svh` once the toolbar hides.
// The panel clips with `overflow-clip`, not `overflow-hidden`: a
// hidden ancestor would become the sticky footer's scrollport and stop it
// pinning to the bottom of the scrim.
export const SECTION_CLASS =
  'flex min-h-[calc(100svh-248px)] min-w-0 flex-1 flex-col bg-card sm:min-h-0'
//
// Safe-area insets: below `sm` the panel fills the scrim edge to edge, so the
// PANEL pads its top and sides (`pt-safe px-safe`, dropped with `sm:pt-0 sm:px-0`) and its card
// background still runs under the insets; each footer pads the bottom one. From
// `sm` up the panel is a card inside the scrim, and the scrim's own gutter
// (`sm:p-safe-or-6`) keeps that card clear of every edge.
export const SCRIM_CLASS =
  'fixed inset-0 z-[120] flex min-h-0 overflow-y-auto bg-bg/70 backdrop-blur-xs p-0 text-text sm:items-center sm:justify-center sm:p-safe-or-6'
export const PANEL_CLASS =
  'relative flex min-h-full w-full flex-col self-start overflow-clip bg-card shadow-xl pt-safe px-safe sm:self-auto sm:h-[calc(100vh-48px)] sm:max-h-[760px] sm:min-h-0 sm:pt-0 sm:px-0 sm:max-w-6xl sm:flex-row sm:rounded-2xl sm:border sm:border-border'

// The pinned-footer behaviour every consumer of the stacked shell needs: on a
// narrow viewport the SCRIM scrolls, so the actions stick to its bottom (the
// panel's `overflow-clip` keeps it the sticky scrollport); from `sm` up the
// section scrolls internally and the footer is ordinary flow. Each footer adds
// its own padding, bottom padding clearing the safe-area inset. The fade above the
// pinned footer says that the page goes on; it is as tall as the body's own bottom
// padding (`pb-8`), so at the end of the scroll it lies on nothing.
export const PINNED_FOOTER_CLASS =
  'sticky bottom-0 z-10 bg-card before:pointer-events-none before:absolute before:inset-x-0 before:bottom-full before:mb-px before:h-8 before:bg-gradient-to-t before:from-card before:to-transparent sm:static sm:before:hidden'

// Embedded mode: the same aside + section, laid out inside a page region
// instead of over the viewport. No `fixed`, no scrim, no viewport min-height:
// the host gives the region its height (`h-full` in a flex column pane), from
// `sm` up the section scrolls internally exactly as in the modal, and on a
// narrow pane the chapter stacks and scrolls with the page, the footer sticking
// to that scrollport's bottom (`overflow-clip`, never `overflow-hidden`, so the
// panel does not become the sticky footer's scrollport).
export const EMBEDDED_PANEL_CLASS =
  'relative flex w-full min-h-0 flex-1 flex-col overflow-clip bg-card sm:h-full sm:flex-row sm:rounded-2xl sm:border sm:border-border'
export const EMBEDDED_SECTION_CLASS = 'flex min-w-0 flex-1 flex-col bg-card sm:min-h-0'

export interface ShellAsideCopy {
  ariaLabel: string
  panelHeadline: string
  panelBody: string
  panelFootnote: string
}

interface OnboardingShellApi {
  // The single persistent dialog element. Flows use it for their focus trap.
  dialogRef: RefObject<HTMLDivElement>
  // The persistent right-column <section>; flows portal their header/body/footer
  // into it. Null until the host has mounted the chrome.
  sectionSlot: HTMLElement | null
  // A flow registers its aside copy while open (and clears it on close). The
  // host shows the chrome whenever any flow is registered.
  setAsideCopy: (id: string, copy: ShellAsideCopy | null) => void
}

const OnboardingShellContext = createContext<OnboardingShellApi | null>(null)

/**
 * Single persistent host for the first-run modal chrome. Wrap the first-run
 * flows (AgentImportFlow + OnboardingFlow) in ONE of these so the scrim, accent
 * panel, and floating mascots mount exactly once and stay mounted across the
 * import→customize (and step 1→2) hand-offs. Only the right-column content and
 * the aside copy swap — nothing in the accent panel remounts, so the mascots
 * never replay their entrance. That is the fix for the transition glitch.
 *
 * When a flow renders OUTSIDE a host (e.g. a unit test rendering it standalone),
 * OnboardingChapterShell falls back to rendering its own full chrome, so
 * behavior is unchanged in isolation.
 */
export function OnboardingShellHost({ children }: { children: ReactNode }) {
  const dialogRef = useRef<HTMLDivElement>(null)
  const [sectionSlot, setSectionSlot] = useState<HTMLElement | null>(null)
  const [copies, setCopies] = useState<Record<string, ShellAsideCopy>>({})

  const setAsideCopy = useCallback((id: string, copy: ShellAsideCopy | null) => {
    setCopies(prev => {
      if (copy === null) {
        if (!(id in prev)) return prev
        const next = { ...prev }
        delete next[id]
        return next
      }
      const cur = prev[id]
      if (
        cur
        && cur.ariaLabel === copy.ariaLabel
        && cur.panelHeadline === copy.panelHeadline
        && cur.panelBody === copy.panelBody
        && cur.panelFootnote === copy.panelFootnote
      ) {
        return prev
      }
      return { ...prev, [id]: copy }
    })
  }, [])

  const api = useMemo<OnboardingShellApi>(
    () => ({ dialogRef, sectionSlot, setAsideCopy }),
    [sectionSlot, setAsideCopy],
  )

  // Exactly one flow is open at a time by construction; if two ever overlap for
  // a commit, the most recently registered wins.
  const ids = Object.keys(copies)
  const active = ids.length > 0 ? copies[ids[ids.length - 1]] : null

  return (
    <OnboardingShellContext.Provider value={api}>
      {children}
      {active
        && <OverlayPortal>
          <div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-label={active.ariaLabel}
            className={SCRIM_CLASS}
          >
            <div className={PANEL_CLASS}>
              <ShellAside copy={active} />
              <section ref={setSectionSlot} className={SECTION_CLASS} />
            </div>
          </div>
        </OverlayPortal>}
    </OnboardingShellContext.Provider>
  )
}

/**
 * Two-column first-run modal shell: a translucent scrim, an accent left panel
 * with the brand lockup + floating mascots, and a right column with a FIXED
 * header (eyebrow + "Skip all" and an optional title/description block), a
 * SCROLLABLE body, and an optional PINNED footer.
 *
 * The header/footer are passed as SLOTS so each flow keeps its own title copy,
 * focus refs, and footer navigation — the Import flow hides the title/footer on
 * its full-panel scanning/error/empty states, while the Customize chapter
 * always shows them.
 *
 * When rendered inside an <OnboardingShellHost>, this component does NOT render
 * its own chrome: it registers its aside copy with the host and portals just
 * the right-column content (header + body + footer) into the host's persistent
 * <section>. Outside a host it renders the full chrome itself (standalone /
 * tests). Either way the flow call sites are identical.
 */
export default function OnboardingChapterShell({
  panelHeadline,
  panelBody,
  panelFootnote,
  eyebrow,
  onSkipAll,
  skipDisabled,
  header,
  footer,
  dialogRef,
  ariaLabel,
  embedded = false,
  headerAction,
  children,
}: {
  panelHeadline: string
  panelBody: string
  panelFootnote: string
  // The uppercase eyebrow above the stage title, e.g. "CUSTOMIZE · 1 OF 2" or
  // "IMPORT SETUP · 1 OF 4". A plain node so each flow owns its counter logic.
  // A single-screen chapter passes just its name, with no counter.
  eyebrow: ReactNode
  // Omit to render NO skip affordance at all — that is how a MANDATORY chapter
  // (the Privacy chapter) is expressed: there is no handler because there is no
  // way past it but forward. Every skippable chapter passes one.
  onSkipAll?: () => void
  skipDisabled?: boolean
  // Stage title/description block. Nullable: the Import flow passes null for its
  // full-panel scanning/error/empty states, which carry their own headings.
  header?: ReactNode
  // Pinned footer navigation. Nullable for the same full-panel states.
  footer?: ReactNode
  // Standalone mode: the dialog element. Inside a host the dialog is host-owned
  // and this ref is unused (the flow reads the host's dialogRef for its trap).
  dialogRef: RefObject<HTMLDivElement>
  ariaLabel: string
  // Render the chapter INSIDE the page (a labelled region) instead of as a
  // viewport modal: no portal, no scrim, no `role="dialog"` / `aria-modal`, and
  // an enclosing <OnboardingShellHost> is ignored. `dialogRef` then points at
  // the region, which the flow may use to seat focus -- never to trap it.
  embedded?: boolean
  // An optional control rendered where "Skip all" sits (the eyebrow row), e.g.
  // an embedded flow's way back to the page it was opened from.
  headerAction?: ReactNode
  children: ReactNode
}) {
  const contextHost = useContext(OnboardingShellContext)
  // An embedded chapter never joins the persistent modal host.
  const host = embedded ? null : contextHost
  // Stable per-mount id so the flow's aside-copy registration can be cleared on
  // close/unmount without colliding with the other flow's registration.
  const id = useId()

  // Register the aside copy with the host while mounted; clear it on unmount.
  // Deps are all primitive strings, so this never loops on node identity.
  useEffect(() => {
    if (!host) return
    host.setAsideCopy(id, { ariaLabel, panelHeadline, panelBody, panelFootnote })
    return () => host.setAsideCopy(id, null)
  }, [host, id, ariaLabel, panelHeadline, panelBody, panelFootnote])

  // The right-column content — identical markup in both host and standalone
  // modes, so the flows' header/body/footer render the same either way.
  const sectionInner = (
    <>
      <header className="shrink-0 px-6 pt-7 sm:px-10 sm:pt-10">
        <div className="flex items-center justify-between gap-4">
          <p className={`text-[11px] font-semibold uppercase text-muted ${embedded ? 'whitespace-nowrap tracking-[0.08em] sm:tracking-[0.18em]' : 'tracking-[0.18em]'}`}>
            {eyebrow}
          </p>
          {onSkipAll && (
            <button
              type="button"
              aria-label={i18nT('components.onboardingChapterShell.skip_all_setup_and_onboarding')}
              disabled={skipDisabled}
              onClick={onSkipAll}
              className="inline-flex items-center gap-1.5 text-[13px] font-medium text-muted transition-colors hover:text-text disabled:cursor-not-allowed disabled:opacity-50"
            >
              {i18nT('components.onboardingChapterShell.skip_all')} <ArrowRight className="lucide-inline" />
            </button>
          )}
          {headerAction}
        </div>
        {header}
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <main className="w-full px-6 pb-8 pt-6 sm:px-10 sm:pb-10 sm:pt-6">
          <div className="mx-auto max-w-2xl">{children}</div>
        </main>
      </div>
      {footer && (
        // Sticky on narrow viewports so the step's navigation stays on screen
        // however tall the stacked aside + body grow; the bottom padding
        // clears the home indicator / floating browser toolbar.
        <footer className={`${PINNED_FOOTER_CLASS} flex shrink-0 flex-wrap items-center justify-end gap-3 border-t border-border px-6 pt-4 pb-[max(1.5rem,var(--safe-area-bottom))] sm:border-t-0 sm:px-10 sm:pb-10`}>
          {footer}
        </footer>
      )}
    </>
  )

  // Host mode: portal the right-column content into the persistent <section>.
  if (host) {
    return host.sectionSlot ? createPortal(sectionInner, host.sectionSlot) : null
  }

  // Embedded mode: the same two columns, in place, as a labelled page region.
  if (embedded) {
    return (
      <div
        ref={dialogRef}
        role="region"
        aria-label={ariaLabel}
        className={EMBEDDED_PANEL_CLASS}
        data-testid="onboarding-chapter-embedded"
      >
        <ShellAside compact copy={{ ariaLabel, panelHeadline, panelBody, panelFootnote }} />
        <section className={EMBEDDED_SECTION_CLASS}>{sectionInner}</section>
      </div>
    )
  }

  // Standalone mode: render the full chrome ourselves.
  return <OverlayPortal>
    <div
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-label={ariaLabel}
      className={SCRIM_CLASS}
    >
      <div className={PANEL_CLASS}>
        <ShellAside copy={{ ariaLabel, panelHeadline, panelBody, panelFootnote }} />
        <section className={SECTION_CLASS}>{sectionInner}</section>
      </div>
    </div>
  </OverlayPortal>
}

export { OnboardingShellContext }
