/**
 * The Kiro ghost on the desktop agent's panel, and the ring around it. Its
 * pose is the panel's state at a glance (`desktopAgentIsland.ts`); a new pose
 * settles in with a short fade and scale over the pose it replaces, which
 * fades out as it comes in, so the orb never shows no ghost. While it is the
 * icon it is alive (`GhostLife`; at rest it stirs now and then, `useStir`), has a
 * light around its edge (`EdgeLight`) and a small mark for what waits or how it ended (`Badge`). Out
 * of view, and under reduced motion, nothing moves.
 * The ring (`OrbRing`) has its own shape for each state
 * (`orbRuling.ts`), drawn by desktopAgentIsland.css, and its motion here
 * (`ringPlays`, played through `desktopAgentMotion.ts`); each animated ring
 * rests in a still form under reduced motion.
 *
 * The art and the ring are one element on the panel's surface
 * (`SurfaceGhost`), in the orb's 36 pt spot at the surface's top left, so
 * they stay put while the surface changes around them. Each face puts its own
 * control in that spot, under the art (`OrbButton`): the icon's own,
 * which opens what it stands for, Type instead while it listens, and Steps on a run's
 * faces, which opens the run, or closes it once open. The typing face has
 * room only there. A face whose orb opens the run says so with a small
 * chevron after its words (`OpenCue`).
 */
import { useEffect, useRef, useState, type CSSProperties, type ReactNode, type Ref } from 'react'
import { AnimatePresence, motion, useAnimationControls, useIsPresent } from 'framer-motion'
import { ArrowUp, Bell, Check, ChevronDown, ChevronUp, Circle, Mic, Pause, Square, TriangleAlert, Volume2, type LucideIcon } from 'lucide-react'
import { GHOST_POSE_URLS } from '../../components/GhostPoses'
import { Btn, IconButton } from '../../components/ui'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { fmtUnit } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { GHOST_POSE, type GhostMood } from './desktopAgentIsland'
import type { IconMark, OrbRing as OrbRingKind } from './orbRuling'
import { FOLLOW_UP_MS } from './handsFree'
import { SET_AT_ONCE, useMotionPlays, useSummonEntrance, type MotionPlay } from './desktopAgentMotion'
import { actAs, type Act } from './desktopAgentActs'
import { carryAs } from './useFocusCarry'

/** How the ghost moves while nothing else says it. */
export type GhostLife = 'none' | 'rest' | 'work' | 'call' | 'voice' | 'joy'

/** One call for the person: the wave and the ring's two beats, then a pause. */
const CALL_S = 1.8

/** Every move is the one `transform` and lasts as long as its state, so the
 *  compositor plays it and the page's own thread rests. */
const still0: MotionPlay = { frames: { transform: 'translateY(0px) rotate(0deg)' }, options: SET_AT_ONCE }
const loop = (transform: string[], duration: number, more: MotionPlay['options'] = {}): MotionPlay => ({ frames: { transform }, options: { duration, ease: 'easeInOut', repeat: Infinity, ...more } })
const LIFE: Readonly<Record<GhostLife, readonly MotionPlay[]>> = {
  none: [still0],
  // At rest it moves only as it stirs (`STIR`).
  rest: [still0],
  // Off to work: quicker, and leaning into it.
  work: [loop(['translate(-0.6px, 0.6px) rotate(-4deg)', 'translate(0.8px, -1.6px) rotate(3deg)', 'translate(-0.6px, 0.6px) rotate(-4deg)'], 1.5)],
  // A wave, twice, then a look whether it was seen.
  call: [loop(['translateY(0px) rotate(0deg)', 'translateY(-1.5px) rotate(-13deg)', 'translateY(-1px) rotate(9deg)', 'translateY(-1.5px) rotate(-13deg)', 'translateY(-1px) rotate(9deg)', 'translateY(0px) rotate(0deg)', 'translateY(0px) rotate(0deg)'], CALL_S, { times: [0, 0.12, 0.25, 0.38, 0.51, 0.64, 1] })],
  voice: [loop(['translateY(0px) rotate(-1.5deg)', 'translateY(-1px) rotate(1.5deg)', 'translateY(0px) rotate(-1.5deg)'], 2.4)],
  // Done: it ducks, jumps, turns on the way, and lands.
  joy: [{ frames: { transform: [
    'translateY(0px) rotate(0deg) scale(1, 1)', 'translateY(1.5px) rotate(0deg) scale(1.12, 0.86)', 'translateY(-4.5px) rotate(-14deg) scale(0.94, 1.08)',
    'translateY(-4px) rotate(12deg) scale(0.96, 1.05)', 'translateY(1px) rotate(0deg) scale(1.1, 0.9)', 'translateY(0px) rotate(0deg) scale(1, 1)',
  ] }, options: { duration: 1.1, ease: 'easeInOut', times: [0, 0.16, 0.4, 0.6, 0.82, 1], delay: 0.12 } }],
}
const lifePlays = (life: GhostLife): readonly MotionPlay[] => LIFE[life]

