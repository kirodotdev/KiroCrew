import React from 'react'
import { twMerge } from 'tailwind-merge'
import { motion, useMotionValue, useSpring, useMotionTemplate, useReducedMotion } from 'framer-motion'
import InfoTip from './InfoTip'
import { useLabelTip } from './InstantTip'
import { i18nT } from '../i18n/t'
import { haptic } from '../lib/haptic'
import { useAutoGrowTextarea } from '../hooks/useAutoGrowTextarea'
import { autoSiteRef } from '../uiLocations/targetRegistry'
import { forwardUiLocation } from '../uiLocations/uiLocation'

/* ── Shared UI primitives ── */

/**
 * `grouped` draws a `Card` the way a Settings group reads: its `CardTitle`
 * becomes the group heading ABOVE the box, and the rest sits in one plain
 * rounded box (no glow, no shadow) at the Settings content width. Settings
 * provides it around its pane, so a panel's cards line up with the grouped
 * `SettingsCard` rows beside them. `grouped-wide` draws the same group with no
 * width cap, for a Settings pane whose content is data tables that fill the pane
 * (the Memory page), so its cards line up with its full-width tab bar.
 */
export const CardFrameContext = React.createContext<'framed' | 'grouped' | 'grouped-wide'>('framed')

export function Card({ children, className = '', ...rest }: Omit<React.ComponentPropsWithoutRef<'div'>, 'dangerouslySetInnerHTML'>) {
  const frame = React.useContext(CardFrameContext)
  if (frame !== 'framed') {
    const { style, ...restNoStyle } = rest
    const items = React.Children.toArray(children)
    const first = items[0]
    // The heading leaves the box: a bare CardTitle, or a header row (title plus
    // an action button) whose children hold one.
    const isTitle = (el: React.ReactNode) => React.isValidElement(el) && el.type === CardTitle
    // A header ROW only (a flex line of title and actions), never a wrapper
    // that holds the whole card body.
    const holdsTitle = (el: React.ReactNode) => isTitle(el) || (React.isValidElement<{ children?: React.ReactNode; className?: string }>(el)
      && /\bflex\b/.test(el.props.className ?? '') && /\bitems-center\b/.test(el.props.className ?? '')
      && React.Children.toArray(el.props.children).some(isTitle))
    const title = holdsTitle(first) ? first : null
    // A plain paragraph right under the heading is the group's description:
    // it sits under the heading, outside the box, at the heading's indent.
    const second = title ? items[1] : undefined
    // Only when the box keeps rows of its own: a lone paragraph (an empty
    // state) stays inside, or the box would draw empty.
    const lede = React.isValidElement(second) && second.type === 'p' && items.length > 2 ? second : null
    const body = items.slice((title ? 1 : 0) + (lede ? 1 : 0))
    return (
      <div className={twMerge(`mb-8 animate-rise ${frame === 'grouped' ? 'max-w-[720px]' : ''}`, className, 'border-0 bg-transparent shadow-none rounded-none p-0 md:px-0')} {...restNoStyle}>
        {title}
        {lede && <div className="-mt-1 mb-2 px-4 [&>p]:m-0">{lede}</div>}
        {/* A caller's style (a hero background) paints the box, not the
            transparent wrapper around the heading and the box. */}
        <div data-settings-box="" className="rounded-[var(--container-radius)] overflow-hidden border border-border bg-card px-4 py-3" style={style}>{body}</div>
      </div>
    )
  }
  // Written narrow-first, like the rest of the layout: the unprefixed inset is
  // the phone one (10px horizontal, 20px vertical) and `md:` widens it. Only the
  // HORIZONTAL value changes, because horizontal is the axis a phone cannot
  // spare and a vertical change would move every card's height. This inset
  // stacks on the page gutter — the budget both serve is in
  // website/docs/page-layout.md.
  //
  // A caller that sets padding OWNS that axis, and the base inset for it is
  // dropped rather than merged. This is not a convenience: the base inset is
  // breakpoint-scoped (`md:px-5`) and twMerge only collapses classes colliding
  // at the SAME breakpoint, so a caller's bare `p-3` would sit BESIDE `md:px-5`
  // and the card would silently widen back to 20px from `md` up. Dropping the
  // base is what makes `p-3` mean 12px at every width, the way a reader of that
  // call site would assume.
  //
  // Deciding it from the final string, at render time, is deliberate: a lexical
  // test cannot see a computed `className={cond ? 'p-3' : ''}`, and two such
  // `Card` call sites already exist. `md:`-prefixed overrides need no help —
  // they collide with the base at their own breakpoint, so twMerge resolves them.
  const owned = className.split(/\s+/)
  const ownsX = owned.some((c) => /^(?:p|px)-/.test(c))
  const ownsY = owned.some((c) => /^(?:p|py)-/.test(c))
  const inset = [ownsX ? '' : 'px-2 md:px-5', ownsY ? '' : 'py-5'].filter(Boolean).join(' ')
  return (
    <div className={twMerge(`card-glow border border-border bg-card rounded-[var(--container-radius)] ${inset} mb-4 animate-rise transition-all`, className)} {...rest}>
      {children}
    </div>
  )
}

export function CardTitle({ children, className, ...rest }: Omit<React.ComponentPropsWithoutRef<'h3'>, 'dangerouslySetInnerHTML'>) {
  const frame = React.useContext(CardFrameContext)
  if (frame !== 'framed') {
    return <h3 className={twMerge('text-base font-semibold text-text-strong mb-2 px-4 flex items-center gap-2 [&_svg.lucide-inline]:hidden', className)} {...rest}>{children}</h3>
  }
  return <h3 className={twMerge("text-sm font-semibold tracking-tight text-text-strong mb-3.5 flex items-center gap-2", className)} {...rest}>{children}</h3>
}

