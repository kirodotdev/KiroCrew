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
 */
import type { ReactNode } from 'react'

const sameTag: Readonly<Record<string, 'p' | 'strong' | 'em' | 'li' | 'code'>> = {
  P: 'p', B: 'strong', STRONG: 'strong', I: 'em', EM: 'em', LI: 'li', CODE: 'code',
}
const heading = /^H[1-6]$/

/** An allow-listed element drawn with its children, or null when `el` is not on the list. */
function allowed(el: Element, key: number): ReactNode {
  const kids = Array.from(el.childNodes, draw)
  const Tag = sameTag[el.tagName]
  if (Tag) return <Tag key={key} className={Tag === 'p' ? 'my-1' : undefined}>{kids}</Tag>
  if (el.tagName === 'BR') return <br key={key} />
  if (el.tagName === 'UL') return <ul key={key} className="list-disc pl-5 my-1">{kids}</ul>
  if (el.tagName === 'OL') return <ol key={key} className="list-decimal pl-5 my-1">{kids}</ol>
  if (heading.test(el.tagName)) return <p key={key} className="my-1"><strong>{kids}</strong></p>
  if (el.tagName === 'PRE') return <pre key={key} className="whitespace-pre-wrap break-words font-mono text-[12px] my-2 p-2 rounded-md border border-border bg-bg-elevated">{kids}</pre>
  if (el.tagName === 'A') return <span key={key}>{kids}{el.hasAttribute('href') ? ` (${el.getAttribute('href')})` : ''}</span>
  return null
}

function draw(node: Node, key: number): ReactNode {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent
  const drawn = node.nodeType === Node.ELEMENT_NODE ? allowed(node as Element, key) : null
  if (drawn !== null) return drawn
  // The one default: anything else, as its serialized source.
  const source = node.nodeType === Node.ELEMENT_NODE ? (node as Element).outerHTML : new XMLSerializer().serializeToString(node)
  return <span key={key} className="font-mono text-[12px] break-all">{source}</span>
}

export function CardPageText({ html }: { html: string }) {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  // Every node the parser made of the page, in order: a doctype or comment before or after
  // the root, what it put in the head (a leading `<style>`, `<script>`, `<title>`), the body,
  // and a comment it put under `<html>` after the body (one written after `</body>`).
  // `<head>` and `<body>` are the parser's own wrappers (an open refuses them as input): only
  // their children are drawn. Anything else under the document or `<html>` goes to `draw`.
  const unwrap = (n: Node): Node[] => (n.nodeName === 'HEAD' || n.nodeName === 'BODY' ? [...n.childNodes] : [n])
  const nodes = Array.from(doc.childNodes).flatMap(n => (n === doc.documentElement ? [...n.childNodes].flatMap(unwrap) : [n]))
  return <>{nodes.map(draw)}</>
}
