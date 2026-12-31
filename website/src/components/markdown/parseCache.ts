import ReactMarkdown from 'react-markdown'
import type { ReactElement } from 'react'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/**
 * Parsed blocks, shared across mounts. The transcript is virtualized: a row
 * that scrolls out unmounts, and mounting it again used to parse every block
 * of it again, 10-34 ms for a message with big tables, in the frame the row
 * appeared. `memo` only helps within one mount.
 *
 * The key holds everything the parse reads besides the fixed plugin chains:
 * the text, the plugin switches (soft breaks, text previews and their
 * generation), the KaTeX generation for text that may hold math, the
 * autolink rule set's generation, and the UI language. `ParsedMarkdown` passes a null key for what it does not share.
 * What is stored is the element tree react-markdown returns; React elements
 * are immutable, and every plugin has finished with the tree before it is
 * built.
 *
 * Bounded by entry count and by the text it holds; the oldest entry goes first.
 */
const PARSE_CACHE_MAX_ENTRIES = 256
const PARSE_CACHE_MAX_CHARS = 250_000
const parseCache = new Map<string, ReactElement>()
let parseCacheChars = 0

/** `keep` is asked after a miss's parse whether its result may be stored. */
export function parseMarkdown(key: string | null, keep: () => boolean, options: Parameters<typeof ReactMarkdown>[0]): ReactElement {
  if (key === null) return ReactMarkdown(options)
  const hit = parseCache.get(key)
  if (hit) {
    // Most recently used goes last.
    parseCache.delete(key)
    parseCache.set(key, hit)
    return hit
  }
  const el = ReactMarkdown(options)
  if (key.length > PARSE_CACHE_MAX_CHARS || !keep()) return el
  parseCache.set(key, el)
  parseCacheChars += key.length
  while (parseCache.size > PARSE_CACHE_MAX_ENTRIES || parseCacheChars > PARSE_CACHE_MAX_CHARS) {
    const oldest = parseCache.keys().next().value as string
    parseCache.delete(oldest)
    parseCacheChars -= oldest.length
  }
  return el
}

function __resetParseCacheForTests(): void {
  parseCache.clear()
  parseCacheChars = 0
}
registerModuleStateReset(__resetParseCacheForTests)
