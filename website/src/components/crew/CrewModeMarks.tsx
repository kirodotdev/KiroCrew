/** The small marks every Crew Mode surface shares: the solid ghost badge,
 *  the composer bolt, a worker's state dot and a stack of tiny worker ghosts
 *  coloured by state. Colours are theme tokens (`styles/crew-mode.css`,
 *  `lib/crewWorkers.ts`), so light and dark themes follow without a branch here. */
import { motion, useReducedMotion, type HTMLMotionProps } from 'framer-motion'
import { KiroGhostMark } from '../KiroGhostMark'
import { InstantTip, useInstantTip, type TipPlacement } from '../InstantTip'
import { Zap } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { CREW_GROUP_LABEL_KEY, CREW_GROUP_TONE, type CrewWorkerGroup } from '../../lib/crewWorkers'

/** The solid ghost on the crew gradient: the breadcrumb's root. */
export function CrewGhostBadge({ size = 28 }: { size?: number }) {
  return (
    <span aria-hidden="true" data-testid="crew-ghost-badge" className="crew-grad shrink-0 rounded-full grid place-items-center" style={{ width: size, height: size }}>
      <KiroGhostMark size={Math.round(size * 0.5)} className="inline-block shrink-0 text-aim-fg" />
    </span>
  )
}

/** A worker's state as a dot and a word. The word is the state, not a hint.
 *  `text` stands in for the group's word: what a waiting worker waits for. */
export function CrewStatusDot({ group, text, withLabel = true, className = '' }: { group: CrewWorkerGroup; text?: string | null; withLabel?: boolean; className?: string }) {
  const label = text || i18nT(CREW_GROUP_LABEL_KEY[group])
  return (
    <span data-testid="crew-status" data-group={group} className={`inline-flex items-center gap-1 text-[12px] shrink-0 ${CREW_GROUP_TONE[group]} ${className}`}>
      <span aria-hidden="true" className={`w-2 h-2 rounded-full ${group === 'waiting' ? 'border border-current' : 'bg-current'}`} />
      {withLabel ? <span>{label}</span> : <span className="sr-only">{label}</span>}
    </span>
  )
}

/** Up to `max` tiny worker ghosts, one per worker, needs-you first. */
export function CrewWorkerStack({ groups, max = 6 }: { groups: CrewWorkerGroup[]; max?: number }) {
  const shown = groups.slice(0, max)
  const extra = groups.length - shown.length
  return (
    <span aria-hidden="true" data-testid="crew-worker-stack" className="inline-flex items-center -space-x-1">
      {shown.map((g, i) => (
        // Tinted by the worker's own state colour, so the stack reads at a glance.
        <span key={i} data-group={g} className={`w-[18px] h-[18px] rounded-full grid place-items-center border border-current ring-2 ring-bg ${CREW_GROUP_TONE[g]}`}
          style={{ backgroundColor: 'color-mix(in srgb, currentColor 22%, var(--bg-elevated))' }}>
          <KiroGhostMark size={11} className="inline-block shrink-0" />
        </span>
      ))}
      {extra > 0 && <span className="pl-2 text-[11px] text-muted">+{extra}</span>}
    </span>
  )
}

/** What a bolt inside a Sessions row does so a press meant to read its name
 *  does nothing to the row. It stops the four row gestures at itself: the row
 *  starts a mouse drag on mousedown and a touch drag from touchstart after a
 *  hold, switches on click and opens a tab on middle-click (auxclick).
 *
 *  The row's context menu is a Radix `ContextMenuTrigger`, which opens after
 *  a 700ms touch or pen hold armed from pointerdown, and at once on the native
 *  `contextmenu` a touch long press fires on Android. Radix skips both when the
 *  event is already `defaultPrevented`, so the bolt cancels their defaults for
 *  touch and pen instead of stopping them: the pointerdown still bubbles to a
 *  document outside-press closer, and a mouse right-click still opens the row
 *  menu. A cancelled touch pointerdown also leaves a tapped bolt unfocused,
 *  which the tip's no-focus touch path already handles. Rename needs nothing:
 *  the row opens it only on a double-click inside `[data-session-title]`,
 *  which the bolt is not. pointerup, mouseup and dblclick bubble untouched,
 *  and the tip's own handlers run unwrapped. */
const stopRowGesture = (e: React.SyntheticEvent) => { e.stopPropagation() }
const ROW_GESTURE_GUARDS = {
  onMouseDown: stopRowGesture,
  onTouchStart: stopRowGesture,
  onClick: stopRowGesture,
  onAuxClick: stopRowGesture,
  // Radix's own test for a hold: any pointer that is not a mouse.
  onPointerDownCapture: (e: React.PointerEvent) => { if (e.pointerType !== 'mouse') e.preventDefault() },
  // A mouse right-click carries `pointerType: 'mouse'` or none at all.
  onContextMenu: (e: React.MouseEvent) => {
    const type = (e.nativeEvent as Partial<PointerEvent>).pointerType
    if (type === 'touch' || type === 'pen') e.preventDefault()
  },
} as const

