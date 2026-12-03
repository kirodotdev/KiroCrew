/**
 * A dashboard upload is stored as `uploads/<32 hex>_<name>`. Its chips, their
 * tooltips and accessible names, its file tab, the pinned-prompt banner and the
 * prompt stash name it as it was attached (`notes.txt`), never by the stored
 * name or the host's upload folder; two uploads of one name stay tellable
 * apart. A click still opens the stored path.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, renderHook, act, screen, cleanup, fireEvent } from '@testing-library/react'
import { usePanelTabs, __resetPanelTabs } from '../hooks/usePanelTabs'
import { displayBasename, uploadDisplayName } from '../utils/pathBasename'
import { buildFileLabels } from '../utils/fileTokens'
import { promptPreview } from '../utils/pinnedPrompt'
import { makeStashEntry } from '../utils/promptStash'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'
import { sentSpokenSource } from '../hooks/useTranscriptAnnouncement'
import ApprovalCard from '../components/ApprovalCard'
import PromptStashPicker from '../components/PromptStashPicker'
import { FilePreviewStrip } from '../components/chat-input/FilePreviewStrip'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import { i18nT } from '../i18n/t'

// The chips are siblings of the bubble's prose; echoing the markdown keeps the
// markdown pipeline out of this test.
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content?: string }) => content ?? null,
}))

afterEach(cleanup)

const HEX = '0123456789abcdef0123456789abcdef'
const HEX2 = 'fedcba9876543210fedcba9876543210'
const NOTES = `/home/u/.kiro/crew/uploads/${HEX}_notes.txt`
const NOTES2 = `/home/u/.kiro/crew/uploads/${HEX2}_notes.txt`
const PICTURE = `/home/u/.kiro/crew/uploads/${HEX2}_headline.png`
const openFileName = (name: string) => i18nT('pages.chatPage.open_file', { path: name })

describe('uploadDisplayName', () => {
  it.each([
    [NOTES, 'notes.txt'],
    [`C:\\Users\\host\\.kiro\\crew\\uploads\\${HEX}_large.pdf`, 'large.pdf'],
    [`/x/uploads/${HEX}_a_b.txt`, 'a_b.txt'],
  ])('%s -> %s', (p, name) => {
    expect(uploadDisplayName(p)).toBe(name)
  })

  it.each([
    [`/home/u/project/${HEX}_notes.txt`],
    [`/x/uploads/${HEX.toUpperCase()}_notes.txt`],
    [`/x/uploads/${HEX.slice(1)}_notes.txt`],
    [`/x/uploads/${HEX}_`],
    ['/x/uploads/notes.txt'],
    [`${HEX}_notes.txt`],
  ])('%s is not a stored upload', p => {
    expect(uploadDisplayName(p)).toBeNull()
    expect(displayBasename(p)).toBe(p.split('/').pop())
  })
})

describe('buildFileLabels on uploads', () => {
  it('labels an upload by its attached name and leaves other files as they were', () => {
    const labels = buildFileLabels([NOTES, '/home/u/report.md'])
    expect(labels.get(NOTES)).toBe('notes.txt')
    expect(labels.get('/home/u/report.md')).toBe('report.md')
  })

  it('counts an attached name another label already holds', () => {
    expect([...buildFileLabels([NOTES, NOTES2]).values()]).toEqual(['notes.txt', 'notes.txt (2)'])
    const mixed = buildFileLabels([NOTES, '/home/u/notes.txt'])
    expect(mixed.get('/home/u/notes.txt')).toBe('notes.txt')
    expect(mixed.get(NOTES)).toBe('notes.txt (2)')
  })
})

describe('composer tiles on uploads', () => {
  it('name each upload by its label, never by its stored path', () => {
    const { container } = render(<FilePreviewStrip files={[NOTES, NOTES2, PICTURE]} onRemove={() => {}} />)
    expect(screen.getByRole('group', { name: 'notes.txt' })).toHaveTextContent('notes.txt')
    expect(screen.getByRole('group', { name: 'notes.txt (2)' })).toHaveTextContent('notes.txt (2)')
    expect(screen.getByRole('group', { name: 'headline.png' })).toHaveAttribute('title', 'headline.png')
    expect(screen.getByRole('button', { name: i18nT('components.chatInput.open_preview_of', { name: 'headline.png' }) })).toBeTruthy()
    // A unique picture keeps its caption-free tile.
    expect(screen.queryByText('headline.png')).toBeNull()
    expect(container.innerHTML.replace(/src="[^"]*"/g, '')).not.toContain('uploads')
  })
})

describe('sent message on uploads', () => {
  it('names each card by its label and opens the stored path', () => {
    const onFileOpen = vi.fn()
    const { container } = render(<div>{renderUserContent({ content: `[attached_file 1] ${NOTES}\n[attached_file 2] ${NOTES2}`, meta: { files: [NOTES, NOTES2] }, onFileOpen })}</div>)
    const first = screen.getByRole('button', { name: openFileName('notes.txt') })
    const second = screen.getByRole('button', { name: openFileName('notes.txt (2)') })
    expect(first).toHaveAttribute('title', 'notes.txt')
    expect(second).toHaveTextContent('notes.txt (2)')
    expect(container.innerHTML).not.toContain('uploads')
    fireEvent.click(second)
    expect(onFileOpen).toHaveBeenCalledWith(NOTES2)
  })

  it('keeps a card and a chip of one paste message apart', () => {
    const block: PasteBlock = { id: 'p1', seq: 1, lines: 3, content: 'a\nb\nc' }
    const content = `read [attached_file 1] ${NOTES} now\n${formatToken(block)}`
    render(<div>{renderUserContent({ content, meta: { files: [NOTES, NOTES2], pastes: [block] }, onFileOpen: () => {} })}</div>)
    expect(screen.getByRole('button', { name: openFileName('notes.txt') })).toHaveTextContent('@notes.txt')
    expect(screen.getByRole('button', { name: openFileName('notes.txt (2)') })).toHaveTextContent('notes.txt (2)')
  })

  it('speaks the attached name of a sent upload', () => {
    expect(sentSpokenSource(`look\n[attached_file 1] ${NOTES}`)).toBe('look\nnotes.txt')
  })

  it('names an inline chip by the attached name', () => {
    render(<div>{renderUserContent({ content: `read [attached_file 1] ${NOTES} please`, meta: { files: [NOTES] }, onFileOpen: () => {} })}</div>)
    expect(screen.getByRole('button', { name: openFileName('notes.txt') })).toHaveTextContent('@notes.txt')
  })

  it('names an inert card by the attached name', () => {
    const { container } = render(<div>{renderUserContent({ content: `[attached_file 1] ${NOTES}`, meta: { files: [NOTES] } })}</div>)
    expect(container).toHaveTextContent(i18nT('pages.chatPage.attached_file_inert', { path: 'notes.txt' }))
    expect(container.innerHTML).not.toContain('uploads')
  })

  it('keeps the full path for a file outside the uploads folder', () => {
    render(<div>{renderUserContent({ content: '[attached_file 1] /home/u/q3/report.pdf', meta: { files: ['/home/u/q3/report.pdf'] }, onFileOpen: () => {} })}</div>)
    expect(screen.getByRole('button', { name: openFileName('/home/u/q3/report.pdf') })).toHaveAttribute('title', '/home/u/q3/report.pdf')
  })
})

describe('file panel tab on uploads', () => {
  it('titles the tab by the attached name and keeps the stored path', () => {
    __resetPanelTabs()
    const { result } = renderHook(() => usePanelTabs('slot-a', []))
    act(() => result.current.openFile(NOTES, 'x', 'slot-a'))
    expect(result.current.activeTab).toMatchObject({ title: 'notes.txt', path: NOTES })
  })
})

describe('pinned prompt and prompt stash on uploads', () => {
  it('name the upload by its attached name', () => {
    expect(promptPreview(`read [attached_file 1] ${NOTES} please`)).toBe('read notes.txt please')
    const stash = { pickerEntries: [makeStashEntry('', [], 1, [NOTES, PICTURE])], restoreEntry: vi.fn(), discardEntry: vi.fn(), closePicker: vi.fn() }
    render(<PromptStashPicker stash={stash} touch={false} onFocusInput={() => {}} />)
    expect(screen.getByRole('option')).toHaveTextContent('notes.txt and headline.png')
  })
})

describe('approval titles naming an upload', () => {
  it('show a pending shell command exactly as it runs', () => {
    render(<ApprovalCard title={`Running: cat ${NOTES}`} toolInput="" showButtons onApprove={() => {}} />)
    expect(screen.getByText(`cat ${NOTES}`)).toBeTruthy()
  })
})
