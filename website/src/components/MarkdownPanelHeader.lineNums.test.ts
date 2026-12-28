import { describe, it, expect } from 'vitest'
import { lineNumsApply } from './MarkdownPanelHeader'

const base = { diffMode: false, showsEditor: false, isRichType: false, isMarkdown: false }

describe('lineNumsApply', () => {
  it('is off for the rendered Markdown preview', () => {
    expect(lineNumsApply({ ...base, isMarkdown: true })).toBe(false)
  })
  it('is off for a rich viewer', () => {
    expect(lineNumsApply({ ...base, isRichType: true })).toBe(false)
  })
  it('is on in the editor, the diff and a code preview', () => {
    expect(lineNumsApply({ ...base, isMarkdown: true, showsEditor: true })).toBe(true)
    expect(lineNumsApply({ ...base, isMarkdown: true, diffMode: true })).toBe(true)
    expect(lineNumsApply(base)).toBe(true)
  })
})
