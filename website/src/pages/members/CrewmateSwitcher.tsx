import { useMemo } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { ChevronDown } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import type { MemberRosterRow } from '../../api/client'
import { crewDisplayName } from '../../components/AgentSelector'
import CrewStateAvatar from '../../components/CrewStateAvatar'
import { Glass } from '../../components/Glass'
import { fmtList } from '../../i18n/format'
import { cn } from '../../lib/utils'
import { rosterPopulation, type MemberSignals } from './rosterFilter'
import { uiLocation } from '../../uiLocations/uiLocation'
import type { RosterFloat } from './useRosterFloat'

/** How many faces the closed chip stacks. Three is enough to read as "a crew"
 *  without the chip growing with the roster; the open list says how many there
 *  really are. */
const STACK_FACES = 3

/** How many unread crewmates get a pill of their own under the chip before the
 *  rest fold into one "+N" pill. Four pills is a glance; a tower over the
 *  conversation is not, and past four the open list reads faster anyway. */
const UNREAD_PILLS = 4

/** The signals a row carries when the page hands none in: presence from the
 *  roster row itself, nothing parked on the user, nothing unread. */
const rowOnlySignals = (m: MemberRosterRow): MemberSignals => ({
  running: !!m.running,
  needsYou: false,
  unread: false,
  patrolling: !!m.heartbeat_on,
  goal: !!m.has_goal,
})

/**
 * The Bot list put away: one header chip with the faces of the OTHER Bots and a
 * chevron. It holds no list of its own. The page has one Bot list, the roster
 * card (`MembersPageRosterColumn`), and this chip is where that card comes out
 * of and goes back to:
 *
 * - Hover, or Tab onto the chip, floats the card over the chat (`float`,
 *   `useRosterFloat`). The chip itself does not grow or tint first: a hover has
 *   one step, the list.
 * - ArrowDown floats it with the focus in its search.
 * - A press (`onPress`) pins it beside the chat, or on a phone, where a channel's
 *   header hosts this chip, slides the roster drawer in.
 *
 * Under the chip the page draws `CrewmateUnreadColumn` (below): one small pill
 * per Bot with an UNREAD message who is not the open one (issue #19045).
 *
 * The closed chip carries one signal for the whole list: a Bot OTHER than the
 * open one waiting on the person. The open Bot's own parked turn is already on
 * screen. The faces follow the card's own hide rule (`rosterPopulation`), so the
 * chip never shows a Bot the card keeps hidden.
 */
