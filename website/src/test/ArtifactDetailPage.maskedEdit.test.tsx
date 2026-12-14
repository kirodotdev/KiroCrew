/**
 * A document whose read had text masked (`content_redacted`) must not be saved from
 * the detail page's editor: the editor is seeded from the masked text and a Save
 * writes the whole document, so the placeholder would replace the text it hides.
 * The canvas editor and the memory document card already open read-only for such a read.
 * The page's other whole-value writes follow the same rule: a revert sends the past
 * version's text, a rename the whole name, a tag change the whole tag list.
 */
import { forwardRef, useImperativeHandle } from 'react'
import { screen, waitFor, fireEvent } from '@testing-library/react'
import { Routes, Route } from 'react-router-dom'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import type { PierreEditorHandle } from '../pierre'
import type { Artifact } from '../types'

vi.mock('../api/client')
vi.mock('../pages/ChatPage', () => ({
  default: () => <div data-testid="chat-page" />,
  PREFILL_STORAGE_KEY: 'kirocrew_prefill',
}))
vi.mock('../pierre', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  PierreEditor: forwardRef<
    PierreEditorHandle,
    { file: { contents: string }; onChange?: (v: string) => void }
  >(function PierreEditorStub({ file, onChange }, ref) {
    useImperativeHandle(ref, () => ({ jumpToLine: () => {}, focus: () => {} }) as unknown as PierreEditorHandle, [])
    return (
      <textarea
        data-testid="editor-stub"
        aria-label="editor stub"
        value={file.contents}
        onChange={e => onChange?.(e.target.value)}
      />
    )
  }),
}))

// What the read returns for a runbook whose stored text holds a webhook token.
const MASKED = '# Runbook\n\nNotify: https://hooks.example.com/services/T01ABCDEF/B02GHIJKL/[REDACTED: credential]\n'
const PLAIN = '# Runbook\n\nNotify the team channel.\n'

const NAME = 'Team runbook'
const MASKED_TAG = 'key-[REDACTED: credential]'

function serve(content: string, contentRedacted: boolean, over: Partial<Artifact> = {}) {
  const art: Artifact = {
    slug: 'runbook', name: NAME, kind: 'markdown', source: 'chat', description: '', tags: [],
    version: 1, created_at: '2026-05-21T22:00:00.000000+00:00', updated_at: '2026-05-21T22:30:00.000000+00:00',
    content, content_token: 'a'.repeat(64), content_redacted: contentRedacted, ...over,
  }
  vi.mocked(api).artifact = vi.fn().mockResolvedValue(art)
  vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'runbook', versions: [art.version] })
  vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: 'runbook', events: [] })
  vi.mocked(api.sandboxDocUrl).mockResolvedValue({ url: '/sandbox-doc/test/tok' })
  vi.mocked(api).updateArtifact = vi.fn().mockResolvedValue(art)
}

async function openPage(name = NAME) {
  renderWithProviders(
    <Routes><Route path="/artifacts/:slug" element={<ArtifactDetailPage />} /></Routes>,
    { route: '/artifacts/runbook' },
  )
  await waitFor(() => expect(screen.getByText(name)).toBeInTheDocument())
  return screen.queryByRole('button', { description: 'Edit content' }) as HTMLButtonElement | null
}

describe('the detail page editor and a masked read', () => {
  it('does not offer Edit on a document whose read had text masked', async () => {
    serve(MASKED, true)
    const edit = await openPage()
    expect(edit === null || edit.disabled).toBe(true)
    // The type control sends only the kind, so it stays.
    expect(screen.getByRole('combobox', { name: 'Document type' })).toBeInTheDocument()
  })

  it('never saves the masked text over the stored document', async () => {
    serve(MASKED, true)
    const edit = await openPage()
    if (edit && !edit.disabled) {
      fireEvent.click(edit)
      const editor = await screen.findByTestId('editor-stub')
      fireEvent.change(editor, { target: { value: MASKED.replace('# Runbook', '# Runbook v2') } })
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
      await waitFor(() => expect(vi.mocked(api.updateArtifact)).toHaveBeenCalled())
    }
    const bodies = vi.mocked(api.updateArtifact).mock.calls.map(([, body]) => body.content ?? '')
    expect(bodies.filter(b => b.includes('[REDACTED'))).toEqual([])
  })

  it('still edits and saves a document whose read masked nothing', async () => {
    serve(PLAIN, false)
    const edit = await openPage()
    expect(edit).not.toBeNull()
    fireEvent.click(edit!)
    const editor = await screen.findByTestId('editor-stub')
    fireEvent.change(editor, { target: { value: PLAIN.replace('# Runbook', '# Runbook v2') } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(vi.mocked(api.updateArtifact)).toHaveBeenCalled())
    expect(vi.mocked(api.updateArtifact).mock.calls[0][1].content).toBe(PLAIN.replace('# Runbook', '# Runbook v2'))
  })

  it('offers no Revert to a past version whose read had text masked', async () => {
    serve(PLAIN, false, { version: 2 })
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: 'runbook', versions: [1, 2] })
    vi.mocked(api).artifactVersion = vi.fn().mockResolvedValue({
      ...(await vi.mocked(api).artifact('runbook')), version: 1, content: MASKED, content_redacted: true,
    })
    await openPage()
    fireEvent.click(screen.getByRole('combobox', { name: /Version/i }))
    fireEvent.click(await screen.findByRole('option', { name: 'v1' }))
    await waitFor(() => expect(screen.getByText(/Showing v1 \(historical\)/i)).toBeInTheDocument())
    await waitFor(() => expect(vi.mocked(api.artifactVersion)).toHaveBeenCalledWith('runbook', 1))
    expect(screen.queryByRole('button', { description: /Revert to v1/ })).toBeNull()
  })

  it('offers no rename for a name whose read had text masked', async () => {
    const masked = 'Deploy [REDACTED: credential]'
    serve(PLAIN, false, { name: masked, name_redacted: true })
    await openPage(masked)
    expect(screen.queryByRole('button', { description: 'Rename this artifact' })).toBeNull()
  })

  it('still renames a name that only looks like a placeholder', async () => {
    const literal = 'Report [REDACTED appendix]'
    serve(PLAIN, false, { name: literal })
    await openPage(literal)
    expect(screen.getByRole('button', { description: 'Rename this artifact' })).toBeInTheDocument()
  })

  it('offers no tag add or remove when a tag in the read was masked', async () => {
    serve(PLAIN, false, { tags: ['ops', MASKED_TAG], tags_redacted: true })
    await openPage()
    expect(screen.getByText(MASKED_TAG)).toBeInTheDocument()
    expect(screen.queryByLabelText('Remove tag ops')).toBeNull()
    expect(screen.queryByLabelText('Add a tag')).toBeNull()
  })

  it('still renames and edits tags when the read masked nothing', async () => {
    serve(PLAIN, false, { tags: ['ops'] })
    await openPage()
    expect(screen.getByRole('button', { description: 'Rename this artifact' })).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Remove tag ops'))
    await waitFor(() => expect(vi.mocked(api.updateArtifact)).toHaveBeenCalledWith('runbook', { tags: [] }))
  })
})
