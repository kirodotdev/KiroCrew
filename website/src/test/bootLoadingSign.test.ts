import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

// The shell's loading sign: what a first load shows while #root is still empty,
// instead of a dark blank page. Reads the REAL markup and stylesheet out of
// index.html, as bootFailureSurface.test.ts does for the panel.

const INDEX_PATH = path.resolve(__dirname, '..', '..', 'index.html')
const html = readFileSync(INDEX_PATH, 'utf8')

/** The shell's own style block that lays out, animates and hides the sign. */
function signCss(): string {
  const parsed = new DOMParser().parseFromString(html, 'text/html')
  const css = Array.from(parsed.querySelectorAll('style'))
    .map(style => style.textContent ?? '')
    .find(text => text.includes('#boot-loading{'))
  expect(css).toBeDefined()
  return css!
}

describe('boot loading sign', () => {
  it('sits beside #root, not inside it, so the failure panel still sees an empty root', () => {
    expect(html).toContain('<div id="root"></div>')
    const root = html.indexOf('<div id="root"></div>')
    const sign = html.indexOf('<div id="boot-loading"')
    const panel = html.indexOf('<div id="boot-failure"')
    expect(sign).toBeGreaterThan(root)
    expect(panel).toBeGreaterThan(sign)
  })

  it('shows while #root is empty and is hidden once anything is put into it', () => {
    // The shell's own #root, sign and the style rule that hides the sign, taken
    // as parsed elements in document order, so the cascade (inline style
    // included) and the sibling relation are the real ones.
    const parsed = new DOMParser().parseFromString(html, 'text/html')
    const rule = Array.from(parsed.querySelectorAll('style'))
      .find(style => style.textContent?.includes('#boot-loading'))
    const shellRoot = parsed.getElementById('root')
    const shellSign = parsed.getElementById('boot-loading')
    expect(rule).toBeDefined()
    expect(shellRoot).not.toBeNull()
    expect(shellSign).not.toBeNull()
    const inShellOrder = [rule!, shellRoot!, shellSign!].sort((a, b) =>
      a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1)
    const host = document.createElement('div')
    host.replaceChildren(...inShellOrder.map(n => document.importNode(n, true)))
    document.body.appendChild(host)
    try {
      const sign = host.querySelector<HTMLElement>('#boot-loading')!
      const root = host.querySelector<HTMLElement>('#root')!
      expect(getComputedStyle(sign).display).toBe('flex')
      root.appendChild(document.createElement('div'))
      expect(getComputedStyle(sign).display).toBe('none')
    } finally {
      host.remove()
    }
  })

  it('declares no inline display, which would outrank the hiding rule', () => {
    const start = html.indexOf('<div id="boot-loading"')
    // Without the tag there is nothing to judge, and the case would pass on nothing.
    expect(start).toBeGreaterThan(-1)
    const tag = html.slice(start, html.indexOf('>', start) + 1)
    expect(tag).not.toMatch(/display\s*:/)
  })

  it('is a status region whose text a screen reader reads', () => {
    expect(html).toContain('<div id="boot-loading" role="status"')
    const parsed = new DOMParser().parseFromString(html, 'text/html')
    expect(parsed.getElementById('boot-loading')?.textContent?.trim()).toBe('Loading')
  })

  it('fades in only after a delay, so a warm load that renders at once never flashes it', () => {
    const css = signCss()
    expect(css).toMatch(/#boot-loading\{[^}]*animation:boot-loading-in \d+ms \S+ [1-9]\d*ms both[;}]/)
    expect(css).toContain('@keyframes boot-loading-in{from{opacity:0}}')
  })

  it('spins as a CSS animation, which ends when the sign is hidden', () => {
    const css = signCss()
    expect(css).toMatch(/#boot-loading-ring\{animation:boot-loading-spin \d+ms linear infinite\}/)
    expect(css).toContain('@keyframes boot-loading-spin{to{transform:rotate(360deg)}}')
  })

  it('keeps the ring still under reduced motion', () => {
    expect(signCss()).toContain('@media (prefers-reduced-motion:reduce){#boot-loading-ring{animation:none}}')
  })
})
