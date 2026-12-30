import { describe, it, expect } from 'vitest'
import { lineNumsApply } from './MarkdownPanelHeader'

const base = { diffShown: false, previewShown: true, showsEditor: false, isRichType: false, isMarkdown: false, truncated: false, fileType: 'py' }

describe('lineNumsApply', () => {
  it('is off for the rendered Markdown preview', () => {
    expect(lineNumsApply({ ...base, isMarkdown: true })).toBe(false)
  })
  it('is off for a rich viewer', () => {
    expect(lineNumsApply({ ...base, isRichType: true, fileType: 'json' })).toBe(false)
  })
  it('is on for a truncated json file, which ContentRenderer shows as code', () => {
    expect(lineNumsApply({ ...base, isRichType: true, fileType: 'json', truncated: true })).toBe(true)
  })
  it('is off when no preview or diff body is shown (binary card, diff notice)', () => {
    expect(lineNumsApply({ ...base, previewShown: false })).toBe(false)
    expect(lineNumsApply({ ...base, previewShown: false, showsEditor: true })).toBe(false)
  })
  it('is on in the editor, a drawn diff and a code preview', () => {
    expect(lineNumsApply({ ...base, isMarkdown: true, showsEditor: true })).toBe(true)
    expect(lineNumsApply({ ...base, isMarkdown: true, previewShown: false, diffShown: true })).toBe(true)
    expect(lineNumsApply(base)).toBe(true)
  })
})
