import { Fragment, useState, useEffect, useId, useLayoutEffect, useCallback, useRef } from 'react'
import { OverlayPortal, useLocalCrewHidden } from './overlayRoot'
import { motion, AnimatePresence } from 'framer-motion'
import { MessageSquareQuote, MessageCircleQuestionMark, MessageSquarePlus, X, Copy, Check, Loader2 } from 'lucide-react'
import { copyToClipboard } from '../utils/clipboard'
import { isTouchDevice } from '../utils/isTouchDevice'
import { containedSelectionRange } from '../utils/selectionContainment'
import { selectionTouchesHostOnly } from '../utils/visibleText'
import { codePassagePosition, plainCodeFenceAtRangeStart, shadowSelectionRange } from '../utils/pierreShadow'
import { useImeGuard } from '../hooks/useImeGuard'
import { ESCAPE_PRIORITY } from '../hooks/useEscapeLayer'
import { useEscapeLayerAfterHandlers } from '../hooks/useEscapeLayerAfterHandlers'
import { escapeFromAnotherDialog } from './chat-input/escapeOwners'
import { measureAutoGrowTextarea } from '../hooks/useAutoGrowTextarea'
import ErrorNotice from './ErrorNotice'
import { CommentVoiceButton } from './CommentVoiceButton'
import { spliceDictationText } from '../lib/dictationText'
import { i18nT } from '../i18n/t'
import { isEditableTarget } from '../utils/editableTarget'
import { SUBMIT_COMMENTS_PRESS_EVENT } from './submitCommentsShortcut'

/**
 * Opt-in annotation input for the toolbar. When a host passes one, selecting
 * text opens a focused comment box straight away — no "Comment" button to find
 * first — and the host's `actions` shrink to icon buttons beside it (below it
 * on a narrow viewport). Chat's toolbar passes none and is unchanged.
 */
export interface SelectionComposer {
  /**
   * Fires each time the composer opens for a selection, BEFORE focus moves
   * into the input. Focusing the input collapses the document selection, so
   * this is the host's one chance to resolve the anchor from the live range
   * and paint its own highlight over it.
   */
  onOpen?: (text: string) => void
  /**
   * The typed comment plus the selection it annotates. A host that stores the
   * comment somewhere that can refuse (a network post) returns a promise
   * resolving to whether it was stored: the box stays open with its text and
   * its persisted draft until then, closes on `true`, and on `false` (or a
   * rejection) keeps both and shows a retry notice — a failed post must never
   * be the moment the only copy of the comment disappears. A void return is
   * the local, cannot-fail case and closes at once.
   */
  onSubmit: (comment: string, text: string) => void | Promise<boolean>
  /** Closed without a submit: Escape, the close button, click-away, selection lost, unmount. */
  onClose?: () => void
  /**
   * Whether the input holds unsaved text. A host that can be re-targeted to
   * another file (the file viewer's rail click replaces a CLEAN tab in place)
   * treats an open draft like a dirty buffer: the tab is not clean, so the
   * new file opens beside it instead of under the draft's anchor.
   */
  onDraftChange?: (hasDraft: boolean, passage: { anchor: string; start: number } | null) => void
  /**
   * Asked before Escape / the close button discards a typed draft; resolve
   * `true` to discard. Omit to discard without asking. The host owns the
   * dialog so the wording matches its other discard prompts.
   */
  confirmDiscard?: () => Promise<boolean>
  /**
   * Durable home for the draft, so a teardown the toolbar cannot guard — a
   * chat-slot switch replaces the whole side panel — does not lose it. The
   * toolbar writes on every keystroke (the text AND the selection it was
   * written for), and reads it back when the box next opens on this host for
   * THE SAME selection text — a comment about sentence A must not come back
   * anchored to sentence B, so a non-matching selection leaves the saved draft
   * where it is until its passage is selected again. Cleared on submit or a
   * confirmed discard; the host clears it too when its own guards discard.
   * Every operation must be non-throwing (a full or refusing storage is a
   * mundane condition, not a crash).
   */
  draftStore?: {
    /** The draft saved for THIS passage (text + character offset in the
     *  container), or null. Keyed per passage, so drafts on two passages of one
     *  file coexist and neither can overwrite or clear the other. */
    read: (anchor: string, start: number) => string | null
    write: (text: string, anchor: string, start: number) => void
    /** Drop the passage's draft; with `onlyIf`, only while it still equals that
     *  text — a post's success clears what it posted, never a newer draft. */
    clear: (anchor: string, start: number, onlyIf?: string) => void
    /** Optional: mark `text`'s post on the passage as in flight. A read that
     *  would return exactly the pending text returns null instead, so a second
     *  box over the same passage (the side panel's full-screen layer, opened
     *  mid-post) cannot restore it and post it twice — while anything newer
     *  typed there is still written and kept. `release` ends the hold; the
     *  flight's settle then clears the posted text (success) or leaves the
     *  slot (refusal). */
    hold?: (anchor: string, start: number, text: string) => void
    release?: (anchor: string, start: number, text: string) => void
    /** Optional: whether the passage has no draft at all, held or not. A
     *  refused flight puts its text back only when this is true — a `read` of
     *  null may be a newer draft held by its own in-flight post. */
    isEmpty?: (anchor: string, start: number) => boolean
  }
}

/** Below this viewport width the composer stacks its icon row under a full-width input. */
const COMPOSER_STACK_BELOW_PX = 480

/**
 * Rebuild a DOM range from character offsets in `root`'s text content. Used to
 * put the document selection back after the composer closes on Escape: focus
 * in the input collapsed it, and a live `Range` saved before the host painted
 * its highlight `<mark>`s does not survive that DOM surgery (`surroundContents`
 * deletes the marked characters from the original text node, which collapses
 * any live range that covered them). Text OFFSETS do survive — wrapping and
 * `normalize()` move node boundaries, never characters.
 */
export function rangeFromTextOffset(root: Node, start: number, length: number): Range | null {
  if (length <= 0) return null
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const range = document.createRange()
  let seen = 0
  let startSet = false
  const end = start + length
  let node: Node | null
  while ((node = walker.nextNode())) {
    const len = (node as Text).data.length
    if (!startSet && start < seen + len) {
      range.setStart(node, start - seen)
      startSet = true
    }
    if (startSet && end <= seen + len) {
      range.setEnd(node, end - seen)
      return range
    }
    seen += len
  }
  return null
}

export interface SelectionAction {
  id: string
  icon: React.ReactNode
  label: string
  /** Tooltip shown on hover when the label alone does not say where the
   *  action lands. Falls back to the label; never the accessible name. */
  hint?: string
  /** Called with selected text and the bounding rect of the selection. A copy
   *  action may return `copyToClipboard`'s promise so the toolbar shows its
   *  checkmark only once the clipboard actually took the text. */
  onClick: (text: string, rect: DOMRect) => void | Promise<boolean>
  /** Another clipboard write beside `copy`: it gets the same checkmark and
   *  refusal notice and leaves the box open. Copy on select runs `copy` only. */
  copies?: boolean
}

/**
 * One piece of selected text, or a boundary between two blocks of it.
 *
 * `pre` marks a fragment taken from preformatted context, where whitespace is
 * content: the assembly pass drops whitespace-only fragments as markup
 * indentation, and must not do that to the blank lines inside a code block.
 */
type TextToken = { text: string; pre?: boolean } | { breakLevel: 1 | 2 }

/**
 * Tag names treated as block-level regardless of what CSS says.
 *
 * `getComputedStyle` is the primary signal, but under test no stylesheet is
 * applied, so a `<span class="block">` reports `display: inline`. Consulting the
 * tag as well keeps separator behaviour the same in the browser and in tests —
 * otherwise the tests would happily agree with an implementation that loses
 * paragraph boundaries only in production, which is the exact blind spot that
 * let the previous version of this function ship broken.
 */
const BLOCK_TAGS = new Set([
  'P', 'DIV', 'LI', 'UL', 'OL', 'BLOCKQUOTE', 'PRE', 'HR', 'TABLE', 'TR',
  'H1', 'H2', 'H3', 'H4', 'H5', 'H6',
])

function isBlockLevel(el: Element): boolean {
  if (BLOCK_TAGS.has(el.tagName)) return true
  const display = getComputedStyle(el).display
  // `inline-flex` and `inline-block` are deliberately absent: an unfurled chip
  // is inline-flex, and treating that as a block is precisely what made the
  // browser inject newlines into the middle of a sentence.
  return display === 'block' || display === 'flow-root' || display === 'list-item' ||
    display === 'flex' || display === 'grid' || display.startsWith('table')
}

/**
 * Walk the LIVE nodes a range covers, emitting tokens in document order.
 *
 * Live nodes, not `range.cloneContents()`: `getComputedStyle` needs an element
 * that is actually in the document, and the clone is detached. The clone is only
 * useful for the cheap "is anything unfurled in here?" test.
 */
function collectSelectionTokens(node: Node, range: Range, out: TextToken[]): void {
  if (!range.intersectsNode(node)) return

  if (node.nodeType === Node.TEXT_NODE) {
    const whole = node.textContent || ''
    const from = node === range.startContainer ? range.startOffset : 0
    const to = node === range.endContainer ? range.endOffset : whole.length
    const slice = whole.slice(from, to)
    if (!slice) return
    // A wrapped paragraph's source newlines render as a single space, so they
    // are collapsed here too — except under `pre`, where the whitespace IS the
    // content and collapsing it would corrupt a quoted code block. The ancestor
    // tag is checked alongside the computed style for the same reason as
    // `BLOCK_TAGS`: `white-space: pre` on `<pre>` comes from the UA stylesheet,
    // which a test environment does not apply, so style alone would make this
    // branch unverifiable outside a real browser.
    const parent = node.parentElement
    const preformatted = !!parent && (
      !!parent.closest('pre') || getComputedStyle(parent).whiteSpace.startsWith('pre')
    )
    out.push(preformatted ? { text: slice, pre: true } : { text: slice.replace(/\s+/g, ' ') })
    return
  }

  if (node.nodeType !== Node.ELEMENT_NODE) return
  const el = node as Element

  // An unfurled link contributes the URL THE MODEL WROTE, and nothing else: its
  // subtree — fetched title, description, domain — is skipped whole.
  //
  // This is a POSITIONAL substitution: the node is replaced where it sits. The
  // previous version instead searched `Selection.toString()` for the element's
  // rendered text, which was unsound three ways. It could land on an earlier
  // identical run of prose and rewrite text the user really had selected; it
  // could not match a card at all, because a card's three block spans put
  // newlines in `toString()` that its `textContent` does not have; and its
  // whitespace absorption could not tell a newline invented around an
  // inline-flex chip from a real paragraph break around a block card, so it ate
  // both. Replacing by position removes all three: there is no text to match.
  //
  // A partially selected link still yields its whole URL — half a URL is not
  // useful to paste, and the alternative is handing over half a page title.
  const url = el.getAttribute('data-unfurl-url')
  if (url) { out.push({ text: url }); return }

  if (getComputedStyle(el).display === 'none') return
  if (el.tagName === 'BR') { out.push({ breakLevel: 1 }); return }

  const block = isBlockLevel(el)
  // A block that contributes no TEXT must contribute no break either. The copy
  // button is the case that forced this: it centres its icon with `display:
  // grid`, which is block-level by any honest reading, but it holds no text — so
  // emitting boundaries around it dropped a paragraph break into the middle of a
  // sentence, right after the URL it sits next to. Rather than special-casing
  // the tag, the breaks are rolled back when the subtree turns out to be empty,
  // which covers every icon-only control and layout spacer.
  const mark = out.length
  if (block) out.push({ breakLevel: 2 })
  for (const child of Array.from(el.childNodes)) collectSelectionTokens(child, range, out)
  if (!block) return
  const contributed = out.slice(mark).some(tok => 'text' in tok && tok.text.trim() !== '')
  if (contributed) out.push({ breakLevel: 2 })
  else out.length = mark
}

