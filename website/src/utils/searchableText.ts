import type { ChatMessage } from '../types'
import { stripMarkersForDisplay } from '../app-sdk/protocol/optionMarker'
import { stripKeepVisibleMarker } from '../app-sdk/protocol/keepVisibleMarker'
import { stripOptionActionTag } from '../app-sdk/protocol/optionActionTag'
import { extractInlineThinking } from '../app-sdk/protocol/inlineThinking'
import { extractSteeringAcks } from '../app-sdk/protocol/steering'
import { warmBriefOf, warmBriefVisibleText } from '../components/chat/WarmBriefCard'

// `<mcwidget>...</mcwidget>` bodies render as a sandboxed iframe (WidgetFrame).
// Their visible text lives in a separate document the in-chat highlighter's
// TreeWalker cannot reach, and the rest is non-visible HTML/CSS — so searching
// raw widget content only ever yields phantom (un-highlightable) matches.
// Excluding the whole block is intentionally conservative: we only strip
// content that is NOT highlightable body text. Highlightable content (fenced
// code, prose, collapsed-but-mounted reasoning) is deliberately left in so
// search never misses something the user can actually see highlighted.
const MCWIDGET_RE = /<mcwidget\b[^>]*>[\s\S]*?<\/mcwidget>/gi

/**
 * The text that is actually rendered (and highlightable) in the chat body for a
 * message. Used by both the search scan (occurrence counting) and the results
 * panel (snippet building) so the result list, the "N results" count, and the
 * highlighted marks all stay consistent. Searching raw content would surface
 * "phantom" matches (inside OPTIONS buttons or widget iframes) the user can
 * never see highlighted.
 *
 * It is the DISPLAY helper rather than `stripOptionMarkers` so this index cannot drift
 * from what the transcript shows: a marker the transcript keeps (one that offers no
 * choice) is kept here too. Markers go FIRST, because the transcript passes the WHOLE
 * message, widget included, to `parseOptions`.
 */
export function searchableText(m: ChatMessage): string {
  // A structured warm brief draws a card, not its plain-text `content` (whose
  // labels differ), so search reads the card's own text.
  const brief = warmBriefOf(m)
  if (brief) return warmBriefVisibleText(brief)
  if (m.role === 'assistant' || m.role === 'streaming') {
    // stripKeepVisibleMarker: the marker is an HTML comment the renderer never
    // shows (#7948), so a search hit inside it would be a phantom match.
    // An inline `<thinking>` block leaves the bubble for a reasoning row whose
    // body mounts only when opened, so it is split off here exactly as the
    // bubble splits it; a hit inside it would be a phantom match.
    // A steering note is drawn as a chip beside the text, so it leaves the same way.
    const hidePartial = m.role === 'streaming'
    const prose = stripMarkersForDisplay(extractInlineThinking(m.content, { hidePartial }).cleaned)
    const shown = extractSteeringAcks(prose, { hidePartial }).cleaned
    return stripKeepVisibleMarker(stripOptionActionTag(shown.replace(MCWIDGET_RE, ''))).trimEnd()
  }
  return m.content
}

// Memo cache keyed by the message object. The search scan recomputes on every
// (debounced) keystroke and SearchResultsList recomputes again for snippets, so
// without this the two regex passes run ~once per message per keystroke on large
// sessions. A WeakMap auto-evicts when messages are dropped (no unbounded
// growth); the stored `content` guards against in-place mutation during
// streaming, where the same object's content changes.
const _memo = new WeakMap<ChatMessage, { content: string; text: string }>()

/**
 * Memoized {@link searchableText}. Returns the same value, cached per message
 * object and invalidated when that message's `content` changes. Use on hot
 * paths (the keystroke-debounced match loop and snippet building).
 */
export function searchableTextMemo(m: ChatMessage): string {
  // Not cached: the card's labels follow the UI language, which `content`
  // does not key, and the brief is a few short fields.
  if (warmBriefOf(m)) return searchableText(m)
  const hit = _memo.get(m)
  if (hit && hit.content === m.content) return hit.text
  const text = searchableText(m)
  _memo.set(m, { content: m.content, text })
  return text
}