/**
 * `danger` colours the LABEL unconditionally, not on `:hover`.
 *
 * A touch viewport never produces `hover`, so the previous
 * `text-text hover:text-danger` rendered a destructive button identically to
 * the non-destructive buttons beside it on a phone — the same class of defect
 * as a hover-revealed control: the affordance existed only under a pointer
 * (#3937). Found on the Channels page at 390px, where `Close` (which dismisses
 * every agent in the channel) sat in a wrapped header row beside the frequent
 * `3 agents` and `Clear Context` buttons at identical visual weight.
 *
 * Hover still does something on a pointer device — it brings up the border and
 * a subtle fill — so the desktop affordance is not lost, only made
 * unnecessary for recognising the control.
 *
 * This satisfies the enabled≠disabled invariant `ui.test.tsx` pins: that
 * assertion exists because an idle label in `text-muted` reads as greyed out,
 * and `text-danger` is emphatically not that. The assertion was written against
 * the `text-text` token because that was the only foreground a Btn then had;
 * it now checks the invariant it states.
 *
 * A disabled `primary` (and `SendBtn`) takes the muted surface, borderless and
 * at 60%: a faded accent reads as pastel, and a full grey fill as a live button.
 */
/**
 * `busy` is the "an action this button started is still running" state and is
 * NOT `disabled`: a busy button keeps `aria-disabled`+`aria-busy` and stays in
 * the tab order, refusing its own press until the work finishes, while a truly
 * unavailable button keeps native `disabled`. Native `disabled` on the button a
 * keyboard user just pressed drops their focus to <body>; `aria-disabled` holds
 * it. (Same fix as the Investigate/Review button, #33132.) The two are
 * independent — a button can be blocked AND busy — so the `aria-disabled:*`
 * dimming mirrors the `disabled:*` opacity, and a busy button's click is
 * swallowed here so every caller refuses the press without repeating the guard.
 */
export const Btn = React.forwardRef<HTMLButtonElement, React.ButtonHTMLAttributes<HTMLButtonElement> & { danger?: boolean; primary?: boolean; busy?: boolean; /** A compact button for a list row's one action. */ small?: boolean }>(
  ({ children, danger, primary, busy, small, className, onClick, ...rest }, ref) => (
    <button
      ref={autoSiteRef((rest as Record<string, unknown>)['data-ui-auto'], ref)}
      aria-disabled={busy || undefined}
      aria-busy={busy || undefined}
      // `data-busy` (set ONLY while busy) is the hook the `.busy-cue*` CSS keys
      // on — NOT `aria-disabled`, which a caller may set itself for a non-busy
      // reason. `busy-cue*` is always in the class list, but the styles only
      // match once this attribute is present, so a plain `<Btn aria-disabled>`
      // is untouched. The look lives in focus-and-state-cues.css (mirroring each
      // branch's `disabled:*` surface) rather than as a long per-variant class
      // string repeated in this always-loaded JS chunk.
      data-busy={busy || undefined}
      onClick={(e) => { if (busy) { e.preventDefault(); return } onClick?.(e) }}
      className={twMerge(`busy-cue inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border text-[13px] cursor-pointer font-body transition-all active:scale-[0.97] active:duration-75 disabled:cursor-not-allowed ${
        primary
          ? 'busy-cue-primary bg-accent text-accent-fg border-accent hover:bg-accent-hover hover:shadow-[0_0_12px_var(--accent-glow)] disabled:bg-bg-hover disabled:text-muted disabled:border-transparent disabled:shadow-none disabled:opacity-60'
          : danger
            ? 'busy-cue-danger border-border bg-transparent text-danger hover:text-danger-text hover:border-danger hover:bg-danger-subtle disabled:opacity-30'
            : 'border-border bg-transparent text-text hover:border-border-strong hover:bg-bg-hover disabled:opacity-30'
      }${small ? ' px-2 py-0.5 text-[11px]' : ''}`, className)}
      {...rest}
    >
      {children}
    </button>
  )
)

export const SendBtn = React.forwardRef<HTMLButtonElement, { children: React.ReactNode; busy?: boolean } & Omit<React.ComponentPropsWithoutRef<'button'>, 'children' | 'dangerouslySetInnerHTML'>>(function SendBtn({ children, onClick, disabled, busy, style, className, ...rest }, ref) {
  return (
    <button
      ref={autoSiteRef((rest as Record<string, unknown>)['data-ui-auto'], ref)}
      // `min-h-9`, not `h-9`. A fixed height around inline content clips the
      // label instead of growing for it: at a narrow width a two-line label
      // needs ~40px and `h-9` gives it 36, so 12px of text is cut off — and the
      // labels here are translated into 12 languages, so the width at which one
      // wraps is not the one it was designed at. Growing leaves the row's
      // heights uneven, which is the lesser defect: uneven is legible, clipped
      // is not.
      // `busy` is the "an action this button started is still running" state,
      // the same split `Btn` draws: a busy SendBtn keeps `aria-disabled`+`aria-busy`
      // and stays in the tab order (native `disabled` on a just-pressed button
      // drops the keyboard focus to <body>), and swallows its own press. The
      // `aria-disabled:` variants mirror the `disabled:` ones so a busy button
      // reads as the same greyed, borderless muted surface, not a faded accent.
      aria-disabled={busy || undefined}
      aria-busy={busy || undefined}
      className={twMerge("btn-sweep bg-accent text-accent-fg border-none rounded-lg px-4 min-h-9 text-sm font-semibold cursor-pointer hover:bg-accent-hover hover:shadow-[0_0_20px_var(--accent-glow)] disabled:bg-bg-hover disabled:text-muted disabled:shadow-none disabled:after:hidden disabled:opacity-60 disabled:cursor-not-allowed aria-disabled:bg-bg-hover aria-disabled:text-muted aria-disabled:shadow-none aria-disabled:after:hidden aria-disabled:opacity-60 aria-disabled:cursor-not-allowed aria-disabled:hover:bg-bg-hover aria-disabled:hover:shadow-none transition-all font-body", className)}
      onClick={(e) => { if (busy) { e.preventDefault(); return } onClick?.(e) }}
      disabled={disabled}
      style={style}
      {...rest}
    >
      {children}
    </button>
  )
})

/* ── Icon button group ──
 * The hover-revealed capsule of small square icon buttons used in chat session
 * rows, the widget header, and other row/card affordances. `IconButtonGroup`
 * is the bordered `bg-card` capsule; pass `reveal` to fade it in on the parent's
 * :hover / focus-within (the parent element must carry the `group` class).
 * `IconButton` is a single square icon button; `variant` sets the hover color.
 * With no `title`, hovering or focusing it shows its `aria-label` in an
 * `InstantTip` (`useLabelTip`). A caller that passes `title` keeps that native
 * tooltip instead, since several use it to say more than the label does.
 * A disabled one (`disabled` or `aria-disabled`) shows no hint, and an open
 * hint closes when it turns disabled: the name of a control that cannot be
 * pressed gives the person nothing to act on. */