/**
 * The unfurled link that wholly CONTAINS a range, if any.
 *
 * `cloneContents()` only ever reveals descendants, so it cannot see the link a
 * selection sits inside. That gap matters for a selection confined to a chip's
 * title: the clone comes back holding bare text, and the fast path would hand
 * over the fetched title — precisely what this function exists to prevent.
 *
 * Matched as `a[data-unfurl-url]`, not on the attribute alone, so the walk up the
 * tree cannot be captured by some future non-anchor ancestor that happens to
 * carry the attribute. Only the chip and the card publish it, and both put it on
 * their anchor.
 */
function enclosingUnfurl(range: Range): Element | null {
  const node = range.commonAncestorContainer
  const el = node.nodeType === Node.ELEMENT_NODE ? (node as Element) : node.parentElement
  return el ? el.closest('a[data-unfurl-url]') : null
}

/** Whether a range contains, or sits inside, an unfurled link. */
function rangeTouchesUnfurl(range: Range): boolean {
  return !!range.cloneContents().querySelector('[data-unfurl-url]') || !!enclosingUnfurl(range)
}

/** Reconstruct one range's text, substituting unfurled links for their URLs. */
function textFromRange(range: Range): string {
  // A selection that lies entirely within one unfurled link cannot express
  // anything except that link, so it IS the URL — however little of the title
  // the user happened to sweep.
  const enclosing = enclosingUnfurl(range)
  if (enclosing) return (enclosing.getAttribute('data-unfurl-url') || range.toString()).trim()

  const root = range.commonAncestorContainer
  const tokens: TextToken[] = []
  collectSelectionTokens(
    root.nodeType === Node.ELEMENT_NODE ? root : root.parentNode ?? root,
    range,
    tokens,
  )

  const parts: string[] = []
  let pendingBreak = 0
  let pendingSpace = false
  for (const tok of tokens) {
    if ('breakLevel' in tok) {
      // A break supersedes a space: the whitespace between two block elements is
      // markup indentation, and keeping it renders as "…sentence.\n\n \n\nhttps://…",
      // a line holding a single space.
      pendingBreak = Math.max(pendingBreak, tok.breakLevel)
      pendingSpace = false
      continue
    }
    if (!tok.text) continue
    // Whitespace-only runs are held rather than emitted, so a break arriving on
    // EITHER side can absorb them. Text inside `pre` is exempt: there the
    // whitespace is the content. A held space between two inline pieces is
    // flushed normally, so the word gap in "a b" survives.
    if (!tok.pre && !tok.text.trim()) { pendingSpace = true; continue }
    if (parts.length) {
      // Leading breaks and spaces are dropped while `parts` is empty; a trailing
      // one is never flushed, because only real text flushes.
      if (pendingBreak) parts.push(pendingBreak === 2 ? '\n\n' : '\n')
      else if (pendingSpace) parts.push(' ')
    }
    pendingBreak = 0
    pendingSpace = false
    parts.push(tok.text)
  }
  return parts.join('').trim()
}

/**
 * The text a selection should hand to Quote / Ask / Copy.
 *
 * `Selection.toString()` returns what is RENDERED, which is wrong the moment a
 * link has been unfurled: the chip and card show the page's fetched title where
 * the URL used to be, so quoting a link produced the title and dropped the URL
 * entirely. An inline chip is also `inline-flex`, which `toString()` treats as a
 * block boundary, so it injected stray newlines mid-sentence.
 *
 * So for a selection touching an unfurled link the text is rebuilt from the DOM,
 * substituting each such node with the URL from its `data-unfurl-url` — which the
 * chip and card both publish for this purpose — and emitting block boundaries
 * explicitly, so a paragraph break survives and a chip does not invent one.
 *
 * Every OTHER selection returns the browser's own string untouched, including the
 * multi-range case: `toString()` already concatenates all ranges, and only the
 * reconstruction path has to walk them itself.
 */
export function selectionTextFrom(sel: Selection): string {
  const ranges: Range[] = []
  for (let i = 0; i < sel.rangeCount; i++) {
    try {
      ranges.push(sel.getRangeAt(i))
    } catch {
      // A range that cannot be read is skipped rather than failing the whole
      // selection; the remaining ranges still produce usable text.
    }
  }
  // Nothing unfurled here: hand back exactly what the browser would have, byte
  // for byte. Every ordinary message takes this path — and with previews off,
  // which is the default, every message does.
  if (!ranges.length || !ranges.some(rangeTouchesUnfurl)) return sel.toString().trim()

  // Firefox is the one engine that gives a Selection more than one range
  // (ctrl+drag). Reconstructing only range 0 would silently DROP the rest, which
  // is worse than the wrong-text bug this function fixes: `toString()` at least
  // returned every selected character.
  //
  // The chunks are joined with a NEWLINE rather than reproducing the stringifier's
  // delimiter-free concatenation, and that is deliberate. Each chunk here can end
  // in a substituted URL, so concatenating without a separator welds the next
  // chunk onto it — `"first https://a.example" + "second …"` yields
  // `https://a.examplesecond`, a URL that no longer resolves and cannot be pasted.
  // Matching the browser byte-for-byte would therefore defeat the one thing this
  // function exists to guarantee. A newline is the least invented separator that
  // keeps every URL intact, and discontiguous chunks were never one sentence.
  return ranges.map(textFromRange).filter(Boolean).join('\n').trim()
}

interface SelectionToolbarProps {
  /** Container element to listen for text selection within */
  containerRef: React.RefObject<HTMLElement | null>
  /** Actions to show in the toolbar */
  actions: SelectionAction[]
  /**
   * External trigger for a selection the document does not hold — a code
   * editor's, or one made inside a sandboxed iframe and relayed by its bridge.
   * Shows the toolbar at the given viewport position with the given text. With
   * a `composer`, this opens the box the same way a DOM selection does
   * (`onOpen` fires before focus moves), so a host whose body is an iframe
   * gets the one annotation flow too; it has no DOM range to save, so Escape
   * cannot hand the selection back and the box does not follow a scroll.
   * Setting it back to null while that box is open CLOSES the box (the host
   * revoked the selection, so there is nothing left to submit against).
   * `start` is the selection's character offset in ITS document, when the
   * host knows it: with the text it keys the `draftStore` slot, so a draft
   * interrupted by a teardown comes back over the same passage here too.
   */
  externalSelection?: { text: string; x: number; y: number; start?: number } | null
  /** Type-first annotation input; see `SelectionComposer`. Omit for the plain action row. */
  composer?: SelectionComposer
  /**
   * Only `externalSelection` opens this toolbar; a document selection inside
   * `containerRef` is ignored. For a host whose annotatable text lives in a
   * sandboxed iframe: the container around the frame still holds selectable
   * text of its own (a "could not render" notice, a Retry button), and a
   * comment anchored to THAT would be pinned to text the artifact does not
   * contain. The container is still used for click-away dismissal.
   */
  externalOnly?: boolean
  /**
   * Hide the toolbar without discarding its state. The file viewer keeps
   * inactive tabs MOUNTED (display:none), but this toolbar portals to
   * the body-level overlay root, so without this an open composer in a hidden tab would
   * stay on screen and submit against a file the user is no longer looking at.
   * The draft survives the suspension and comes back with the tab.
   */
  suspended?: boolean
  /**
   * Touch placement: instead of floating at the selection, the action row
   * docks above the chat composer (or the bottom safe area when there is
   * none). A touch selection carries the platform's own handles, magnifier and
   * Copy callout around it, and a row drawn there takes the taps meant for
   * them; the dock leaves the selection's surroundings to the platform. Plain
   * action rows only -- a `composer` host keeps its floating box.
   */
  dock?: boolean
  /**
   * The host can anchor text selected inside a code block. Pierre draws a code
   * block into a shadow root, where a drag reaches the document as a collapsed
   * selection that a host's anchor resolver rejects (a remote artifact comment
   * would post pinned at offset 0), so a host keeps ignoring such a selection
   * until it opts in.
   */
  codeSelection?: boolean
  /**
   * Copy on select: when a MOUSE drag opens the row, run its own Copy action
   * at once, so the selection is on the clipboard without a second click (the
   * checkmark and a refused write show exactly as they do for a click). The
   * row still opens, so the other actions stay one click away. Keyboard and
   * touch selections are left alone: a Shift+Arrow walk would copy every
   * intermediate step, and the touch platform has its own Copy callout. A row
   * with no `copy` action copies nothing.
   */
  copyOnSelect?: boolean
  /**
   * Items installed apps add (`contributes.selectionActions`), drawn in their own
   * row under `actions`, so the host's row never grows. Plain rows only.
   */
  appActions?: SelectionAction[]
  /**
   * Rank of the toolbar's Escape layer (#25202). Default: just under the chat
   * composer. A host that is itself a full-screen dialog passes a rank just
   * under `ESCAPE_PRIORITY.dialog`, and its own layer passes while the box is
   * open, so the box closes ahead of anything left open under the dialog.
   */
  escapePriority?: number
}

/** Gap between the docked row and whatever it sits on (composer or screen edge). */
const DOCK_GAP_PX = 8

/**
 * The composer area the docked row sits above: the visible `.input-area` (the
 * whole composer column, so the follow-up option chips above the input box
 * stay uncovered) whose column overlaps the selection's container, so a split
 * view docks over its own pane. Null when no composer is on screen (the row
 * then sits on the safe area at the bottom of the viewport).
 */
