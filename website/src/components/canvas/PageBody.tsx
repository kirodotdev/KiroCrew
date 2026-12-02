/**
 * A page: a card on the board that holds a short document, written in a small
 * markdown subset: `#`, `##` and `###` headings, `-` and `1.` lists, `- [ ]` and
 * `- [x]` to-dos, `|` tables, `**bold**`, `` `code` `` and `[label](https://...)`
 * links. Anything else is a paragraph. It is parsed here into elements, never
 * set as HTML, so a page cannot carry markup of its own.
 */

import type { CSSProperties, ReactNode } from 'react'

export type PageBlock =
  | { type: 'h1' | 'h2' | 'h3' | 'p'; text: string }
  | { type: 'li'; text: string; ordered: boolean; index: number }
  | { type: 'todo'; text: string; done: boolean }
  | { type: 'table'; rows: string[][] }
  | { type: 'gap' }

/** The page's text as blocks, one per line except a table, which takes its run of `|` lines. */
export function pageBlocks(text: string): PageBlock[] {
  const out: PageBlock[] = []
  const lines = text.split('\n')
  let ordered = 0
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trimEnd()
    const t = line.trim()
    if (t.startsWith('|')) {
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        const cells = lines[i].trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim())
        // The separator row under a header (`|---|:--:|`) only marks the header.
        if (!cells.every(c => /^:?-{2,}:?$/.test(c))) rows.push(cells)
        i++
      }
      i--
      out.push({ type: 'table', rows })
      ordered = 0
      continue
    }
    const todo = /^[-*] \[( |x|X)\] (.*)$/.exec(t)
    const bullet = /^[-*] (.*)$/.exec(t)
    const numbered = /^(\d+)[.)] (.*)$/.exec(t)
    if (!t) out.push({ type: 'gap' })
    else if (t.startsWith('### ')) out.push({ type: 'h3', text: t.slice(4) })
    else if (t.startsWith('## ')) out.push({ type: 'h2', text: t.slice(3) })
    else if (t.startsWith('# ')) out.push({ type: 'h1', text: t.slice(2) })
    else if (todo) out.push({ type: 'todo', text: todo[2], done: todo[1] !== ' ' })
    else if (bullet) out.push({ type: 'li', text: bullet[1], ordered: false, index: 0 })
    else if (numbered) out.push({ type: 'li', text: numbered[2], ordered: true, index: ++ordered })
    else out.push({ type: 'p', text: t })
    if (!numbered) ordered = 0
  }
  return out
}

/** `**bold**`, `` `code` `` and `[label](url)` within a line; everything else is text. */
export function pageInline(text: string): ReactNode[] {
  const out: ReactNode[] = []
  const re = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g
  let at = 0
  let m: RegExpExecArray | null
  let k = 0
  while ((m = re.exec(text))) {
    if (m.index > at) out.push(text.slice(at, m.index))
    if (m[1] !== undefined) out.push(<strong key={k++}>{m[1]}</strong>)
    else if (m[2] !== undefined) out.push(<code key={k++} style={CODE}>{m[2]}</code>)
    else out.push(
      <a key={k++} href={m[4]} target="_blank" rel="noopener noreferrer" style={{ color: 'inherit', textDecoration: 'underline' }}
        onPointerDown={e => e.stopPropagation()}>{m[3]}</a>,
    )
    at = m.index + m[0].length
  }
  if (at < text.length) out.push(text.slice(at))
  return out
}

const CODE: CSSProperties = { fontFamily: 'ui-monospace, Menlo, monospace', fontSize: '0.9em', padding: '0 3px', borderRadius: 3, background: 'rgba(31,35,40,.08)' }

/** Text sizes inside a page, in canvas units. The board's sizing (canvas_diagram.page_size) uses the same. */
export const PAGE_TYPE = { h1: 20, h2: 15, h3: 13, body: 12, pad: 14 } as const

export default function PageBody({ text, ink }: { text: string; ink: string }) {
  const blocks = pageBlocks(text)
  return (
    <div data-testid="canvas-page" style={{ position: 'relative', zIndex: 1, width: '100%', height: '100%', overflow: 'hidden', padding: PAGE_TYPE.pad, color: ink, fontSize: PAGE_TYPE.body, lineHeight: 1.4, textAlign: 'left' }}>
      {blocks.map((b, i) => {
        switch (b.type) {
          case 'h1': return <div key={i} style={{ fontSize: PAGE_TYPE.h1, fontWeight: 700, lineHeight: 1.25, margin: i ? '10px 0 4px' : '0 0 4px' }}>{pageInline(b.text)}</div>
          case 'h2': return <div key={i} style={{ fontSize: PAGE_TYPE.h2, fontWeight: 700, lineHeight: 1.3, margin: i ? '8px 0 3px' : '0 0 3px' }}>{pageInline(b.text)}</div>
          case 'h3': return <div key={i} style={{ fontSize: PAGE_TYPE.h3, fontWeight: 700, margin: i ? '6px 0 2px' : '0 0 2px' }}>{pageInline(b.text)}</div>
          case 'p': return <div key={i} style={{ margin: '2px 0' }}>{pageInline(b.text)}</div>
          case 'gap': return <div key={i} style={{ height: 4 }} />
          case 'li': return (
            <div key={i} style={{ display: 'flex', gap: 6, margin: '2px 0' }}>
              <span style={{ flex: '0 0 auto', minWidth: 12, opacity: 0.6 }}>{b.ordered ? `${b.index}.` : '•'}</span>
              <span>{pageInline(b.text)}</span>
            </div>
          )
          case 'todo': return (
            <div key={i} style={{ display: 'flex', gap: 6, margin: '2px 0', opacity: b.done ? 0.55 : 1 }}>
              <span aria-hidden style={{ flex: '0 0 auto', width: 11, height: 11, marginTop: 3, borderRadius: 2, border: '1.5px solid currentColor', textAlign: 'center', fontSize: 9, lineHeight: '9px' }}>{b.done ? '✓' : ''}</span>
              <span style={{ textDecoration: b.done ? 'line-through' : undefined }}>{pageInline(b.text)}</span>
            </div>
          )
          case 'table': return (
            <table key={i} style={{ width: '100%', borderCollapse: 'collapse', margin: '4px 0', fontSize: PAGE_TYPE.body - 1 }}>
              <tbody>
                {b.rows.map((row, r) => (
                  <tr key={r} style={{ borderBottom: '1px solid rgba(31,35,40,.15)' }}>
                    {row.map((cell, c) => {
                      const Cell = r === 0 ? 'th' : 'td'
                      return <Cell key={c} style={{ textAlign: 'left', padding: '3px 5px', fontWeight: r === 0 ? 700 : 400, verticalAlign: 'top' }}>{pageInline(cell)}</Cell>
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          )
        }
      })}
    </div>
  )
}
