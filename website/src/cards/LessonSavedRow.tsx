/**
 * One line in the chat for a lesson the agent just saved (`learn_add`).
 *
 * A lesson is injected into every later session, so the gateway records each
 * write that changed the store as its own `card` row in the conversation that
 * made it (`dashboard/chat_cards.record_lesson_saved`): one row per lesson, the
 * way each tool permission is its own prompt. The row is already applied, so it
 * has nothing to press but a link to the Memory page, where the lessons are
 * reviewed and deleted. Drawn centred and quiet like `SelfChangeRow`, its
 * sibling for a change the agent already made.
 *
 * The link is a plain route change: the composer's unsent draft is kept per
 * slot across navigation (`utils/chatDrafts`), so leaving loses nothing.
 *
 * A long rule is truncated to one line, so the full text shows in the shared
 * `InstantTip` rather than a native `title`: the desktop app's Electron does
 * not reliably paint `title` tooltips on macOS (electron/electron#49843), and
 * no browser shows one on keyboard focus. The hint sits on the whole pill, so
 * hovering anywhere on it, or tabbing to the link, shows it, and Escape closes
 * it. The link is described by the full text, which also tells several
 * "Review lessons" links apart for a screen reader.
 *
 * `PinnedMemoryRow` draws a change to the chat's pinned memory
 * (`chat_cards.pinned_memory_card`): a memory pinned or unpinned, or one the chat
 * is told about (deleted, replaced, expired). It is a plain centred line, not a
 * pill, with no hint, and its text wraps. The line quotes only the start of the
 * memory, so a pin the chat still holds is a button that opens the chat's side
 * panel at that pin, where it reads whole (`pages/chat/PinnedMemoryTab`). Every
 * other row has nothing to press and takes no focus. `QuietLine` is that plain
 * line; the memories-received row (`MemoryReceivedRow`) draws it too, and the
 * pinned row's icon and text are its `QuietLineBody`.
 */
import { useId, type ReactNode } from 'react'
import { BookOpen, ChevronRight, Pin, type LucideIcon } from 'lucide-react'
import { Link } from 'react-router-dom'
import { InstantTip, useInstantTip } from '../components/InstantTip'
import { i18nT } from '../i18n/t'
import { findPinnedMemory, useChatPinnedMemoryState, usePinnedMemoryReveal } from '../pages/chat/PinnedMemoryTab'

export interface LessonSavedRef {
  surface: 'lesson'
  id: string
  slot: string
  /** The rule as the gateway recorded it: redacted, single-line, bounded. */
  rule: string
  /** `updated` for a write that enriched a stored lesson, else `saved`. */
  status: 'saved' | 'updated'
  /** The semantic row the write landed on (`lesson.<hex>`), when the store has
   *  one: the link opens that exact lesson. */
  key?: string
  /** The named memory store the lesson was saved in; absent for global. */
  store?: string
}

/** Where lessons are reviewed: the Memory view, landed on its lessons
 *  (`focus=lessons`): the Lessons card, or the Semantic browser filtered to
 *  `lesson.` rows when vector memory keeps them (pages/overview/MemoryTab). */
export const LESSONS_ROUTE = '/settings/memory?focus=lessons'

/** The lessons route, opened on one saved lesson when its key is known
 *  (`lesson=`: the Semantic browser pins and highlights that row). */
export function lessonsRoute(key?: string, store?: string): string {
  return LESSONS_ROUTE + (key ? `&lesson=${encodeURIComponent(key)}` : '') + (store ? `&store=${encodeURIComponent(store)}` : '')
}

export const PINNED_STATUSES = ['pinned', 'unpinned', 'deleted', 'replaced', 'expired'] as const
export type PinnedStatus = typeof PINNED_STATUSES[number]

export interface PinnedMemoryRef {
  surface: 'pinned'
  id: string
  slot: string
  /** The memory's first characters as the gateway recorded them, for a pin, an unpin or an expiry. */
  text: string
  status: PinnedStatus
  /** The pin's ref, on a row written once rows carried one. */
  memory?: { kind: string; id: string }
}

const PINNED_TEXT_KEYS = {
  pinned: 'components.pinnedMemoryChanged.pinned',
  unpinned: 'components.pinnedMemoryChanged.unpinned',
  deleted: 'components.pinnedMemoryChanged.deleted',
  replaced: 'components.pinnedMemoryChanged.replaced',
  expired: 'components.pinnedMemoryChanged.expired',
} as const satisfies Record<PinnedStatus, string>

export default function LessonSavedRow({ lesson }: { lesson: LessonSavedRef }) {
  const text = i18nT(
    lesson.status === 'updated' ? 'components.lessonSaved.updated' : 'components.lessonSaved.saved',
    { rule: lesson.rule },
  )
  return (
    <SavedPill icon={<BookOpen size={12} className="lucide-inline shrink-0" aria-hidden="true" />} text={text} testId="lesson-saved" status={lesson.status}>
      {descId => (
        <Link
          to={lessonsRoute(lesson.key, lesson.store)}
          className="shrink-0 rounded-full px-1.5 py-0.5 text-accent hover:bg-accent-subtle"
          aria-describedby={descId}
          data-testid="lesson-saved-review"
        >
          {i18nT('components.lessonSaved.review')}
        </Link>
      )}
    </SavedPill>
  )
}