/** The one read-only Conductor mode bolt: an icon with no visible text that
 *  shows its accessible name in an `InstantTip` on hover, keyboard focus and
 *  touch tap, so a sighted person can learn what the bolt means. Every
 *  read-only bolt renders through this, so the composer and the Sessions row
 *  cannot drift.
 *
 *  It is a focusable button with no click action, as the resource posture chip
 *  is, so a tap has no click to lose: the tip opens on the touch release
 *  itself (`openOnTouchRelease`), with or without a focus event. The bubble
 *  repeats the accessible name, so the anchor carries no `aria-describedby`.
 *  `quietAncestorTitle` sets an empty `title` for a mark inside an element
 *  that has a native tooltip of its own (the session title's full name), so
 *  that tooltip does not stack a second bubble on this one. `motionProps` is
 *  the caller's entrance animation, if it has one; `placement` is the side
 *  the bubble opens on. `data-read-only-bolt` is the stable hook a layout
 *  rule reads (the Sessions row hides the mark with the title it leads).
 *  `expandTouchTarget` is off when adjacent content owns the space outside
 *  the physical box; an isolated mark keeps the 44px coarse-pointer target.
 *  `stopRowGestures` is for a mark inside a row that acts on presses (the
 *  Sessions row): it applies `ROW_GESTURE_GUARDS` at the bolt. Off, as in the
 *  composer, every press bubbles, so pressing the bolt closes an open attach
 *  menu or filtered dropdown like a press anywhere else outside it. */
function ReadOnlyBoltMark({ label, testId, size, className, motionProps, placement, quietAncestorTitle = false, expandTouchTarget = true, stopRowGestures = false }: {
  label: string
  testId: string
  size: number
  className: string
  motionProps?: Pick<HTMLMotionProps<'button'>, 'initial' | 'animate' | 'transition'>
  placement?: TipPlacement
  quietAncestorTitle?: boolean
  expandTouchTarget?: boolean
  stopRowGestures?: boolean
}) {
  const { tip, tipHandlers, tipId } = useInstantTip({ openOnTouchRelease: true, placement })
  const { 'aria-describedby': _bubbleId, ...handlers } = tipHandlers
  void _bubbleId
  return (
    <>
      <motion.button
        type="button"
        data-testid={testId}
        data-read-only-bolt=""
        aria-label={label}
        title={quietAncestorTitle ? '' : undefined}
        {...handlers}
        {...(stopRowGestures ? ROW_GESTURE_GUARDS : undefined)}
        {...motionProps}
        className={`${expandTouchTarget ? 'mc-touch-hit ' : ''}shrink-0 cursor-default select-none focus-visible:outline-2 focus-visible:outline-accent ${className}`}
      >
        <Zap size={size} aria-hidden="true" className="shrink-0 conductor-mode-accent" />
      </motion.button>
      <InstantTip tip={tip} tipId={tipId} className="w-max max-w-[20rem] break-words">{label}</InstantTip>
    </>
  )
}

/** One coloured bolt on a Conductor mode session row's first line, read-only.
 *
 *  It sits in the slot where every other row names its agent, so the row's
 *  title starts at the same x as its neighbours'. The box is the 12px of that
 *  line, so it never makes the line taller; the bubble opens below, since
 *  above it would cover the Sessions search field. */
export function ConductorModeTitleMark() {
  return (
    <ReadOnlyBoltMark
      label={i18nT('components.crewMode.chip_off')}
      testId="conductor-mode-title-mark"
      size={12}
      className="inline-grid h-3 w-3 place-items-center p-0 bg-transparent border-none focus-visible:-outline-offset-2"
      placement="below"
      quietAncestorTitle
      expandTouchTarget={false}
      stopRowGestures
    />
  )
}

/** The composer's read-only Conductor mode mark: one lightning bolt whose
 *  accessible name and tip state the chat's mode and offer no action. On a
 *  worker (a crew member that is not itself a conductor) they also name its
 *  role, `Conductor mode · Worker`, so the bolt does not read as a conductor of
 *  its own. Before the first message the main chat's composer shows the labelled,
 *  pressed `CrewModeChip` instead, which is the control that turns the mode off;
 *  a Split View pane has no chip row and keeps the bolt. */
export function CrewModeComposerChip({ worker = false }: { worker?: boolean } = {}) {
  // The composer hands this chip over as one shared element, which React skips
  // when the composer re-renders; follow a language switch here instead.
  useLanguageGeneration()
  const reduceMotion = useReducedMotion()
  const fade = { initial: reduceMotion ? { opacity: 0 } : false, animate: { opacity: 1 }, transition: { duration: 0.2 } } as const
  return (
    <ReadOnlyBoltMark
      label={i18nT(worker ? 'components.crewMode.composer_chip_label_worker' : 'components.crewMode.composer_chip_label')}
      testId="crew-mode-composer-chip"
      size={16}
      className="inline-grid h-7 w-7 place-items-center"
      motionProps={fade}
    />
  )
}