/** The box the art moves in. It stays mounted, so the art in it is never drawn
 *  anew when the state changes. */
function GhostBody({ life, children }: { life: GhostLife; children: ReactNode }) {
  const scope = useMotionPlays<HTMLSpanElement, GhostLife>(lifePlays, life)
  return <span ref={scope} className="relative inline-flex origin-[50%_85%]" data-desktop-agent-life={life} data-stirs={life === 'rest' ? 'body' : undefined} data-testid="desktop-agent-ghost-body">{children}</span>
}

/** One stir of the icon at rest: the ghost leans to each side, lifts and
 *  blinks, the light around it swells, and a glint goes round once. Each move is
 *  one `transform` or `opacity` the compositor plays, and each ends where the
 *  stylesheet has it, so between two stirs nothing is drawn at all. A loop would
 *  have the screen drawn on every frame for as long as the icon is there. */
const STIR_MS = 1_500
/** In 20 steps a second, which a move this small does not show, and a screen
 *  of 120 frames is drawn a sixth as often. */
const STIR_STEPS = 'steps(30)'
const STIR: Readonly<Record<string, Keyframe[]>> = {
  body: [
    { transform: 'translateY(0px) rotate(0deg)', easing: 'ease-in-out' }, { transform: 'translateY(0.4px) rotate(-4deg)', easing: 'ease-in-out', offset: 0.24 },
    { transform: 'translateY(-1.8px) rotate(4deg)', easing: 'ease-in-out', offset: 0.62 }, { transform: 'translateY(0px) rotate(0deg)' },
  ],
  blink: [{ opacity: 0 }, { opacity: 0, offset: 0.46 }, { opacity: 1, offset: 0.461 }, { opacity: 1, offset: 0.539 }, { opacity: 0, offset: 0.54 }, { opacity: 0 }],
  glow: [{ opacity: 0.45, easing: 'ease-in-out' }, { opacity: 1, easing: 'ease-in-out' }, { opacity: 0.45 }],
  glint: [{ opacity: 0, transform: 'rotate(0deg)' }, { opacity: 1, transform: 'rotate(70deg)', offset: 0.2 }, { opacity: 1, transform: 'rotate(270deg)', offset: 0.75 }, { opacity: 0, transform: 'rotate(360deg)' }],
}
/** How long nothing moves after each stir, in a fixed round, so it has no beat
 *  to it, and which stirs look the other way. */
const REST_FOR_MS = [6_200, 7_600, 5_800, 8_000] as const
const FIRST_STIR_MS = 600
const LOOKS_EACH = 3

/** Stirs what is inside *root* (`data-stirs`) now and then while *on*, and says
 *  whether the ghost looks the other way. Another *life* ends the stir under way
 *  and begins again, so a ghost that stops does not finish its lean. */
