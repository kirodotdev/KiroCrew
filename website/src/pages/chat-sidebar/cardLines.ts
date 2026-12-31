import { useSyncExternalStore } from 'react'
import { loadChatConfig } from '../chat/ChatSettings'
import { isCardLineCount, type CardLineCount } from '../chat/cardLineCount'

/**
 * How a session card lays out its lines.
 *
 * Settings → Chat → Sessions → "Title lines" / "Preview lines". One line is the
 * default and keeps today's single-line ellipsis. More lines wrap the text and
 * cut it off with an ellipsis after the last allowed line, so a list of titles
 * that share a long prefix can still be told apart at rest.
 *
 * Settings → Chat → Sessions → "Show Agent Name on Session Cards". On (the
 * default) keeps the agent name as the card's first line. Off drops the name
 * and floats the rest of that line onto the title row (see AGENT_LINE_INLINE_CLS).
 *
 * Settings → Chat → Sessions → "Show Folder Name on Session Cards". On (the
 * default) names a filed session's folder on that same line in the flat lanes,
 * which draw no folder rows. Independent of the agent name switch.
 *
 * One snapshot is shared by every row: a sidebar can hold hundreds of cards,
 * and each one subscribing to `mc-config-changed` on its own would re-read
 * localStorage once per row on every settings change.
 */
export interface CardLines { title: CardLineCount; preview: CardLineCount; agent: boolean; folder: boolean }

let snapshot: CardLines | null = null
const listeners = new Set<() => void>()

function read(): CardLines {
  const cfg = loadChatConfig()
  const one = (v: unknown): CardLineCount => (isCardLineCount(v) ? v : 1)
  return { title: one(cfg.sessionTitleLines), preview: one(cfg.sessionPreviewLines), agent: cfg.showAgentNameOnCards !== false, folder: cfg.showFolderNameOnCards !== false }
}

function onConfigChanged() {
  const next = read()
  if (snapshot && next.title === snapshot.title && next.preview === snapshot.preview && next.agent === snapshot.agent && next.folder === snapshot.folder) return
  snapshot = next
  for (const l of listeners) l()
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) {
    window.addEventListener('mc-config-changed', onConfigChanged)
    // A change that landed between the first render and this subscribe had no
    // listener to hear it.
    onConfigChanged()
  }
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
    if (listeners.size === 0) {
      window.removeEventListener('mc-config-changed', onConfigChanged)
      snapshot = null
    }
  }
}

function getSnapshot(): CardLines {
  if (!snapshot) snapshot = read()
  return snapshot
}

export function useSessionCardLines(): CardLines {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
}

/** Literal class names, so Tailwind's scanner emits every one of them. */
const CLAMP: Record<CardLineCount, string> = {
  1: 'truncate',
  2: 'line-clamp-2 break-words',
  3: 'line-clamp-3 break-words',
}

/** The text-overflow class for a card line allowed `n` lines. */
export function cardLineClass(n: CardLineCount): string {
  return CLAMP[n]
}

/**
 * The agent line's extra classes once its agent name is hidden: what is left
 * (the timestamp, tags, channel and state markers) floats to the right edge of
 * the title row instead of taking a row of its own. The title is an
 * `overflow-hidden` block (`truncate` or `line-clamp-*`), so it starts a block
 * formatting context and sits beside the float rather than running under it.
 * `mt-1` centres the 12px meta line in the title's 20px line box.
 *
 * The float takes its own width, up to the whole row, so nothing on it is cut
 * to fit the title. The title keeps at least half the row (AGENT_LINE_TITLE_CLS):
 * when the rest of the line needs more, the title does not fit beside the float
 * and is placed under it, and the line keeps its own row. If the line is wider
 * than the whole row, its items give way in order: the text items (creator name,
 * "answered by", slot tags, the search folder label) first, by their own
 * `min-w-0 truncate` (every item carries a huge shrink weight); then
 * the participant chip group (`data-participant-chips`), weight 1, which wraps
 * inside a one-chip-high clipped box, so whole chips drop from its end ("+N"
 * first) and its first chip always stays; nothing else can shrink below its
 * width, so no chip or marker is cut mid-glyph. The time group stays whole unless
 * the markers, one chip, the time and their gaps are wider than the row, when the
 * line's end is cut as it is with the name shown. SessionRow applies both only
 * to a row whose line has nothing that must keep its width (see `agentLineInline`).
 */
export const AGENT_LINE_INLINE_CLS = 'float-right ml-2 mt-1 max-w-full [&>*]:shrink-[100000] [&>*]:data-participant-chips:shrink [&>*]:data-participant-chips:flex-wrap [&>*]:data-participant-chips:h-3 [&>*]:data-participant-chips:overflow-clip'

/** The title's share beside the floated agent line (see AGENT_LINE_INLINE_CLS). */
export const AGENT_LINE_TITLE_CLS = 'min-w-[50%]'

/**
 * The agent line's classes whenever its agent name is hidden: the items after
 * the name each open with a ` · ` separator (`data-meta-sep`), so the one that
 * now renders first would start the line with a separator that follows nothing.
 * This hides that first item's separator, whether it sits on the item itself or
 * on its first child (the slot-tag group wraps each tag in a span).
 */
export const AGENT_HIDDEN_LINE_CLS = '[&>:first-child>*]:data-meta-sep:hidden [&>:first-child>:first-child>*]:data-meta-sep:hidden'