export default function CrewmateSwitcher({ members, activeName, onPress, float, drawerOpen, signals = rowOnlySignals, faceOnStageFor = '' }: {
  /** The FULL roster, in the page's display order. */
  members: MemberRosterRow[]
  /** The crewmate whose thread is open, by exact name. */
  activeName: string
  drawerOpen?: boolean
  onPress: () => void
  /** The roster card's floating mode. */
  float: Pick<RosterFloat, 'floating' | 'chipRef' | 'chipProps'>
  /** The page's per-row live facts — the same resolver its roster filters
   *  read, so the dot here can never disagree with the filter that counts it. */
  signals?: (m: MemberRosterRow) => MemberSignals
  /** The crewmate whose face is centre stage in the first Mate's entrance
   *  (#23207): its face in the stack holds its place unpainted until the face
   *  lands, as the header pill's slot and the roster row do. `''` for none. */
  faceOnStageFor?: string
}) {
  const { t } = useTranslation()
  const population = useMemo(
    () => rosterPopulation(members, { search: '', chosen: activeName }),
    [members, activeName],
  )
  // Somebody you are NOT talking to is waiting on you.
  const othersNeedYou = useMemo(
    () => population.some((m) => m.name !== activeName && signals(m).needsYou),
    [population, activeName, signals],
  )
  // The chip's accessible name is the page's own word, then the signal when
  // there is one; the action stays in the tooltip. Joined by the locale's list
  // formatter, not a literal separator (i18n-catalog).
  const rosterLabel = t('pages.membersPage.title')
  const chipLabel = othersNeedYou ? fmtList([rosterLabel, t('pages.membersPage.filter_status_needs_you')], { type: 'unit' }) : rosterLabel
  // The OTHER crewmates lead the stack, in roster order: the open one is already
  // named by the identity pill beside this chip, and a second copy of its face
  // here read as a duplicate rather than as "the rest of the crew". It joins the
  // stack only when it is the whole roster, so the chip never draws empty.
  const stack = useMemo(() => {
    const rest = population.filter((m) => m.name !== activeName)
    if (rest.length > 0) return rest.slice(0, STACK_FACES)
    const active = population.find((m) => m.name === activeName)
    return active ? [active] : []
  }, [population, activeName])

  return (
    // A Glass chip (#18325): the header floats over the thread with no
    // background of its own, so a bare button here sat on scrolled rows and read
    // as text printed over text. The identity pill's material at a smaller size.
    <Glass
      as="button"
      type="button"
      variant="chip"
      radius={999}
      className="flex items-center gap-1.5 h-[42px] px-2.5 rounded-full text-text cursor-pointer focus-ring shrink-0"
      aria-label={chipLabel}
      // A static key: the generator reads the registered label off this attribute.
      title={t('pages.membersPage.switch_crewmate')}
      aria-expanded={drawerOpen ?? float.floating}
      data-testid="crewmate-switcher"
      {...uiLocation('members.switcher', float.chipRef)}
      data-needs-you={othersNeedYou || undefined}
      {...float.chipProps}
      onClick={onPress}
    >
      {/* `relative` so the needs-you dot can sit over the stack's corner
          without taking a column of its own: the chip's width is the same
          with the dot and without it. */}
      <span className="relative flex items-center" aria-hidden="true">
        {stack.map((m, i) => (
          <span
            key={m.name}
            className={cn('rounded-full ring-2 ring-bg', i > 0 && '-ml-2')}
            style={{ zIndex: STACK_FACES - i, ...(faceOnStageFor === m.name ? { visibility: 'hidden' as const } : {}) }}
            data-testid="crewmate-switcher-face"
            data-entrance-empty={faceOnStageFor === m.name ? '' : undefined}
          >
            <CrewStateAvatar seed={m.name} avatar={m.avatar} slotKey={m.slot_key} running={signals(m).running} size={22} working="subtle" />
          </span>
        ))}
        {othersNeedYou && (
          <span
            className="absolute -right-0.5 -top-0.5 z-10 w-2.5 h-2.5 rounded-full border-2 border-bg bg-warn"
            data-testid="crewmate-switcher-needs-you"
          />
        )}
      </span>
      <ChevronDown size={13} className="text-muted" aria-hidden="true" />
    </Glass>
  )
}

/** How a pill enters and leaves: it grows out of the row above (height, so the
 *  pills below move with it) while fading in; leaving runs the same in reverse.
 *  The column floats over the conversation, so nothing else moves. */
const PILL_SPRING = { duration: 0.22, ease: [0.2, 0.8, 0.2, 1] as const }

/** The listed rows, other than the open Bot, that carry an unread reply. */
export function unreadOthers(
  members: MemberRosterRow[],
  activeName: string,
  signals: (m: MemberRosterRow) => MemberSignals = rowOnlySignals,
): MemberRosterRow[] {
  return rosterPopulation(members, { search: '', chosen: activeName })
    .filter((m) => m.name !== activeName && signals(m).unread)
}

/**
 * The unread column under the switcher chip (issue #19045): one small pill per
 * crewmate with an unread message who is not the open one, in roster order --
 * the face with the unread dot on its corner, then the display name. A pill
 * opens that thread the way a list row does; the page clears the unread, and
 * the pill leaves. Past `UNREAD_PILLS` the rest fold into one "+N" pill that
 * hands the page `onMore` (it floats the Bot list, whose rows carry the same
 * dot). Nothing unread, nothing drawn.
 *
 * It is a separate component, not a child of the chip, because the page hangs
 * it from the thread header's bottom edge, absolutely: it adds nothing to the
 * header's measured height (the thread's top inset), so the conversation
 * keeps scrolling up under the band, and under these Glass pills, the way it
 * scrolls under the identity pill. Pills float over the text; they never push
 * it. The same `rosterPopulation` rule as the chip decides who can have a
 * pill, so a row the chip does not list never gets one.
 */
