/**
 * A decision card's page, drawn from an allow-list only.
 *
 * The page is HTML a Bot stored. It is parsed by `DOMParser`, whose document has
 * no browsing context, so nothing in it loads or runs. Every node of the parsed
 * page is drawn by node type with one default: a text node is its text, and only
 * these elements become elements: paragraphs, line breaks, bold and italic, lists,
 * headings (as bold lines), inline code and code blocks, and links (their text,
 * then their address as text, not clickable). Any other node (an element, a
 * comment, a processing instruction, a doctype, CDATA), wherever it sits, shows
 * as its serialized source. No branch draws nothing. No plugin, lazy import,
 * hover handler or request.
 *
 * Two shapes are drawn larger. An `<h4>` that is short and holds a digit is the card's one
 * big number. A `<pre>` that holds only a `- old` line and a `+ new` line is the two texts
 * one above the other, what differs marked; the labels stand for the two signs. A sentence
 * is in the card's own type; `<pre><code>` says the text is code. A list is always neutral:
 * bold or italic at the start of an item says nothing about passed or failed, so only the
 * card's `chart` draws that.
 */
import { isValidElement, type ReactNode } from 'react'

const sameTag: Readonly<Record<string, 'p' | 'strong' | 'em' | 'li' | 'code'>> = {
  P: 'p', B: 'strong', STRONG: 'strong', I: 'em', EM: 'em', LI: 'li', CODE: 'code',
}
const heading = /^H[1-6]$/
/** The widest `<h4>` drawn as a big number, in units (a wide character counts 2). */
const NUMBER_MAX = 24

const isWide = (c: string) => /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\uff00-\uff60]/u.test(c)
export const width = (s: string) => [...s].reduce((n, c) => n + (isWide(c) ? 2 : 1), 0)

export interface ChangeLabels { before: string; after: string }
/** How a page is drawn. *quiet*: its paragraphs only add to a picture or to the answers. */
interface Look extends ChangeLabels { quiet?: boolean }

/** The part of *a* and *b* that differs, as [start, end in a, end in b], in whole words. */
function changed(a: readonly string[], b: readonly string[]): [number, number, number] {
  let s = 0
  while (s < a.length && s < b.length && a[s] === b[s]) s += 1
  let e = 0
  while (e < a.length - s && e < b.length - s && a[a.length - 1 - e] === b[b.length - 1 - e]) e += 1
  const inWord = (c?: string) => !!c && !isWide(c) && /[\p{L}\p{M}\p{N}_.]/u.test(c)
  while (s > 0 && inWord(a[s - 1]) && (inWord(a[s]) || inWord(b[s]))) s -= 1
  while (e > 0 && inWord(a[a.length - e]) && (inWord(a[a.length - e - 1]) || inWord(b[b.length - e - 1]))) e -= 1
  return [s, a.length - e, b.length - e]
}

/** Whether *n* is more than the space or new line between two tags. */
const says = (n: Node) => n.nodeType !== Node.TEXT_NODE || !!n.textContent?.trim()

/** A `<pre>` of one `- old` line and one `+ new` line, as two boxes; null for any other. */
function change(el: Element, key: number, labels: ChangeLabels): ReactNode {
  const only = Array.from(el.childNodes).filter(says).length === 1 && el.firstElementChild?.tagName === 'CODE' ? el.firstElementChild : null
  const holder = only ?? el
  if (Array.from(holder.childNodes).some(n => n.nodeType !== Node.TEXT_NODE)) return null
  // Trimmed first: a pattern that also skips the space at the end takes N² steps on a long run of it.
  // The space is part of the mark: "-5" over "+5" are two readings with their signs.
  const m = /^- (\S[^\n]*)\n\+ (\S[^\n]*)$/.exec((holder.textContent ?? '').trim())
  if (!m) return null
  const old = [...m[1]], now = [...m[2]]
  const [s, oldEnd, nowEnd] = changed(old, now)
  const box = (label: string, text: string[], end: number, tone: string) => (
    <div className="rounded-[10px] border border-border bg-card px-3 py-2 min-w-0">
      <div className="text-[12px] text-muted">{label}</div>
      <div className={`mt-0.5 leading-[1.5] whitespace-pre-wrap break-words text-text ${only ? 'font-mono text-[12px]' : 'text-[13px]'}`}>
        {text.slice(0, s).join('')}
        {end > s && <span data-changed="" className={`rounded-[4px] px-[3px] font-semibold ${tone}`}>{text.slice(s, end).join('')}</span>}
        {text.slice(end).join('')}
      </div>
    </div>
  )
  return (
    <div key={key} className="my-2 grid gap-2">
      {box(labels.before, old, oldEnd, 'bg-danger-subtle')}
      {box(labels.after, now, nowEnd, 'bg-ok-subtle')}
    </div>
  )
}

/** The page's last line when it says when its Bot checked it ("Checked 22:40"): short, with a clock time. */
const saysWhen = (el: Element) => el.parentElement?.tagName === 'BODY' && !el.nextElementSibling && /\d:\d\d/.test(el.textContent ?? '') && width(el.textContent ?? '') <= 40
/** The widest such line that fits beside the Bot's name at the top of the card. */
const TIME_MAX = 24
/** Whether *el* is that line and goes to the card's top: never the only thing the evidence holds, nor a link, whose address stands in the page alone. */
const goesUp = (el: Element, beside: boolean) => saysWhen(el) && !el.querySelector('a') && el.tagName !== 'A' && width(el.textContent ?? '') <= TIME_MAX && (beside || !!el.previousElementSibling)

