/**
 * The chat card and its right-docked side panel read as one box. The seam rule in
 * sidebar-and-side-panel.css selects explicit data- attributes that three components
 * carry, so a refactor that drops one leaves the rule matching nothing. This pins
 * both halves, and that the rule never keys on an inline-style string.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const read = (...p: string[]) => readFileSync(join(__dirname, '..', ...p), 'utf8')

describe('chat + side panel container seam', () => {
  const css = read('styles', 'sidebar-and-side-panel.css')
  const seam = css.slice(css.indexOf('One container per thing you work on'))

  it('selects the three attributes, not inline-style text or gesture flags', () => {
    expect(seam).toContain('[data-panel-docked="right"]')
    expect(seam).toContain('[data-container="chat"]')
    expect(seam).toContain('[data-container-frame]')
    expect(seam).not.toMatch(/\[style\*=/)
    expect(seam).not.toContain('data-owns-swipe')
    expect(seam).not.toContain('data-chat-scope')
  })

  it('has each attribute rendered by its owner', () => {
    expect(read('pages', 'chat', 'page', 'ChatSidePanels.tsx')).toContain('data-panel-docked=')
    expect(read('pages', 'ChatPage.tsx')).toContain("data-container={embedded || popout ? undefined : 'chat'}")
    expect(read('pages', 'chat', 'page', 'ChatPageFrame.tsx')).toContain('data-container-frame=')
    expect(read('pages', 'chat', 'SidePanel.tsx')).toContain('data-dock=')
  })
})
