/**
 * The session list draws its attention marks on more than the main row. The
 * crew header button (`CrewGroups`) and the folded code-channel crew lines
 * (`CodeChannelCrewRow`) draw the same owed-approval and unanswered-question
 * states. These tests pin every one of those surfaces to the single shared
 * `attentionGlyph`, so the glyph they draw cannot drift from the row and tab
 * surfaces: each assertion compares a surface's rendered glyph to the shared
 * helper's own output, not to a copied literal. If a surface stops calling the
 * helper and inlines its own icon, its output diverges and the test fails.
 */
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { attentionGlyph } from '../../lib/attentionIcon'
import { ATTENTION_GLYPH } from './CrewGroups'
import { CodeChannelCrewAttentionMark, codeChannelCrewMark } from './CodeChannelCrewRow'
import type { ReactNode } from 'react'

/** The lone `<svg>` of a rendered glyph, as markup, so two glyphs compare equal
 *  only when they render the identical icon, size, tone and attributes. */
function glyphSvg(node: ReactNode): string {
  const svg = render(<>{node}</>).container.querySelector('svg')
  expect(svg).toBeTruthy()
  return svg!.outerHTML
}

describe('session-list attention marks share the one mapping', () => {
  it('crew header button draws the shared approval and question glyphs', () => {
    expect(glyphSvg(ATTENTION_GLYPH.approval)).toBe(glyphSvg(attentionGlyph('approval', 10)))
    expect(glyphSvg(ATTENTION_GLYPH.question)).toBe(glyphSvg(attentionGlyph('question', 10)))
  })

  it('folded crew status line draws the shared approval glyph', () => {
    const { glyph } = codeChannelCrewMark({ key: 'needs_you', count: 1, detail: '', approval: true }, 14)
    expect(glyphSvg(glyph)).toBe(glyphSvg(attentionGlyph('approval', 14)))
  })

  it('folded crew attention mark draws the shared approval glyph', () => {
    const mark = <CodeChannelCrewAttentionMark attention="needs_you" interrupted={0} iconPx={14} />
    expect(glyphSvg(mark)).toBe(glyphSvg(attentionGlyph('approval', 14)))
  })
})