const ICON_BUTTON_VARIANTS: Record<'default' | 'accent' | 'danger' | 'active', string> = {
  default: 'text-muted hover:text-text hover:bg-bg-hover',
  accent: 'text-muted hover:text-accent hover:bg-bg-hover',
  danger: 'text-muted hover:text-danger-text hover:bg-danger-subtle',
  active: 'text-accent hover:bg-bg-hover',
}

export const IconButton = React.forwardRef<
  HTMLButtonElement,
  Omit<React.ButtonHTMLAttributes<HTMLButtonElement>, 'aria-label'> & { variant?: keyof typeof ICON_BUTTON_VARIANTS; 'aria-label': string }
>(({ variant = 'default', className, children, onPointerEnter, onPointerDown, onPointerUp, onMouseEnter, onMouseLeave, onFocus, onBlur, ...rest }, ref) => {
  const off = rest.disabled || rest['aria-disabled'] === true || rest['aria-disabled'] === 'true'
  const { handlers, bubble } = useLabelTip(rest.title === undefined && !off ? rest['aria-label'] : undefined, {
    onPointerEnter, onPointerDown, onPointerUp, onMouseEnter, onMouseLeave, onFocus, onBlur,
  })
  return (
    <button
      ref={autoSiteRef((rest as Record<string, unknown>)['data-ui-auto'], ref)}
      type="button"
      className={twMerge(
        'p-[4px] rounded transition-all active:scale-[0.97] active:duration-75 cursor-pointer bg-transparent border-none disabled:opacity-30 disabled:cursor-not-allowed',
        ICON_BUTTON_VARIANTS[variant],
        className,
      )}
      {...rest}
      {...handlers}
    >
      {children}
      {bubble}
    </button>
  )
})

export function IconButtonGroup({ reveal, className, children }: { reveal?: boolean; className?: string; children: React.ReactNode }) {
  return (
    <div
      className={twMerge(
        'flex items-center gap-0.5 rounded-md p-1 bg-card border border-border shadow-sm transition-all',
        reveal ? 'opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100 group-focus-within:opacity-100 focus-within:opacity-100' : '',
        className,
      )}
    >
      {children}
    </div>
  )
}

const FIELD_CLASS = 'bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm font-body outline-hidden flex-1 min-w-0 transition-colors focus-ring disabled:bg-bg-hover disabled:text-muted disabled:border-dashed disabled:cursor-not-allowed'

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className = '', ...props }, ref) => (
    <input
      ref={ref}
      className={twMerge(FIELD_CLASS, className)}
      {...props}
    />
  )
)

/** `Input` for text that may hold line breaks, which an `<input>` drops: editing
 *  stored multi-line text in one saves its lines joined. It grows with its text,
 *  wrapped lines included, up to 200px, then scrolls. */
export function Textarea({ className = '', value, ...props }: Omit<React.TextareaHTMLAttributes<HTMLTextAreaElement>, 'value'> & { value: string }) {
  const ref = React.useRef<HTMLTextAreaElement>(null)
  useAutoGrowTextarea(ref, value)
  return <textarea ref={ref} rows={1} value={value} className={twMerge(FIELD_CLASS, 'resize-none', className)} {...props} />
}

export function SearchInput({ className = '', ...props }: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <div className={`relative ${className}`}>
      <svg className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-muted pointer-events-none stroke-current fill-none" viewBox="0 0 24 24" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
      <input
        className="w-full bg-bg-elevated border border-border rounded-md pl-7 pr-3 py-1.5 text-text text-[13px] font-body outline-hidden transition-all focus-ring placeholder:text-muted/50"
        {...props}
      />
    </div>
  )
}

export function Badge({ variant, children, className, ...rest }: { variant: 'ok' | 'err' | 'warn' | 'aim' | 'muted' } & Omit<React.ComponentPropsWithoutRef<'span'>, 'children' | 'dangerouslySetInnerHTML'> & { children: React.ReactNode }) {
  const cls =
    variant === 'ok' ? 'bg-ok-subtle text-ok-text'
    : variant === 'err' ? 'bg-danger-subtle text-danger-text'
    : variant === 'aim' ? 'bg-aim-subtle text-aim'
    : variant === 'muted' ? 'bg-[var(--bg-hover)] text-[var(--muted)]'
    : 'bg-warn-subtle text-warn-text'
  return (
    // No hover transform: a Badge is a non-interactive status label, so growing
    // it under the cursor announced an affordance that isn't there.
    <span className={twMerge(`inline-flex items-center gap-1 px-2 py-[2px] rounded-full text-[13px] font-medium font-mono whitespace-nowrap ${cls}`, className)} {...rest}>
      {children}
    </span>
  )
}

/** `source` picks the colour; pass `children` to show a translated label instead
 *  of the raw field value, which is an internal identifier in every language.
 *  `tone="neutral"` forces the grey style for every source — used where several
 *  of these sit together (the template list) and one coloured chip among grey
 *  peers reads as "why is this one different?" rather than as a category. */
export function SourceBadge({ source, children, tone = 'auto', title }: { source: string; children?: React.ReactNode; tone?: 'auto' | 'neutral'; title?: string }) {
  const neutral = 'bg-bg-elevated text-muted border-border'
  const cls =
    tone === 'neutral' ? neutral
    : source === 'package' ? 'bg-aim-subtle text-aim border-aim/30'
    : source === 'kirocrew' ? neutral
    : source === 'project' ? 'text-ok border-ok/30'
    : neutral
  return <span title={title} className={`px-1.5 py-[2px] rounded-full text-[11px] font-bold border shrink-0 ${cls}`}>{children ?? source}</span>
}