/** A pinned-memory change as the reader's language says it: the row and the live region share it. */
export function pinnedMemoryText(entry: Pick<PinnedMemoryRef, 'status' | 'text'>): string {
  return i18nT(PINNED_TEXT_KEYS[entry.status], { text: entry.text })
}

export function PinnedMemoryRow({ entry, slot }: { entry: PinnedMemoryRef; slot?: string | null }) {
  const text = pinnedMemoryText(entry)
  const reveal = usePinnedMemoryReveal()
  const { pins, failed, retry } = useChatPinnedMemoryState(entry.status === 'pinned' && reveal ? slot : null)
  // A pin the chat still holds opens the side panel at it; any other row has
  // nowhere to go (an unpinned or deleted memory is not in the list). While the
  // read fails the list cannot say, so the row's own ref opens the panel at the
  // notice and reads again.
  const pin = (pins ? findPinnedMemory(entry, pins) : null) ?? (failed && entry.status === 'pinned' ? entry.memory ?? null : null)
  const body = <QuietLineBody icon={Pin} text={text} testId="pinned-memory" />
  return (
    <div className="flex justify-center px-3 py-1.5" data-testid="pinned-memory-row" data-pinned-status={entry.status}>
      {pin && slot && reveal ? (
        <button
          type="button"
          onClick={() => {
            if (failed) retry()
            reveal(slot, pin)
          }}
          // A touch screen reaches the short line through a taller hit area, the look unchanged.
          className="relative inline-flex max-w-full cursor-pointer items-start gap-2.5 rounded-md border-none bg-transparent px-1.5 py-0.5 text-left text-[12px] text-muted transition-colors hover:bg-bg-hover hover:text-text focus-ring-accent [@media(pointer:coarse)]:after:absolute [@media(pointer:coarse)]:after:inset-x-0 [@media(pointer:coarse)]:after:-inset-y-3 [@media(pointer:coarse)]:after:content-['']"
          data-testid="pinned-memory-open"
        >
          {body}
          <ChevronRight size={12} className="lucide-inline mt-[3px] shrink-0" aria-hidden="true" />
        </button>
      ) : (
        <p className="m-0 inline-flex max-w-full items-start gap-2.5 text-[12px] text-muted">{body}</p>
      )}
    </div>
  )
}

/** The quiet centred pill both rows draw: an icon, the one-line text with its
 *  full copy in the hover tip, and an optional control described by that text. */
function SavedPill({ icon, text, testId, status, children }: {
  icon: ReactNode
  text: string
  testId: string
  status: string
  children?: (descId: string) => ReactNode
}) {
  const { tip, tipHandlers, tipId } = useInstantTip()
  // The bubble mounts only while open, so the link is described by a copy that
  // is always in the DOM (`HoverTip` does the same). `hidden`, not `sr-only`:
  // the visible span already reads the text in place.
  const descId = useId()
  const { 'aria-describedby': _bubbleId, ...handlers } = tipHandlers
  void _bubbleId
  return (
    <div className="flex flex-col items-center" data-testid={`${testId}-row`} data-lesson-status={testId === 'lesson-saved' ? status : undefined} data-pinned-status={testId === 'pinned-memory' ? status : undefined}>
      <div
        className="inline-flex max-w-full items-center gap-2.5 rounded-full border border-border bg-bg-elevated px-3 py-1.5 text-[12px] text-muted"
        data-testid={`${testId}-pill`}
        /* Without a control the pill itself takes focus, so a keyboard reaches the full text. */
        tabIndex={children ? undefined : 0}
        {...handlers}
      >
        {icon}
        <span className="min-w-0 truncate" data-testid={`${testId}-text`}>{text}</span>
        {children?.(descId)}
        <span id={descId} hidden>{text}</span>
      </div>
      <InstantTip tip={tip} tipId={tipId} className="w-max max-w-[min(26rem,calc(100vw-1rem))] whitespace-normal break-words">
        {text}
      </InstantTip>
    </div>
  )
}

/** A quiet line's icon and its muted text that wraps. */
function QuietLineBody({ icon: Icon, text, testId }: { icon: LucideIcon; text: string; testId: string }) {
  return (
    <>
      <Icon size={12} className="lucide-inline mt-[3px] shrink-0" aria-hidden="true" />
      <span className="min-w-0 whitespace-normal break-words" data-testid={`${testId}-text`}>{text}</span>
    </>
  )
}

/** The plain centred line a row with nothing to press draws, as the pinned row
 *  draws a change that opens nothing. The memories-received row uses it. */
export function QuietLine({ icon, text, testId }: { icon: LucideIcon; text: string; testId: string }) {
  return (
    <div className="flex justify-center px-3 py-1.5" data-testid={`${testId}-row`}>
      <p className="m-0 inline-flex max-w-full items-start gap-2.5 text-[12px] text-muted">
        <QuietLineBody icon={icon} text={text} testId={testId} />
      </p>
    </div>
  )
}
