/**
 * A dashboard upload is stored as `uploads/<32 hex>_<name>`. Every chip, label
 * and tooltip names it as it was attached (`notes.txt`), never by the stored
 * name or the host's uploads folder: a Shared Crew teammate saw both.
 */
import React from 'react'
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, renderHook, act, screen, cleanup, fireEvent } from '@testing-library/react'
import { usePanelTabs, __resetPanelTabs } from '../hooks/usePanelTabs'
import { displayBasename, displayPath, uploadDisplayName, withUploadNames } from '../utils/pathBasename'
import { pickToolLabel } from '../utils/toolLabel'
import ApprovalCard from '../components/ApprovalCard'
import { buildFileLabels } from '../utils/fileTokens'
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
const NOTES = `/home/host/.kiro/crew/uploads/${HEX}_notes.txt`
const PICTURE = `/home/host/.kiro/crew/uploads/${HEX2}_headline.png`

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
    expect(displayPath(p)).toBe(p)
  })

  it('displayBasename falls back to the plain basename', () => {
    expect(displayBasename(NOTES)).toBe('notes.txt')
    expect(displayBasename('/home/u/report.md')).toBe('report.md')
  })
})

describe('buildFileLabels on uploads', () => {
  it('labels an upload by its attached name', () => {
    const labels = buildFileLabels([NOTES, '/home/u/report.md'])
    expect(labels.get(NOTES)).toBe('notes.txt')
    expect(labels.get('/home/u/report.md')).toBe('report.md')
  })

  it('counts two uploads that share an attached name', () => {
    const other = `/home/host/.kiro/crew/uploads/${HEX2}_notes.txt`
    const labels = buildFileLabels([NOTES, other])
    expect(labels.get(NOTES)).toBe('notes.txt')
    expect(labels.get(other)).toBe('notes.txt (2)')
  })

  it('names an upload whose stored name collides with another file', () => {
    const project = `/home/u/project/${HEX}_notes.txt`
    const labels = buildFileLabels([NOTES, project])
    expect(labels.get(NOTES)).toBe('notes.txt')
    expect(labels.get(project)).toBe(`project/${HEX}_notes.txt`)
  })

  it('names two uploads with one stored name in different upload folders', () => {
    const other = `/home/other/uploads/${HEX}_notes.txt`
    const labels = buildFileLabels([NOTES, other])
    expect(labels.get(NOTES)).toBe('notes.txt')
    expect(labels.get(other)).toBe('notes.txt (2)')
  })

  it('counts an upload whose name another file already labels as', () => {
    const labels = buildFileLabels([NOTES, '/home/u/notes.txt'])
    expect(labels.get(NOTES)).toBe('notes.txt (2)')
    expect(labels.get('/home/u/notes.txt')).toBe('notes.txt')
  })
})

describe('withUploadNames', () => {
  it.each([
    // A bare stored-looking name may be an ordinary file: it stays whole.
    [`Read ${HEX}_cache.json`, `Read ${HEX}_cache.json`],
    [`Reading ${NOTES}`, 'Reading notes.txt'],
    [`Reading C:\\Users\\h\\.kiro\\crew\\uploads\\${HEX}_large.pdf, lines 1-5`, 'Reading large.pdf, lines 1-5'],
    [`Reading "${NOTES}" (2 lines)`, 'Reading "notes.txt" (2 lines)'],
    [`Read path=${NOTES}`, 'Read path=notes.txt'],
    [`Diff /home/u/a.md and /home/u/uploads/${HEX}_b.md`, 'Diff /home/u/a.md and b.md'],
    [`Read ${NOTES} and ${PICTURE}`, 'Read notes.txt and headline.png'],
    [`one /home/u\n/home/u/uploads/${HEX}_b.md`, 'one /home/u\nb.md'],
    // Only the upload's own token changes: another argument before it stays.
    [`Copy /tmp/source /x/uploads/${HEX}_a`, 'Copy /tmp/source a'],
    [`Copy /etc/ x/uploads/${HEX}_a`, `Copy /etc/ x/uploads/${HEX}_a`],
    // A shell command is shown exactly as it runs.
    [`Running: rm -rf /etc/ ${NOTES}`, `Running: rm -rf /etc/ ${NOTES}`],
    [`Running: cat ${HEX}_notes.txt`, `Running: cat ${HEX}_notes.txt`],
    ['Reading /home/u/report.md', 'Reading /home/u/report.md'],
    [`Reading /home/u/project/${HEX}_x.txt`, `Reading /home/u/project/${HEX}_x.txt`],
    [`id ${HEX}`, `id ${HEX}`],
  ])('%s -> %s', (text, shown) => {
    expect(withUploadNames(text)).toBe(shown)
  })

  it('names the upload in the approval card title', () => {
    render(<ApprovalCard title={`Read ${NOTES}`} toolInput="" showButtons={false} onApprove={() => Promise.resolve()} />)
    expect(screen.getByText('Read notes.txt')).toBeTruthy()
  })

  it('shows a pending shell command in the approval card as it runs', () => {
    render(<ApprovalCard title={`Running: rm -rf /etc/ ${NOTES}`} toolInput="" showButtons onApprove={() => Promise.resolve()} />)
    expect(screen.getByText(`rm -rf /etc/ ${NOTES}`, { exact: false })).toBeTruthy()
  })

  it('names the upload in the tool pill and approval bar label', () => {
    expect(pickToolLabel({ simplified: false, rawLabel: `Read ${NOTES}`, uiLang: 'en' })).toBe('Read notes.txt')
  })
})