export function StatCard({ label, value, accent, colorClass, delay, onClick, active, title, className, ...rest }: { label: string; value?: string | number | null; accent?: boolean; colorClass?: string; delay?: number; onClick?: () => void; active?: boolean; title?: string } & Omit<React.ComponentPropsWithoutRef<'div'>, 'title' | 'onClick' | 'dangerouslySetInnerHTML'>) {
  const loading = value === undefined || value === null
  return (
    // role/tabIndex/onKeyDown are all applied together with onClick, so the card
    // is fully keyboard-accessible whenever it is interactive; eslint can't see
    // the conditional role, hence the scoped disables. The hover lift and pointer
    // ride on onClick too: a summary card that lit up under the cursor read as a
    // target with nothing behind it.
    /* eslint-disable-next-line jsx-a11y/no-static-element-interactions */
    <div
      className={twMerge(`stat-accent relative overflow-hidden bg-card rounded-md px-4 py-3.5 border shadow-[inset_0_1px_0_var(--card-hl)] animate-rise transition-all ${active ? 'border-accent ring-1 ring-accent/40' : 'border-border'} ${onClick ? 'cursor-pointer hover:border-border-strong hover:shadow-md' : ''}`, className)}
      style={delay ? { animationDelay: `${delay}ms` } : undefined}
      onClick={onClick}
      role={onClick ? 'button' : undefined}
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
      tabIndex={onClick ? 0 : undefined}
      onKeyDown={onClick ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick() } } : undefined}
      // Placed before {...rest} so a consumer can override it with a more
      // specific id (e.g. data-testid="stat-card-unread") when one card among
      // several needs to be addressed directly.
      data-testid="stat-card"
      {...rest}
    >
      <div className="text-muted text-[13px] font-medium uppercase tracking-[.04em] flex items-center gap-1" data-testid="stat-card-label">{label}{title && <InfoTip text={title} />}</div>
      {loading
        ? <div className="skeleton h-7 w-16 mt-1.5 rounded" data-testid="stat-card-skeleton" />
        : <div className={`text-2xl font-bold mt-1.5 tracking-tight leading-none ${accent ? 'text-accent' : colorClass || ''}`} data-testid="stat-card-value">{value ?? '—'}</div>
      }
    </div>
  )
}

/** Shared loading-placeholder box. Mirrors shadcn's Skeleton: a pulsing rounded
 *  box you size via `className`. (shadcn uses `bg-accent`; we map that neutral to
 *  this app's `--bg-hover` token.) */
export function Skeleton({ className, ...props }: React.ComponentProps<'div'>) {
  return <div data-slot="skeleton" className={twMerge('bg-bg-hover animate-pulse rounded-md', className)} {...props} />
}

export function ContentSkeleton({ rows = 5 }: { rows?: number }) {
  return (
    <div className="space-y-4">
      <Skeleton className="h-5 w-48" />
      <Skeleton className="h-3 w-72" />
      <div className="space-y-2 mt-4">
        {Array.from({ length: rows }).map((_, i) => (
          <div key={i} className="flex items-center gap-3">
            <Skeleton className="h-4 w-4" />
            <Skeleton className="h-4 flex-1" style={{ maxWidth: `${60 + (i * 17) % 30}%` }} />
          </div>
        ))}
      </div>
    </div>
  )
}

/* ── Form-shaped loading skeleton ──
 * Composes the shared <Skeleton> box into form-row shapes (label box +
 * full-width control box / toggle pill / info value). Reusable across any
 * form-like view: compose the rows directly or pass a `rows` spec to FormSkeleton.
 */

/** Label block on the left, toggle pill on the right. */
export function SkeletonToggleRow() {
  return (
    <div className="flex items-center justify-between py-1.5">
      <Skeleton className="h-9 w-44 max-w-[55%]" />
      <Skeleton className="h-5 w-9 rounded-full shrink-0" />
    </div>
  )
}

/** Small label box above a full-width control box (select / input). */
export function SkeletonField() {
  return (
    <div className="flex flex-col gap-2 py-1.5">
      <Skeleton className="h-4 w-28" />
      <Skeleton className="h-9 w-full" />
    </div>
  )
}

/** Read-only info row: label box on the left, short value box on the right. */
export function SkeletonInfoRow() {
  return (
    <div className="flex items-center justify-between py-1.5">
      <Skeleton className="h-4 w-24" />
      <Skeleton className="h-5 w-16" />
    </div>
  )
}

export type SkeletonRowKind = 'toggle' | 'field' | 'info'

/** Compose a form skeleton from a row spec, e.g. ['toggle','field','field','info']. */
export function FormSkeleton({ rows }: { rows: SkeletonRowKind[] }) {
  return (
    <>
      {rows.map((kind, i) =>
        kind === 'toggle' ? <SkeletonToggleRow key={i} />
          : kind === 'info' ? <SkeletonInfoRow key={i} />
            : <SkeletonField key={i} />,
      )}
    </>
  )
}

/**
 * @param testId Base `data-testid` for this instance. Several EmptyStates can be
 *   mounted on one page (AppsPage renders 3; /notifications renders the page's own
 *   plus NotificationFeed's), so a single shared id makes a Playwright lookup
 *   ambiguous. Consumers on such pages pass a specific base; the title and
 *   subtitle derive `<base>-title` / `<base>-subtitle` from it.
 * @param action Optional CTA rendered below the subtitle. Accepts a ReactNode
 *   (typically a `<SendBtn>` or `<Btn>`) so the empty state guides the user
 *   toward populating the surface.
 */
export function EmptyState({ icon, title, subtitle, action, testId = 'empty-state' }: { icon: React.ReactNode; title: string; subtitle?: string; action?: React.ReactNode; testId?: string }) {
  return (
    <div className="flex flex-col items-center justify-center py-12 gap-2 animate-rise" data-testid={testId}>
      <div className="text-[40px] opacity-[.12] select-none">{icon}</div>
      <div className="text-muted text-sm font-medium" data-testid={`${testId}-title`}>{title}</div>
      {subtitle && <div className="text-muted text-[13px] text-center max-w-[320px]" data-testid={`${testId}-subtitle`}>{subtitle}</div>}
      {action && <div className="mt-2" data-testid={`${testId}-action`}>{action}</div>}
    </div>
  )
}

/**
 * Shown when a filter/search reduces a non-empty list to zero results.
 * Echoes the query back so the user sees what excluded everything, and offers
 * a clear-filter action. Visually lighter than EmptyState (no large icon) to
 * signal "your data exists, your filter hid it" rather than "nothing here yet".
 */