function dockAnchorRect(container: HTMLElement | null): DOMRect | null {
  const c = container?.getBoundingClientRect()
  let best: DOMRect | null = null
  // `input-area` is the composer's stable theming hook (website/docs/theming-contract.md).
  for (const el of Array.from(document.querySelectorAll<HTMLElement>('.input-area'))) {
    const r = el.getBoundingClientRect()
    if (r.width === 0 || r.height === 0) continue
    if (c && c.width > 0 && (r.right <= c.left || r.left >= c.right)) continue
    if (!best || r.top > best.top) best = r
  }
  return best
}

/** The bottom safe-area inset (`--safe-area-bottom`) in px, read through a probe (JS cannot read env() directly). */
function safeAreaBottomPx(): number {
  const probe = document.createElement('div')
  // Out of flow but never pinned to an edge: it only measures its own height.
  probe.className = 'pointer-events-none invisible fixed h-[var(--safe-area-bottom)]'
  document.body.appendChild(probe)
  const h = probe.getBoundingClientRect().height
  probe.remove()
  return h
}

/** Generic floating toolbar that appears when user selects text within a container.
 *  Extensible — pass any actions (quote, copy, etc.) via the `actions` prop. */
export default function SelectionToolbar({ containerRef, actions, externalSelection, composer, suspended: suspendedProp = false, externalOnly = false, dock: dockProp = false, codeSelection = false, copyOnSelect = false, appActions, escapePriority = ESCAPE_PRIORITY.composer - 1 }: SelectionToolbarProps) {
  // Behind a remote Crew the toolbar is hidden with its Crew (components/overlayRoot)
  // and suspends like a hidden tab, so a key aimed at the Crew in front cannot
  // reach it. The draft survives and returns with the Crew.
  const crewHidden = useLocalCrewHidden()
  const suspended = suspendedProp || crewHidden
  // The composer is a floating annotation box by design; it never docks.
  const dock = dockProp && !composer
  const [visible, setVisible] = useState(false)
  // Mirrors for the document listeners (bound once): whether the box is up,
  // and whether the host has hidden it.
  const visibleRef = useRef(false)
  visibleRef.current = visible
  const suspendedRef = useRef(suspended)
  suspendedRef.current = suspended
  const externalOnlyRef = useRef(externalOnly)
  externalOnlyRef.current = externalOnly
  // Bumped each time `externalSelection` opens the box. A press inside the
  // container defers its dismissal a tick; when that same press is what made
  // the host hand over a selection (a code block's gutter button), the open
  // can land BEFORE the deferred close — a touch tap fires mousedown, mouseup
  // and click together — and the close must not undo it.
  const externalOpenSeqRef = useRef(0)
  const codeSelectionRef = useRef(codeSelection)
  codeSelectionRef.current = codeSelection
  const copyOnSelectRef = useRef(copyOnSelect)
  copyOnSelectRef.current = copyOnSelect
  // Runs the row's Copy action; set below once `handleAction` exists.
  const autoCopyRef = useRef<() => void>(() => {})
  // The composer's draft text lives HERE, not in `ComposerBox`, so it survives
  // a suspension (the box unmounts while its tab is hidden) and comes back
  // with the tab. Reset on submit and on every close.
  const [composerText, setComposerText] = useState('')
  const [pos, setPos] = useState({ x: 0, y: 0 })
  // Id prefix for the per-action hint nodes (`aria-describedby` targets);
  // several toolbars can be mounted at once (split view), so it is per instance.
  const hintIdBase = useId()
  // Clamped top-left, computed after measuring the toolbar so it never clips
  // the viewport edges. The layout effect below corrects this before paint,
  // and framer-motion's `initial opacity: 0` hides the mount frame, so there's
  // no visible jump from the pre-measure value.
  const [clampedPos, setClampedPos] = useState({ x: 0, y: 0 })
  // Mirrors clampedPos so the layout effect can compare against the last value
  // without listing the effect's own output in its dependency array (which
  // would fire the effect a second, redundant time on every reposition).
  const clampedRef = useRef({ x: 0, y: 0 })
  const [copiedId, setCopiedId] = useState<string | null>(null)
  // A refused clipboard write, reported inside the composer (the plain row
  // shows the same notice under its buttons).
  const [copyFailed, setCopyFailed] = useState(false)
  // A submit whose host has not answered yet (the box waits), and one the host
  // refused (the box stays with its text and says so). Ref + state: the ref
  // gates a second Enter inside the same tick, the state renders.
  const submittingRef = useRef(false)
  const [submitting, setSubmitting] = useState(false)
  const [submitFailed, setSubmitFailed] = useState(false)
  // Which flight the box is showing. Escape/✕ mid-flight abandons it (the box
  // closes, the slot keeps the text): its settle must still release the slot
  // and clear it on success, but must not touch a box that is no longer its —
  // the next selection may have opened a fresh one.
  const flightRef = useRef(0)
  // Tracks the "copied!" reset timer so it can be cancelled on unmount — a late
  // setCopiedId firing after the host/jsdom is torn down would touch `window`
  // via React DOM and throw (an uncaught post-teardown ReferenceError).
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const selectedTextRef = useRef('')
  // The selection EXACTLY as made: boundary whitespace included, every range
  // included. `selectedTextRef` is the trimmed first-range passage (anchors and
  // actions want that); the copy shortcut wants what the user selected — a
  // double-click word selection carries its trailing space, and "copy" that
  // drops it is a copy the user has to repair.
  const rawSelectedTextRef = useRef('')
  // What app items are handed: only the one range inside this container, so a
  // Firefox ctrl+drag that also selects text elsewhere never reaches an app.
  const appTextRef = useRef('')
  const toolbarRef = useRef<HTMLDivElement>(null)
  const sourceRef = useRef<'dom' | 'external' | null>(null)

  const selectionRectRef = useRef<DOMRect | null>(null)

  const lastMouseRef = useRef({ x: 0, y: 0 })
  const triggeredByMouseRef = useRef(false)

  // ── Composer bookkeeping ──────────────────────────────────────────────────
  // Latest composer callbacks, so the document listeners (bound once) and the
  // visibility effect never call a stale closure.
  const composerRef = useRef(composer)
  useEffect(() => { composerRef.current = composer }, [composer])
  const hasAppRow = !!appActions && appActions.length > 0
  // `onClose` fires exactly once per open. Starts "closed" so the mount-time
  // run of the visibility effect below does not fire it for a composer that
  // was never open. A submit sets it before hiding, so the host is told about
  // the submit OR the close, never both.
  const composerClosedRef = useRef(true)
  // The selection as text offsets in the container, saved BEFORE `onOpen` so
  // Escape can put it back (see `rangeFromTextOffset`).
  const savedSelectionRef = useRef<{ start: number; length: number } | null>(null)
  // The live range of a selection inside a code block, which has no text offset to rebuild it from.
  const codeRangeRef = useRef<Range | null>(null)
  // Bumped when the input auto-grows, so the clamp/flip below re-measures and
  // a box that grew past the bottom edge flips above the selection.
  const [composerGrowTick, setComposerGrowTick] = useState(0)
  // Whether the CURRENT open should put the caret in the input at once. True
  // for a mouse selection — the gesture is over on mouseup — and false for the
  // incremental modalities: a Shift+Arrow selection is still being extended
  // (focus would turn the next arrow into typing), and a touch selection is
  // still under its drag handles (focus collapses them and summons the
  // keyboard). Those open the box unfocused; Enter, or a tap, moves in.
  const [composerAutoFocus, setComposerAutoFocus] = useState(true)
  // Bumped on every open of the composer over a passage: the dictation key.
  const [composerOpenSeq, setComposerOpenSeq] = useState(0)
  // The composer's textarea, for the Enter-to-focus path above.
  const composerInputRef = useRef<HTMLTextAreaElement>(null)
  // Whether the input holds unsaved text. A click-away with a draft keeps the
  // box open instead of silently discarding what was typed.
  const composerDraftRef = useRef(false)

  const fireComposerClose = useCallback(() => {
    if (composerClosedRef.current) return
    composerClosedRef.current = true
    composerRef.current?.onClose?.()
  }, [])

  // Draft flag, mirrored to the host (see `SelectionComposer.onDraftChange`).
  const onComposerDraftChange = useCallback((hasDraft: boolean) => {
    if (composerDraftRef.current === hasDraft) return
    composerDraftRef.current = hasDraft
    // The passage rides along so a host guard that discards can clear THIS
    // draft's slot and no other passage's.
    const passage = hasDraft && savedSelectionRef.current
      ? { anchor: selectedTextRef.current, start: savedSelectionRef.current.start }
      : null
    composerRef.current?.onDraftChange?.(hasDraft, passage)
  }, [])

  // A draft interrupted by a teardown (slot switch) comes back into the box —
  // but only over the passage it was written for: same text AND same position
  // (`savedSelectionRef`), so a repeated sentence elsewhere in the document
  // does not inherit a comment about its twin. A box holding a draft keeps what
  // it holds (the re-target guards never reach here with one); an EMPTY box
  // that is re-targeted onto another passage restores THAT passage's saved
  // draft — skipping it would leave the box empty over a slot with text in it,
  // and the first keystroke would overwrite that text for good.
  const restoreDraft = useCallback((text: string) => {
    const store = composerRef.current?.draftStore
    if (composerDraftRef.current || !store) return
    const saved = store.read(text, savedSelectionRef.current?.start ?? -1)
    if (saved && saved.trim()) {
      setComposerText(saved)
      onComposerDraftChange(true)
    }
  }, [onComposerDraftChange])

  const checkSelection = useCallback(() => {
    // A hidden tab's toolbar must not react to selections made in whatever is
    // on screen instead.
    if (suspendedRef.current) return
    // The container's own text is not annotatable here (see `externalOnly`).
    if (externalOnlyRef.current) return
    // A typed draft is anchored to the selection it was written for. A new
    // selection while it is open must NOT silently move the anchor under the
    // draft (the text would be submitted against the wrong passage): the box
    // stays where it is until the draft is submitted or discarded.
    if (visibleRef.current && composerRef.current && composerDraftRef.current) return
    const sel = window.getSelection()
    const container = containerRef.current
    // Text selected inside a code block's shadow root is reported collapsed (both
    // ends move to the host's parent) while `toString()` still holds it; the
    // composed range is where it really is. Only a host that opts in takes it, and
    // only that odd shape pays for the lookup.
    const inCode = codeSelectionRef.current && sel && container && sel.isCollapsed && sel.toString().trim() ? shadowSelectionRange(sel, container) : null
    if (!sel || (sel.isCollapsed && !inCode) || !sel.toString().trim()) {
      // Only dismiss if toolbar was shown by DOM selection (not external/editor).
      // An OPEN composer is the exception: its selection is collapsed by design
      // (focus, or the host's <mark> wrapping), so an empty selection is not a
      // dismissal there — the box closes through ✕ / Escape / click-away.
      if (sourceRef.current === 'dom' && !(composerRef.current && visibleRef.current)) setVisible(false)
      return
    }

    if (!container) { setVisible(false); return }

    // Ensure selection is within our container. Containment cannot be judged by
    // `commonAncestorContainer` alone — see `containedSelectionRange`, which
    // carries the boundary-normalization mechanism and both rejection tiers.
    //
    // `measureRange` is what the toolbar is positioned from, and the helper
    // returns it clamped to the container: an accepted overhang's boundary point
    // would otherwise pull the next block's line box into the rect and park the
    // toolbar one line below the selection on the touch/keyboard paths.
    // A code block's own range needs no such test: it is inside the container because
    // its host is (`shadowSelectionRange` looked only under the container).
    const measureRange = inCode ?? containedSelectionRange(sel.getRangeAt(0), container)
    if (!measureRange) {
      setVisible(false)
      return
    }
    // Host-only content (the owner's revealed credential) never feeds Quote,
    // Ask or an app's selection action: a selection touching it gets no
    // toolbar. The owner's own Copy button and the browser's copy still work.
    if (selectionTouchesHostOnly(sel, container)) {
      setVisible(false)
      return
    }

    // The composer anchors its comment by offsets taken from `measureRange`
    // (below), so its text must come from that same contiguous range: on a
    // Firefox ctrl+drag multi-range selection the aggregated text would
    // describe passages the offsets do not, and the highlight would land on
    // the wrong span. Plain actions (Copy) keep every selected chunk.
    const composerMode = !!composerRef.current
    const text = composerMode && sel.rangeCount > 1
      ? measureRange.toString().trim()
      : selectionTextFrom(sel)
    if (!text) { setVisible(false); return }

    selectedTextRef.current = text
    // EVERY selected character, every range: the anchor is pinned to range 0
    // (above), but a copy that silently drops the other ranges of a Firefox
    // ctrl+drag selection is a copy the user has to redo.
    rawSelectedTextRef.current = sel.toString()
    // App items get the characters the user selected in range 0, as shown: no
    // link-card URL substitution, which would hand over address parts the user
    // never selected.
    appTextRef.current = measureRange.toString().trim()

    const rect = measureRange.getBoundingClientRect()
    selectionRectRef.current = rect
    // The composer is a comment box, not a pointer-anchored pill: it hangs from
    // the selection's left edge, where a margin note would sit, rather than
    // centring on wherever the mouse happened to let go (which parked a
    // 460px box half a panel to the left of the text it annotates).
    const x = composerMode
      ? rect.left
      : triggeredByMouseRef.current
        ? lastMouseRef.current.x
        : rect.left + rect.width / 2
    const y = triggeredByMouseRef.current && !composerMode
      ? lastMouseRef.current.y + 8
      : rect.bottom + 8
    setPos({ x, y })
    sourceRef.current = 'dom'

    const activeComposer = composerRef.current
    if (activeComposer) {
      // Offsets first, then the host's `onOpen`: the host may wrap the selection
      // in <mark>s, and a live range would not survive that (offsets do).
      try {
        const pre = document.createRange()
        pre.setStart(container, 0)
        pre.setEnd(measureRange.startContainer, measureRange.startOffset)
        // The passage the host is told about (`text`) is TRIMMED, and the hosts'
        // own `anchorFromRange` keys its offset on the quote's first character —
        // so the slot offset skips whatever whitespace the drag started on. An
        // untrimmed start would file a draft typed after selecting " beta" under
        // a key that re-selecting "beta" can never read back.
        const raw = measureRange.toString()
        const lead = raw.length - raw.trimStart().length
        savedSelectionRef.current = { start: pre.toString().length + lead, length: raw.trim().length }
      } catch {
        savedSelectionRef.current = null
      }
      // Code selections have no stable text offset in the container: a plain
      // fallback is replaced during highlighting, and a shadow range is outside
      // the light-DOM text. Their shared passage position keys the draft while
      // the live range follows scroll; zero length prevents Escape rebuilding a
      // selection over unrelated light-DOM text.
      const inPlainCode = !inCode && codeSelectionRef.current && plainCodeFenceAtRangeStart(measureRange) != null
      const codePosition = inCode || inPlainCode ? codePassagePosition(container, measureRange) : null
      codeRangeRef.current = inCode ?? (inPlainCode ? measureRange : null)
      if (inCode || inPlainCode) {
        savedSelectionRef.current = { start: codePosition == null ? -1 : -codePosition, length: 0 }
      }
      // A re-open over an already-open composer (the user re-selected) is a
      // fresh open for the host too: it resolves the new anchor and re-paints.
      composerClosedRef.current = false
      setComposerAutoFocus(triggeredByMouseRef.current && !isTouchDevice())
      // A notice from an earlier copy or post attempt does not belong to this selection.
      setCopyFailed(false)
      setSubmitFailed(false)
      setComposerOpenSeq(n => n + 1)
      activeComposer.onOpen?.(text)
      restoreDraft(text)
    }
    setVisible(true)
    // Tells the mouseup path a selection was actually taken (copy on select).
    return true
  }, [containerRef, restoreDraft])

  // After the toolbar mounts/repositions, measure it and clamp its position so
  // it stays fully inside the viewport. We position by the top-left (left/top)
  // and deliberately do NOT use a CSS translate to center it: this is a
  // framer-motion element, and framer-motion owns the `transform` property for
  // its mount animation (scale/y) — it silently drops any `translate(-50%)` we
  // set, which left the toolbar's left edge (not its center) at the anchor and
  // clipped it by half its width near the right edge.
  // `pos.x` is the desired horizontal center, so convert to a left edge
  // (`pos.x - w/2`) and clamp into [margin, viewportWidth - w - margin].
  // `offsetWidth/Height` report the layout footprint independent of the in-flight
  // scale animation, so the clamp uses the toolbar's true size. Runs in a layout
  // effect so the corrected position commits before paint — no visible jump.
  useLayoutEffect(() => {
    if (!visible) return
    const el = toolbarRef.current
    if (!el) return
    const w = el.offsetWidth
    const h = el.offsetHeight
    const margin = 8
    const vw = window.innerWidth
    const vh = window.innerHeight
    if (dock) {
      // Centred over the composer the reply belongs to, just above it; the
      // selection's position plays no part (see `dock`).
      const anchor = dockAnchorRect(containerRef.current)
      const floor = anchor ? anchor.top : vh - safeAreaBottomPx()
      const centre = anchor ? anchor.left + anchor.width / 2 : vw / 2
      const left = Math.max(margin, Math.min(centre - w / 2, vw - margin - w))
      const top = Math.max(margin, floor - DOCK_GAP_PX - h)
      if (left !== clampedRef.current.x || top !== clampedRef.current.y) {
        clampedRef.current = { x: left, y: top }
        setClampedPos({ x: left, y: top })
      }
      return
    }
    // `pos.x` is the pill's CENTRE, but the composer's LEFT edge (see checkSelection).
    const desiredLeft = composer ? pos.x : pos.x - w / 2
    // The composer stays inside its container's column when it can: a box that
    // opens near the column's right edge would otherwise spill over whatever
    // sits beside it (the artifact page's comments sidebar), covering the very
    // cards the commenter is reading. A container narrower than the box (the
    // docked side panel) still gets the viewport clamp alone.
    const containerRight = composer ? containerRef.current?.getBoundingClientRect().right : undefined
    const rightLimit = containerRight != null && containerRight - margin - w >= margin
      ? Math.min(vw - margin, containerRight - margin)
      : vw - margin
    const left = Math.max(margin, Math.min(desiredLeft, rightLimit - w))
    let top: number
    if (composer && selectionRectRef.current) {
      // The composer sits ABOVE the selection when there is room: a 520px box
      // below it hides the lines that follow, and a reader commenting on a
      // claim usually needs the sentence after it, while the lines above have
      // already been read. Below the selection (`pos.y`) is the fallback when
      // the selection is too close to the top edge; a box that would still
      // overflow the bottom there is pushed up as far as the top margin.
      const above = selectionRectRef.current.top - margin - h
      if (above >= margin) top = above
      else top = pos.y + h + margin > vh ? Math.max(margin, vh - h - margin) : pos.y
    } else {
      // The pill flips above its anchor only when it would overflow the bottom edge.
      top = pos.y + h + margin > vh ? Math.max(margin, pos.y - h - margin) : pos.y
    }
    // Compare against the ref (not state) so clampedPos stays out of the deps —
    // the effect runs once per pos change instead of twice.
    if (left !== clampedRef.current.x || top !== clampedRef.current.y) {
      clampedRef.current = { x: left, y: top }
      setClampedPos({ x: left, y: top })
    }
    // `composerGrowTick`, `copyFailed` and `submitFailed` are not read: they
    // re-run the measurement after the box changed height (the input grew, or
    // a copy-failed / post-failed notice appeared), since the flip decision
    // depends on it — without the re-measure an above-selection box would grow
    // down over the annotated passage.
    // `suspended` likewise: a hidden tab does not render the box, so a resize
    // while hidden leaves `pos` untouched, and resuming must re-clamp against
    // the viewport it comes back to rather than the one it left.
    // `hasAppRow` likewise: the app row can appear while the toolbar is open
    // (the app list read lands), and a docked toolbar must move up for it.
  }, [visible, pos, composerGrowTick, composer, copyFailed, submitFailed, suspended, containerRef, dock, hasAppRow])

  // A docked row hangs off the composer, not the selection, so it re-measures
  // when the viewport changes under it (rotation, the address bar collapsing).
  useEffect(() => {
    if (!visible || !dock) return
    const remeasure = () => setComposerGrowTick(t => t + 1)
    window.addEventListener('resize', remeasure)
    window.visualViewport?.addEventListener('resize', remeasure)
    return () => {
      window.removeEventListener('resize', remeasure)
      window.visualViewport?.removeEventListener('resize', remeasure)
    }
  }, [visible, dock])

  useEffect(() => {
    // Every deferred selection check has to be cancellable. These fire 0-50ms
    // after a pointer/key event, so an unmount inside that window leaves a
    // check running for a component that is gone. In a browser that is benign
    // but wrong — `setVisible` on an unmounted component is a no-op and the
    // stale `checkSelection` just reads the live selection for nothing. Where
    // it actually breaks is host teardown: with the document/window already
    // gone (jsdom between tests), the same late callback throws an uncaught
    // `ReferenceError: window is not defined` from `window.getSelection()`.
    // That is the identical failure mode `copyTimerRef` above already guards;
    // only the touch-path `selectionChangeTimer` below was ever cleared here.
    const pending = new Set<ReturnType<typeof setTimeout>>()
    const defer = (fn: () => void, ms: number) => {
      const id = setTimeout(() => { pending.delete(id); fn() }, ms)
      pending.add(id)
    }

    // The document selection as the last press began. Copy on select copies
    // only when the press itself changed it: a click on a control that keeps
    // the selection (a `preventDefault` mousedown, such as a Copy button)
    // leaves it as it was and must not overwrite the clipboard with it again.
    type SelectionSnapshot = { anchor: Node | null; anchorOffset: number; focus: Node | null; focusOffset: number }
    const readSelection = (): SelectionSnapshot | null => {
      const sel = window.getSelection()
      if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return null
      return { anchor: sel.anchorNode, anchorOffset: sel.anchorOffset, focus: sel.focusNode, focusOffset: sel.focusOffset }
    }
    let selectionAtPress: SelectionSnapshot | null = null
    const selectionChangedSincePress = () => {
      const now = readSelection()
      const before = selectionAtPress
      if (!now || !before) return !!now
      return now.anchor !== before.anchor || now.anchorOffset !== before.anchorOffset
        || now.focus !== before.focus || now.focusOffset !== before.focusOffset
    }

    const onMouseUp = (e: MouseEvent) => {
      if (suspendedRef.current) return
      if (toolbarRef.current && toolbarRef.current.contains(e.target as Node)) return
      triggeredByMouseRef.current = true
      lastMouseRef.current = { x: e.clientX, y: e.clientY }
      // Only a primary-button release can copy. A right-click on macOS selects
      // the word under the pointer before the context menu opens, and that
      // must not replace the clipboard.
      const primary = e.button === 0
      // Small delay to let selection finalize. Only a selection the check took
      // is copied: a collapsed click, a whitespace-only drag, one outside the
      // container, or one under a typed draft returns without it. So is one
      // this press left untouched (see `selectionAtPress`).
      defer(() => {
        if (checkSelection() && primary && copyOnSelectRef.current && selectionChangedSincePress()) autoCopyRef.current()
      }, 50)
    }

    const onKeyUp = (e: KeyboardEvent) => {
      // A hidden tab's toolbar owns no key: its selection check must not run
      // against the tab in front.
      if (suspendedRef.current) return
      // Keys typed INTO the composer are not selection gestures: a shifted
      // letter or Shift+Enter would otherwise re-run the check against the
      // now-collapsed document selection and close the box mid-sentence.
      if (toolbarRef.current && toolbarRef.current.contains(e.target as Node)) return
      // Escape is answered on keydown, through the Escape stack (see below).
      if (e.key === 'Escape') return
      // Check selection on Shift+Arrow keys (keyboard selection)
      if (e.shiftKey) {
        triggeredByMouseRef.current = false
        defer(checkSelection, 50)
      }
    }

    const onMouseDown = (e: MouseEvent) => {
      selectionAtPress = readSelection()
      if (suspendedRef.current) return
      // Don't dismiss if clicking inside the toolbar
      if (toolbarRef.current && toolbarRef.current.contains(e.target as Node)) return
      // A typed draft is not discarded by a stray click: the box stays until the
      // user submits it, or closes it deliberately (Escape, the close button).
      if (composerDraftRef.current) return
      // Clicking inside the container clears the selection (cursor reposition) —
      // dismiss after a tick so the new (empty) selection state is readable.
      if (containerRef.current && containerRef.current.contains(e.target as Node)) {
        const seq = externalOpenSeqRef.current
        defer(() => {
          if (externalOpenSeqRef.current !== seq) return
          if (!window.getSelection()?.toString().trim()) setVisible(false)
        }, 0)
        return
      }
      setVisible(false)
    }

    // Keyboard path into an UNFOCUSED composer (opened by Shift+Arrow or touch,
    // see `composerAutoFocus`): a bare Enter with the selection still in the
    // document moves the caret into the input. Only while the box is open, only
    // from a non-editable target, and never with modifiers, so it cannot steal a
    // real Enter from a form field or a shortcut.
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Enter' || e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return
      const input = composerInputRef.current
      if (!input || !composerRef.current) return
      if (toolbarRef.current && toolbarRef.current.contains(e.target as Node)) return
      if (isEditableTarget(e)) return
      const target = e.target as HTMLElement | null
      // A control the user Tabbed to (Submit All, a tree row, a link in the
      // preview) keeps its own Enter: only a bare document target, or the
      // document container itself, is ours.
      if (target && target !== containerRef.current && target.closest('button, a, summary, [role="button"], [role="link"], [role="treeitem"], [role="menuitem"], [role="tab"], [tabindex]')) return
      if (suspendedRef.current) return
      e.preventDefault()
      input.focus()
    }

    // Touch devices never fire `mouseup` for text selection — the selection is
    // made by long-press then adjusted with drag handles, so the mouse-based
    // triggers above never run and the toolbar never appears. `selectionchange`
    // is the reliable cross-mobile signal: it fires as the selection grows and
    // again each time a handle settles. Debounce so the toolbar only appears
    // once the user stops adjusting (avoids flicker mid-drag), and gate to touch
    // so desktop drag-select — which already works via `mouseup` and would show
    // the toolbar prematurely mid-drag under this path — is left unchanged.
    let selectionChangeTimer: ReturnType<typeof setTimeout> | null = null
    const onSelectionChange = () => {
      if (!isTouchDevice()) return
      // The caret moving inside the composer's input fires this too; that is
      // typing, not a new text selection, and must not close the box.
      if (toolbarRef.current && document.activeElement && toolbarRef.current.contains(document.activeElement)) return
      // With the box open (and, on touch, NOT focused), the host's own <mark>
      // wrapping collapses the document selection and fires this event. An
      // EMPTY selection is therefore not a dismissal here — the box has its own
      // ways out (✕, Escape, tap-away); only a NEW non-empty selection re-runs
      // the check.
      if (visibleRef.current && composerRef.current && !window.getSelection()?.toString().trim()) return
      if (selectionChangeTimer) clearTimeout(selectionChangeTimer)
      // No mouse anchor on touch — checkSelection falls back to the selection
      // rect for positioning when triggeredByMouse is false.
      triggeredByMouseRef.current = false
      selectionChangeTimer = setTimeout(checkSelection, 350)
    }

    document.addEventListener('mouseup', onMouseUp)
    document.addEventListener('keyup', onKeyUp)
    document.addEventListener('keydown', onKeyDown)
    // The submit chord has no pointer to land outside the box: an empty box
    // closes for it as for a press on the submit button; a typed draft stays.
    const onSubmitPress = () => { if (!suspendedRef.current && !composerDraftRef.current) setVisible(false) }
    document.addEventListener('mousedown', onMouseDown)
    document.addEventListener(SUBMIT_COMMENTS_PRESS_EVENT, onSubmitPress)
    document.addEventListener('selectionchange', onSelectionChange)
    return () => {
      document.removeEventListener('mouseup', onMouseUp)
      document.removeEventListener('keyup', onKeyUp)
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('mousedown', onMouseDown)
      document.removeEventListener(SUBMIT_COMMENTS_PRESS_EVENT, onSubmitPress)
      document.removeEventListener('selectionchange', onSelectionChange)
      if (selectionChangeTimer) clearTimeout(selectionChangeTimer)
      // Cancel every deferred check still in flight. `checkSelection` depends
      // only on the stable `containerRef`, so this effect does not re-run after
      // mount and this cleanup is effectively unmount-only.
      for (const id of pending) clearTimeout(id)
      pending.clear()
    }
    // `containerRef` is a stable RefObject (its identity never changes across
    // renders), so listing it does not re-run the effect; it satisfies the
    // linter without changing the listener lifecycle.
  }, [checkSelection, containerRef])

  const flashCopied = useCallback((id: string) => {
    setCopiedId(id)
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current)
    copyTimerRef.current = setTimeout(() => {
      copyTimerRef.current = null
      setCopiedId(null)
    }, 1500)
  }, [])

  /** An app item: handed only the contained single-range text (`appTextRef`). */
  const handleAppAction = useCallback((action: SelectionAction) => {
    const text = appTextRef.current
    if (!text) return
    action.onClick(text, selectionRectRef.current || new DOMRect(0, 0, 0, 0))
    setVisible(false)
    window.getSelection()?.removeAllRanges()
  }, [])

  const handleAction = useCallback((action: SelectionAction) => {
    const text = selectedTextRef.current
    if (!text) return
    const rect = selectionRectRef.current || new DOMRect(0, 0, 0, 0)
    const outcome = action.onClick(text, rect)
    if (action.id === 'copy' || action.copies) {
      setCopyFailed(false)
      // A copy action that reports its result gets a truthful checkmark: shown
      // only when the clipboard took the text, and a refusal is surfaced (the
      // composer renders it; the plain row simply shows no checkmark). A void
      // action keeps the optimistic flash it always had.
      if (outcome && typeof (outcome as Promise<boolean>).then === 'function') {
        // `outcome` is the copy action's own return, not the shared copy helper
        // (which never rejects), so a rejection here is a failed action, not a
        // crash.
        void (outcome as Promise<boolean>).then(
          ok => { if (ok) flashCopied(action.id); else setCopyFailed(true) },
          () => setCopyFailed(true),
        )
      } else {
        // A void copy action gives no result to wait for. Every in-repo copy
        // action now returns the promise; this is the contract's floor.
        flashCopied(action.id)
      }
    } else {
      // In composer mode the host's remaining actions are secondary; the box
      // closing here is a close, not a submit, and the visibility effect
      // reports it as such.
      setVisible(false)
      window.getSelection()?.removeAllRanges()
    }
  }, [flashCopied])

  useEffect(() => {
    autoCopyRef.current = () => {
      const copy = actions.find(a => a.id === 'copy')
      if (copy) handleAction(copy)
    }
  }, [actions, handleAction])

  // Cancel a pending "copied!" reset timer on unmount so it can never fire
  // after the component (or a test's jsdom environment) is torn down.
  useEffect(() => () => {
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current)
  }, [])

  // Every way the box can go away that is not a submit — click-away, the
  // selection collapsing, a non-copy action, Escape, unmount — ends up here
  // with `visible === false`, and the host hears `onClose` once.
  useEffect(() => {
    // A stale "Copy failed" must not greet the NEXT selection either.
    if (!visible) { onComposerDraftChange(false); setComposerText(''); setCopyFailed(false); setSubmitFailed(false); fireComposerClose() }
  }, [visible, fireComposerClose, onComposerDraftChange])
  // Unmount (the host switched to edit/fullscreen, the file changed, or the
  // slot switched) is a close AND the end of any draft the host was told
  // about; otherwise its "not clean" flag would outlive the box that carried
  // the draft. The draft TEXT is not touched here: it lives in the host's
  // `draftStore` precisely so an unguarded teardown cannot lose it, and the
  // host clears it itself when one of its own guards discards.
  useEffect(() => () => { onComposerDraftChange(false); fireComposerClose() }, [fireComposerClose, onComposerDraftChange])

  // External trigger (editor / in-iframe selections that don't use
  // window.getSelection). Declared AFTER the visibility effect above on
  // purpose: an external selection present at mount opens the composer in the
  // mount-time effect pass, and the visibility effect's mount run (which sees
  // the initial `visible === false`) would otherwise fire `onClose` on the box
  // this effect had just opened.
  useEffect(() => {
    if (!externalSelection) {
      // The host REVOKED the selection it handed over (a version switch, edit
      // mode, the frame changed): its anchor is gone with it, so a box still
      // open on that selection would submit against nothing and silently lose
      // the draft. Close it now, in the same effect pass — the visibility
      // effect then tells the host `onClose` once. The host's own clear after
      // a submit or close arrives with the box already down and is a no-op.
      if (sourceRef.current === 'external' && visibleRef.current) {
        sourceRef.current = null
        setVisible(false)
      }
      return
    }
    // Same rule as `checkSelection`: a typed draft keeps the anchor it was
    // written for, so a new external selection does not re-target it.
    if (visibleRef.current && composerRef.current && composerDraftRef.current) return
    selectedTextRef.current = externalSelection.text
    rawSelectedTextRef.current = externalSelection.text
    // No DOM range to check against the container: app items get nothing.
    appTextRef.current = ''
    // The point handed over is the selection's BOTTOM-left; its height is not
    // known, so the composer's above-the-selection placement (which measures
    // from the rect's top) would end exactly over the annotated line. With no
    // rect the box takes the below-the-point placement instead, like the pill.
    selectionRectRef.current = composerRef.current ? null : new DOMRect(externalSelection.x, externalSelection.y, 0, 0)
    setPos({ x: externalSelection.x, y: externalSelection.y + 8 })
    sourceRef.current = 'external'
    externalOpenSeqRef.current += 1
    const activeComposer = composerRef.current
    if (activeComposer) {
      // The selection lives in another document (or an editor), so there is no
      // container range to rebuild: a zero LENGTH keeps Escape from restoring
      // one (and the scroll-follow from moving the box), while the host's
      // `start` keys the draft slot exactly as a container offset would.
      savedSelectionRef.current = { start: externalSelection.start ?? -1, length: 0 }
      codeRangeRef.current = null
      composerClosedRef.current = false
      setComposerAutoFocus(!isTouchDevice())
      setCopyFailed(false)
      setSubmitFailed(false)
      setComposerOpenSeq(n => n + 1)
      activeComposer.onOpen?.(externalSelection.text)
      restoreDraft(externalSelection.text)
    }
    setVisible(true)
  }, [externalSelection, restoreDraft])

  const handleComposerSubmit = useCallback((comment: string) => {
    const text = selectedTextRef.current
    const trimmed = comment.trim()
    const activeComposer = composerRef.current
    // `composerClosedRef` also makes this idempotent: the exiting box is still
    // rendered with its last props for the length of the exit animation, so a
    // second click inside that window must not append the comment twice.
    if (!text || !trimmed || !activeComposer || composerClosedRef.current || submittingRef.current) return
    const start = savedSelectionRef.current?.start ?? -1
    // Submit and close are exclusive: mark closed BEFORE hiding so the
    // visibility effect does not also report a close. The text and the
    // persisted draft go only once the host has the comment — for a void
    // (local) submit that is now; for a promise, when it resolves true. Only
    // the draft that was posted goes (`onlyIf`): a newer one written into the
    // slot meanwhile — by a second box over the same passage — is kept.
    const finish = () => {
      composerClosedRef.current = true
      onComposerDraftChange(false)
      setComposerText('')
      activeComposer.draftStore?.clear(text, start, comment)
      setVisible(false)
      window.getSelection()?.removeAllRanges()
    }
    setSubmitFailed(false)
    const outcome = activeComposer.onSubmit(trimmed, text)
    if (outcome && typeof (outcome as Promise<boolean>).then === 'function') {
      submittingRef.current = true
      setSubmitting(true)
      const flight = ++flightRef.current
      // Held for the flight: no other box over this passage restores the
      // pending text while the host is still answering — though anything it
      // types there is a newer draft and is written.
      activeComposer.draftStore?.hold?.(text, start, comment)
      void (outcome as Promise<boolean>).then(ok => ok, () => false).then(ok => {
        activeComposer.draftStore?.release?.(text, start, comment)
        // The host HAS the comment: its persisted draft goes now, whether or
        // not the box is still mounted — a slot that survived a teardown
        // mid-post would come back as a draft of a comment already stored and
        // invite posting it twice. The captured `text`/`start` name the slot
        // and `comment` the draft that was posted: this input was read-only
        // for the flight, but a second box over the passage may have written
        // a newer draft there, and that one stays.
        if (ok) activeComposer.draftStore?.clear(text, start, comment)
        // Refused: the slot is the text's way back. It still holds `comment`
        // unless a second box over this passage wrote a newer draft (kept: the
        // user's later words win) — or wrote one and then DISCARDED it, which
        // also emptied the slot. An empty slot under a refused post is that
        // case, and the pending text is put back so the refusal's "select the
        // text again to pick it up" holds; the box has kept the only copy.
        // "Empty" is the store's UNMASKED check: `read` returns null for a
        // draft whose own post is still in flight, and writing over that one
        // would replace the user's newer words with these older ones.
        else if (activeComposer.draftStore?.isEmpty?.(text, start)) activeComposer.draftStore.write(comment, text, start)
        // Abandoned (Escape/✕ mid-flight): the box that showed this flight is
        // gone and a later selection may have opened a fresh one — leave it
        // alone. A refusal is the host's to report (see the hook's
        // `onRefusedAfterClose`); the slot still holds the text.
        if (flightRef.current !== flight) return
        submittingRef.current = false
        setSubmitting(false)
        // The box may have gone (unmount, host teardown) while the post was in
        // flight; on a refusal the store still holds the text for the next open.
        if (!visibleRef.current || composerClosedRef.current) return
        if (ok) finish(); else setSubmitFailed(true)
      })
      return
    }
    finish()
  }, [onComposerDraftChange])
  const dismissSubmitFailed = useCallback(() => setSubmitFailed(false), [])

  // Escape (or the close button) closes the box but KEEPS the selection: focus
  // in the input had collapsed it, so it is rebuilt from the saved offsets —
  // after the host's `onClose` has removed its <mark>s, so the range is built
  // over the restored text nodes rather than around wrappers that are about to
  // be unwrapped.
  const composerEscapeRef = useRef<() => Promise<void>>(async () => {})
  const handleComposerEscape = useCallback(async () => {
    // Same idempotence as submit: a box already on its way out ignores ✕/Escape.
    if (composerClosedRef.current) return
    // While the host has the post in flight, Escape/✕ close the box but ask
    // nothing and clear nothing: the text is in the durable slot, and the
    // flight's own settle decides it — a success clears the slot, a refusal
    // leaves it for the next open over this passage. Confirming a discard here
    // would clear the slot under a post that may still be refused, and waiting
    // on the network for the answer would leave the box stuck on a hung POST.
    if (submittingRef.current) {
      // Abandon the flight: the next box this toolbar opens is not sending.
      flightRef.current += 1
      submittingRef.current = false
      setSubmitting(false)
      fireComposerClose()
      onComposerDraftChange(false)
      setComposerText('')
      setVisible(false)
      window.getSelection()?.removeAllRanges()
      return
    }
    // A typed draft gets the same "discard?" the host asks before Edit /
    // full screen / close: Escape is the most-pressed key on the box, and
    // without this it was the one path that lost a multi-line comment silently.
    const activeComposer = composerRef.current
    if (composerDraftRef.current && activeComposer?.confirmDiscard) {
      const discard = await activeComposer.confirmDiscard()
      if (!discard) { composerInputRef.current?.focus(); return }
    }
    // Escape/✕ (confirmed when there was a draft) is a deliberate discard — of
    // THIS passage's draft. A draft saved for another passage is not touched.
    if (composerDraftRef.current) activeComposer?.draftStore?.clear(selectedTextRef.current, savedSelectionRef.current?.start ?? -1)
    fireComposerClose()
    onComposerDraftChange(false)
    setComposerText('')
    setVisible(false)
    const saved = savedSelectionRef.current
    const container = containerRef.current
    if (!saved || !container) return
    const range = rangeFromTextOffset(container, saved.start, saved.length)
    const sel = window.getSelection()
    if (!range || !sel) return
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
    sel.removeAllRanges()
    sel.addRange(range)
  }, [containerRef, fireComposerClose, onComposerDraftChange])

  useEffect(() => { composerEscapeRef.current = handleComposerEscape }, [handleComposerEscape])

  // An Escape from outside the box closes it, through the Escape stack (issue
  // #25202). It used to be read on document keyup, after every keydown
  // handler had run, so a press a dialog, menu or panel had already answered
  // closed the toolbar too. Now it is answered once, on keydown, after the
  // key handlers on the press's way (a field's own Escape), and only when
  // none of them claimed it. It ranks just under the chat composer's layer:
  // a press the composer owns (cancelling an optimize) is the composer's, and
  // every flyout, sheet, menu and dialog answers first; the docked panel that
  // holds the toolbar answers after it.
  //
  // With the composer open but focus elsewhere (a click-away that kept a
  // draft), Escape takes the composer's own path: the discard prompt over a
  // draft, the selection handed back, never a silent close. A hidden tab's
  // toolbar holds no layer: its composer may still be `visible` (a draft kept
  // it open across the switch), and its discard prompt would pop over the
  // tab in front. Left alone: a press inside the composer (`ComposerBox` owns
  // it) and one the IME owns. A press from a dialog in front (the discard
  // prompt included) passes, so that dialog's own layer, or its own handler
  // off the stack, answers it.
  useEscapeLayerAfterHandlers(visible && !suspended, e => {
    if (e.isComposing) return 'yield'
    if (toolbarRef.current?.contains(e.target as Node)) return composerRef.current ? 'yield' : 'pass'
    if (escapeFromAnotherDialog(e, containerRef.current?.closest('[role="dialog"]') ?? null)) return 'pass'
    return 'act'
  }, () => {
    if (composerRef.current) void composerEscapeRef.current()
    else setVisible(false)
  }, { priority: escapePriority })

  // Cmd/Ctrl+C in an EMPTY input copies the document selection the box is
  // annotating. Focus stole that selection from the browser, so without this
  // the reflex "select, copy" would copy an empty textarea — the one regression
  // a type-first box must not introduce. Result-aware: the checkmark shows only
  // when the clipboard actually took the text; a refusal is reported by the box.
  const handleComposerCopyShortcut = useCallback(async (): Promise<boolean> => {
    // The raw selection, not the trimmed passage: see `rawSelectedTextRef`.
    const text = rawSelectedTextRef.current
    if (!text.trim()) return false
    setCopyFailed(false)
    const ok = await copyToClipboard(text)
    if (ok) flashCopied('copy'); else setCopyFailed(true)
    return ok
  }, [flashCopied])

  const onComposerGrow = useCallback(() => setComposerGrowTick(t => t + 1), [])
  const dismissCopyFailed = useCallback(() => setCopyFailed(false), [])
  const onComposerTextChange = useCallback((next: string) => {
    setComposerText(next)
    onComposerDraftChange(next.trim().length > 0)
    const store = composerRef.current?.draftStore
    if (store) {
      const start = savedSelectionRef.current?.start ?? -1
      if (next.trim()) store.write(next, selectedTextRef.current, start); else store.clear(selectedTextRef.current, start)
    }
  }, [onComposerDraftChange])

  // d. The box is `position: fixed`, so a scroll moves the selected text out
  // from under it. Re-anchor from the saved text offsets on every scroll of
  // any ancestor (capture phase catches the panel's own scroll box), throttled
  // to a frame. The old popover simply dismissed on scroll; a typed draft must
  // not be lost to that, so the box follows instead.
  useEffect(() => {
    if (!visible || !composer) return
    let frame: number | null = null
    const onScroll = () => {
      if (frame != null) return
      frame = requestAnimationFrame(() => {
        frame = null
        const saved = savedSelectionRef.current
        const container = containerRef.current
        if (!saved || !container) return
        const range = codeRangeRef.current ?? rangeFromTextOffset(container, saved.start, saved.length)
        if (!range) return
        const rect = range.getBoundingClientRect()
        if (rect.width === 0 && rect.height === 0) return
        selectionRectRef.current = rect
        setPos({ x: rect.left, y: rect.bottom + 8 })
      })
    }
    document.addEventListener('scroll', onScroll, { capture: true, passive: true })
    // A viewport resize moves the text too (reflow) and can strand a fixed box
    // past the new edge; same re-anchor, and the clamp effect re-measures.
    window.addEventListener('resize', onScroll)
    return () => {
      document.removeEventListener('scroll', onScroll, { capture: true })
      window.removeEventListener('resize', onScroll)
      if (frame != null) cancelAnimationFrame(frame)
    }
  }, [visible, composer, containerRef])

  return <OverlayPortal>
    <AnimatePresence>
      {visible && !suspended && (
        <motion.div
          ref={toolbarRef}
          initial={{ opacity: 0, y: 4, scale: 0.95 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          exit={{ opacity: 0, y: 4, scale: 0.95 }}
          transition={{ duration: 0.15 }}
          className="fixed z-[9999] pointer-events-auto"
          // `clampedPos` is the true top-left after measurement. No CSS
          // translate — framer-motion owns `transform` for its animation and
          // would drop it (see the layout effect above).
          style={{ left: clampedPos.x, top: clampedPos.y }}
        >
          {composer ? (
            <ComposerBox
              inputRef={composerInputRef}
              autoFocus={composerAutoFocus}
              actions={actions}
              copiedId={copiedId}
              hintIdBase={hintIdBase}
              onAction={handleAction}
              onSubmit={handleComposerSubmit}
              onEscape={handleComposerEscape}
              onCopyShortcut={handleComposerCopyShortcut}
              onGrow={onComposerGrow}
              text={composerText}
              onTextChange={onComposerTextChange}
              copyFailed={copyFailed}
              onDismissCopyFailed={dismissCopyFailed}
              submitting={submitting}
              submitFailed={submitFailed}
              onDismissSubmitFailed={dismissSubmitFailed}
              voiceTarget={composerOpenSeq}
            />
          ) : (
          <div
            data-testid={dock ? 'selection-dock' : undefined}
            className={`flex flex-wrap items-center gap-0.5 p-0.5 rounded-lg bg-bg-elevated border border-border shadow-lg ${dock ? 'max-w-[calc(100vw-16px)]' : ''}`}
          >
            {actions.map(action => (
              <Fragment key={action.id}>
                <button
                  className={`flex items-center gap-1.5 rounded-md font-medium text-text hover:text-accent hover:bg-bg-hover transition-colors cursor-pointer whitespace-nowrap ${dock ? 'px-3.5 min-h-10 text-[13px]' : 'px-2.5 py-1.5 text-[12px]'}`}
                  onMouseDown={e => e.preventDefault()}
                  onClick={() => handleAction(action)}
                  aria-label={action.label}
                  // The hint is the tooltip AND the accessible description: a
                  // keyboard or screen-reader user never sees a hover title.
                  aria-describedby={action.hint ? `${hintIdBase}-${action.id}` : undefined}
                  title={action.hint ?? action.label}
                >
                  {copiedId === action.id ? <Check size={12} className="text-ok" /> : action.icon}
                  {action.label}
                </button>
                {/* Sibling, not child: the button's own text stays the label
                    (the capture harnesses and tests read it as such). */}
                {action.hint && <span id={`${hintIdBase}-${action.id}`} className="sr-only">{action.hint}</span>}
              </Fragment>
            ))}
            {hasAppRow && appActions && (
              <div data-testid="selection-app-row" className="basis-full min-w-0 max-w-full flex flex-wrap items-center gap-0.5 border-t border-border pt-0.5">
                {appActions.map(action => (
                  <Fragment key={action.id}>
                  <button
                    // An app title can be long: the button never outgrows the row,
                    // and the label truncates inside it (the full name stays in
                    // aria-label and the tooltip).
                    className={`flex min-w-0 max-w-full items-center gap-1.5 rounded-md font-medium text-text hover:text-accent hover:bg-bg-hover transition-colors cursor-pointer whitespace-nowrap ${dock ? 'px-3.5 min-h-10 text-[13px]' : 'px-2.5 py-1.5 text-[12px]'}`}
                    onMouseDown={e => e.preventDefault()}
                    onClick={() => handleAppAction(action)}
                    aria-label={action.label}
                    aria-describedby={action.hint ? `${hintIdBase}-${action.id}` : undefined}
                    title={action.hint ?? action.label}
                  >
                    <span className="shrink-0">{action.icon}</span>
                    <span className="min-w-0 truncate">{action.label}</span>
                  </button>
                  {action.hint && <span id={`${hintIdBase}-${action.id}`} className="sr-only">{action.hint}</span>}
                  </Fragment>
                ))}
              </div>
            )}
            {/* No hand-off: this row floats over a chat whose composer may hold
                an unsent draft; the hand-off navigates and would discard it. A
                refused clipboard write is recoverable in place anyway. */}
            {copyFailed && (
              <ErrorNotice
                variant="inline"
                className="basis-full px-2 py-1"
                message={i18nT('components.selectionToolbar.copy_failed')}
                onDismiss={dismissCopyFailed}
              />
            )}
          </div>
          )}
        </motion.div>
      )}
    </AnimatePresence>
  </OverlayPortal>
}

/** `true` below `COMPOSER_STACK_BELOW_PX`; tracks window resizes. */
function useStackedComposer(): boolean {
  const [stacked, setStacked] = useState(() => window.innerWidth < COMPOSER_STACK_BELOW_PX)
  useEffect(() => {
    const onResize = () => setStacked(window.innerWidth < COMPOSER_STACK_BELOW_PX)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])
  return stacked
}

const COMPOSER_MAX_INPUT_H = 160

/**
 * The type-first annotation box: the comment input, a labelled "Add comment"
 * button next to it, and — past a divider, so they read as acting on the
 * SELECTION rather than on the draft — the host's actions as icon buttons plus
 * a close button. Stacked (narrow viewport), the input takes the full width and
 * that row sits beneath it.
 *
 * Enter submits, Shift+Enter breaks the line, Escape or ✕ closes and hands the
 * selection back. The icon buttons work with an empty input — a user who only
 * wants Copy loses nothing to the box being there — and `onMouseDown` prevents
 * default on every one of them so a click never pulls focus out of the input.
 *
 * `autoFocus` is false when the selection is still being made by an
 * incremental modality (Shift+Arrow, touch handles): the box then opens with
 * its placeholder naming the way in (Enter), and the toolbar's document-level
 * Enter handler moves focus here.
 */
/** The comment box itself, exported so a box drawn on an image opens the same
 *  composer a text selection does rather than a look-alike that drifts from it. */
export function ComposerBox({ inputRef, autoFocus, actions, copiedId, hintIdBase, onAction, onSubmit, onEscape, onCopyShortcut, onGrow, text, onTextChange, copyFailed, onDismissCopyFailed, submitting, submitFailed, onDismissSubmitFailed, inputLabel, voiceTarget }: {
  inputRef: React.RefObject<HTMLTextAreaElement>
  autoFocus: boolean
  actions: SelectionAction[]
  copiedId: string | null
  hintIdBase: string
  onAction: (action: SelectionAction) => void
  onSubmit: (comment: string) => void
  onEscape: () => void | Promise<void>
  /** Resolves true when the clipboard took the text. */
  onCopyShortcut: () => Promise<boolean>
  onGrow: () => void
  /** Draft text, owned by the toolbar so it survives a suspension. */
  text: string
  onTextChange: (next: string) => void
  /** A clipboard write (icon or shortcut) was refused; owned by the toolbar. */
  copyFailed: boolean
  onDismissCopyFailed: () => void
  /** A submit the host has not answered yet: the row's submit is held. */
  submitting: boolean
  /** The host refused the last submit: the text is still here, say so. */
  submitFailed: boolean
  onDismissSubmitFailed: () => void
  /** The input's accessible name. Defaults to the text-selection wording; a
   *  caller commenting on something other than selected text names its own. */
  inputLabel?: string
  /** What the comment is about (a passage open, an image box). A new value
   *  starts a fresh dictation session and drops one still in flight. */
  voiceTarget?: string | number
}) {
  const ime = useImeGuard()
  const stacked = useStackedComposer()
  // The placeholder names the way IN while the caret is elsewhere, and reads
  // as an ordinary prompt once it is here — whichever modality opened the box
  // (a keyboard open that the user then Enters into must not keep saying
  // "Press Enter").
  const [focused, setFocused] = useState(false)

  // Focus on the frame after mount — the box is the point of the feature, and
  // waiting one frame lets framer-motion place it before the caret lands. A
  // later flip of `autoFocus` (Shift+Arrow open, then a mouse re-select) focuses
  // too; the reverse never blurs, since the caret was the user's own doing.
  useEffect(() => {
    if (!autoFocus) return
    const frame = requestAnimationFrame(() => {
      const el = inputRef.current
      if (!el) return
      el.focus()
      // A restored draft continues from its end, not from before its first word.
      const end = el.value.length
      el.setSelectionRange(end, end)
    })
    return () => cancelAnimationFrame(frame)
  }, [autoFocus, inputRef])

  const autoGrow = useCallback((el: HTMLTextAreaElement) => {
    // The shared measure counts the border, which scrollHeight leaves out, so
    // the box keeps its resting height on the first keystroke and a draft at
    // the cap scrolls instead of clipping its last line.
    measureAutoGrowTextarea(el, COMPOSER_MAX_INPUT_H)
    onGrow()
  }, [onGrow])

  // Read when a transcript lands, which can be renders after the press.
  const textRef = useRef(text)
  textRef.current = text
  // The input is read-only while the post is in flight, and a transcript that
  // settles then is dropped too: written, it would land in the draft slot after
  // the posted text and outlive the post as a draft of an already-stored comment.
  const submittingRef = useRef(submitting)
  submittingRef.current = submitting
  const [voiceError, setVoiceError] = useState<string | null>(null)
  // A notice about a dictation for another passage does not belong here.
  const [errorTarget, setErrorTarget] = useState(voiceTarget)
  if (errorTarget !== voiceTarget) { setErrorTarget(voiceTarget); setVoiceError(null) }
  // Re-clamp after the notice changes the rendered box height.
  useLayoutEffect(() => { onGrow() }, [voiceError, onGrow])
  const canSubmit = text.trim().length > 0 && !submitting
  // The button names the state while the host has the post in flight: a
  // spinner alone reads as "could be loading"; "Saving…" says wait, not retry.
  const submitLabel = submitting ? i18nT('components.selectionToolbar.saving') : i18nT('components.commentOverlay.add_comment')
  // ✕ mid-flight closes the box but does not abort the post; say so at the
  // point of action rather than letting the comment appear later unannounced.
  const closeLabel = submitting ? i18nT('components.selectionToolbar.close_saving_continues') : i18nT('components.commentOverlay.close')
  const iconBtn = 'flex items-center justify-center w-7 h-7 rounded-md text-muted hover:text-accent hover:bg-bg-hover transition-colors cursor-pointer bg-transparent border-none'

  // The first host action sits beside ✕; any further one gets a row of its own
  // under the box, so that group keeps two controls (max-two-buttons-per-row).
  const [groupAction, ...rowActions] = actions
  const actionButton = (action: SelectionAction) => (
    <Fragment key={action.id}>
      <button
        type="button"
        className="flex items-center gap-1 h-7 px-2 rounded-md text-[12px] font-medium text-muted hover:text-accent hover:bg-bg-hover transition-colors cursor-pointer bg-transparent border-none whitespace-nowrap"
        onMouseDown={e => e.preventDefault()}
        onClick={() => onAction(action)}
        aria-label={action.label}
        aria-describedby={action.hint ? `${hintIdBase}-${action.id}` : undefined}
        title={action.hint ?? action.label}
      >
        {copiedId === action.id ? <Check size={14} className="text-ok" /> : action.icon}
        {/* The verb stays visible: an unlabelled two-squares glyph next to a
            comment box reads as "copy the comment", and a first-time user
            avoids it rather than guess. */}
        {action.label}
      </button>
      {action.hint && <span id={`${hintIdBase}-${action.id}`} className="sr-only">{action.hint}</span>}
    </Fragment>
  )

  const controls = (
    // In a row the controls are as tall as a ONE-line input (1px border, 6px
    // padding, 20px line, top and bottom), so they center on it and stay
    // level with its first line when a long draft grows the box downward.
    <div className={`flex items-center gap-1 shrink-0 ${stacked ? 'justify-between' : 'h-[34px]'}`}>
      <button
        type="button"
        className="flex items-center gap-1.5 h-7 px-2.5 rounded-md text-[12px] font-medium text-accent hover:bg-bg-hover transition-colors cursor-pointer bg-transparent border-none whitespace-nowrap disabled:opacity-40 disabled:cursor-default"
        onMouseDown={e => e.preventDefault()}
        onClick={() => canSubmit && onSubmit(text)}
        disabled={!canSubmit}
        aria-label={submitLabel}
        title={submitLabel}
      >{/* A plus, not a paper plane: this ADDS to the pending list; the list's
          own Submit All is what sends. A spinner and "Saving…" while the host
          has the post in flight, so a slow network reads as saving, not as a
          frozen box. */}
        {submitting ? <Loader2 size={13} className="animate-spin" data-testid="composer-submitting" /> : <MessageSquarePlus size={13} />}{submitLabel}</button>
      {/* Dictation ADDS to the draft; the person still reads it and adds it.
          Keyed by the passage, so a dictation started for one never lands in
          the box after it moved to another. */}
      <CommentVoiceButton
        key={voiceTarget}
        disabled={submitting}
        onError={setVoiceError}
        onText={t => {
          if (submittingRef.current) return
          onTextChange(spliceDictationText(textRef.current, t.trim(), null).value)
          requestAnimationFrame(() => { const el = inputRef.current; if (el) { autoGrow(el); el.focus() } })
        }}
      />
      <div
        role="group"
        aria-label={i18nT('components.selectionToolbar.more_actions')}
        className="flex items-center gap-0.5 shrink-0 pl-1 border-l border-border"
      >
        {groupAction && actionButton(groupAction)}
        <button
          type="button"
          className={iconBtn}
          onMouseDown={e => e.preventDefault()}
          onClick={() => { void onEscape() }}
          aria-label={closeLabel}
          title={closeLabel}
        ><X size={14} /></button>
      </div>
    </div>
  )

  return (
    // The box owns Escape for everything inside it (input AND buttons), since
    // the document-level Escape handler deliberately ignores keys that
    // originate here.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      data-testid="selection-composer" data-comment-box=""
      data-layout={stacked ? 'stack' : 'row'}
      className={`rounded-lg bg-bg-elevated border border-border shadow-lg p-1.5 flex gap-1.5 ${stacked ? 'flex-col w-[calc(100vw-16px)]' : 'items-start flex-wrap w-[520px] max-w-[calc(100vw-16px)]'}`}
      onKeyDown={e => {
        if (e.key !== 'Escape') return
        // An Escape that cancels an IME candidate list belongs to the IME:
        // closing on it would discard the draft mid-composition.
        if (!ime.claimKey(e)) return
        ime.reset()
        e.preventDefault()
        e.stopPropagation()
        void onEscape()
      }}
    >
      <textarea
        ref={inputRef}
        aria-label={inputLabel ?? i18nT('components.selectionToolbar.comment_input')}
        placeholder={focused || autoFocus
          ? i18nT('components.commentOverlay.write_a_comment')
          : isTouchDevice() ? i18nT('components.selectionToolbar.tap_to_comment') : i18nT('components.selectionToolbar.press_enter_to_comment')}
        value={text}
        rows={1}
        // Read-only while the host has the text in flight: a keystroke landing
        // between Add comment and the host's answer would be blanked by the
        // success path (and rewrite the durable slot the success then clears).
        readOnly={submitting}
        aria-busy={submitting || undefined}
        onChange={e => { onTextChange(e.target.value); autoGrow(e.target) }}
        {...ime.bindComposition({ onFocus: () => setFocused(true), onBlur: () => setFocused(false) })}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.shiftKey) {
            // An empty Enter is swallowed (nothing to submit, and the newline
            // it would insert reads as a phantom submit). Shift+Enter is the
            // newline and falls through to the textarea.
            if (!canSubmit) { e.preventDefault(); return }
            if (ime.claimEnter(e)) { e.stopPropagation(); onSubmit(text) }
            return
          }
          // Only an EMPTY input hands Copy to the document selection; once a
          // draft exists the shortcut is the textarea's own.
          if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'c' && text.length === 0) {
            e.preventDefault()
            void onCopyShortcut()
          }
        }}
        className={`bg-bg border border-border rounded-md px-2.5 py-1.5 text-text text-[13px] font-body outline-hidden focus-ring resize-none leading-[20px] overflow-hidden placeholder:whitespace-nowrap placeholder:overflow-hidden placeholder:text-ellipsis ${stacked ? 'w-full' : 'flex-1 min-w-[140px]'}`}
      />
      {controls}
      {rowActions.length > 0 && <div className="basis-full w-full flex flex-wrap items-center gap-0.5 pt-1 border-t border-border">{rowActions.map(actionButton)}</div>}
      {/* No hand-off: the comment draft in this box's textarea is unsaved, and
          the agent hand-off navigates to the chat, which would discard it. A
          refused clipboard write is also recoverable in place (select and copy
          again), so there is nothing an agent could do for it. */}
      {copyFailed && (
        <ErrorNotice
          variant="inline"
          className="basis-full"
          message={i18nT('components.selectionToolbar.copy_failed')}
          onDismiss={onDismissCopyFailed}
        />
      )}
      {/* No hand-off: the comment draft in this box is unsaved, and the agent
          hand-off navigates to the chat, which would discard it. Pressing the
          mic again is the retry. */}
      {voiceError && (
        <ErrorNotice
          variant="inline"
          className="basis-full"
          message={voiceError}
          onDismiss={() => setVoiceError(null)}
        />
      )}
      {/* No hand-off here either: the text the post refused is still in this
          box, and navigating to the chat would lose it. */}
      {submitFailed && (
        <ErrorNotice
          variant="inline"
          className="basis-full"
          message={i18nT('components.selectionToolbar.comment_post_failed')}
          onDismiss={onDismissSubmitFailed}
        />
      )}
    </div>
  )
}