function useStir(root: { readonly current: HTMLElement | null }, life: GhostLife, on: boolean): boolean {
  const [stir, setStir] = useState({ n: 0, away: false, life })
  if ((!on && stir.n > 0) || stir.life !== life) setStir({ n: 0, away: false, life })
  const { n } = stir
  useEffect(() => {
    if (!on) return
    const next = setTimeout(() => setStir({ n: n + 1, away: (n + 1) % LOOKS_EACH === 0, life }), n === 0 ? FIRST_STIR_MS : STIR_MS + REST_FOR_MS[n % REST_FOR_MS.length])
    if (n === 0) return () => clearTimeout(next)
    const moves = [...root.current?.querySelectorAll<HTMLElement>('[data-stirs]') ?? []].map(el => el.animate?.(STIR[el.dataset.stirs ?? ''], { duration: STIR_MS, easing: STIR_STEPS }))
    const back = n % LOOKS_EACH === 0 ? setTimeout(() => setStir({ n, away: false, life }), STIR_MS) : undefined
    return () => { clearTimeout(next); clearTimeout(back); for (const move of moves) move?.cancel() }
  }, [root, life, on, n])
  return stir.away
}

/** The light around the icon's edge: with each stir it swells, and one soft
 *  glint goes round. Behind the ghost and inside the edge, so the window needs
 *  no room around the icon for it. The ground comes in once a face that closes
 *  over it has drawn back. */
const GROUND_IN: readonly MotionPlay[] = [{ frames: { opacity: [0, 1] }, options: { duration: 0.2, delay: 0.22, ease: 'easeOut' } }]
const PLAIN: readonly MotionPlay[] = [{ frames: { opacity: 1 }, options: SET_AT_ONCE }]
const lightPlays = (still: boolean): readonly MotionPlay[] => (still ? PLAIN : GROUND_IN)
function EdgeLight({ still, glint }: { still: boolean; glint: boolean }) {
  const scope = useMotionPlays<HTMLSpanElement, boolean>(lightPlays, still)
  return (
    <span ref={scope} className={`pointer-events-none absolute inset-0 rounded-full ${still ? '' : 'opacity-0'}`} data-desktop-agent-light="" data-testid="desktop-agent-light">
      <i data-tint="" />{glint && <><i data-glow="" data-stirs="glow" /><i data-glint="" data-stirs="glint" /></>}
    </span>
  )
}

/** The icon's marks: each has its own shape as well as its own tone. */
const MARKS: Readonly<Record<Exclude<IconMark, 'none' | 'draft'>, { icon: LucideIcon; tone: string; fill?: boolean }>> = {
  needs: { icon: Bell, tone: 'accent', fill: true },
  paused: { icon: Pause, tone: 'warn', fill: true },
  done: { icon: Check, tone: 'ok' },
  stopped: { icon: Square, tone: 'muted', fill: true },
  notdone: { icon: TriangleAlert, tone: 'danger' },
  warning: { icon: TriangleAlert, tone: 'warn' },
  mic: { icon: Mic, tone: 'accent' },
  speaking: { icon: Volume2, tone: 'accent' },
}

/** The mark at the icon's lower right. Decorative: the status line and the
 *  face behind the icon say the same in words. */
function Badge({ mark, still }: { mark: IconMark; still: boolean }) {
  const shown = mark === 'none' ? null : mark
  const Icon = shown && shown !== 'draft' ? MARKS[shown].icon : null
  return (
    <AnimatePresence initial={false}>
      {shown && (
        <motion.span
          key={shown}
          className="absolute right-1 bottom-1 z-10 inline-flex items-center justify-center rounded-full"
          data-desktop-agent-mark={shown === 'draft' ? 'draft' : MARKS[shown].tone}
          data-mark={shown}
          data-testid="desktop-agent-icon-mark"
          initial={still ? false : { opacity: 0, transform: 'scale(0.3)' }}
          animate={{ opacity: 1, transform: 'scale(1)' }}
          exit={{ opacity: 0, transition: { duration: still ? 0 : 0.12 } }}
          transition={{ type: 'spring', stiffness: 520, damping: 18, delay: still ? 0 : 0.1 }}
        >
          {Icon && shown !== 'draft' && <Icon size={shown === 'stopped' ? 6 : 8} strokeWidth={shown === 'done' ? 3.75 : 2.75} fill={MARKS[shown].fill ? 'currentColor' : 'none'} />}
        </motion.span>
      )}
    </AnimatePresence>
  )
}

/** A new pose's way in, and the way out of the pose it replaces: the same
 *  time and easing, so the two always add up to one ghost. */
