/* Keeps link URLs from a rich-text paste. A <textarea> inserts only the
   clipboard's text/plain copy, and an email or web page puts its link targets
   only in the text/html copy, so a paste would drop them. `keepPastedLinks`
   writes each link's text in the plain copy as a markdown `[text](url)` and
   leaves every other character as the plain copy has it. The HTML is parsed
   with DOMParser into a detached document and never reaches the live DOM. */

import { TERMINAL_DRAFT } from '../../components/composerCodePaste'
import { linkSlots, type WrittenLink } from './pasteLinkContext'

const KEPT_SCHEME = /^(?:https?|mailto):/i
const SPACE_RUN = /[\s\u00a0]+/g
const SPACE = /[\s\u00a0]/
// Elements the plain copy separates with a line break; their text runs into
// neighbouring element text in the HTML document otherwise.
const LINE_ENDING = ['br', 'p', 'div', 'li', 'tr', 'td', 'th', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'pre'].join(', ')
// Parsing runs on the main thread during the paste event; past this size, in
// either copy, the paste keeps its plain text, as a paste with no HTML does.
const MAX_HTML_CHARS = 500_000
// Each link's text is searched across both copies, so the work grows with the
// link count times the text length; past this budget the paste keeps its
// plain text. A 100-link page of 100,000 characters spends 20,000,000.
const MAX_SCAN_CHARS = 200_000_000
// A longer link text is left plain, which keeps each search short.
const MAX_LINK_TEXT_CHARS = 2_000
// A link text that occurs more often than this is too common to place, so it
// is left plain; the cap also bounds the counting.
const MAX_OCCURRENCES = 1_000

interface PastedLink {
  text: string
  /** The target as the page wrote it, which the plain copy may print. */
  href: string
  /** The target as the browser opens it, written into the markdown link. */
  url: string
  /** Offsets of the link's text in `PastedHtml.text`. */
  start: number
  end: number
}

interface PastedHtml {
  /** The document's text nodes joined in order. */
  text: string
  links: PastedLink[]
}

function normalizeSpaces(text: string): string {
  return text.replace(SPACE_RUN, ' ').trim()
}

/** An http(s) URL in the form the browser opens (WHATWG URL serialization: a
 *  backslash read as `/`, tabs and line breaks dropped), so the markdown
 *  target names the same host the page linked; null when it does not parse. */
function canonicalUrl(url: string): string | null {
  if (!/^https?:/i.test(url)) return url
  try {
    return new URL(url).href
  } catch {
    return null
  }
}

/** True when the link text already is its URL, letter for letter: the URL,
 *  or the URL without its `http(s)://`, its final `/` or both (`x.com` for
 *  `https://x.com/`), or a `mailto:` address with no query without its scheme.
 *  A final `/` inside a query or fragment is data, so there it counts. Any
 *  other difference rewrites the link, which at worst repeats a URL. */
