/** A card in its own colours reads, whatever colours the gateway let through. */
import { describe, expect, it } from 'vitest'
import type { CardLook } from '../api/decisionCards'
import { cardLook, contrast, inkOn, lookOf } from './cardLook'

const LOOKS: Record<string, CardLook> = {
  board: { surface: '#121417', ink: '#f4efe2', muted: '#b3ac9b', accent: '#f6c343', radius: 8 },
  paper: { surface: '#f4efe3', ink: '#1b1916', muted: '#5c5546', accent: '#1b1916', radius: 3, title: 'serif' },
  water: { surface: '#e3f5f6', ink: '#0c3440', muted: '#3c6470', accent: '#0d6b78', radius: 20 },
  // The least the gateway takes: ink 7:1, small text 4.5:1, on a ground in the middle.
  least: { surface: '#8a8a8a', ink: '#000000', muted: '#1b1b1b', accent: '#2a2a2a' },
}
const vars = (look: CardLook) => cardLook({ look }) as Record<string, string>

describe('cardLook', () => {
  it.each(Object.entries(LOOKS))('reads on its own ground: %s', (_name, look) => {
    const v = vars(look)
    const low = [
      ['--text', v['--text'], v['--card']],
      ['--muted', v['--muted'], v['--card']],
      ['--accent-fg', v['--accent-fg'], v['--accent']],
      ['--ok-text', v['--ok-text'], v['--card']], ['--ok-text on its tint', v['--ok-text'], v['--ok-subtle']],
      ['--warn-text', v['--warn-text'], v['--card']], ['--danger-text', v['--danger-text'], v['--card']],
    ].filter(([, ink, under]) => contrast(ink, under) < 4.5).map(([name, ink, under]) => `${name} ${contrast(ink, under).toFixed(2)}`)
    expect(low).toEqual([])
  })

  it('sets the corners and the title\u2019s letters only when the look says them', () => {
    expect(vars(LOOKS.paper)).toMatchObject({ '--card-radius': '3px', '--card-title-font': expect.stringContaining('serif') })
    expect(vars(LOOKS.water)).not.toHaveProperty('--card-title-font')
    expect(vars(LOOKS.least)).not.toHaveProperty('--card-radius')
  })

  it('sets nothing for a card with no look, or one that is not four plain colours', () => {
    expect(cardLook({})).toEqual({})
    for (const bad of ['red', 'url(https://example.com)', '#fff', undefined]) {
      const look = { ...LOOKS.board, accent: bad } as CardLook
      expect(lookOf({ look })).toBeNull()
      expect(cardLook({ look })).toEqual({})
    }
  })

  it('writes on a ground in black or white, whichever reads better', () => {
    expect(inkOn('#f6c343')).toBe('#111113')
    expect(inkOn('#0d6b78')).toBe('#ffffff')
  })
})