const POSE_CHANGE = { duration: 0.18, ease: [0.16, 1, 0.3, 1] } as const

/** One pose of the art. It adds up with the pose it replaces (`plus-lighter`,
 *  in the art's own group), so the change is a dissolve; the pose on its way
 *  out names nothing. */
function Pose({ mood, still }: { mood: GhostMood; still: boolean }) {
  const present = useIsPresent()
  return (
    <motion.img
      src={GHOST_POSE_URLS[GHOST_POSE[mood]]}
      alt=""
      aria-hidden="true"
      draggable={false}
      className="col-start-1 row-start-1 size-5.5 select-none mix-blend-plus-lighter"
      data-testid={present ? 'desktop-agent-ghost' : undefined}
      data-mood={mood}
      initial={still ? false : { opacity: 0, scale: 0.85 }}
      animate={{ opacity: 1, scale: 1 }}
      exit={{ opacity: 0 }}
      transition={POSE_CHANGE}
    />
  )
}

/** The pose art for *mood*, 22 pt. Decorative: the status line says the same
 *  in words. *bob*: the run's working indicator, as long as the work lasts.
 *  The pose the art shows first is there at once, and under reduced motion
 *  each new pose takes the old one's place in the same frame. Each change is
 *  a pose of its own (*turn*): one that comes back while it still fades out
 *  comes in anew, since the one on its way out would stay out. */
function GhostArt({ mood: own, still, life, away, pulse }: { mood: GhostMood; still: boolean; life: GhostLife; away: boolean; pulse: number }) {
  const alive = life === 'rest' && !still
  // The pose that listens looks the other way.
  const mood = alive && away ? 'listening' : own
  const [shown, setShown] = useState({ mood, turn: 0 })
  if (shown.mood !== mood) setShown({ mood, turn: shown.turn + 1 })
  return (
    <GhostPulse pulse={pulse} still={still}>
      <GhostBody life={still ? 'none' : life}>
        <span className="isolate inline-grid" data-testid="desktop-agent-ghost-poses">
          {still ? (
            <Pose key={mood} mood={mood} still />
          ) : (
            <AnimatePresence initial={false}>
              <Pose key={shown.turn} mood={shown.mood} still={false} />
            </AnimatePresence>
          )}
        </span>
        {alive && mood === 'idle' && <span className="pointer-events-none absolute inset-0 opacity-0" data-desktop-agent-blink="" data-stirs="blink"><i /><i /></span>}
      </GhostBody>
    </GhostPulse>
  )
}

/** One short pulse each time *pulse* counts up: a swell, or a dim under
 *  reduced motion. The art inside stays mounted. */
function GhostPulse({ pulse, still, children }: { pulse: number; still: boolean; children: ReactNode }) {
  const controls = useAnimationControls()
  const played = useRef(0)
  useEffect(() => {
    if (!pulse || pulse === played.current) return
    played.current = pulse
    void controls.start(still ? { opacity: [1, 0.4, 1] } : { scale: [1, 1.25, 1] }, { duration: 0.45, ease: 'easeInOut' })
  }, [pulse, still, controls])
  return (
    <motion.span className="inline-flex" animate={controls} data-testid="desktop-agent-ghost-pulse" data-pulse={pulse}>
      {children}
    </motion.span>
  )
}

/** The hearing ring's width for a microphone *level* (0 to 1): 2 pt in a
 *  quiet room, 4 pt at full voice. */
export function hearingWidth(level: number): number {
  return 2 + 2 * Math.min(1, Math.max(0, level))
}

/** The ring's length, 2 pi times its 14.5 pt radius, in the units of its
 *  24-unit box drawn at 36 pt (1.5 pt each): the dash the done ring draws
 *  closed. */
const RING_LENGTH = 60.74
/** One turn, in seconds, of each ring that turns. */
const RING_TURN_S: Partial<Record<OrbRingKind, number>> = { sending: 0.7, working: 1.1, stopping: 3 }
/** The listening ring breathes from .55 to full over 1.8 s, and back. */
const BREATHE_S = 1.8
/** The done ring draws closed in 0.5 s. */
const DRAW_S = 0.5
/** A card's attention ring beats twice, then rests, in step with the wave. */
const BEAT_SCALE = 0.86