function textIsUrl(text: string, url: string): boolean {
  if (/^mailto:/i.test(url)) return text === url || (!url.includes('?') && text === url.slice('mailto:'.length))
  const forms = [url, url.replace(/^https?:\/\//i, '')]
  if (!/[?#]/.test(url)) forms.push(...forms.map((form) => form.replace(/\/$/, '')))
  return forms.includes(text)
}

function parsePastedHtml(html: string): PastedHtml {
  if (typeof DOMParser === 'undefined') return { text: '', links: [] }
  const doc = new DOMParser().parseFromString(html, 'text/html')
  for (const el of Array.from(doc.body.querySelectorAll(LINE_ENDING))) {
    if (el.tagName !== 'BR') el.prepend('\n')
    el.append('\n')
  }
  const offsets = new Map<Node, number>()
  let text = ''
  const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT)
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    offsets.set(node, text.length)
    text += node.nodeValue ?? ''
  }
  const links: PastedLink[] = []
  for (const anchor of Array.from(doc.body.querySelectorAll('a[href]'))) {
    const href = (anchor.getAttribute('href') ?? '').trim()
    const label = normalizeSpaces(anchor.textContent ?? '')
    if (!label || label.length > MAX_LINK_TEXT_CHARS || !KEPT_SCHEME.test(href)) continue
    const url = canonicalUrl(href)
    if (url === null) continue
    // A bare URL the source auto-linked already carries its target, in the
    // page's spelling or the browser's.
    if (textIsUrl(label, href) || textIsUrl(label, url)) continue
    const first = doc.createTreeWalker(anchor, NodeFilter.SHOW_TEXT).nextNode()
    const start = first ? offsets.get(first) : undefined
    if (start === undefined) continue
    links.push({ text: label, href, url, start, end: start + (anchor.textContent ?? '').length })
  }
  return { text, links }
}

/** A text with each whitespace run (line breaks, nbsp) collapsed to one
 *  space, and the offset in the source text of each of its characters, since
 *  the two copies break lines differently. */
interface Collapsed {
  text: string
  source: number[]
}

function collapseSpaces(text: string): Collapsed {
  const chars: string[] = []
  const source: number[] = []
  let afterSpace = false
  for (let i = 0; i < text.length; i++) {
    const space = SPACE.test(text[i])
    if (space && afterSpace) continue
    chars.push(space ? ' ' : text[i])
    source.push(i)
    afterSpace = space
  }
  return { text: chars.join(''), source }
}

/** The collapsed offset of source offset `at`: the first collapsed character
 *  that comes from `at` or later. */
function collapsedOffset(collapsed: Collapsed, at: number): number {
  let lo = 0
  let hi = collapsed.source.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (collapsed.source[mid] < at) lo = mid + 1
    else hi = mid
  }
  return lo
}

/** Counts the occurrences of `needle` in `text` that start in [`from`,
 *  `until`), overlapping ones included (`ana` occurs twice in `banana`), up to
 *  `MAX_OCCURRENCES + 1`. */
function countOccurrences(text: string, needle: string, from = 0, until = text.length): number {
  let count = 0
  for (let at = text.indexOf(needle, from); at !== -1 && at < until && count <= MAX_OCCURRENCES; at = text.indexOf(needle, at + 1)) {
    count++
  }
  return count
}

/** The start of the `nth` (0-based) occurrence of `needle` in `text` from
 *  `from`, counting overlapping ones as `countOccurrences` does, or -1. */
function nthOccurrence(text: string, needle: string, from: number, nth: number): number {
  let at = text.indexOf(needle, from)
  for (let i = 0; at !== -1 && i < nth; i++) at = text.indexOf(needle, at + 1)
  return at
}

const CHARACTER_REFERENCE = /&(?=[A-Za-z][A-Za-z0-9]*;|#\d+;|#[xX][0-9a-fA-F]+;)/g

function percentEncode(char: string): string {
  return Array.from(new TextEncoder().encode(char), (byte) => `%${byte.toString(16).toUpperCase().padStart(2, '0')}`).join('')
}

/** The URL as a markdown link target. A browser drops a tab or newline inside
 *  an href (WHATWG URL parsing), so those go; any other whitespace or control
 *  character is percent-encoded, so the target cannot end the link or start a
 *  line of its own. A backslash and the parentheses are escaped with a
 *  backslash, and so are an `&` that starts a character reference (markdown
 *  would decode `&copy;` to `©`) and a `|` (a GFM table would end its cell
 *  there). Markdown decodes each escape back, so the link's href is the URL
 *  itself, since a server can read `%28` differently from `(`. The backslash
 *  is escaped first, so the escapes added after it are not doubled. */
function markdownTarget(url: string): string {
  return url
    .replace(/[\t\n\r]/g, '')
    .replace(/[\s\u0000-\u001f\u007f-\u009f]/g, percentEncode)
    .replace(/[\\()]/g, '\\$&')
    .replace(CHARACTER_REFERENCE, '\\$&')
    .replace(/\|/g, '\\|')
}

function markdownLink(text: string, url: string): string {
  const label = normalizeSpaces(text).replace(/[[\]\\]/g, '\\$&')
  return `[${label}](${markdownTarget(url)})`
}

/** True when the plain copy already prints the URL right after the link text,
 *  as `text <url>` or `text (url)`, spaces before it allowed. */
function urlFollows(plain: string, at: number, url: string): boolean {
  let open = at
  while (open < plain.length && SPACE.test(plain[open])) open++
  const close = plain[open] === '<' ? '>' : plain[open] === '(' ? ')' : null
  return close !== null && plain.startsWith(url + close, open + 1)
}

// A reference definition line, `[label]: url`.
const LINK_DEFINITION = /^ {0,3}\[[^\]\n]+\]:/m

/** True when the plain copy already is markdown with links, as Kiro Crew's
 *  Copy as rich text writes it: an inline link `](`, a reference link `][`,
 *  or a reference definition. */
function holdsMarkdownLinks(plain: string): boolean {
  return plain.includes('](') || plain.includes('][') || LINK_DEFINITION.test(plain)
}

/** Returns `plain` with each http(s) or mailto link from `html` written as a
 *  markdown link, or `plain` unchanged when it already holds markdown links
 *  or either copy is over `MAX_HTML_CHARS`. Both texts are searched with whitespace runs collapsed. A
 *  link's text recurs in the plain copy as often as in the HTML text before
 *  it, so the match skips that many occurrences after the previous link. A
 *  link right after `!` or a backslash stays text: `![` is an image and `\[`
 *  a literal bracket. A link whose text is not found is left out, and so is one
 *  whose text occurs a different number of times in the two copies (text the
 *  plain copy hides, such as an email preheader), since its occurrence there
 *  cannot be told apart. When `allowed` is given, a link is written only when
 *  it accepts the link text's offsets in `plain`. */
export function keepPastedLinks(plain: string, html: string, allowed?: (start: number, end: number) => boolean): string {
  return rewriteLinks(plain, html, allowed).text
}

function rewriteLinks(
  plain: string,
  html: string,
  allowed?: (start: number, end: number) => boolean,
): { text: string; written: WrittenLink[] } {
  const unchanged = { text: plain, written: [] }
  if (!plain || !html || html.length > MAX_HTML_CHARS || plain.length > MAX_HTML_CHARS) return unchanged
  if (!/<a[\s>]/i.test(html) || holdsMarkdownLinks(plain)) return unchanged
  const pasted = parsePastedHtml(html)
  if (pasted.links.length * (pasted.text.length + plain.length) > MAX_SCAN_CHARS) return unchanged
  const page = collapseSpaces(pasted.text)
  const copy = collapseSpaces(plain)
  let out = ''
  const written: WrittenLink[] = []
  let cursor = 0 // in `plain`
  let copyCursor = 0 // in `copy.text`
  let pageCursor = 0 // in `page.text`
  const placeable = new Map<string, boolean>()
  for (const link of pasted.links) {
    const linkStart = collapsedOffset(page, link.start)
    if (linkStart < pageCursor) continue // nested in the previous link
    if (!placeable.has(link.text)) {
      const count = countOccurrences(page.text, link.text)
      placeable.set(link.text, count <= MAX_OCCURRENCES && count === countOccurrences(copy.text, link.text))
    }
    if (!placeable.get(link.text)) continue
    const earlier = countOccurrences(page.text, link.text, pageCursor, linkStart)
    const at = nthOccurrence(copy.text, link.text, copyCursor, earlier)
    if (at === -1) continue
    const start = copy.source[at]
    const end = copy.source[at + link.text.length - 1] + 1
    const before = start > 0 ? plain[start - 1] : ''
    if (
      before !== '!' && before !== '\\'
      && !urlFollows(plain, end, link.href) && !urlFollows(plain, end, link.url)
      && (allowed === undefined || allowed(start, end))
    ) {
      const markdown = markdownLink(plain.slice(start, end), link.url)
      out += plain.slice(cursor, start) + markdown
      written.push({ start, end, length: markdown.length })
      cursor = end
    }
    copyCursor = at + link.text.length
    pageCursor = collapsedOffset(page, link.end)
  }
  return { text: out + plain.slice(cursor), written }
}

/** `keepPastedLinks` for a paste between `draftBeforeCaret` and
 *  `draftAfterCaret` (chips expanded, as the draft is sent, and the selection
 *  left out). A resulting `! ` shell command is not markdown, so the paste
 *  keeps its plain text. Otherwise `linkSlots` parses the draft to say where
 *  a link may go and checks the rewritten draft; when it cannot, the paste
 *  keeps its plain text. */
export function keepPastedLinksInDraft(plain: string, html: string, draftBeforeCaret: string, draftAfterCaret = ''): string {
  if (!html || !/<a[\s>]/i.test(html) || TERMINAL_DRAFT.test(draftBeforeCaret + plain)) return plain
  const slots = linkSlots(draftBeforeCaret, plain, draftAfterCaret)
  if (slots === null) return plain
  const { text, written } = rewriteLinks(plain, html, slots.allowed)
  return slots.rewriteHolds(text, written) ? text : plain
}