export function FilteredEmpty({ query, onClear, noun, testId = 'filtered-empty' }: { query: string; onClear: () => void; noun?: string; testId?: string }) {
  return (
    <div className="flex flex-col items-center justify-center py-8 gap-1.5 animate-rise" data-testid={testId}>
      <div className="text-muted text-sm">
        {noun
          ? i18nT('components.ui.no_noun_match', { noun })
          : i18nT('components.ui.no_matches_for')}{' '}
        <span className="font-medium text-text">&ldquo;{query}&rdquo;</span>
      </div>
      <button
        onClick={onClear}
        className="text-accent text-[13px] hover:underline cursor-pointer bg-transparent border-none p-0"
        data-testid={`${testId}-clear`}
      >
        {i18nT('components.ui.clear_filter')}
      </button>
    </div>
  )
}

/**
 * Header for one counted list group inside a side panel: a sentence-case label,
 * the group's count as its own token, and a hairline rule filling the remaining
 * width so one group reads as separated from the next.
 *
 * Shared on purpose. The chat side panel's Files and Artifacts tabs each
 * hand-rolled a header, and the two diverged on every axis — case, size,
 * weight, colour, whether the count was a node or punctuation baked into the
 * label, and whether a rule was drawn at all — so one panel looked like two.
 * Route new panel sections through here instead of adding a third idiom.
 *
 * Two properties are deliberate rather than incidental:
 *
 *  - Hierarchy comes from WEIGHT and SIZE, never from opacity. The idiom this
 *    replaced dimmed the label to `text-muted/40` (~1.7:1 against the panel on
 *    both default themes) and the count to `text-muted/50` (~1.9:1), well under
 *    WCAG 1.4.3's 4.5:1 for text this small. Full `text-muted` clears it.
 *  - The label is NOT uppercased. `text-transform` is a no-op on CJK, so an
 *    uppercase micro-header keeps its hierarchy in English and loses it
 *    entirely in zh-CN / ja / ko.
 *
 * @param count Rendered as a separate node, so no translated label has to carry
 *   `(%{count})` punctuation — that interpolation was a concatenation seam.
 * @param trailing Placed AFTER the rule (e.g. a "resolving links…" pulse), so a
 *   transient indicator cannot push the label or count around.
 */
export function PanelSectionHeader({ label, count, trailing, className }: {
  label: string
  /** A number, or a translated count string such as a capped `14+`. */
  count?: number | string
  trailing?: React.ReactNode
  className?: string
}) {
  return (
    <div className={twMerge('flex items-center gap-2', className)} data-testid="panel-section-header">
      <span className="text-[11.5px] font-semibold text-muted">{label}</span>
      {count !== undefined && (
        <span className="text-[10.5px] text-muted font-mono tabular-nums">{count}</span>
      )}
      <span className="flex-1 h-px bg-border" />
      {trailing}
    </div>
  )
}

export function PageHeader({ title, subtitle, actions }: { title: React.ReactNode; subtitle?: string; actions?: React.ReactNode }) {
  return (
    // 16px below `md`, the SAME gutter as the page content container, so the title
    // shares its left edge with the cards and rows it labels. That shared edge is
    // the page's content column, and the title belongs to the content -- not to the
    // chrome above it.
    //
    // The top bar is now held to the same line rather than exempted from it: its
    // hamburger's box is `pl-2` + `p-2` = 16px, plus a 2.5px transform that pulls
    // the glyph's artwork onto the line too (`Menu` does not fill its own box).
    // An earlier round instead moved THIS header out to meet a 20px top bar, which
    // read worse -- the title then sat inside the cards directly beneath it. The
    // defect was always in the chrome, not in the content column.
    //
    // Measured budget and the full rationale: website/docs/narrow-viewport.md.
    <div className="flex flex-wrap items-end justify-between gap-x-4 gap-y-2 pl-rail-offset-4 pr-rail-offset-4 md:pl-rail-offset-6 md:pr-rail-offset-6 pt-2 pb-3" data-testid="page-header">
      <div className="min-w-0">
        <div className="text-2xl font-bold tracking-tight text-text-strong" data-testid="page-title">{title}</div>
        {subtitle && <div className="text-muted text-sm mt-1" data-testid="page-subtitle">{subtitle}</div>}
      </div>
      {actions && <div className="flex items-center gap-2.5 flex-wrap justify-end">{actions}</div>}
    </div>
  )
}