/** What the ring plays: its own motion for each state, or none at all
 *  under reduced motion, where every ring rests in its still form. */
type RingMotion = OrbRingKind | 'still'

/** The ring's plays for *kind*, one per value, each value set back where
 *  the state does not move it: the arc turns, the attention ring beats, the
 *  listening ring breathes, the done ring draws closed. */
function ringPlays(kind: RingMotion): MotionPlay[] {
  const turn = kind === 'still' ? undefined : RING_TURN_S[kind]
  return [
    turn
      ? { frames: { transform: ['rotate(0deg)', 'rotate(360deg)'] }, options: { duration: turn, ease: 'linear', repeat: Infinity } }
      : kind === 'attention'
        ? { frames: { transform: [1, BEAT_SCALE, 1, BEAT_SCALE, 1, 1].map(by => `scale(${by})`) }, options: { duration: CALL_S, ease: 'easeInOut', times: [0, 0.16, 0.32, 0.48, 0.64, 1], repeat: Infinity } }
        : { frames: { transform: 'none' }, options: SET_AT_ONCE },
    kind === 'listening'
      ? { frames: { opacity: [0.55, 1] }, options: { duration: BREATHE_S, ease: 'easeInOut', repeat: Infinity, repeatType: 'reverse' } }
      : { frames: { opacity: 1 }, options: SET_AT_ONCE },
    kind === 'done'
      ? { part: 'circle', frames: { strokeDashoffset: [RING_LENGTH, 0] }, options: { duration: DRAW_S, ease: 'easeOut' } }
      : { part: 'circle', frames: { strokeDashoffset: 0 }, options: SET_AT_ONCE },
  ]
}

/** The ring around the ghost: a 2 pt circle of radius 14.5 pt in the orb's
 *  36 pt, so its outer edge stays 1.5 pt inside the face's edge. It is
 *  lucide's `Circle` at 36 pt. Its shape for each state is
 *  desktopAgentIsland.css's, its motion is `ringPlays`; *still* puts it in
 *  its still form. Nothing for `none`. Decorative: the face's words or a
 *  control say the same. */
export function OrbRing({ ring, level = 0, still }: { ring: OrbRingKind; level?: number; still: boolean }) {
  const plays: RingMotion = still ? 'still' : ring
  const scope = useMotionPlays<HTMLSpanElement, RingMotion>(ringPlays, plays)
  if (ring === 'none') return null
  const style = ring === 'hearing' ? ({ '--da-ring-w': `${hearingWidth(level)}px` } as CSSProperties) : undefined
  // The done ring starts open, so its first frame does not show it closed
  // before it draws: its circle takes the offset from the box.
  return (
    <span ref={scope} className="pointer-events-none absolute inset-0">
    {plays === 'working' && <i aria-hidden="true" data-comet="" />}
    <Circle
      size={36}
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 size-9"
      style={style}
      strokeDashoffset={plays === 'done' ? RING_LENGTH : 0}
      data-desktop-agent-ring=""
      data-ring={ring}
      data-still={still ? 'true' : 'false'}
      data-testid="desktop-agent-ring"
    />
    </span>
  )
}

export interface SurfaceGhostProps {
  mood: GhostMood
  still: boolean
  /** How it moves. */
  life?: GhostLife
  /** The icon's mark; none on a face, whose words and controls say it. */
  mark?: IconMark
  /** The icon's own ground and, at rest, the light around its edge. */
  light?: boolean
  /** Counts the pulses asked for; 0 is none. */
  pulse?: number
  ring?: OrbRingKind
  /** The microphone's level, 0 to 1, for the hearing ring. */
  level?: number
  /** Counts the summons (`DesktopAgentPanel.summons`); 0 is none. */
  summons?: number
}

/** The ghost and its ring on the surface, over each face's control in the
 *  orb's spot. Clicks go through them to that control. Each summons brings
 *  them in, 6 pt down and from .6 of their size about the orb's center
 *  (`useSummonEntrance`), while the surface takes the face's size. Nothing
 *  measures this spot, so the move never changes the size the window is
 *  told. */
