import { useState } from 'react'
import {
  Activity, Clock, Code2, Compass, Eye, FileText, ListChecks, Search, Sparkles, type LucideIcon,
} from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import ErrorNotice from './ErrorNotice'
import { KiroGhost } from './KiroGhost'
import { useTheme } from '../hooks/useTheme'
import { useWindowAway } from '../hooks/useWindowAway'
import { cn } from '../lib/utils'
import { getThemeBranding } from '../themeBranding'
import { api, type SuggestionItem, type SuggestionKind } from '../api/client'
import { reportForError } from '../utils/errorReport'
import { openMilestonesPanel, useTryTodayCount } from './milestones/useMilestones'
import { useExplorePreview } from '../hooks/usePreviewFlag'
import { PackLoaderImage } from '../pages/chat/PackLoaderImage'

import { i18nT } from '../i18n/t'
interface WelcomeViewProps {
  setInput: (v: string) => void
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

function SuggestedCards({ setInput, tryTodayCount = 0 }: { setInput: (v: string) => void; tryTodayCount?: number }) {
  const { data, isError, error } = useQuery({
    queryKey: ['suggestions'],
    queryFn: () => api.suggestions(),
    staleTime: 5 * 60_000,
    refetchInterval: 10 * 60_000,
    refetchOnWindowFocus: false,
  })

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
  const served = (data?.suggestions ?? []).map(normalizeSuggestion).filter(s => s.text !== '')
  const all = served.length ? served : fallbackSuggestions
  // Only the LAST card gives way to the Try today entry; the personal
  // suggestions before it stay exactly as they are.
  const cards: Array<Suggestion & { entry?: true }> = tryTodayCount > 0
    ? [...all.slice(0, -1), { text: i18nT('milestones.try_today_entry', { count: tryTodayCount }), kind: 'general', entry: true }]
    : all

  return (
    // Short wide windows (under 600px tall, 640px+ wide) show the compact one-line
    // rows in three columns; at 620px those rows kept ~15 characters of label, so
    // the grid widens to the content column there and the labels keep ~30.
    <div className="w-full max-w-[620px] [@media(min-width:640px)_and_(max-height:599px)]:max-w-[900px] mx-auto">
      {/* A failed fetch still shows the built-in cards below, but says so: the
          welcome screen holds no unsaved state, so the agent hand-off is on. The
          message is the localized line, not the transport error -- "Failed to
          fetch" is jargon on the product's first screen -- so the structured
          report (endpoint, status, code) rides along explicitly for the hand-off. */}
      {isError && (
        <ErrorNotice
          message={i18nT('components.welcomeView.suggestions_failed_to_load')}
          report={reportForError(error)}
          read
          variant="inline"
          askAgent
          className="mb-3"
        />
      )}
      {/* Phones: a tight list of bare rows (2px apart). sm+: 12px gaps between
          cards, compact or tall. */}
      <div className="grid grid-cols-1 gap-0.5 sm:grid-cols-3 sm:gap-3">
        {cards.map(({ text, kind, entry }, i) => {
          // The Try today entry opens Explore; it wears the Explore glyph.
          const { Icon, tile } = entry ? { Icon: Compass, tile: 'bg-accent-subtle text-accent' } : SUGGESTION_KIND_STYLE[kind]
          return (
            // Phones: a compact one-line row with no box around it, so six of them stack
            // tightly. Short wide windows (under 600px tall): the same compact row, boxed,
            // so the whole hero fits above the composer dock without scrolling. Wide AND tall: fixed-height cell with the card
            // absolute inside it, so on hover/focus it grows DOWN over the next row
            // instead of reflowing. Same media query as the layout grid below.
            <div key={`${i}-${text}`} className="relative [@media(min-width:640px)_and_(min-height:600px)]:h-[108px] hover:z-10 focus-within:z-10">
              {/* type=button + onMouseDown preventDefault stop the card from taking
                  keyboard focus on click. Without this the focused card is re-activated
                  by a follow-up Enter (re-firing setInput) instead of submitting via the
                  textarea, so the prompt appears to clear instead of send. */}
              <button
                type="button"
                data-kind={entry ? undefined : kind}
                {...(entry ? { 'data-milestones-trigger': '', 'data-testid': 'try-today-entry' } : {})}
                onMouseDown={e => e.preventDefault()}
                onClick={() => (entry ? openMilestonesPanel() : setInput(text))}
                // Native tooltip for the compact row's truncated label (the hover /
                // focus wrap below is the reveal; the tooltip names the full text
                // for a pointer that only pauses).
                title={text}
                className="group relative w-full [@media(min-width:640px)_and_(min-height:600px)]:absolute [@media(min-width:640px)_and_(min-height:600px)]:top-0 [@media(min-width:640px)_and_(min-height:600px)]:inset-x-0 [@media(min-width:640px)_and_(min-height:600px)]:min-h-full flex flex-row [@media(min-width:640px)_and_(min-height:600px)]:flex-col items-center [@media(min-width:640px)_and_(min-height:600px)]:items-start gap-2.5 px-2 py-1.5 sm:gap-3 sm:px-4 sm:py-3 [@media(min-width:640px)_and_(min-height:600px)]:gap-2.5 [@media(min-width:640px)_and_(min-height:600px)]:p-3.5 rounded-lg sm:rounded-xl border border-transparent sm:border-border bg-transparent sm:bg-card text-text sm:text-card-fg text-[13px] font-medium text-left overflow-hidden cursor-pointer transition-[border-color,box-shadow,background-color] duration-200 hover:bg-bg-hover sm:hover:bg-card sm:hover:border-accent sm:hover:shadow-lg focus-visible:bg-bg-hover sm:focus-visible:bg-card sm:focus-visible:border-accent sm:focus-visible:shadow-lg"
              >
                <span aria-hidden="true" className={`w-7 h-7 sm:w-8 sm:h-8 shrink-0 rounded-lg flex items-center justify-center ${tile}`}>
                  <Icon size={16} />
                </span>
                {/* Compact rows truncate to one line; hover or keyboard focus lets the
                    label wrap to its full text, the compact counterpart of the tall
                    card's line-clamp release (a tap sends the text to the composer,
                    where it is fully readable before it is sent). */}
                <span className="min-w-0 leading-[1.35] truncate group-hover:whitespace-normal group-focus-visible:whitespace-normal [@media(min-width:640px)_and_(min-height:600px)]:whitespace-normal [@media(min-width:640px)_and_(min-height:600px)]:line-clamp-2 [@media(min-width:640px)_and_(min-height:600px)]:group-hover:line-clamp-none [@media(min-width:640px)_and_(min-height:600px)]:group-focus-visible:line-clamp-none">{text}</span>
              </button>
            </div>
          )
        })}
      </div>
    </div>
  )
}

export default function WelcomeView({ setInput, agentWelcome }: WelcomeViewProps) {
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
      <SuggestedCards setInput={setInput} tryTodayCount={tryTodayCount} />
      <div aria-hidden="true" className="hidden [@media(min-width:640px)_and_(min-height:600px)]:block" />
    </div>
  )
}