const parse = (html: string) => new DOMParser().parseFromString(html, 'text/html')

/** The words that say when the Bot checked, when they stand at the card's top. *beside*: the card shows more than its page. */
export function checkedLine(html: string, beside: boolean): string | undefined {
  const last = parse(html).body.lastElementChild
  return last && goesUp(last, beside) ? last.textContent?.trim().replace(/[.。]$/, '') : undefined
}

/** A list's own numbers stay: an answer may name one of its steps. Read as a browser reads them, up to the largest it counts with. */
const whole = (el: Element, name: string) => {
  const said = parseInt(el.getAttribute(name) ?? '', 10)
  return Math.abs(said) < 2 ** 31 ? said : undefined
}
const MARKS: Readonly<Record<string, string | undefined>> = { a: 'lower-alpha', A: 'upper-alpha', i: 'lower-roman', I: 'upper-roman' }

/** An allow-listed element drawn with its children, or null when `el` is not on the list. */
function allowed(el: Element, key: number, labels: Look): ReactNode {
  const kids = Array.from(el.childNodes, (n, i) => draw(n, i, labels))
  const Tag = sameTag[el.tagName]
  // Spaces inside code can matter (`LIKE 'A  B%'`), so code keeps them wherever it stands.
  if (Tag === 'code') return <code key={key} className="whitespace-pre-wrap">{kids}</code>
  if (Tag === 'li') return <li key={key} value={whole(el, 'value')}>{kids}</li>
  if (Tag) return <Tag key={key} className={Tag === 'p' ? `my-1.5 ${labels.quiet ? 'text-[12px] text-pretty text-muted' : saysWhen(el) ? 'text-muted' : 'text-text'}` : undefined}>{kids}</Tag>
  if (el.tagName === 'BR') return <br key={key} />
  if (el.tagName === 'UL') return <ul key={key} className="list-disc pl-5 my-1">{kids}</ul>
  if (el.tagName === 'OL') return <ol key={key} start={whole(el, 'start')} reversed={el.hasAttribute('reversed') || undefined} style={{ listStyleType: MARKS[el.getAttribute('type') ?? ''] }} className="list-decimal pl-5 my-1">{kids}</ol>
  const words = el.textContent ?? ''
  if (el.tagName === 'H4' && /\p{N}/u.test(words) && width(words) <= NUMBER_MAX) return <p key={key} data-number="" className="text-[28px] leading-[1.15] font-bold tracking-[-0.01em] text-text-strong break-words [&+p]:mt-0.5 [&+p]:mb-2">{kids}</p>
  if (heading.test(el.tagName)) return <p key={key} className="my-1"><strong>{kids}</strong></p>
  const pair = el.tagName === 'PRE' ? change(el, key, labels) : null
  if (pair) return pair
  if (el.tagName === 'PRE') return <pre key={key} className="whitespace-pre-wrap break-words font-mono text-[12px] my-2 p-2 rounded-md border border-border bg-bg-elevated">{kids}</pre>
  if (el.tagName === 'A') return <span key={key}>{kids}{el.hasAttribute('href') ? ` (${el.getAttribute('href')})` : ''}</span>
  return null
}

function draw(node: Node, key: number, labels: Look): ReactNode {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent
  const drawn = node.nodeType === Node.ELEMENT_NODE ? allowed(node as Element, key, labels) : null
  if (drawn !== null) return drawn
  // The one default: anything else, as its serialized source.
  const source = node.nodeType === Node.ELEMENT_NODE ? (node as Element).outerHTML : new XMLSerializer().serializeToString(node)
  return <span key={key} className="font-mono text-[12px] whitespace-pre-wrap break-all">{source}</span>
}

/** *timeUp*: the line saying when it was checked is drawn at the card's top, not here (`checkedLine`).
 *  *chart* (the card's picture) stands under a big number that opens the page and its caption, else first. */
export function CardPageText({ html, labels, chart, timeUp = false }: { html: string; labels: Look; chart?: ReactNode; timeUp?: boolean }) {
  const doc = parse(html)
  if (timeUp) doc.body.lastElementChild?.remove()
  // Every node the parser made of the page, in order: a doctype or comment before or after
  // the root, what it put in the head (a leading `<style>`, `<script>`, `<title>`), the body,
  // and a comment it put under `<html>` after the body (one written after `</body>`).
  // `<head>` and `<body>` are the parser's own wrappers (an open refuses them as input): only
  // their children are drawn. Anything else under the document or `<html>` goes to `draw`.
  const unwrap = (n: Node): Node[] => (n.nodeName === 'HEAD' || n.nodeName === 'BODY' ? [...n.childNodes] : [n])
  const nodes = Array.from(doc.childNodes).flatMap(n => (n === doc.documentElement ? [...n.childNodes].flatMap(unwrap) : [n]))
  const drawn = nodes.map((n, i) => draw(n, i, labels))
  if (!chart) return <>{drawn}</>
  const [first, second] = nodes.flatMap((n, i) => (says(n) ? [i] : []))
  const opening = drawn[first]
  const number = isValidElement<{ 'data-number'?: string }>(opening) && opening.props['data-number'] === ''
  const at = !number ? 0 : (nodes[second]?.nodeName === 'P' ? second : first) + 1
  return <>{drawn.slice(0, at)}{chart}{drawn.slice(at)}</>
}