export function SurfaceGhost({ mood, still, life = 'none', mark = 'none', light = false, pulse = 0, ring = 'none', level = 0, summons = 0 }: SurfaceGhostProps) {
  const entrance = useSummonEntrance<HTMLSpanElement>(summons, still)
  const lit = light && ring === 'none'
  const away = useStir(entrance, life, !still && (life === 'rest' || (life === 'none' && lit)))
  return (
    <span ref={entrance} aria-hidden="true" className="pointer-events-none absolute top-0 left-0 z-10 inline-flex size-9 items-center justify-center" data-testid="desktop-agent-ghost-spot" data-desktop-agent-ghost-spot="">
      {light && <EdgeLight still={still} glint={lit} />}
      <OrbRing ring={ring} level={level} still={still} />
      {/* The art gives the mark its room. */}
      <span className="inline-flex transition-transform duration-200 motion-reduce:transition-none" style={{ transform: mark === 'none' || mark === 'draft' ? 'none' : 'translate(-1.5px, -1.5px) scale(0.94)' }}>
        <GhostArt mood={mood} still={still} life={life} away={away} pulse={pulse} />
      </span>
      <Badge mark={mark} still={still} />
    </span>
  )
}

/** A control in the orb's spot: a 36 pt circle under the ghost's art, named
 *  for what a press does. It sits at the face's top left by position, so it
 *  can come last in the face's order (after Stop). *wide*: it is its whole row
 *  (an `isolate` box), under the row's other controls. Its press is its own,
 *  and the second click of a double-click, whose first changed the face, is
 *  none. */
export function OrbButton({ label, onPress, act, note, expanded, wide = false, orbRef, testId }: { label: string; note?: string; onPress: () => void; act: Act; expanded?: boolean; wide?: boolean; orbRef?: Ref<HTMLButtonElement>; testId: string }) {
  return (
    <IconButton
      ref={orbRef}
      aria-label={label}
      aria-description={note}
      aria-expanded={expanded}
      title={label}
      onPointerDown={e => e.stopPropagation()}
      onClick={e => { e.stopPropagation(); if (e.detail !== 2) onPress() }}
      className={`absolute top-0 left-0 rounded-full p-0 hover:bg-transparent ${wide ? '-z-10 size-full' : 'size-9'}`}
      {...actAs(act)}
      data-desktop-agent-orb=""
      data-testid={testId}
    />
  )
}

/** The small chevron after a face's words that says a press opens the run:
 *  on every face whose orb opens it. Pointing up (*open*) at the
 *  end of the opened run's head row, it says a press on that row closes it.
 *  Decorative: the orb's name and its `aria-expanded` say the same. */
export function OpenCue({ open = false, className = '' }: { open?: boolean; className?: string }) {
  const Chevron = open ? ChevronUp : ChevronDown
  return <Chevron size={11} className={`pointer-events-none shrink-0 text-muted ${className}`} aria-hidden="true" data-testid="desktop-agent-open-cue" />
}

/** The time words kept until *until* have left, in ms. */
const keptFor = (until: number) => Math.min(FOLLOW_UP_MS, Math.max(0, until - Date.now()))

/** The kept-words line runs out as the words go at *until*, from as much of it
 *  as their time left is of `FOLLOW_UP_MS`. */
const drainPlays = (until: number): MotionPlay[] => [
  { frames: { scaleX: [keptFor(until) / FOLLOW_UP_MS, 0] }, options: { duration: keptFor(until) / 1000, ease: 'linear' } },
]

/** The 2 pt line under kept words. Decorative, and never drawn under reduced
 *  motion. */
function DrainLine({ until }: { until: number }) {
  const scope = useMotionPlays<HTMLSpanElement, number>(drainPlays, until)
  return (
    <span
      ref={scope}
      aria-hidden="true"
      className="pointer-events-none absolute inset-x-2 -bottom-1 h-0.5 origin-left rounded-full bg-accent/45"
      data-desktop-agent-drain=""
      data-testid="desktop-agent-take-heard-expiry"
    />
  )
}

