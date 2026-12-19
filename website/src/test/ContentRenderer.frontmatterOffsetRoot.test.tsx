/**
 * The frontmatter strip renders INSIDE the preview root (`previewRef`).
 *
 * Comment capture (`anchorFromRange`) and highlight lookup (`findBestOccurrence`)
 * both measure text offsets under that root, so a comment on strip text anchors
 * like any other. Collapsing the strip hides its rows without unmounting them,
 * so the root's text, and every stored offset, is the same before and after.
 */
import { describe, it, expect } from 'vitest'
import { createRef } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import { ContentRenderer } from '../components/ContentRenderer'
import '../i18n/all'

const DOC = ['---', 'title: Hello', 'tags: [a, b]', '---', '# Hello', '', 'Hello'].join('\n')

function preview(frontmatterStrip = true) {
  const previewRef = createRef<HTMLElement>()
  render(
    <ContentRenderer
      isRichType={false}
      fileType="markdown"
      filePath="/w/notes.md"
      content={DOC}
      editing={false}
      lang="markdown"
      lineNums={false}
      wordWrap
      onChange={() => {}}
      previewRef={previewRef}
      displayContent={DOC}
      isMarkdown
      frontmatterStrip={frontmatterStrip}
    />,
  )
  return previewRef
}

describe('ContentRenderer frontmatter strip and the comment offset root', () => {
  it('renders the strip inside the preview root', () => {
    const root = preview().current!
    const strip = screen.getByTestId('md-frontmatter')
    expect(root.contains(strip)).toBe(true)
    expect(root.textContent).toContain('tags')
  })

  it('keeps the preview root text identical when the strip collapses', () => {
    const root = preview().current!
    const before = root.textContent
    fireEvent.click(screen.getByRole('button', { expanded: true }))
    expect(screen.getByRole('button', { expanded: false })).toBeTruthy()
    expect(root.textContent).toBe(before)
  })

  it('keeps the block as plain markdown on a surface that does not ask for the strip', () => {
    // Artifacts, the Drive dialog and session docs restore comments by text
    // alone, so they keep main's rendering of the block.
    const root = preview(false).current!
    expect(screen.queryByTestId('md-frontmatter')).toBeNull()
    expect(root.textContent).toContain('title: Hello')
  })
})