export const Toggle = React.forwardRef<HTMLButtonElement, { checked: boolean; onChange: (v: boolean) => void; disabled?: boolean; /** Opt-in: the switch is writing its own change right now. It stays in the tab order (not `tabIndex={-1}`, which drops a keyboard user to the page) and ignores presses while the write runs, announced as `aria-disabled` + `aria-busy`. Default unset keeps today's behaviour. `busy` wins when both are set. */ busy?: boolean; label?: string; describedBy?: string; /** Lets a `<label htmlFor>` point at the switch, so a click on the label's text presses it. */ id?: string; tone?: 'accent' | 'muted'; /** The build's auto-tier marker (scripts/lib/ui-auto-stamp.mjs), put on the switch a guide points at. */ 'data-ui-auto'?: string; /** A registered find_ui location (`{...uiLocation(id)}` spread on the switch), put on the switch with the spread's ref. */ 'data-ui-location'?: string }>(function Toggle({ checked, onChange, disabled, busy, label, describedBy, id, tone = 'accent', 'data-ui-auto': uiAuto, 'data-ui-location': uiLocationId }, forwardedRef) {
  // While busy the switch refuses presses but stays focusable, so it keeps a
  // tab stop; a non-busy `disabled` leaves the tab order as before.
  const inert = disabled || busy
  return (
    // A real <button>, so a <label> can be tied to it and the row around a
    // switch needs no click handler of its own. `type="button"` keeps it from
    // submitting a form it sits in.
    <button
      type="button"
      role="switch"
      id={id}
      data-ui-auto={uiAuto}
      {...forwardUiLocation<HTMLButtonElement>(uiLocationId, autoSiteRef<HTMLButtonElement>(uiAuto, forwardedRef))}
      aria-checked={checked}
      // Without this a screen reader announces a disabled switch as actionable:
      // the disabled state was carried only by `tabIndex={-1}` and an opacity
      // class, neither of which reaches the accessibility tree.
      aria-disabled={inert || undefined}
      aria-busy={busy || undefined}
      aria-label={label}
      // Ties a consequence the caller renders NEXT to the switch (rather than as
      // its description) into the switch's own accessible description, so an AT
      // user hears it before acting rather than discovering it by exploring.
      aria-describedby={describedBy}
      // Busy keeps the tab stop so focus does not fall to the page while the
      // write runs; a plain disabled switch is taken out of the order as before.
      tabIndex={disabled && !busy ? -1 : 0}
      // A switch is the one control whose physical twin clicks under the thumb, so
      // it gets a tap where the device can give one (phones); elsewhere no-op.
      onClick={() => { if (!inert) { haptic(); onChange(!checked) } }}
      // The key is handled here and its default stopped, so the button's own
      // press-to-click does not flip the switch a second time.
      onKeyDown={e => { if (!inert && (e.key === ' ' || e.key === 'Enter')) { e.preventDefault(); haptic(); onChange(!checked) } }}
      // `muted` is for a LIST of switches, where an accent fill on every row
      // shouts and duplicates a state the row's own grouping already carries.
      // The knob position still reads the state, so nothing is lost by dropping
      // the hue. Accent stays the default so a lone switch keeps its emphasis.
      // A switch the reader cannot use gets a dashed edge besides the fade: an off
      // track is pale already, so fading alone reads as an ordinary off switch.
      // The `disabled:` half is for a switch inside a disabled fieldset.
      className={`w-9 h-5 rounded-full relative transition-colors shrink-0 cursor-pointer disabled:opacity-60 disabled:outline-1 disabled:outline-dashed disabled:outline-offset-1 disabled:outline-text disabled:cursor-not-allowed ${busy ? 'opacity-40 cursor-not-allowed' : disabled ? 'opacity-60 outline-1 outline-dashed outline-offset-1 outline-text cursor-not-allowed' : ''} ${checked ? (tone === 'muted' ? 'bg-border-strong' : 'bg-accent') : 'bg-border'}`}
    >
      {/* `left-0` is spelled out: a button centres its content, and an
          absolutely placed child with no `left` would start from that centre. */}
      <span className={`absolute left-0 top-0.5 w-4 h-4 rounded-full bg-white shadow transition-transform ${checked ? 'translate-x-[18px]' : 'translate-x-0.5'}`} />
    </button>
  )
})

/* ── Slider ── */

export interface SliderProps {
  value: number
  onChange: (value: number) => void
  min?: number
  max?: number
  /** Snap increment. Discrete tick marks render automatically for small, even step counts. */
  step?: number
  disabled?: boolean
  /** Label shown above the track (left-aligned). */
  label?: string
  /** Show the numeric value above the track (right-aligned). */
  showValue?: boolean
  /** Custom formatter for the displayed / announced value (e.g. v => `${v}%`). */
  formatValue?: (v: number) => string
  /** Set while no value is in force, such as a level a model picks for itself:
   *  shown and announced instead of the value, with the knob and fill faded out. */
  unsetLabel?: string
  /** Force tick marks on/off. Defaults to auto (on when 2–40 even steps). */
  ticks?: boolean
  /** When true, the knob pulses an accent halo while parked at the max notch. */
  emphasizeMax?: boolean
  /** Independent reference marker on the same axis, such as a configured default. */
  markerValue?: number
  /** Visible and accessible label for markerValue. */
  markerLabel?: string
  className?: string
  'aria-label'?: string
  /** Id of a description the slider reads out after its name, such as why it
   *  is disabled -- a `title` on a wrapper reaches only a hovering pointer. */
  'aria-describedby'?: string
}

/** macOS-style range slider: accent fill, circular knob, optional step ticks.
 *  Fully custom (not <input type="range">) for precise theming. Controlled —
 *  pass `value` + `onChange`. Supports drag, click-to-seek, and full keyboard
 *  (arrows = step, Shift+arrow / PageUp-Down = ×10, Home/End = min/max). */
