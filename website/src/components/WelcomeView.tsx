import { Fragment, useEffect, useLayoutEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import {
  Activity, CalendarDays, Clock, Code2, Compass, Eye, FileText, ListChecks, Search, Settings, Sparkles, type LucideIcon,
} from 'lucide-react'
import { useLocation } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { CrewMemberMark } from './CrewMemberMark'
import ErrorNotice from './ErrorNotice'
import { CONFIRM_DEAD_TIME_MS } from './useOverLimitSendConfirm'
import { SettingsLink } from './SettingsLink'
import { Btn } from './ui'
import { KiroGhost } from './KiroGhost'
import { useTheme } from '../hooks/useTheme'
import { isFramedOrEmbeddedPath } from '../lib/framedWindow'
import { useWindowAway } from '../hooks/useWindowAway'
import { cn } from '../lib/utils'
import { getThemeBranding } from '../themeBranding'
import { api, type SuggestionItem, type SuggestionKind } from '../api/client'
import { reportForError } from '../utils/errorReport'
import { openMilestonesPanel, useTryTodayCount } from './milestones/useMilestones'
import { useExplorePreview, usePreviewFlag } from '../hooks/usePreviewFlag'
import { PREVIEW_FIRST_RUN_CARDS } from '../utils/previewFlags'
import { PackLoaderImage } from '../pages/chat/PackLoaderImage'

import { i18nT } from '../i18n/t'
import { activeLocale } from '../i18n/format'
import { useLanguage } from '../i18n/LanguageProvider'
import { isDevOnlyLanguage, isSupportedLanguage } from '../i18n/languages'
import { dispatchIsCommandShaped } from '../app-sdk/protocol/dispatchShape'
interface WelcomeViewProps {
  setInput: (v: string) => void
  /** Sends a card's text as the user's message. With the `first_run_cards`
   *  preview on a click calls this; off, a click fills the message box. */
  onSend?: (text: string) => unknown
  /** The chat this start screen belongs to. "Show more ideas" stays open for
   *  that chat only, so another new chat starts with three cards again. */
  chatKey?: string
  /** The chats "Show more ideas" is open in, and its setter, held by a parent
   *  that outlives this screen. Without them the screen keeps its own list. */
  moreOpenIn?: readonly string[]
  setMoreOpenIn?: Dispatch<SetStateAction<readonly string[]>>
  /** The chat's agent greeting (`ChatSlot.welcome_message`), shown under the
   *  heading until the chat's first row. Untrusted spec text: rendered as plain
   *  text, never markdown or HTML. */
  agentWelcome?: string
}

/** Icon and tint per suggestion kind. */
export const SUGGESTION_KIND_STYLE: Record<SuggestionKind, { Icon: LucideIcon; tile: string }> = {
  code: { Icon: Code2, tile: 'bg-accent-subtle text-accent' },
  review: { Icon: Eye, tile: 'bg-info-subtle text-info-text' },
  ops: { Icon: Activity, tile: 'bg-danger-subtle text-danger-text' },
  tasks: { Icon: ListChecks, tile: 'bg-ok-subtle text-ok-text' },
  write: { Icon: FileText, tile: 'bg-warn-subtle text-warn-text' },
  research: { Icon: Search, tile: 'bg-info-subtle text-info-text' },
  schedule: { Icon: Clock, tile: 'bg-accent-subtle text-accent' },
  general: { Icon: Sparkles, tile: 'bg-accent-subtle text-accent' },
}

export interface Suggestion { text: string; kind: SuggestionKind }

/** A card as the grid draws it: `look` replaces the kind's icon and tint. */
type Card = Suggestion & { entry?: true; look?: { Icon: LucideIcon | typeof CrewMemberMark; tile: string } }

/** How many cards the `first_run_cards` preview shows before "Show more ideas". */
const FIRST_RUN_VISIBLE = 3
/** How long the card area stays empty for Crew's suggestions before it draws without them. */
const FIRST_RUN_WAIT_MS = 1000
/** How often the suggestions are read again while the answer is for another language. */
const OTHER_LANGUAGE_REREAD_MS = 15_000
/** Whether an answer's suggestions were written for another language than `language`,
 *  the page's own choice. On Auto ('') the page goes by the language it shows, and an
 *  answer without a tag belongs to any page, unless the gateway says it is another's. */
const forOtherLanguage = (answer: { language?: string; language_changed?: boolean } | undefined, language: string) => {
  if (answer === undefined) return false
  if (language) return (answer.language || '') !== language
  return answer.language ? answer.language !== activeLocale() : answer.language_changed === true
}

/** The three first-run cards, each with its own icon and tint, and the three
 *  "Show more ideas" adds under them. Built at render, like the fallback set. */
function firstRunCards(githubSignedIn: boolean): { top: Card[]; more: Card[] } {
  return {
    top: [
      { text: githubSignedIn ? i18nT('components.welcomeView.first_run_code_signed_in') : i18nT('components.welcomeView.first_run_code'), kind: 'code' },
      { text: i18nT('components.welcomeView.first_run_schedule'), kind: 'schedule', look: { Icon: CalendarDays, tile: 'bg-warn-subtle text-warn-text' } },
      { text: i18nT('components.welcomeView.first_run_bot'), kind: 'general', look: { Icon: CrewMemberMark, tile: 'bg-info-subtle text-info-text' } },
    ],
    more: [
      { text: i18nT('components.welcomeView.suggestion_write_design_doc'), kind: 'write' },
      { text: i18nT('components.welcomeView.more_idea_compare_tools'), kind: 'research' },
      { text: i18nT('components.welcomeView.more_idea_summarize_document'), kind: 'general' },
    ],
  }
}

/** Coerce an untrusted suggestion `text` to a string. The server payload is
 *  LLM-generated, so `text` can arrive as a nested `{ text, kind }` object (or
 *  any non-string); rendering that raw object as a React child throws the
 *  minified React #31 that crashed `/chat`. Strict-drop: only a real string is
 *  kept — any non-string `text` becomes '', which the caller's filter drops in
 *  favor of the curated fallback. We do not try to reshape malformed model
 *  output into a card, so half-parsed nested objects can never surface as text. */
function coerceSuggestionText(text: unknown): string {
  return typeof text === 'string' ? text : ''
}

/** Accept a legacy bare string or `{ text, kind }`; an unknown or missing kind becomes `general`.
 *  The item itself is as untrusted as its `text`: a `null` or other non-object
 *  element coerces to an empty suggestion, which the caller's filter drops. */
export function normalizeSuggestion(item: SuggestionItem): Suggestion {
  if (typeof item === 'string') return { text: item, kind: 'general' }
  if (!item || typeof item !== 'object') return { text: '', kind: 'general' }
  const kind = item.kind && Object.hasOwn(SUGGESTION_KIND_STYLE, item.kind) ? item.kind as SuggestionKind : 'general'
  return { text: coerceSuggestionText(item.text), kind }
}

/** First local hour that counts as morning: before it no time-of-day greeting fits. */
const MORNING_START_HOUR = 5

/** Greeting catalog keys the heading picks from; from 05:00 on the last one follows the
 *  local hour, and in the small hours the list holds only the greetings that fit any time. */
export function welcomeGreetingKeys(hour: number = new Date().getHours()): string[] {
  const timeOfDay = hour < MORNING_START_HOUR
    ? null
    : hour < 12
      ? 'components.welcomeView.greeting_good_morning'
      : hour < 18 ? 'components.welcomeView.greeting_good_afternoon' : 'components.welcomeView.greeting_good_evening'
  return [
    'components.welcomeView.what_can_i_do_for_you',
    'components.welcomeView.greeting_what_are_we_building_today',
    'components.welcomeView.greeting_where_should_we_start',
    'components.welcomeView.greeting_whats_on_your_mind',
    'components.welcomeView.greeting_ready_when_you_are',
    'components.welcomeView.greeting_good_to_see_you',
    ...(timeOfDay ? [timeOfDay] : []),
  ]
}

/** Every greeting the heading can show in the active language, for tests that must not pin one. */
export function welcomeGreetings(): string[] {
  const keys = [MORNING_START_HOUR, 12, 18].flatMap(h => welcomeGreetingKeys(h))
  return [...new Set(keys)].map(k => i18nT(k))
}

function SuggestedCards({ setInput, onSend, tryTodayCount = 0, chatKey = '', moreOpenIn: openIn, setMoreOpenIn: setOpenIn }: Pick<WelcomeViewProps, 'setInput' | 'onSend' | 'chatKey' | 'moreOpenIn' | 'setMoreOpenIn'> & { tryTodayCount?: number }) {
  // The `first_run_cards` preview: three cards and "Show more ideas". Off, every
  // line below draws the grid as before.
  const threeCards = usePreviewFlag(PREVIEW_FIRST_RUN_CARDS)
  // The live Explore switch: a held Try today card is off while Explore is off.
  const exploreOn = useExplorePreview()
  // The chats "Show more ideas" was pressed in: each keeps its own ideas open.
  // A start screen with no chat yet keeps its own list, so the next one starts with three.
  const own = useState<readonly string[]>([])
  const [moreOpenIn, setMoreOpenIn] = openIn && setOpenIn && chatKey ? [openIn, setOpenIn] as const : own
  const moreOpen = moreOpenIn.includes(chatKey)
  // The button leaves once pressed, so focus moves to the first card it added:
  // at the press only, never on the way back to a chat that has it open.
  // A card that is off (disconnected) takes no focus, so their group takes it.
  const firstMoreRef = useRef<HTMLButtonElement>(null)
  const moreGroupRef = useRef<HTMLDivElement>(null)
  const morePressed = useRef(false)
  useEffect(() => {
    if (moreOpen && morePressed.current) (firstMoreRef.current?.disabled ? moreGroupRef.current : firstMoreRef.current)?.focus()
    morePressed.current = false
  }, [moreOpen])
  // A card's send in flight: a second click of a double click sends nothing.
  const sending = useRef(false)
  // Preview on, the cards go by the language this page has chosen: a change of
  // it draws them again, the one case in which cards on screen are replaced.
  const { language: stored, resolved } = useLanguage()
  // The choice as this page draws it: a tag it has no catalog for (a padded one
  // included) is no language set, so the page counts as on Auto.
  const language = isSupportedLanguage(stored) && !isDevOnlyLanguage(stored) ? stored : ''
  // The chosen language's texts are on the page: until then no card is drawn
  // (also when they never come), as its text would be the old language's.
  const texts = resolved === activeLocale()
  const cardsKey = threeCards ? JSON.stringify([chatKey, stored]) : chatKey
  // The chat whose cards have waited their second for Crew's suggestions.
  const [waitedFor, setWaitedFor] = useState<string | null>(null)
  useEffect(() => {
    if (!threeCards) return
    const timer = setTimeout(() => setWaitedFor(cardsKey), FIRST_RUN_WAIT_MS)
    return () => clearTimeout(timer)
  }, [threeCards, cardsKey])
  const { data: answer, isError, error } = useQuery({
    queryKey: ['suggestions'],
    queryFn: () => api.suggestions(),
    staleTime: 5 * 60_000,
    // Preview on, an answer written for another language is read again sooner,
    // until one for this language is there; a failed read keeps that answer.
    // So is a read that failed with no answer yet: a change may have come before it.
    refetchInterval: ({ state }) => threeCards && (state.data ? forOtherLanguage(state.data, language) : state.status === 'error') ? OTHER_LANGUAGE_REREAD_MS : 10 * 60_000,
    refetchOnWindowFocus: false,
  })
  // Such an answer counts as not there yet, the one the browser stored included:
  // a click sends at once, so no card may carry text in the old language.
  const data = threeCards && forOtherLanguage(answer, language) ? undefined : answer

  // Built at render (not module scope) so each i18nT() reads the active language;
  // the App remounts on a language switch, re-evaluating these.
  const fallbackSuggestions: Suggestion[] = [
    { text: i18nT('components.welcomeView.suggestion_daily_reminder'), kind: 'schedule' },
    { text: i18nT('components.welcomeView.suggestion_what_next'), kind: 'tasks' },
    { text: i18nT('components.welcomeView.suggestion_search_code'), kind: 'research' },
    { text: i18nT('components.welcomeView.suggestion_summarize_chat'), kind: 'general' },
    { text: i18nT('components.welcomeView.suggestion_write_design_doc'), kind: 'write' },
    { text: i18nT('components.welcomeView.suggestion_review_changes'), kind: 'review' },
  ]
  // Filter first, then fall back: a payload whose every item is malformed would
  // otherwise leave the grid blank while a curated set exists for exactly that.
  // Preview on, a click sends, and the gateway runs a leading `/` as a command, a
  // leading `@` as a saved prompt and `$name` as a skill: such a suggestion is left out.
  const served = (data?.suggestions ?? []).map(normalizeSuggestion)
    .filter(s => s.text !== '' && !(threeCards && dispatchIsCommandShaped(s.text)))
  // Preview on: Crew's first three suggestions with the rest behind the button.
  // The first-run cards fill what Crew did not serve (all three when it served
  // none), and their three more ideas sit behind the button then.
  const firstRun = firstRunCards(answer?.github_signed_in === true)
  const top: Card[] = threeCards ? [...served, ...firstRun.top].slice(0, FIRST_RUN_VISIBLE) : served.length ? served : fallbackSuggestions
  const fresh = {
    key: cardsKey,
    // Only the LAST visible card gives way to the Try today entry; the personal
    // suggestions before it stay exactly as they are.
    top: tryTodayCount > 0
      ? [...top.slice(0, -1), { text: i18nT('milestones.try_today_entry', { count: tryTodayCount }), kind: 'general', entry: true } as Card]
      : top,
    // The card that gave way comes first behind the button.
    more: [...(tryTodayCount > 0 ? top.slice(-1) : []), ...(served.length > FIRST_RUN_VISIBLE ? served.slice(FIRST_RUN_VISIBLE) : firstRun.more)],
    isNew: served.length === 0,
  }
  // A click sends at once, so the cards a chat drew stay while its start screen
  // is on screen: a later answer, the 10-minute reread or a Try today entry that
  // turns up late never swaps one under the pointer. After a visit to another
  // chat, or a change of the language, they are drawn again. They are drawn
  // once the suggestions answer, or after the wait.
  const [held, setHeld] = useState<typeof fresh | null>(null)
  if (threeCards && texts && held?.key !== cardsKey && (data !== undefined || isError || waitedFor === cardsKey)) setHeld(fresh)
  const drawn = threeCards && held?.key === cardsKey ? held : fresh
  // Until then the card area is empty; the hidden cards only keep its height.
  const waiting = threeCards && drawn !== held
  const hiddenCards = waiting ? { 'aria-hidden': true } : {}
  const shown: Card[] = drawn.top
  const more: Card[] = threeCards ? drawn.more : []
  // With the card that gave way among them the added cards stand two in a row, so it
  // neither makes a row of three buttons nor stands alone beside empty places.
  const cameBack = shown.some(c => c.entry)
  // What a click on each grid sends now, '' while it sends nothing. Whatever
  // changes it, the grid's first moments start again: a click in them was meant
  // for what stood there before.
  const sends = (cards: Card[]) => threeCards && onSend && !waiting ? JSON.stringify([chatKey, ...cards.map(c => c.text)]) : ''
  const topSends = sends(shown)
  const addedSends = moreOpen ? sends(more) : ''
  // A pop-out or embedded chat has its own routes only and sends such a press back.
  const opensSettings = !isFramedOrEmbeddedPath(useLocation().pathname)
  const readyAt = useRef([0, 0]) // top grid, added grid
  useLayoutEffect(() => { readyAt.current[0] = Date.now() }, [topSends])
  useLayoutEffect(() => { readyAt.current[1] = Date.now() }, [addedSends])
  // Preview on, a card's cell is as high as its full text and padding need (cells
  // of one row share a height) where the grid's cell has a fixed height.
  const cell: { className?: string } = threeCards ? { className: 'relative flex hover:z-10 focus-within:z-10' } : {}

  return (
    // Short wide windows (under 600px tall, 640px+ wide) show the compact one-line
    // rows in three columns; at 620px those rows kept ~15 characters of label, so
    // the grid widens to the content column there and the labels keep ~30.
    <div aria-hidden={(waiting && !isError) || undefined} className={`relative w-full max-w-[620px] [@media(min-width:640px)_and_(max-height:599px)]:max-w-[900px] mx-auto${waiting && !isError ? ' invisible' : ''}`}>
      {/* A failed fetch still shows the built-in cards below, but says so: the
          welcome screen holds no unsaved state, so the agent hand-off is on. The
          message is the localized line, not the transport error -- "Failed to
          fetch" is jargon on the product's first screen -- so the structured
          report (endpoint, status, code) rides along explicitly for the hand-off. */}
      {/* Preview on, the line keeps its place from the start (hidden until the
          request fails), so showing or clearing it never moves a card under the pointer. */}
      {(isError || threeCards) && (
        <div data-testid="suggestions-error-place" aria-hidden={!isError || undefined} className={isError ? undefined : 'invisible'}>
          <ErrorNotice
            message={i18nT('components.welcomeView.suggestions_failed_to_load')}
            report={reportForError(error)}
            read
            variant="inline"
            askAgent
            className="mb-3"
          />
        </div>
      )}
      {/* Phones: a tight list of bare rows (2px apart). sm+: 12px gaps between
          cards, compact or tall. The cards "Show more ideas" adds are a second
          grid taken out of the flow (it starts where it would have stood, under
          the button's box), so this block keeps its height and the top cards stay put. */}
      {/* A failed read shows its line also while the cards still wait for the
          chosen language's texts: then only the cards and the button are hidden. */}
      {[shown, ...(moreOpen ? [more] : [])].map((group, g) => <Fragment key={g}><div {...(g ? { 'data-testid': 'more-ideas', ref: moreGroupRef, tabIndex: -1 } : {})} {...hiddenCards} className={`grid grid-cols-1 gap-0.5 ${g && cameBack ? 'sm:grid-cols-2' : 'sm:grid-cols-3'} sm:gap-3${g ? ' absolute inset-x-0 mt-0.5 pb-4' : ''}${waiting ? ' invisible' : ''}`}>
        {group.map(({ text, kind, entry, look }, i) => {
          // The Try today entry opens Explore; it wears the Explore glyph.
          const { Icon, tile } = entry ? { Icon: Compass, tile: 'bg-accent-subtle text-accent' } : look ?? SUGGESTION_KIND_STYLE[kind]
          return (
            // Phones: a compact one-line row with no box around it, so six of them stack
            // tightly. Short wide windows (under 600px tall): the same compact row, boxed,
            // so the whole hero fits above the composer dock without scrolling. Wide AND tall: fixed-height cell with the card
            // absolute inside it, so on hover/focus it grows DOWN over the next row
            // instead of reflowing. Same media query as the layout grid below.
            <div key={`${i}-${text}`} className="relative [@media(min-width:640px)_and_(min-height:600px)]:h-[108px] hover:z-10 focus-within:z-10" {...cell}>
              {/* type=button + onMouseDown preventDefault stop the card from taking
                  keyboard focus on click. Without this the focused card is re-activated
                  by a follow-up Enter (re-firing setInput) instead of submitting via the
                  textarea, so the prompt appears to clear instead of send. */}
              <button
                type="button"
                ref={g && i === 0 ? firstMoreRef : undefined}
                data-kind={entry ? undefined : kind}
                {...(entry ? { 'data-milestones-trigger': '', 'data-testid': 'try-today-entry' } : {})}
                onMouseDown={e => e.preventDefault()}
                // Preview on, a held key sends nothing: the Enter that pressed "Show
                // more ideas" repeats on the card that took the focus.
                onKeyDown={e => { if (threeCards && e.repeat && (e.key === 'Enter' || e.key === ' ')) e.preventDefault() }}
                // Preview on, every card is off while nothing can be sent: a click never replaces a draft.
                // The Try today card is off while Explore is off too: its click would open nothing.
                disabled={threeCards && (!onSend || (!!entry && !exploreOn))}
                onClick={e => {
                  if (entry) openMilestonesPanel()
                  else if (!threeCards) setInput(text)
                  // The second click of a double click sends nothing: not the card
                  // again, and not a card "Show more ideas" put under the pointer.
                  else if (onSend && !sending.current && e.detail < 2 && Date.now() - readyAt.current[g] >= CONFIRM_DEAD_TIME_MS) {
                    sending.current = true
                    void Promise.resolve(onSend(text)).finally(() => { sending.current = false })
                  }
                }}
                // Native tooltip for the compact row's truncated label (the hover /
                // focus wrap below is the reveal; the tooltip names the full text
                // for a pointer that only pauses).
                title={text}
                // Preview on, the icon sits left of the text at every window size, both
                // centered on the card's height; off, wide and tall windows stack them.
                className={`group relative w-full ${threeCards ? 'sm:py-5 disabled:opacity-60 disabled:cursor-not-allowed' : '[@media(min-width:640px)_and_(min-height:600px)]:absolute [@media(min-width:640px)_and_(min-height:600px)]:top-0 [@media(min-width:640px)_and_(min-height:600px)]:inset-x-0 [@media(min-width:640px)_and_(min-height:600px)]:min-h-full [@media(min-width:640px)_and_(min-height:600px)]:flex-col [@media(min-width:640px)_and_(min-height:600px)]:items-start sm:py-3 [@media(min-width:640px)_and_(min-height:600px)]:gap-2.5 [@media(min-width:640px)_and_(min-height:600px)]:p-3.5'} flex flex-row items-center gap-2.5 px-2 py-1.5 sm:gap-3 sm:px-4 rounded-lg sm:rounded-xl border border-transparent sm:border-border bg-transparent sm:bg-card text-text sm:text-card-fg text-[13px] font-medium text-left overflow-hidden cursor-pointer transition-[border-color,box-shadow,background-color] duration-200 hover:bg-bg-hover sm:hover:bg-card sm:hover:border-accent sm:hover:shadow-lg focus-visible:bg-bg-hover sm:focus-visible:bg-card sm:focus-visible:border-accent sm:focus-visible:shadow-lg`}
              >
                <span aria-hidden="true" className={`w-7 h-7 sm:w-8 sm:h-8 shrink-0 rounded-lg flex items-center justify-center ${tile}`}>
                  <Icon size={16} />
                </span>
                {/* Compact rows truncate to one line; hover or keyboard focus lets the
                    label wrap to its full text, the compact counterpart of the tall
                    card's line-clamp release (a tap fills the composer, where it is fully
                    readable). Preview on, a click sends, so the label always wraps in full. */}
                <span className={threeCards ? 'min-w-0 leading-[1.35] break-words' : "min-w-0 leading-[1.35] truncate group-hover:whitespace-normal group-focus-visible:whitespace-normal [@media(min-width:640px)_and_(min-height:600px)]:whitespace-normal [@media(min-width:640px)_and_(min-height:600px)]:line-clamp-2 [@media(min-width:640px)_and_(min-height:600px)]:group-hover:line-clamp-none [@media(min-width:640px)_and_(min-height:600px)]:group-focus-visible:line-clamp-none"}>{text}</span>
              </button>
            </div>
          )
        })}
      </div>
      {/* Plain muted text, still a button. Pressed, it stays as a hidden box: its
          height is part of what keeps the top cards where they are. The added
          cards start below that box, so a second click on it lands on no card. */}
      {!g && more.length > 0 && (
        <div {...hiddenCards} className={`mt-3 flex justify-center${waiting ? ' invisible' : ''}`}>
          <Btn type="button" data-testid="show-more-ideas" disabled={moreOpen} aria-hidden={moreOpen || undefined} className={`border-none bg-transparent text-[12px] text-muted hover:text-text hover:bg-transparent${moreOpen ? ' invisible' : ''}`} onClick={() => { morePressed.current = true; setMoreOpenIn(keys => [...keys, chatKey]) }}>
            {i18nT('components.welcomeView.show_more_ideas')}
          </Btn>
        </div>
      )}
      </Fragment>)}
      {/* With the preview on, first run skips both screens, so a new person finds both here
          until Crew has suggestions of its own. Out of sight the row keeps its box, so no
          card moves; the cards "Show more ideas" adds lie over it. SettingsLink asks the
          page's leave guard first, so an unsaved edit beside a companion chat is not lost. */}
      {threeCards && drawn.isNew && opensSettings && (
        <div data-testid="setup-links" className={`mt-1 flex items-center justify-center gap-x-4 text-[12px] text-muted${waiting || moreOpen ? ' invisible' : ''}`}>
          <Settings className="lucide-inline" aria-hidden="true" />
          <SettingsLink tab="display" sub="appearance" className="py-1 text-muted hover:text-text hover:underline focus-ring">{i18nT('components.onboardingFlow.pick_your_look')}</SettingsLink>
          <SettingsLink tab="chat" sub="aboutyou" className="py-1 text-muted hover:text-text hover:underline focus-ring">{i18nT('components.onboardingFlow.tell_kiro_about_you')}</SettingsLink>
        </div>
      )}
    </div>
  )
}

export default function WelcomeView({ setInput, onSend, agentWelcome, chatKey, moreOpenIn, setMoreOpenIn }: WelcomeViewProps) {
  // One greeting per mount: the KEY is fixed here so a re-render never reshuffles,
  // while i18nT below still re-resolves it on a language switch.
  const [greetingKey] = useState(() => {
    const keys = welcomeGreetingKeys()
    return keys[Math.floor(Math.random() * keys.length)] ?? keys[0]
  })

  // Per-theme brand mark, resolved in the shell's order: compiled edition
  // branding (the themeBranding seam) first, then the installed pack's own
  // welcome image, then its left-rail logo, then the stock KiroGhost (what the
  // standalone build shows on its built-in themes). An animated image holds its
  // first frame under reduced motion, like the pack's loader art.
  const { colorTheme, brandWelcome, brandLogo } = useTheme()
  const heroImage = getThemeBranding(colorTheme)?.logo ?? brandWelcome ?? brandLogo
  // It floats without end, which keeps the page painting, so it holds still where it is
  // while the person uses another window.
  const away = useWindowAway()
  const brandMark = heroImage
    ? <PackLoaderImage src={heroImage} className={cn('w-12 h-12 drop-shadow-lg shrink-0 animate-float rounded-md object-contain', away && '[animation-play-state:paused]!')} />
    : <KiroGhost size={48} className={cn('drop-shadow-lg shrink-0 animate-float', away && '[animation-play-state:paused]!')} />

  // Explore's "Try today" (RFC 4.5): while any feature is untried, the last
  // suggestion card becomes one entry card that opens Explore. Only while the
  // Explore preview is on.
  const tryTodayCount = useTryTodayCount(useExplorePreview())

  // The memory chip sits above the composer (ComposerDockView renders it).
  return (
    // Unprefixed = phones: a safe-centred column (falls back to top-aligned when it
    // overflows, so nothing clips). Short wide windows stack from the top. Wide and tall
    // viewports switch to the spread grid: greeting ~20% down, cards ~60%.
    // `min-h-0` only in the grid mode: there the fr rows must size from the hero's
    // height, or intrinsic sizing scales every fr row from the tallest one's ratio
    // and the grid outgrows the box. In the column mode the column must GROW to
    // its content instead: shrunk to the hero's height, its rows spilled out as
    // overflow the scroller did not count, so it could not scroll and the last
    // row sat under the composer for good.
    <div data-testid="welcome-layout" className="w-full flex-1 pt-12 pb-4 flex flex-col [justify-content:safe_center] sm:justify-start gap-6 [@media(min-width:640px)_and_(min-height:600px)]:min-h-0 [@media(min-width:640px)_and_(min-height:600px)]:pt-0 [@media(min-width:640px)_and_(min-height:600px)]:pb-0 [@media(min-width:640px)_and_(min-height:600px)]:grid [@media(min-width:640px)_and_(min-height:600px)]:grid-cols-1 [@media(min-width:640px)_and_(min-height:600px)]:grid-rows-[1.3fr_auto_0.7fr] [@media(min-width:640px)_and_(min-height:600px)]:gap-0">
      {/* No `min-h-0` here: as a grid item this block's content height is the first
          row's floor, so a tight hero scrolls rather than sliding the greeting under
          the cards. */}
      <div className="flex flex-col items-center w-full shrink-0">
        {/* min-h-12, not min-h-4: the spacer may shrink, but never past the title
            row's height, or a tight hero slides the brand mark under that row. */}
        <div aria-hidden="true" className="hidden basis-[45%] shrink min-h-12 [@media(min-width:640px)_and_(min-height:600px)]:block" />
        <div className="flex flex-col items-center gap-3 text-center shrink-0">
          {/* Under 600px tall the brand mark yields its 60px so both card rows fit
              above the composer dock without scrolling; the greeting keeps the
              identity. */}
          <div className="contents [@media(max-height:599px)]:hidden">{brandMark}</div>
          <h2 className="text-3xl sm:text-4xl font-light text-text-strong tracking-tight">{i18nT(greetingKey)}</h2>
          {/* The agent's own greeting, the one its first turn then writes into
              the transcript. A text node, so the spec's text cannot render as
              markup; its line breaks are kept. */}
          {agentWelcome ? (
            <p data-testid="agent-welcome" className="max-w-[560px] text-[14px] leading-relaxed text-muted whitespace-pre-line break-words">{agentWelcome}</p>
          ) : null}
        </div>
        <div aria-hidden="true" className="hidden grow min-h-8 [@media(min-width:640px)_and_(min-height:600px)]:block" />
      </div>
      <SuggestedCards key={activeLocale()} setInput={setInput} onSend={onSend} tryTodayCount={tryTodayCount} chatKey={chatKey} moreOpenIn={moreOpenIn} setMoreOpenIn={setMoreOpenIn} />
      <div aria-hidden="true" className="hidden [@media(min-width:640px)_and_(min-height:600px)]:block" />
    </div>
  )
}
