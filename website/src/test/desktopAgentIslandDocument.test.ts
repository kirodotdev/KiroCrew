import { readFileSync } from 'node:fs'
import path from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'
import { DESKTOP_AGENT_PANEL_PATH, PERMISSION_GUIDE_PATH } from '../lib/framedWindow'
import { ISLAND_DOCUMENT_ATTR } from '../pages/desktop-agent/useIslandWindow'

// The desktop agent's panel window is transparent, so its document must paint
// nothing from the first frame: index.html marks it before the body exists and
// holds the rule the mark selects. A mark set only when the page mounts first
// paints the body's background, then fades it out over the body's transition.
// Reads the REAL index.html, with Vite's %BASE_URL% as the stock build has it.

const INDEX_PATH = path.resolve(__dirname, '..', '..', 'index.html')
const html = readFileSync(INDEX_PATH, 'utf8').split('%BASE_URL%').join('/')
const parsed = new DOMParser().parseFromString(html, 'text/html')

function islandScript(): HTMLScriptElement {
  const script = Array.from(parsed.querySelectorAll('script')).find(s => s.textContent?.includes(ISLAND_DOCUMENT_ATTR))
  expect(script).toBeDefined()
  return script!
}

function islandStyle(): HTMLStyleElement {
  const style = Array.from(parsed.querySelectorAll('style')).find(s => s.textContent?.includes(`[${ISLAND_DOCUMENT_ATTR}]`))
  expect(style).toBeDefined()
  return style!
}

/** Runs the shell's script as the browser would, at *pathname*. */
function runAt(pathname: string) {
  window.history.replaceState(null, '', pathname)
  new Function(islandScript().textContent ?? '')()
}

const marked = () => document.documentElement.hasAttribute(ISLAND_DOCUMENT_ATTR)

afterEach(() => {
  document.documentElement.removeAttribute(ISLAND_DOCUMENT_ATTR)
  window.history.replaceState(null, '', '/')
})

describe('the desktop agent panel document', () => {
  it('is marked by a plain script in the head, which runs before the body is parsed', () => {
    const script = islandScript()
    expect(script.parentElement?.tagName).toBe('HEAD')
    expect(script.hasAttribute('src')).toBe(false)
    expect(script.hasAttribute('type')).toBe(false)
    expect(script.hasAttribute('defer')).toBe(false)
    expect(script.hasAttribute('async')).toBe(false)
  })

  it('is marked on the panel\'s and the permission guide\'s own paths only', () => {
    for (const own of [DESKTOP_AGENT_PANEL_PATH, PERMISSION_GUIDE_PATH]) {
      runAt(own)
      expect(marked()).toBe(true)
      document.documentElement.removeAttribute(ISLAND_DOCUMENT_ATTR)
    }
    for (const other of ['/', '/chat', `${DESKTOP_AGENT_PANEL_PATH}-x`, `/popout${DESKTOP_AGENT_PANEL_PATH}`, `${PERMISSION_GUIDE_PATH}/x`, `${DESKTOP_AGENT_PANEL_PATH}/other`]) {
      runAt(other)
      expect(marked()).toBe(false)
    }
  })

  it('is cleared by a head rule outside every layer, so no body background is ever painted', () => {
    const style = islandStyle()
    expect(style.parentElement?.tagName).toBe('HEAD')
    const css = style.textContent ?? ''
    // Unlayered: it wins over the base layer's `body { background: var(--bg) }`.
    expect(css).not.toContain('@layer')
    expect(css).toContain(`html[${ISLAND_DOCUMENT_ATTR}] body::before{content:none}`)
    const live = document.createElement('style')
    live.textContent = `body{background:rgb(19, 22, 26)}${css}`
    document.head.appendChild(live)
    try {
      expect(getComputedStyle(document.body).backgroundColor).toBe('rgb(19, 22, 26)')
      runAt(DESKTOP_AGENT_PANEL_PATH)
      expect(getComputedStyle(document.documentElement).backgroundColor).toBe('transparent')
      expect(getComputedStyle(document.body).backgroundColor).toBe('transparent')
    } finally {
      live.remove()
    }
  })
})