/** Pre-built actions for common use cases. `copy` is what Copy writes, so a
 *  host can add a rich-text flavour; plain text by default. */
export function useSelectionActions(
  onQuote?: (text: string, rect: DOMRect) => void,
  onAsk?: (text: string, rect: DOMRect) => void,
  copy: (text: string) => Promise<boolean> = copyToClipboard,
  /** Quote's hint, for a host whose composer is not the main chat's. */
  quoteHint?: string,
): SelectionAction[] {
  const actions: SelectionAction[] = []

  if (onQuote) {
    actions.push({
      id: 'quote',
      icon: <MessageSquareQuote size={12} />,
      label: i18nT('components.selectionToolbar.quote'),
      // The pair's hints disambiguate each other: by default this one names
      // the main conversation as the destination, Ask's names the Side Chat.
      // A host whose composer is not the main chat's passes its own.
      hint: quoteHint ?? i18nT('components.selectionToolbar.quote_hint'),
      onClick: onQuote,
    })
  }

  // "Ask" opens the isolated /side conversation seeded with the selection so
  // the user can ask a scoped follow-up WITHOUT polluting the main chat
  // context (unlike Quote, which injects into the main composer). The label
  // says what the action does to the selection ("ask about this"); WHERE the
  // question lands is the hint's job — a first-time reader has not met the
  // Side Chat panel yet, so naming it on the button explained nothing.
  if (onAsk) {
    actions.push({
      id: 'ask',
      icon: <MessageCircleQuestionMark size={12} />,
      label: i18nT('components.selectionToolbar.ask'),
      hint: i18nT('components.selectionToolbar.ask_hint'),
      onClick: onAsk,
    })
  }

  actions.push({
    id: 'copy',
    icon: <Copy size={12} />,
    label: i18nT('components.selectionToolbar.copy'),
    // Returns the clipboard result so the toolbar's checkmark is truthful
    // (and a refusal is reported rather than flashed as success).
    onClick: (text) => copy(text),
  })

  return actions
}
