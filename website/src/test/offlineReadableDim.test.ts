/**
 * In an offline pane the grey look of refused controls (focus-and-state-cues.css)
 * reaches an icon button, and leaves alone what is also there to read: a session
 * row or tab and the chat title keep their own look, so the pane stays readable.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const css = readFileSync(resolve(process.cwd(), 'src/styles/focus-and-state-cues.css'), 'utf-8').replace(/\/\*[\s\S]*?\*\//g, '')
const dimSelector = css.split('}').map(r => r.trim()).find(r => r.includes('filter:grayscale(.6) opacity(.45)'))!.split('{')[0].trim()

afterEach(() => { document.documentElement.removeAttribute('data-reads-offline'); document.body.innerHTML = '' })

describe('offline dim', () => {
  it('greys a refused icon button and leaves a readable row as it is', () => {
    document.documentElement.setAttribute('data-reads-offline', '')
    document.body.innerHTML = '<button id="icon" data-offline=""></button><div id="row" role="button" data-offline="" data-offline-readable=""></div>'
    expect(document.getElementById('icon')!.matches(dimSelector)).toBe(true)
    expect(document.getElementById('row')!.matches(dimSelector)).toBe(false)
  })

  it('marks the session row and its title, the session tab and both chat title controls readable', () => {
    const count = (file: string) => readFileSync(resolve(process.cwd(), file), 'utf-8').split('data-offline-readable=""').length - 1
    // The row and its title, each marked offline on its own.
    expect(count('src/pages/chat-sidebar/SessionRow.tsx')).toBe(2)
    expect(count('src/components/SessionTabStrip.tsx')).toBe(1)
    expect(count('src/pages/chat/ChatHeaderMenu.tsx')).toBe(1)
    expect(count('src/pages/chat/SessionTitleControl.tsx')).toBe(1)
  })
})