/** What becomes of kept words, and when: they go away, counted down to
 *  *until*, a part of a second as a whole one. */
function GoesAway({ until }: { until: number }) {
  // Counts the looks, so a look a moment early is followed by another.
  const [look, setLook] = useState(0)
  const left = Math.max(1, Math.ceil(keptFor(until) / 1000))
  useEffect(() => {
    if (left <= 1) return
    const timer = setTimeout(() => setLook(n => n + 1), Math.max(1, keptFor(until) - (left - 1) * 1000))
    return () => clearTimeout(timer)
  }, [look, left, until])
  return <span aria-hidden="true" className="tabular-nums" data-testid="desktop-agent-take-heard-left">{i18nT('desktopAgent.panel.kept_goes', { time: fmtUnit(left, 'second') })}</span>
}

/** While words the session judged not meant for the agent are kept, the one
 *  control that takes them as meant for it: Send with the kept words, quoted,
 *  which are its name, so the press sends words the person can read, and a
 *  small accent arrow. It is as wide as its row and takes two lines, so a
 *  sentence reads in full; a longer one is cut there, whole in the name and
 *  the native tooltip. Not sent, over it, is its status: what the words are
 *  now, and in its name and its tooltip what becomes of them. After it stands
 *  the same in words, with the seconds left (`GoesAway`), so nobody takes the
 *  end of the time for the moment they are sent. A 2 pt line under it runs out
 *  over the time they have left. Both read *until*, when the words go: a face
 *  that comes meanwhile draws them anew, and goes on where the last one was
 *  (each *until* is a hold of its own). Under reduced motion no line is drawn. Its press is its own,
 *  so a face's own press does not open the run under it. Gone with its press,
 *  it leaves its keys to the voice's stop, and it never takes another's
 *  (`useFocusCarry`). */
export function TakeHeard({ words, until, onTake }: { words: string; until: number; onTake: () => void }) {
  const still = useReducedMotion()
  const name = i18nT('desktopAgent.panel.take_heard_words', { words })
  const dropped = i18nT('desktopAgent.panel.not_sent_dropped')
  // Only words just heard come in; the same words on another face are there.
  const [comesIn] = useState(() => !still && keptFor(until) > FOLLOW_UP_MS - POSE_CHANGE.duration * 1000)
  return (
    <>
      <div className="flex items-center gap-1 pb-1 pl-1.5 text-[11px] leading-4 text-muted">
        <span
          role="status"
          aria-label={dropped}
          title={dropped}
          className="shrink-0 whitespace-nowrap"
          data-testid="desktop-agent-take-heard-held"
        >
          <span className="sr-only">{dropped}</span>
          <span aria-hidden="true">{i18nT('desktopAgent.panel.not_sent')}</span>
        </span>
        <span aria-hidden="true">·</span>
        <GoesAway key={until} until={until} />
      </div>
      <div className="relative">
        <Btn
          type="button"
          title={name}
          aria-label={name}
          onPointerDown={e => e.stopPropagation()}
          onClick={e => { e.stopPropagation(); onTake() }}
          className="min-h-6.5 w-full justify-between gap-1.5 rounded-[13px] border-none bg-accent-subtle py-0.75 pr-1 pl-2.75 text-left text-[13px] leading-4.5 font-medium whitespace-normal text-accent hover:bg-accent-subtle"
          {...carryAs('take')}
          {...actAs('send-heard', until)}
          data-testid="desktop-agent-take-heard"
        >
          <motion.span
            className="line-clamp-4 min-w-0 break-words"
            initial={comesIn ? { opacity: 0, x: -4 } : false}
            animate={{ opacity: 1, x: 0 }}
            transition={{ duration: 0.18, ease: [0.16, 1, 0.3, 1] }}
            data-testid="desktop-agent-take-heard-words"
          >
            {name}
          </motion.span>
          <span aria-hidden="true" className="inline-flex size-5 shrink-0 items-center justify-center rounded-full bg-accent text-accent-fg">
            <ArrowUp size={11} strokeWidth={2.5} />
          </span>
        </Btn>
        {!still && <DrainLine key={until} until={until} />}
      </div>
    </>
  )
}