export function Slider({
  value, onChange, min = 0, max = 100, step = 1, disabled,
  label, showValue, formatValue, unsetLabel, ticks, emphasizeMax, markerValue, markerLabel, className = '', 'aria-label': ariaLabel,
  'aria-describedby': ariaDescribedBy,
}: SliderProps) {
  const trackRef = React.useRef<HTMLDivElement>(null)
  const [dragging, setDragging] = React.useState(false)
  const pointerDown = React.useRef(false)
  const [hoverVal, setHoverVal] = React.useState<number | null>(null)
  const reduceMotion = useReducedMotion()

  const range = (max - min) || 1
  const clamp = (v: number) => Math.min(max, Math.max(min, v))
  const snap = (v: number) => {
    if (step <= 0) return clamp(v)
    const snapped = Math.round((v - min) / step) * step + min
    const decimals = (String(step).split('.')[1] || '').length
    return clamp(Number(snapped.toFixed(decimals)))
  }
  const current = clamp(value)
  const pct = ((current - min) / range) * 100
  const display = unsetLabel ?? (formatValue ? formatValue(current) : String(current))
  const unset = unsetLabel !== undefined
  const atMax = emphasizeMax && current >= max
  const markerCurrent = markerValue === undefined ? null : clamp(markerValue)
  const markerFrac = markerCurrent === null ? null : (markerCurrent - min) / range
  const markerTransform = markerCurrent === min
    ? 'translateX(0)'
    : markerCurrent === max
      ? 'translateX(-100%)'
      : 'translateX(-50%)'

  // Discrete-stepper detection: a small, even number of steps. Discrete sliders
  // render tick marks AND spring to each notch even while dragging; continuous
  // sliders (many/fine steps) track the pointer 1:1 with no spring lag.
  const segments = step > 0 ? range / step : 0
  const showTicks = ticks ?? (step > 0 && Number.isInteger(segments) && segments >= 2 && segments <= 40)
  const tickCount = Math.round(segments)
  const tickFracs = showTicks ? Array.from({ length: tickCount + 1 }, (_, i) => i / tickCount) : []

  // KNOB px width. Knob center, fill end, and every tick all use the SAME
  // travel formula so they line up exactly: the center sweeps [r, W-r] as the
  // value goes min→max, keeping the knob fully inside the track at both ends.
  const KNOB = 18
  const center = (f: number) => `calc(${f} * (100% - ${KNOB}px) + ${KNOB / 2}px)`

  // Spring the knob/fill along the track. Discrete steppers spring to each
  // notch even while dragging (snappy stepped feel); continuous sliders jump
  // to the pointer so there's zero lag under the finger.
  const targetFrac = useMotionValue(pct / 100)
  const springFrac = useSpring(targetFrac, { stiffness: 300, damping: 26, mass: 0.9 })
  React.useEffect(() => {
    targetFrac.set(pct / 100)
    if (dragging && !showTicks) springFrac.jump(pct / 100)
  }, [pct, dragging, showTicks, targetFrac, springFrac])
  const motionPos = useMotionTemplate`calc(${springFrac} * (100% - ${KNOB}px) + ${KNOB / 2}px)`

  const setFromClientX = (clientX: number) => {
    const el = trackRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const usable = rect.width - KNOB
    const frac = usable > 0 ? (clientX - rect.left - KNOB / 2) / usable : 0
    const next = snap(min + Math.min(1, Math.max(0, frac)) * range)
    if (next !== value) onChange(next)
  }

  // Armed only when setPointerCapture is missing or throws on pointer-down:
  // window-level up/cancel listeners for that specific pointerId, so an
  // uncaptured drag can always terminate — the same acquisition-side
  // fallback the shared usePointerDrag hook arms.
  const fallbackRef = React.useRef<{ pointerId: number; dispose: () => void } | null>(null)
  const disarmFallback = React.useCallback(() => {
    fallbackRef.current?.dispose()
    fallbackRef.current = null
  }, [])
  // Single-fire end path shared by the element handlers, the capture-loss
  // handler and the window fallback below.
  const terminateDrag = React.useCallback(() => {
    if (!pointerDown.current) return
    pointerDown.current = false
    disarmFallback()
    setDragging(false)
  }, [disarmFallback])
  // If the component unmounts mid-uncaptured-drag, the window listeners must
  // not outlive it.
  React.useEffect(() => disarmFallback, [disarmFallback])

  const onPointerDown = (e: React.PointerEvent) => {
    if (disabled) return
    e.preventDefault()
    // preventDefault suppresses the implicit focus from the pointer gesture, so
    // focus the track explicitly — otherwise arrow keys after a click-to-seek go
    // to whatever had focus before instead of the slider.
    trackRef.current?.focus()
    // A new press replaces whatever gesture was in flight, so a fallback armed
    // for the outgoing pointer goes with it.
    disarmFallback()
    // Capture is best-effort (missing or throwing): the seek below still runs.
    // But an uncaptured drag gets no retargeting, so without a fallback a
    // release outside the track strands `pointerDown` with the slider pressed.
    let captured = true
    try { (e.target as Element).setPointerCapture(e.pointerId) } catch { captured = false }
    if (!captured) {
      const pointerId = e.pointerId
      const onWindowEnd = (ev: PointerEvent) => {
        if (ev.pointerId !== pointerId) return
        terminateDrag()
      }
      window.addEventListener('pointerup', onWindowEnd)
      window.addEventListener('pointercancel', onWindowEnd)
      fallbackRef.current = {
        pointerId,
        dispose: () => {
          window.removeEventListener('pointerup', onWindowEnd)
          window.removeEventListener('pointercancel', onWindowEnd)
        },
      }
    }
    pointerDown.current = true
    // A click (down without move) is a discrete seek — leave `dragging` false
    // so the knob springs to the new spot. Movement below flips into drag mode.
    setFromClientX(e.clientX)
  }
  const onPointerMove = (e: React.PointerEvent) => {
    if (disabled) return
    // Track the step under the cursor for the hover tooltip (hover or drag).
    const el = trackRef.current
    if (el) {
      const rect = el.getBoundingClientRect()
      const usable = rect.width - KNOB
      const frac = usable > 0 ? Math.min(1, Math.max(0, (e.clientX - rect.left - KNOB / 2) / usable)) : 0
      setHoverVal(snap(min + frac * range))
    }
    if (!pointerDown.current) return
    if (!dragging) setDragging(true) // first move → drag mode (lag-free jump)
    setFromClientX(e.clientX)
  }
  const onPointerLeave = () => { if (!pointerDown.current) setHoverVal(null) }
  const endDrag = (e: React.PointerEvent) => {
    if (!pointerDown.current) return
    try { (e.target as Element).releasePointerCapture(e.pointerId) } catch { /* best-effort */ }
    terminateDrag()
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (disabled) return
    const big = step * 10
    let next = value
    switch (e.key) {
      case 'ArrowRight': case 'ArrowUp':   next = value + (e.shiftKey ? big : step); break
      case 'ArrowLeft':  case 'ArrowDown': next = value - (e.shiftKey ? big : step); break
      case 'PageUp':   next = value + big; break
      case 'PageDown': next = value - big; break
      case 'Home': next = min; break
      case 'End':  next = max; break
      default: return
    }
    e.preventDefault()
    next = snap(next)
    if (next !== value) onChange(next)
  }


  return (
    <div className={`relative flex flex-col gap-1.5 ${disabled ? 'opacity-40' : ''} ${className}`}>
      {(label || showValue) && (
        <div className="flex items-center justify-between">
          {label ? <span className="text-[13px] font-semibold text-text">{label}</span> : <span />}
          {showValue && <span className="text-[12px] text-muted tabular-nums">{display}</span>}
        </div>
      )}

      {/* The track is the single interactive control: role=slider, owns pointer
          (drag + click-to-seek) and keyboard. The knob below is decorative. */}
      <div
        ref={trackRef}
        role="slider"
        aria-label={ariaLabel || label}
        aria-describedby={ariaDescribedBy}
        aria-valuemin={min}
        aria-valuemax={max}
        aria-valuenow={current}
        aria-valuetext={display}
        aria-orientation="horizontal"
        aria-disabled={disabled || undefined}
        tabIndex={disabled ? -1 : 0}
        onKeyDown={onKeyDown}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        // A capture steal (another element capturing mid-drag) stops
        // retargeting pointerup here with no further event: end the drag on
        // the loss itself, as the shared usePointerDrag hook does.
        onLostPointerCapture={endDrag}
        onPointerLeave={onPointerLeave}
        // outline-hidden is CORRECT here and must stay: the knob below already
        // carries the replacement cue (`group-focus-visible:ring-2`), which
        // points at the current value instead of boxing the whole track. Letting
        // the global :focus-visible outline through as well would paint two
        // indicators on one control.
        className={`group relative h-[18px] flex items-center select-none touch-none outline-hidden ${disabled ? 'cursor-not-allowed' : 'cursor-pointer'}`}
      >
        {/* groove */}
        <div className="absolute left-0 right-0 top-1/2 -translate-y-1/2 h-1 rounded-full bg-border" />
        {/* filled — springs with the knob, ending at its center. Unset, both
            fade rather than unmount, so the eye can follow them back. */}
        <motion.div className={`absolute left-0 top-1/2 -translate-y-1/2 h-1 rounded-full bg-accent overflow-hidden transition-opacity motion-reduce:transition-none ${unset ? 'opacity-0' : ''}`} style={{ width: motionPos }}>
          {atMax && (
            <motion.div
              aria-hidden
              className="absolute inset-y-0 w-1/3"
              style={{ background: 'linear-gradient(90deg, transparent, rgba(255,255,255,.85), transparent)' }}
              animate={{ x: ['-120%', '420%'] }}
              transition={{ repeat: Infinity, duration: 1.6, ease: 'easeInOut', repeatDelay: 0.3 }}
            />
          )}
        </motion.div>
        {/* notches on the bar itself */}
        {showTicks && tickFracs.map((f, i) => (
          <span
            key={`bar-${i}`}
            aria-hidden
            className="absolute top-1/2 -translate-x-1/2 -translate-y-1/2 w-[2px] h-1 rounded-full bg-muted opacity-40"
            style={{ left: center(f) }}
          />
        ))}
        {/* hover/drag tooltip — value of the step under the cursor */}
        {hoverVal !== null && (
          <div
            aria-hidden
            className="pointer-events-none absolute -translate-x-1/2 z-30"
            style={{ left: center((hoverVal - min) / range), bottom: 'calc(100% + 6px)' }}
          >
            <span className="whitespace-nowrap rounded-md border border-border bg-card px-1.5 py-0.5 text-[10px] font-medium text-text shadow-md">
              {formatValue ? formatValue(hoverVal) : String(hoverVal)}
            </span>
          </div>
        )}
        {/* knob (decorative — the track is the control). Positioner springs to
            the value; the inner circle owns press/drag scale + focus ring. */}
        <motion.div aria-hidden className={`absolute top-1/2 -translate-x-1/2 -translate-y-1/2 transition-opacity motion-reduce:transition-none ${unset ? 'opacity-0' : ''}`} style={{ left: motionPos }}>
          <motion.div
            className="relative w-[18px] h-[18px] rounded-full bg-white border border-black/10 group-hover:border-black/30 shadow-[0_1px_3px_rgba(0,0,0,.3),0_0.5px_1px_rgba(0,0,0,.2)] group-focus-visible:ring-2 group-focus-visible:ring-[var(--ring)] group-focus-visible:ring-offset-1 group-focus-visible:ring-offset-[var(--bg)]"
            animate={{ scale: reduceMotion ? 1 : (dragging ? 1.15 : 1), boxShadow: dragging ? '0 2px 7px rgba(0,0,0,.4)' : atMax ? '0 0 10px var(--accent)' : '0 1px 3px rgba(0,0,0,.3)' }}
            // The knob is the visual grab target, so pointing at the slider has to
            // say so — the removed `whileHover` scale was its only cue. It darkens
            // its BORDER via `group-hover` rather than deepening its shadow, because
            // `animate` above owns `boxShadow` as an INLINE style and an inline style
            // beats any class, so a shadow cue would simply never paint. Nothing
            // animates borderColor, so the two cannot fight, and no geometry changes.
            // `group` is the same one the focus ring already keys on.
            whileTap={disabled || reduceMotion ? undefined : { scale: 1.2 }}
            transition={reduceMotion ? { duration: 0 } : { type: 'spring', stiffness: 500, damping: 26 }}
          />
        </motion.div>
        {/* Rendered AFTER the knob on purpose: the focus-cue gate looks for the
            knob's `group-focus-visible:` ring within a fixed window below the
            track's opening tag, and this block would push it out. z-10 keeps the
            label above the knob regardless of DOM order. */}
        {markerFrac !== null && markerLabel && markerValue === markerCurrent && (
          <span
            role="img"
            aria-label={markerLabel}
            data-slider-marker
            className="absolute bottom-[calc(100%+4px)] z-10 whitespace-nowrap text-[10px] font-medium text-muted"
            style={{ left: center(markerFrac), transform: markerTransform }}
          >
            {markerLabel}
          </span>
        )}
      </div>

      {/* discrete tick marks under the groove (static reference; the hover
          tooltip lives on the bar itself) */}
      {showTicks && (
        <div className="relative h-[5px]" aria-hidden>
          {tickFracs.map((f, i) => (
            <span
              key={i}
              className="absolute top-0 -translate-x-1/2 w-[1.5px] h-[5px] rounded-full bg-muted opacity-40"
              style={{ left: center(f) }}
            />
          ))}
        </div>
      )}
    </div>
  )
}

/** Bare themed checkbox. Pairs with a caller-supplied label. */
export const Checkbox = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ style, ...rest }, ref) => (
    <input
      ref={ref}
      type="checkbox"
      style={{ margin: 0, accentColor: 'var(--accent)', cursor: 'pointer', ...style }}
      {...rest}
    />
  ),
)
Checkbox.displayName = 'Checkbox'

/* There is deliberately no `Select` here any more.
 *
 * This module used to export one, and it wrapped a native `<select>`: the closed
 * trigger picked up the theme, but the OPEN popup was drawn by the OS, so it
 * ignored every theme token and could not be styled per row. Dropdowns now go
 * through `ui/select.tsx` (Radix) via `SimpleSelect` / `SettingsSelect`, or
 * `SearchableSelect` when the list is long enough to need a filter box.
 * See website/docs/page-layout.md. */
