import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { ContentRenderer, rendersMarkdownPreview } from '../components/ContentRenderer'
import { resolveSourcePos } from '../components/markdownPanelSourcePos'

// A .txt file opens in the preview. Parsed as markdown, a single newline is a
// soft break, so a three-line note used to read as one paragraph.
const NOTE = 'Team sync on Thursday\nBring the projector\nStart at nine sharp'

function preview(filePath: string, content = NOTE, placeholder = false) {
  return render(
    <ContentRenderer
      isRichType={false}
      fileType="markdown"
      filePath={filePath}
      content={content}
      editing={false}
      lang="plaintext"
      lineNums={false}
      wordWrap
      onChange={() => {}}
      onSave={() => {}}
      previewRef={{ current: null }}
      displayContent={content}
      isMarkdown
      placeholder={placeholder}
    />,
  )
}

describe('ContentRenderer plain text preview', () => {
  it('shows a .txt file as written, one line per line', () => {
    const { getByTestId } = preview('/workspace/project/notes.txt')
    const box = getByTestId('plain-text-preview')
    expect(box.textContent).toBe(NOTE)
    expect(box.className).toContain('whitespace-pre-wrap')
    // Each line resolves its own direction, so RTL punctuation stays at the end.
    expect(box.className).toContain('[unicode-bidi:plaintext]')
  })

  it('matches the extension in any case', () => {
    const { getByTestId } = preview('/workspace/project/NOTES.TXT')
    expect(getByTestId('plain-text-preview').textContent).toBe(NOTE)
  })

  it('keeps blank lines and markdown-looking lines of a .txt file as text', () => {
    const text = '# agenda\n\n\n- first\n1. second\n*not bold*'
    const { container, getByTestId } = preview('/workspace/project/agenda.txt', text)
    expect(getByTestId('plain-text-preview').textContent).toBe(text)
    expect(container.querySelector('h1, ul, ol, em')).toBeNull()
  })

  it('places a selection on the line it was made on, not the first match', () => {
    const text = 'Repeat\n\nRepeat'
    const { getByTestId } = preview('/workspace/project/repeat.txt', text)
    const box = getByTestId('plain-text-preview')
    const lines = box.querySelectorAll('[data-sourcepos]')
    expect([...lines].map(el => el.getAttribute('data-sourcepos'))).toEqual(['1:1-1:7', '2:1-2:1', '3:1-3:7'])
    const range = document.createRange()
    range.setStart(lines[2].firstChild!, 0)
    range.setEnd(lines[2].firstChild!, 6)
    expect(resolveSourcePos(range, box, text)).toEqual({ line: 3, column: 1 })
  })

  it('draws the missing-file placeholder of a .txt as markdown', () => {
    const { container, queryByTestId } = preview('/workspace/project/gone.txt', '_File not found on disk._', true)
    expect(queryByTestId('plain-text-preview')).toBeNull()
    expect(container.querySelector('em')?.textContent).toBe('File not found on disk.')
  })

  it('still renders a markdown file as markdown', () => {
    const { container, queryByTestId } = preview('/workspace/project/notes.md', '# agenda\n\n- first')
    expect(queryByTestId('plain-text-preview')).toBeNull()
    expect(container.querySelector('h1')).not.toBeNull()
    expect(container.querySelector('li')).not.toBeNull()
  })
})

describe('rendersMarkdownPreview', () => {
  it('is false only for a .txt file that is not the missing-file placeholder', () => {
    for (const fp of ['/a/notes.md', '/a/notes.markdown', '/a/notes.mdx', '/a/README', undefined]) expect(rendersMarkdownPreview(fp)).toBe(true)
    expect(rendersMarkdownPreview('/a/notes.txt')).toBe(false)
    expect(rendersMarkdownPreview('/a/notes.txt', true)).toBe(true)
  })
})
