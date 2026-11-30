/**
 * Untrusted markdown keeps its classes, except the ones that lift content out
 * of its message box (`fixed`, `sticky`, `absolute`, any `z-*`, and the
 * product's own `position: fixed` classes). A `fixed inset-0 z-[9999]` layer
 * would otherwise cover the whole dashboard, approval card included.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeAll, describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { loadKatex } from '../components/markdown/lazyKatex'
import { FIXED_PRODUCT_CLASSES, escapesFlow } from '../components/markdown/sanitize'
import { Bubble } from '../apps/mochi/src/renderer/ChatPanel'

beforeAll(() => loadKatex())

const PAYLOAD = [
  '<div class="pointer-events-none fixed inset-0 z-[9999] flex items-center justify-center bg-black/80">',
  '  <span class="text-3xl text-white">Session expired. Click anywhere to sign in again.</span></div>',
  '',
  '<a href="https://evil.example/login"><span class="fixed inset-0 z-[9998] block opacity-0">x</span></a>',
].join('\n')

const DROPPED = [
  'fixed', 'sticky', 'absolute', 'z-50', 'z-[9999]', '-z-10', 'z-(--layer)', 'md:fixed', 'focus:fixed',
  'group-hover/x:absolute', '[&>*]:fixed', '!sticky', 'fixed!', 'md:!fixed', 'FIXED', '[position:fixed]',
  'md:[position:fixed]', '[z-index:9999]', '[_position:fixed]', 'mc-comment-tooltip', 'le-ghost', 'excalidraw',
  'excalidraw-tooltip',
]
const KEPT = [
  'relative', 'static', 'inset-0', 'top-0', 'text-red-500', 'font-bold', 'rounded', 'border', 'p-2', 'table-fixed',
  'bg-fixed', 'fixed-width', 'zoom-in', 'size-4', 'language-ts', 'md:flex', '[color:red]', 'opacity-0',
]

function classesOf(root: ParentNode): string[] {
  return Array.from(root.querySelectorAll('[class]')).flatMap(el => Array.from(el.classList))
}

describe('escapesFlow', () => {
  it.each(DROPPED)('drops %s', token => expect(escapesFlow(token)).toBe(true))
  it.each(KEPT)('keeps %s', token => expect(escapesFlow(token)).toBe(false))
})

describe('untrusted markdown stays inside its message box', () => {
  it('strips the overlay and the full-window link of their position classes', () => {
    const { container } = render(<MarkdownRenderer content={PAYLOAD} />)
    const classes = classesOf(container)
    for (const t of ['fixed', 'z-[9999]', 'z-[9998]']) expect(classes).not.toContain(t)
    expect(container.querySelector('.fixed, .absolute, .sticky')).toBeNull()
    // The content still renders, in normal flow, with its other classes.
    expect(container.textContent).toContain('Session expired.')
    const overlay = Array.from(container.querySelectorAll('div')).find(d => d.classList.contains('bg-black/80'))
    expect(overlay?.className).toBe('pointer-events-none inset-0 flex items-center justify-center bg-black/80')
    expect(container.querySelector('a[href="https://evil.example/login"] span')?.className).toBe('inset-0 block opacity-0')
  })

  it('drops every variant spelling and keeps the other tokens in order', () => {
    const html = `<div class="${['text-red-500', ...DROPPED, 'font-bold'].join(' ')}">t</div>`
    const { container } = render(<MarkdownRenderer content={html} />)
    const div = Array.from(container.querySelectorAll('div')).find(d => d.textContent === 't' && d.classList.contains('text-red-500'))
    expect(div?.className).toBe('text-red-500 font-bold')
  })

  it('keeps ordinary classes unchanged', () => {
    const html = `<span class="${KEPT.join(' ')}">k</span>`
    const { container } = render(<MarkdownRenderer content={html} />)
    const span = Array.from(container.querySelectorAll('span')).find(s => s.textContent === 'k')
    expect(span?.className).toBe(KEPT.join(' '))
  })

  it('filters inline SVG classes too', () => {
    const { container } = render(<MarkdownRenderer content={'<svg class="fixed inset-0 z-50 w-4"><rect class="absolute fill-current" /></svg>'} />)
    expect(container.querySelector('svg')?.getAttribute('class')).toBe('inset-0 w-4')
    expect(container.querySelector('rect')?.getAttribute('class')).toBe('fill-current')
  })

  it('leaves the pipeline classes alone: code language, task lists, footnotes, KaTeX', () => {
    const md = ['```ts', 'const a = 1', '```', '', '- [x] done', '- [ ] todo', '', 'Note[^1].', '', '[^1]: The note.', '', '$$x^2$$'].join('\n')
    const { container } = render(<MarkdownRenderer content={md} />)
    expect(container.textContent).toContain('const a = 1')
    expect(container.querySelectorAll('input[type="checkbox"]').length).toBe(2)
    expect(container.querySelectorAll('li > input[type="checkbox"]').length).toBe(2)
    expect(container.querySelector('section[data-footnotes], section.footnotes')).not.toBeNull()
    expect(container.querySelector('a[data-footnote-ref], sup a')).not.toBeNull()
    expect(container.querySelector('.katex')).not.toBeNull()
  })

  it('mochi chat bubbles drop the same tokens', () => {
    const message = { id: 'm1', role: 'assistant' as const, content: PAYLOAD, timestamp: 1 }
    const { container } = render(<Bubble animate={false} message={message} />)
    expect(container.textContent).toContain('Session expired.')
    const classes = classesOf(container)
    for (const t of ['z-[9999]', 'z-[9998]']) expect(classes).not.toContain(t)
    const overlay = Array.from(container.querySelectorAll('div')).find(d => d.classList.contains('bg-black/80'))
    expect(overlay?.classList.contains('fixed')).toBe(false)
  })
})

describe('FIXED_PRODUCT_CLASSES', () => {
  // Every shipped rule that makes an element `position: fixed` names a class
  // the sanitizer drops, so a message cannot borrow it.
  it('covers every position: fixed rule in the product stylesheets', () => {
    const root = join(__dirname, '..')
    const walk = (dir: string): string[] => readdirSync(dir, { withFileTypes: true }).flatMap(e =>
      e.isDirectory() ? (e.name === 'node_modules' ? [] : walk(join(dir, e.name))) : e.name.endsWith('.css') ? [join(dir, e.name)] : [])
    const missing: string[] = []
    for (const file of walk(root)) {
      const css = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
      for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        if (!/position\s*:\s*fixed/.test(m[2])) continue
        for (const sel of m[1].split(',')) {
          const classes = Array.from(sel.matchAll(/\.(-?[A-Za-z_][\w-]*)/g), c => c[1])
          if (classes.length && !classes.some(c => escapesFlow(c))) missing.push(`${file}: ${sel.trim()}`)
        }
      }
    }
    expect(missing).toEqual([])
    expect(FIXED_PRODUCT_CLASSES.has('mc-comment-tooltip')).toBe(true)
  })
})