export function CrewmateUnreadColumn({
  members,
  activeName,
  onPick,
  onMore,
  signals = rowOnlySignals,
  className,
}: {
  members: MemberRosterRow[]
  activeName: string
  onPick: (name: string) => void
  /** Floats the Bot list; the "+N" pill's action. */
  onMore: () => void
  signals?: (m: MemberRosterRow) => MemberSignals
  className?: string
}) {
  const { t } = useTranslation()
  const reduced = useReducedMotion()
  const unreadRows = useMemo(() => unreadOthers(members, activeName, signals), [members, activeName, signals])
  const pills = unreadRows.slice(0, UNREAD_PILLS)
  const rest = unreadRows.length - pills.length
  const unreadLabel = t('pages.membersPage.unread_message')
  // Height + opacity, from the row above; reduced motion cuts to the end state.
  const grow = reduced
    ? { initial: false as const, animate: { height: 'auto', opacity: 1 }, exit: { height: 0, opacity: 0, transition: { duration: 0 } }, transition: { duration: 0 } }
    : { initial: { height: 0, opacity: 0, y: -6 }, animate: { height: 'auto', opacity: 1, y: 0 }, exit: { height: 0, opacity: 0, y: -6 }, transition: PILL_SPRING }

  return (
    <div className={cn('flex flex-col items-start', className)} data-testid="crewmate-switcher-unread-column" data-count={unreadRows.length}>
      <AnimatePresence initial={false}>
        {pills.map((m) => {
          const label = crewDisplayName(m)
          return (
            <motion.div key={m.name} {...grow} className="overflow-hidden flex px-[3px] -mx-[3px] pb-[3px] -mb-[3px]" data-testid="crewmate-switcher-unread-row">
              <Glass
                as="button"
                type="button"
                variant="chip"
                radius={999}
                // The gap between pills (and above the first) rides INSIDE the
                // animated box as a top margin, so it grows and shrinks with it.
                className="glass-hover mt-1.5 flex items-center gap-1.5 h-[34px] pl-1.5 pr-2.5 max-w-[240px] rounded-full text-text transition-colors cursor-pointer focus-ring pointer-events-auto"
                // Name, then state: the pill IS the unread signal, so the dot's
                // meaning rides in the button's name rather than a second image.
                aria-label={fmtList([label, unreadLabel], { type: 'unit' })}
                // A static key: the generator reads the registered label off this attribute.
                title={t('pages.membersPage.unread_message')}
                onClick={() => onPick(m.name)}
                data-testid="crewmate-switcher-unread-pill"
                data-member={m.name}
                {...uiLocation('members.switcher.unread')}
              >
                <span className="relative flex shrink-0" aria-hidden="true">
                  <CrewStateAvatar seed={m.name} avatar={m.avatar} slotKey={m.slot_key} running={signals(m).running} size={22} working="subtle" />
                  {/* The roster row's unread dot, on the face's corner: accent,
                      never the green of the working presence dot. */}
                  <span className="absolute -right-0.5 -bottom-0.5 w-2.5 h-2.5 rounded-full border-2 border-bg bg-accent" />
                </span>
                <span className="text-[12.5px] font-medium truncate" aria-hidden="true">{label}</span>
              </Glass>
            </motion.div>
          )
        })}
        {rest > 0 && (
          <motion.div key="more" {...grow} className="overflow-hidden flex px-[3px] -mx-[3px] pb-[3px] -mb-[3px]" data-testid="crewmate-switcher-unread-row">
            <Glass
              as="button"
              type="button"
              variant="chip"
              radius={999}
              className="glass-hover mt-1.5 flex items-center h-[34px] px-3 rounded-full text-[12.5px] font-medium text-muted transition-colors cursor-pointer focus-ring pointer-events-auto"
              onClick={onMore}
              // A static key: the generator reads the registered label off this attribute.
              title={t('pages.membersPage.switch_crewmate')}
              data-testid="crewmate-switcher-unread-more"
              {...uiLocation('members.switcher.unread-more')}
            >
              {t('pages.membersPage.switcher_more_unread', { n: rest })}
            </Glass>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