describe('FilePreviewStrip on uploads', () => {
  it('shows the attached names and no host path', () => {
    const { container } = render(<FilePreviewStrip files={[NOTES, PICTURE]} onRemove={() => {}} />)
    expect(screen.getByText('notes.txt')).toBeTruthy()
    expect(screen.getByRole('group', { name: 'notes.txt' })).toBeTruthy()
    expect(screen.getByRole('group', { name: 'headline.png' })).toBeTruthy()
    // A unique picture keeps its caption-free tile.
    expect(screen.queryByText('headline.png')).toBeNull()
    expect(container.innerHTML).not.toContain('/uploads/')
    expect(container.innerHTML.replace(/src="[^"]*"/g, '')).not.toContain(HEX)
  })
})

describe('file panel tab on uploads', () => {
  it('titles the tab by the attached name and keeps the stored path', () => {
    __resetPanelTabs()
    const { result } = renderHook(() => usePanelTabs('slot-a', []))
    act(() => result.current.openFile(NOTES, 'x', 'slot-a'))
    expect(result.current.tabs.at(-1)?.title).toBe('notes.txt')
    expect(result.current.tabs.at(-1)?.path).toBe(NOTES)
  })
})

describe('sent message on uploads', () => {
  it('names the card and its Open file label by the attached name, and opens the stored path', () => {
    const onFileOpen = vi.fn()
    const { container } = render(<div>{renderUserContent({ content: `[attached_file 1] ${NOTES}`, meta: { files: [NOTES] }, onFileOpen })}</div>)
    const card = screen.getByRole('button', { name: i18nT('pages.chatPage.open_file', { path: 'notes.txt' }) })
    expect(card).toHaveTextContent('notes.txt')
    expect(card.getAttribute('title')).toBe('notes.txt')
    expect(container.innerHTML).not.toContain(HEX)
    fireEvent.click(card)
    expect(onFileOpen).toHaveBeenCalledWith(NOTES)
  })

  it('names an inline chip by the attached name', () => {
    render(<div>{renderUserContent({ content: `read [attached_file 1] ${NOTES} please`, meta: { files: [NOTES] }, onFileOpen: () => {} })}</div>)
    const chip = screen.getByRole('button', { name: i18nT('pages.chatPage.open_file', { path: 'notes.txt' }) })
    expect(chip).toHaveTextContent('@notes.txt')
  })

  it('keeps the full path for a file outside the uploads folder', () => {
    render(<div>{renderUserContent({ content: '[attached_file 1] /home/u/q3/report.pdf', meta: { files: ['/home/u/q3/report.pdf'] }, onFileOpen: () => {} })}</div>)
    expect(screen.getByRole('button', { name: i18nT('pages.chatPage.open_file', { path: '/home/u/q3/report.pdf' }) })).toBeTruthy()
  })
})
