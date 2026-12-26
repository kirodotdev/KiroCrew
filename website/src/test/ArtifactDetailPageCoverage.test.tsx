/**
 * Coverage suite for `ArtifactDetailPage` — the write-side behaviour the existing
 * suites do not reach.
 *
 * The sibling suites (`ArtifactDetailPage.test.tsx`,
 * `.anchoredComments`, `.companionChat`, `.dirtyDelete`, `.newBlank`,
 * `.popoutNav`) cover rendering, panel state and the blank hand-off. What was
 * left cold is everything that MUTATES: save / snapshot / revert, kind + tag +
 * rename edits, the download export, comment-thread mutations, and the upstream
 * sync banner. Those are the paths where a silent failure loses a user's work,
 * so each is pinned here together with its error branch.
 *
 * Kiro Crew convention: this suite mirrors `ArtifactDetailPage.test.tsx` —
 * automocked api client, `renderWithProviders` on the real `/artifacts/:slug`
 * route so `useParams` and `navigate` run for real.
 *
 * Two harness substitutions, both deliberate:
 *  1. `ArtifactBodyNative` is replaced with a plain textarea. The real editor is
 *     a lazily-imported Monaco instance that never mounts under jsdom, so
 *     `editedContent` — and therefore `dirty`, and therefore every save path —
 *     is otherwise unreachable from the UI.
 *  2. `PublishHub` and `useArtifactPopouts` are stubbed so the toolbar's publish
 *     and pop-out branches can be exercised without their own dependency graphs.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import { i18nT } from '../i18n/t'
import { fmtDate } from '../i18n/format'
import { confirmAction } from './confirmAction'
import { Routes, Route, useNavigate } from 'react-router-dom'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { createHttpOnlyTestStore, renderWithProviders } from './helpers'
import { api } from '../api/client'
import type { Artifact, ArtifactComment } from '../types'
import { chooseMore, findMoreItem, hasMoreItem, moreButton } from './artifactMoreMenu'
import { pressMouse } from './mousePress'

// The sandboxed frame mints its document URL through the api client. The
// automock resolves every method to `undefined`, which the component cannot
// await — without this stub the frame throws instead of rendering.
beforeEach(() => {
  vi.mocked(api).artifactComments = artifactCommentsDefault
  vi.mocked(api).chatSlots = chatSlotsDefault
  vi.mocked(api).getArtifactPublishProviders = getArtifactPublishProvidersDefault
  vi.mocked(api).updateArtifact = updateArtifactDefault
  vi.mocked(api).upstreamStatus = upstreamStatusDefault
  for (const mock of [artifactCommentsDefault, chatSlotsDefault, getArtifactPublishProvidersDefault, updateArtifactDefault, upstreamStatusDefault]) {
    vi.mocked(mock).mockReset()
  }
  vi.mocked(api.sandboxDocUrl).mockResolvedValue({ url: '/sandbox-doc/test/tok' })
})


vi.mock('../api/client')

const artifactCommentsDefault = api.artifactComments
const chatSlotsDefault = api.chatSlots
const getArtifactPublishProvidersDefault = api.getArtifactPublishProviders
const updateArtifactDefault = api.updateArtifact
const upstreamStatusDefault = api.upstreamStatus

// The embedded companion chat page — its own suites cover it; here it only has
// to mount without ChatPage's full hook graph.
vi.mock('../pages/ChatPage', () => ({
  default: () => <div data-testid="chat-page" />,
  PREFILL_STORAGE_KEY: 'kirocrew_prefill',
}))

// The publish panel is a separate surface with its own provider queries; the
// page's contract is only that toggling the toolbar button mounts it.
vi.mock('../components/PublishHub', () => ({
  PublishHub: ({ onClose }: { onClose: () => void }) => (
    <div>
      <span>publish hub stub</span>
      <button type="button" onClick={onClose}>close hub</button>
    </div>
  ),
}))

// Pop-out state is driven by a real cross-window registry. A module-level flag
// lets one test assert the popped-out toolbar without a second window.
let poppedOut = false
const popoutCalls: string[] = []
vi.mock('../hooks/useArtifactPopouts', () => ({
  useArtifactPopouts: () => ({
    isPoppedOut: () => poppedOut,
    open: (s: string) => { popoutCalls.push(`open:${s}`) },
    focus: (s: string) => { popoutCalls.push(`focus:${s}`) },
    bringBack: (s: string) => { popoutCalls.push(`back:${s}`) },
  }),
}))
beforeEach(() => { poppedOut = false })

// Monaco never mounts under jsdom, so stand in a textarea for the editable body
// and one activate button per comment (the real overlay's click target).
vi.mock('../components/ArtifactBody', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../components/ArtifactBody')>()
  return {
    ...actual,
    ArtifactBodyNative: ({
      content, editing, onChange, previewRef, comments, onActivateComment,
    }: {
      content: string
      editing: boolean
      onChange: (v: string) => void
      previewRef: React.RefObject<HTMLDivElement | null>
      comments?: ArtifactComment[]
      onActivateComment?: (id: string) => void
    }) => (
      editing ? (
        <textarea
          aria-label="body editor"
          value={content}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <div ref={previewRef}>
          <pre>{content}</pre>
          {(comments ?? []).map((c) => (
            <button key={c.id} type="button" onClick={() => onActivateComment?.(c.id)}>
              {`activate ${c.id}`}
            </button>
          ))}
        </div>
      )
    ),
  }
})

const SLUG = 'cr-queue'

const mkArtifact = (overrides: Partial<Artifact> = {}): Artifact => ({
  slug: SLUG,
  name: 'CR Queue',
  kind: 'markdown',
  source: 'chat',
  description: 'Hourly CR snapshot',
  tags: ['ops'],
  version: 2,
  created_at: '2026-05-21T22:00:00.000000+00:00',
  updated_at: '2026-05-21T22:30:00.000000+00:00',
  content: '# Doc body',
  ...overrides,
})

const mkComment = (overrides: Partial<ArtifactComment> = {}): ArtifactComment => ({
  id: 'c1',
  author: 'joe',
  is_agent: false,
  body: 'first review note',
  thread_id: 'c1',
  status: 'open',
  scope: 'private',
  origin: 'local',
  sync_state: 'local_only',
  created_at: '2026-07-01T00:00:00Z',
  updated_at: '2026-07-01T00:00:00Z',
  ...overrides,
})

function NextArtifact() {
  const navigate = useNavigate()
  return <button onClick={() => navigate('/artifacts/other')}>Other artifact</button>
}

/** Mount on the real route; a sibling route stands in for the library. */
function renderRoute() {
  return renderWithProviders(
    <><NextArtifact /><Routes>
      <Route path="/artifacts/:slug" element={<ArtifactDetailPage />} />
      <Route path="/artifacts" element={<div>library page</div>} />
      <Route path="/chat" element={<div>chat page</div>} />
    </Routes></>,
    { route: `/artifacts/${SLUG}`, store: createHttpOnlyTestStore() },
  )
}

/** Seed the four queries the page always issues, then mount and settle. */
async function mount(artifact: Artifact, versions: number[] = [1, 2]) {
  vi.mocked(api).artifact = vi.fn().mockResolvedValue(artifact)
  vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: SLUG, versions })
  const utils = renderRoute()
  await waitFor(() => expect(screen.getByText(artifact.name)).toBeInTheDocument())
  return utils
}

/** Open the inline editor and type, so `dirty` becomes true. */
async function typeIntoEditor(text: string) {
  fireEvent.click(screen.getByRole('button', { description: 'Edit content' }))
  const box = await screen.findByLabelText('body editor')
  fireEvent.change(box, { target: { value: text } })
  await waitFor(() => expect(screen.getByText('• unsaved changes')).toBeInTheDocument())
  return box
}

const saveBtn = () => screen.getByRole('button', { description: /Save to Live/i })

/** Pick a row from the Radix-backed version select (open, then click). */
async function pickVersion(label: string) {
  fireEvent.click(screen.getByRole('combobox', { name: /Version/i }))
  fireEvent.click(await screen.findByRole('option', { name: label }))
}

describe('ArtifactDetailPage — mutation paths', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    poppedOut = false
    popoutCalls.length = 0
    localStorage.clear()
    sessionStorage.clear()
    if (!URL.createObjectURL) {
      // Well-formed blob: URI, not a bare 'blob:test' literal — see the note in
      // WidgetFrame.test.tsx's beforeEach for why a malformed mock value here
      // risks a deferred ECONNREFUSED crashing an unrelated shard.
      // @ts-expect-error jsdom lacks blob URLs
      URL.createObjectURL = vi.fn().mockReturnValue('blob:http://localhost:6776/test')
      // @ts-expect-error jsdom lacks blob URLs
      URL.revokeObjectURL = vi.fn()
    }
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: SLUG, events: [] })
    vi.mocked(api.artifactComments).mockResolvedValue({ comments: [] })
    vi.mocked(api.chatSlots).mockResolvedValue([])
    // The companion panel shows the chat once the bound session has opened.
    vi.mocked(api).chatSlotDetail = vi.fn().mockResolvedValue({ messages: [], has_more: false, total: 0 })
    vi.mocked(api.updateArtifact).mockResolvedValue({})
    vi.mocked(api).artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
    vi.mocked(api.getArtifactPublishProviders).mockResolvedValue({ providers: [], kind: 'markdown' })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  // ── save / snapshot ───────────────────────────────────────────────────────
  for (const branch of ['loading', 'error', 'not-found'] as const) {
    it(`keeps the revert confirmation open while the page shows its ${branch} state`, async () => {
      vi.mocked(api).artifactVersion = vi.fn().mockResolvedValue(mkArtifact({ version: 1, content: '# old' }))
      const { queryClient } = await mount(mkArtifact({ version: 2 }))
      await pickVersion('v1')
      fireEvent.click(await screen.findByRole('button', { description: 'Revert to v1' }))
      const dialog = await screen.findByRole('dialog', { name: 'Revert' })
      expect(within(dialog).getByText(i18nT('pages.artifactDetailPage.revert_confirm', { version: 1, newVersion: 3 }), { selector: 'p' })).toBeInTheDocument()
      expect(within(dialog).getByRole('button', { name: 'Revert' })).not.toHaveClass('text-danger')
      const key = ['artifact', SLUG, 'version', 1]
      let finishRead: (() => void) | undefined
      if (branch === 'not-found') {
        act(() => { queryClient.setQueryData(key, null) })
        await screen.findByText('Not found.')
      } else {
        let release!: (value: Artifact) => void
        vi.mocked(api).artifactVersion = branch === 'error'
          ? vi.fn().mockRejectedValue(new Error('snapshot unavailable'))
          : vi.fn().mockImplementation(() => new Promise<Artifact>(resolve => { release = resolve }))
        act(() => { void queryClient.resetQueries({ queryKey: key, exact: true }) })
        await screen.findByText(branch === 'error' ? 'snapshot unavailable' : 'Loading…')
        if (branch === 'loading') {
          expect(screen.getByRole('dialog')).toBeInTheDocument()
          finishRead = () => release(mkArtifact({ version: 1 }))
        }
      }
      expect(screen.getByRole('dialog')).toBeInTheDocument()
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
      if (finishRead) await act(async () => { finishRead() })
    })
  }

  it('reverts the version named by the dialog after the selected version changes', async () => {
    vi.mocked(api).artifactVersion = vi.fn().mockImplementation(async (_slug: string, version: number) =>
      mkArtifact({ version, content: `# version ${version}` }))
    await mount(mkArtifact({ version: 2 }))
    await pickVersion('v1')
    fireEvent.click(await screen.findByRole('button', { description: 'Revert to v1' }))
    await screen.findByRole('dialog', { name: 'Revert' })
    await pickVersion('v2')
    await screen.findByText('# version 2')
    const question = screen.getByRole('dialog', { name: 'Revert' })
    expect(question.querySelector('p')?.textContent).toBe(i18nT('pages.artifactDetailPage.revert_confirm', { version: 1, newVersion: 3 }))
    await confirmAction('Revert')
    await waitFor(() => expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
      content: '# version 1', event_type: 'reverted', from_version: 1,
    }))
    await waitFor(() => expect(screen.getByRole('combobox', { name: /Version/i })).toBeEnabled())
  })

  it.each(['succeeds', 'fails'] as const)('leaves the next artifact untouched when the previous artifact\'s revert %s after navigation', async (outcome) => {
    let resolveWrite!: (value: object) => void
    let rejectWrite!: (reason: Error) => void
    const write = new Promise<object>((resolve, reject) => { resolveWrite = resolve; rejectWrite = reject })
    const other = mkArtifact({ slug: 'other', name: 'Other document' })
    vi.mocked(api).artifact = vi.fn().mockImplementation(async (slug: string) => slug === SLUG ? mkArtifact() : other)
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ versions: [1, 2] })
    vi.mocked(api).artifactVersion = vi.fn().mockImplementation(async (slug: string, version: number) =>
      mkArtifact({ slug, version, content: `# ${slug} version ${version}` }))
    vi.mocked(api).updateArtifact = vi.fn().mockImplementation((slug: string) =>
      slug === SLUG ? write : Promise.reject(new Error('Other write refused')))
    const { queryClient } = renderRoute()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    await screen.findByText('CR Queue')
    await pickVersion('v1')
    fireEvent.click(await screen.findByRole('button', { description: 'Revert to v1' }))
    await screen.findByRole('dialog', { name: 'Revert' })
    await confirmAction('Revert')
    await waitFor(() => expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
      content: `# ${SLUG} version 1`, event_type: 'reverted', from_version: 1,
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Other artifact' }))
    await screen.findByText('Other document')
    await pickVersion('v1')
    await screen.findByText('# other version 1')
    fireEvent.click(screen.getByLabelText('Remove tag ops'))
    await screen.findByText('Other write refused')
    const expectOtherState = () => {
      expect(screen.getByRole('combobox', { name: /Version/i })).toBeEnabled()
      expect(screen.getByRole('combobox', { name: /Version/i })).toHaveTextContent('v1')
      expect(screen.getByText('Other write refused')).toBeInTheDocument()
      expect(screen.queryByText('Revert refused')).not.toBeInTheDocument()
    }
    expectOtherState()
    await act(async () => {
      if (outcome === 'succeeds') resolveWrite({})
      else rejectWrite(new Error('Revert refused'))
    })
    if (outcome === 'succeeds') {
      await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['artifact-events', SLUG] }))
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['artifact', SLUG] })
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['artifact-versions', SLUG] })
    }
    expectOtherState()
  })

  it('withdraws the revert question when the route moves to another artifact', async () => {
    const other = mkArtifact({ slug: 'other', name: 'Other document' })
    vi.mocked(api).artifact = vi.fn().mockImplementation(async (slug: string) => slug === SLUG ? mkArtifact() : other)
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ versions: [1, 2] })
    vi.mocked(api).artifactVersion = vi.fn().mockImplementation(async (slug: string, version: number) =>
      mkArtifact({ slug, version, content: `# ${slug} version ${version}` }))
    vi.mocked(api).updateArtifact = vi.fn().mockResolvedValue({})
    renderRoute()
    await screen.findByText('CR Queue')
    await pickVersion('v1')
    fireEvent.click(await screen.findByRole('button', { description: 'Revert to v1' }))
    await screen.findByRole('dialog', { name: 'Revert' })
    fireEvent.click(screen.getByRole('button', { name: 'Other artifact' }))
    await screen.findByText('Other document')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Revert' })).not.toBeInTheDocument())
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
    expect(screen.getByRole('combobox', { name: /Version/i })).toBeEnabled()
  })

  it('silent Save posts the buffer without a version bump and stays in the editor', async () => {
    await mount(mkArtifact())
    await typeIntoEditor('# edited body')
    fireEvent.click(saveBtn())
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
        content: '# edited body',
        snapshot: false,
      }),
    )
    // Silent save keeps the user in the editor so they can keep iterating.
    expect(await screen.findByLabelText('body editor')).toBeInTheDocument()
  })

  it('Snapshot bumps the version and drops out of the editor', async () => {
    await mount(mkArtifact())
    await typeIntoEditor('# snapshot me')
    await chooseMore(/^Snapshot/)
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
        content: '# snapshot me',
        snapshot: true,
      }),
    )
    // A snapshot is a deliberate checkpoint, so the editor closes.
    await waitFor(() => expect(screen.queryByLabelText('body editor')).toBeNull())
  })

  it('surfaces a save failure instead of silently dropping the buffer', async () => {
    await mount(mkArtifact())
    vi.mocked(api).updateArtifact = vi.fn().mockRejectedValue(new Error('disk full'))
    await typeIntoEditor('# will fail')
    fireEvent.click(saveBtn())
    await waitFor(() => expect(screen.getByText('disk full')).toBeInTheDocument())
    // The buffer is still open and still dirty — the user can copy their work out.
    expect(screen.getByLabelText('body editor')).toBeInTheDocument()
    expect(screen.getByText('• unsaved changes')).toBeInTheDocument()
  })

  it('Cmd+S saves silently and Cmd+Shift+S snapshots', async () => {
    await mount(mkArtifact())
    await typeIntoEditor('# keyboard')
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
        content: '# keyboard',
        snapshot: false,
      }),
    )
    fireEvent.keyDown(document, { key: 's', metaKey: true, shiftKey: true })
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
        content: '# keyboard',
        snapshot: true,
      }),
    )
  })

  it('Cmd+Shift+S with an uppercase key still snapshots', async () => {
    // With Shift (or Caps Lock) held, the browser reports e.key as 'S', not
    // 's'. An exact-case match would miss it and let AppKit's word-select fire;
    // a case-insensitive match keeps the snapshot branch reachable.
    await mount(mkArtifact())
    await typeIntoEditor('# keyboard')
    fireEvent.keyDown(document, { key: 'S', metaKey: true, shiftKey: true })
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
        content: '# keyboard',
        snapshot: true,
      }),
    )
  })

  it('claims a clean-buffer Cmd+S instead of letting it fall through, without saving', async () => {
    // Opening the editor without typing leaves the buffer clean. The chord must
    // still be claimed (preventDefault) so AppKit does not select the word under
    // the cursor, but no redundant write is issued.
    await mount(mkArtifact())
    fireEvent.click(screen.getByRole('button', { description: 'Edit content' }))
    await screen.findByLabelText('body editor')
    const evt = new KeyboardEvent('keydown', {
      key: 's',
      metaKey: true,
      bubbles: true,
      cancelable: true,
    })
    document.dispatchEvent(evt)
    expect(evt.defaultPrevented).toBe(true)
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
  })

  it('still saves when the chord was already defaultPrevented upstream', async () => {
    // This editor wires no onSave into Pierre, but Pierre's capture handler
    // still preventDefaults Cmd+S and then no-ops. So by the time the chord
    // reaches this document handler it is already defaultPrevented yet carries
    // no save. Gating on !e.defaultPrevented here would drop both the save and
    // the snapshot; this handler is the only one that actually persists.
    await mount(mkArtifact())
    await typeIntoEditor('# keyboard')
    const evt = new KeyboardEvent('keydown', {
      key: 's',
      metaKey: true,
      bubbles: true,
      cancelable: true,
    })
    evt.preventDefault() // Pierre's capture handler already claimed it.
    expect(evt.defaultPrevented).toBe(true)
    act(() => { document.dispatchEvent(evt) })
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
        content: '# keyboard',
        snapshot: false,
      }),
    )
  })

  it('Escape and Cancel both gate a dirty discard behind a confirm', async () => {
    await mount(mkArtifact())
    await typeIntoEditor('# unsaved work')
    // The guard is the in-app dialog, never window.confirm — the native
    // confirm freezes the renderer's event loop.
    const confirmSpy = vi.spyOn(window, 'confirm')
    fireEvent.keyDown(document, { key: 'Escape' })
    const first = await screen.findByRole('dialog')
    expect(within(first).getByText('Discard unsaved changes?')).toBeInTheDocument()
    fireEvent.click(within(first).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    // Declined — the buffer survives.
    expect(screen.getByLabelText('body editor')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { description: /Cancel \(Esc\)/i }))
    const second = await screen.findByRole('dialog')
    fireEvent.click(within(second).getByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(screen.queryByLabelText('body editor')).toBeNull())
    expect(confirmSpy).not.toHaveBeenCalled()
  })

  it('ignores Cmd+S while the discard dialog is open', async () => {
    // The native confirm blocked the event loop, so no shortcut could fire
    // mid-question; the async dialog must restore that property — a mid-dialog
    // save would persist the very draft the user is about to discard.
    await mount(mkArtifact())
    await typeIntoEditor('# unsaved work')
    fireEvent.keyDown(document, { key: 'Escape' })
    await screen.findByRole('dialog')
    fireEvent.keyDown(document, { key: 's', metaKey: true })
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('registers a beforeunload guard only while the buffer is dirty', async () => {
    await mount(mkArtifact())
    const addSpy = vi.spyOn(window, 'addEventListener')
    await typeIntoEditor('# guard me')
    await waitFor(() =>
      expect(addSpy.mock.calls.some(([type]) => type === 'beforeunload')).toBe(true),
    )
    const evt = new Event('beforeunload', { cancelable: true })
    const prevented = !window.dispatchEvent(evt)
    expect(prevented).toBe(true)
  })

  it('toggles the rendered preview of the edit buffer without committing it', async () => {
    await mount(mkArtifact())
    await typeIntoEditor('# preview me')
    await chooseMore('Preview')
    // Preview swaps the textarea for the rendered body; nothing was posted.
    await waitFor(() => expect(screen.queryByLabelText('body editor')).toBeNull())
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
    expect(screen.getByText('• unsaved changes')).toBeInTheDocument()
  })

  it('snapshots live state when the record is live_dirty, and reports failures', async () => {
    await mount(mkArtifact({ live_dirty: true }))
    await chooseMore('Snapshot')
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, { snapshot: true }),
    )
    // The snapshot holds `saving` (and so disables the Version select) until its three refetches land.
    await waitFor(() => expect(screen.getByRole('combobox', { name: /Version/i })).toBeEnabled())
    vi.mocked(api).updateArtifact = vi.fn().mockRejectedValue(new Error('snapshot refused'))
    // The rejected mock settles in microtasks, so the click that starts the handler owns those updates.
    const snapshotItem = await findMoreItem('Snapshot')
    await act(async () => { fireEvent.click(snapshotItem) })
    await waitFor(() => expect(screen.getByText('snapshot refused')).toBeInTheDocument())
  })

  // ── revert ────────────────────────────────────────────────────────────────
  it('a declined revert confirm leaves the artifact untouched', async () => {
    vi.mocked(api).artifactVersion = vi
      .fn()
      .mockResolvedValue(mkArtifact({ version: 1, content: '# old' }))
    await mount(mkArtifact({ version: 2 }))
    await pickVersion('v1')
    const revert = await screen.findByRole('button', { description: 'Revert to v1' })
    const confirmSpy = vi.spyOn(window, 'confirm')
    fireEvent.click(revert)
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
  })

  it('surfaces a revert failure', async () => {
    vi.mocked(api).artifactVersion = vi
      .fn()
      .mockResolvedValueOnce(mkArtifact({ version: 1, content: '# old' }))
      .mockRejectedValue(new Error('version gone'))
    await mount(mkArtifact({ version: 2 }))
    await pickVersion('v1')
    fireEvent.click(await screen.findByRole('button', { description: 'Revert to v1' }))
    await confirmAction('Revert')
    await waitFor(() => expect(screen.getByText('version gone')).toBeInTheDocument())
  })

  it('returning to Live from a historical version clears the selection', async () => {
    vi.mocked(api).artifactVersion = vi
      .fn()
      .mockResolvedValue(mkArtifact({ version: 1, content: '# old' }))
    await mount(mkArtifact({ version: 2 }))
    await pickVersion('v1')
    await waitFor(() => expect(screen.getByRole('button', { description: 'Revert to v1' })).toBeInTheDocument())
    await pickVersion('Live')
    // Revert is meaningless on Live, so the control disappears again.
    await waitFor(() => expect(screen.queryByRole('button', { description: 'Revert to v1' })).toBeNull())
    expect(screen.getByText(/Showing Live \(v2\)/)).toBeInTheDocument()
  })

  // ── document type ─────────────────────────────────────────────────────────
  it('changing the document type patches the record and reports failures', async () => {
    await mount(mkArtifact({ kind: 'markdown' }))
    fireEvent.click(screen.getByRole('combobox', { name: 'Document type' }))
    fireEvent.click(await screen.findByRole('option', { name: 'text' }))
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, { kind: 'text' }),
    )
    vi.mocked(api).updateArtifact = vi.fn().mockRejectedValue(new Error('kind locked'))
    fireEvent.click(screen.getByRole('combobox', { name: 'Document type' }))
    fireEvent.click(await screen.findByRole('option', { name: 'json' }))
    await waitFor(() => expect(screen.getByText('kind locked')).toBeInTheDocument())
  })

  it('re-picking the current type is a no-op', async () => {
    await mount(mkArtifact({ kind: 'markdown' }))
    fireEvent.click(screen.getByRole('combobox', { name: 'Document type' }))
    fireEvent.click(await screen.findByRole('option', { name: 'markdown' }))
    await waitFor(() => expect(screen.getByText('CR Queue')).toBeInTheDocument())
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
  })

  // ── tags ──────────────────────────────────────────────────────────────────
  it('removes a tag through a metadata-only patch', async () => {
    await mount(mkArtifact({ tags: ['ops', 'cr'] }))
    fireEvent.click(screen.getByLabelText('Remove tag ops'))
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, { tags: ['cr'] }),
    )
  })

  it('hands focus to the add-tag button when a tag is removed', async () => {
    await mount(mkArtifact({ tags: ['ops', 'cr'] }))
    const remove = screen.getByLabelText('Remove tag ops')
    remove.focus()
    fireEvent.click(remove)
    expect(screen.getByLabelText('Add a tag')).toHaveFocus()
  })

  it('surfaces a tag-write failure', async () => {
    await mount(mkArtifact({ tags: ['ops'] }))
    vi.mocked(api).updateArtifact = vi.fn().mockRejectedValue(new Error('tags rejected'))
    fireEvent.click(screen.getByLabelText('Remove tag ops'))
    await waitFor(() => expect(screen.getByText('tags rejected')).toBeInTheDocument())
  })

  it('a duplicate tag closes the input without a write', async () => {
    await mount(mkArtifact({ tags: ['ops'] }))
    fireEvent.click(screen.getByLabelText('Add a tag'))
    const input = await screen.findByLabelText('Add a tag')
    fireEvent.change(input, { target: { value: 'OPS' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(screen.getByLabelText('Add a tag').tagName).toBe('BUTTON'))
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
  })

  it('space and comma both commit a tag; Escape abandons it', async () => {
    await mount(mkArtifact({ tags: [] }))
    fireEvent.click(screen.getByLabelText('Add a tag'))
    let input = await screen.findByLabelText('Add a tag')
    fireEvent.change(input, { target: { value: 'oncall' } })
    fireEvent.keyDown(input, { key: ',' })
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, { tags: ['oncall'] }),
    )
    fireEvent.click(screen.getByLabelText('Add a tag'))
    input = await screen.findByLabelText('Add a tag')
    fireEvent.change(input, { target: { value: 'draft' } })
    fireEvent.keyDown(input, { key: 'Escape' })
    await waitFor(() => expect(screen.getByLabelText('Add a tag').tagName).toBe('BUTTON'))
    expect(vi.mocked(api).updateArtifact).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['Escape', 'draft'],
    ['Enter', 'release'],
    [',', 'oncall'],
  ])('returns focus to the add-tag button when %s closes the input', async (key, tag) => {
    await mount(mkArtifact({ tags: [] }))
    fireEvent.click(screen.getByLabelText('Add a tag'))
    const input = await screen.findByLabelText('Add a tag')
    input.focus()
    fireEvent.change(input, { target: { value: tag } })
    fireEvent.keyDown(input, { key })
    await waitFor(() => expect(screen.getByLabelText('Add a tag').tagName).toBe('BUTTON'))
    expect(screen.getByLabelText('Add a tag')).toHaveFocus()
  })

  it.each([['Enter'], [' ']])(
    'cancels the default of a %j that closes the tag input, so it cannot click the refocused button',
    async (key) => {
      await mount(mkArtifact({ tags: [] }))
      fireEvent.click(screen.getByLabelText('Add a tag'))
      const input = await screen.findByLabelText('Add a tag')
      fireEvent.change(input, { target: { value: 'release' } })
      // fireEvent returns false when a handler called preventDefault.
      expect(fireEvent.keyDown(input, { key })).toBe(false)
    },
  )

  it('leaves focus alone when the tag input closes on blur', async () => {
    await mount(mkArtifact({ tags: [] }))
    fireEvent.click(screen.getByLabelText('Add a tag'))
    const input = await screen.findByLabelText('Add a tag')
    fireEvent.blur(input)
    await waitFor(() => expect(screen.getByLabelText('Add a tag').tagName).toBe('BUTTON'))
    expect(screen.getByLabelText('Add a tag')).not.toHaveFocus()
  })

  it('blurring the tag input commits a typed tag and discards an empty one', async () => {
    await mount(mkArtifact({ tags: [] }))
    fireEvent.click(screen.getByLabelText('Add a tag'))
    let input = await screen.findByLabelText('Add a tag')
    fireEvent.blur(input)
    // Nothing typed → the input just closes.
    await waitFor(() => expect(screen.getByLabelText('Add a tag').tagName).toBe('BUTTON'))
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
    fireEvent.click(screen.getByLabelText('Add a tag'))
    input = await screen.findByLabelText('Add a tag')
    fireEvent.change(input, { target: { value: 'weekly' } })
    fireEvent.blur(input)
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, { tags: ['weekly'] }),
    )
  })

  // ── star / rename ─────────────────────────────────────────────────────────
  it('starring patches the pinned flag and reports a failure', async () => {
    vi.mocked(api).setArtifactPinned = vi.fn().mockResolvedValue({})
    await mount(mkArtifact({ pinned: false }))
    fireEvent.click(screen.getByLabelText('Star artifact'))
    await waitFor(() => expect(vi.mocked(api).setArtifactPinned).toHaveBeenCalledWith(SLUG, true))
    await waitFor(() => expect(screen.getByLabelText(/Remove star/i)).toBeInTheDocument())
    vi.mocked(api).setArtifactPinned = vi.fn().mockRejectedValue(new Error('pin refused'))
    fireEvent.click(screen.getByLabelText(/Remove star/i))
    await waitFor(() => expect(screen.getByText('pin refused')).toBeInTheDocument())
  })

  it('renaming patches the name; a rejected rename surfaces', async () => {
    await mount(mkArtifact())
    fireEvent.click(screen.getByRole('button', { description: 'Rename this artifact' }))
    const field = await screen.findByLabelText('Artifact name')
    fireEvent.change(field, { target: { value: 'Release plan' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, { name: 'Release plan' }),
    )
    vi.mocked(api).updateArtifact = vi.fn().mockRejectedValue(new Error('name taken'))
    fireEvent.click(screen.getByRole('button', { description: 'Rename this artifact' }))
    const field2 = await screen.findByLabelText('Artifact name')
    fireEvent.change(field2, { target: { value: 'Something else' } })
    fireEvent.blur(field2)
    await waitFor(() => expect(screen.getByText('name taken')).toBeInTheDocument())
  })

  it('Escape abandons a rename without a write', async () => {
    await mount(mkArtifact())
    fireEvent.click(screen.getByRole('button', { description: 'Rename this artifact' }))
    const field = await screen.findByLabelText('Artifact name')
    fireEvent.change(field, { target: { value: 'discarded' } })
    fireEvent.keyDown(field, { key: 'Escape' })
    await waitFor(() => expect(screen.getByRole('button', { description: 'Rename this artifact' })).toBeInTheDocument())
    expect(vi.mocked(api).updateArtifact).not.toHaveBeenCalled()
  })

  // ── download ──────────────────────────────────────────────────────────────
  /** Capture the synthesized <a> the download handler clicks. */
  function captureDownload() {
    const seen: { download: string; type: string }[] = []
    const blobTypes: string[] = []
    const origCreate = URL.createObjectURL
    URL.createObjectURL = vi.fn((b: Blob) => {
      blobTypes.push(b.type)
      return 'blob:download'
    }) as typeof URL.createObjectURL
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function mockClick(this: HTMLAnchorElement) {
        seen.push({ download: this.download, type: blobTypes[blobTypes.length - 1] ?? '' })
      })
    return {
      seen,
      restore: () => {
        clickSpy.mockRestore()
        URL.createObjectURL = origCreate
      },
    }
  }

  it.each([
    ['markdown' as const, 'md', 'text/plain'],
    ['text' as const, 'txt', 'text/plain'],
    ['json' as const, 'json', 'application/json'],
    ['svg' as const, 'svg', 'image/svg+xml'],
  ])('downloads a %s artifact as .%s', async (kind, ext, mime) => {
    const cap = captureDownload()
    try {
      await mount(mkArtifact({ kind, content: 'body', name: 'CR Queue' }))
      await chooseMore('Download')
      await waitFor(() => expect(cap.seen.length).toBe(1))
      expect(cap.seen[0].download).toBe(`CR Queue-v2.${ext}`)
      expect(cap.seen[0].type).toBe(mime)
    } finally {
      cap.restore()
    }
  })

  it('downloads a widget as standalone html and strips unsafe filename chars', async () => {
    const cap = captureDownload()
    try {
      await mount(mkArtifact({ kind: 'widget', name: 'CR/Queue: v2?', content: '<b>hi</b>' }))
      await chooseMore('Download')
      await waitFor(() => expect(cap.seen.length).toBe(1))
      expect(cap.seen[0].download).toBe('CRQueue v2-v2.html')
      expect(cap.seen[0].type).toBe('text/html')
    } finally {
      cap.restore()
    }
  })

  it('falls back to the slug when the name has no safe characters left', async () => {
    const cap = captureDownload()
    try {
      await mount(mkArtifact({ kind: 'markdown', name: '???', content: 'x' }))
      await chooseMore('Download')
      await waitFor(() => expect(cap.seen.length).toBe(1))
      expect(cap.seen[0].download).toBe(`${SLUG}-v2.md`)
    } finally {
      cap.restore()
    }
  })

  const WEBVIEW_UA = 'Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP2A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/126.0 Mobile Safari/537.36'

  it.each([
    ['markdown' as const, 'CR Queue-v2.md', 'text/plain'],
    ['widget' as const, 'CR Queue-v2.html', 'text/html'],
  ])('in an Android in-app browser a %s downloads the same bytes from a gateway URL, not a blob', async (kind, name, mime) => {
    const ua = vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(WEBVIEW_UA)
    vi.mocked(api).artifactDownloadUrl = vi.fn().mockResolvedValue({ url: '/api/artifact-downloads/abc' })
    const hrefs: string[] = []
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function mockClick(this: HTMLAnchorElement) {
        hrefs.push(`${this.getAttribute('href')} ${this.download}`)
      })
    const create = vi.fn(() => 'blob:download')
    const origCreate = URL.createObjectURL
    URL.createObjectURL = create as typeof URL.createObjectURL
    try {
      await mount(mkArtifact({ kind, content: 'body', name: 'CR Queue' }))
      await chooseMore('Download')
      await waitFor(() => expect(hrefs.length).toBe(1))
      expect(hrefs[0]).toBe(`/api/artifact-downloads/abc ${name}`)
      const [sentName, sentType, sentBody] = vi.mocked(api).artifactDownloadUrl.mock.calls[0]
      expect([sentName, sentType]).toEqual([name, mime])
      // A widget sends the page's own export, which carries its CSP, not the raw content.
      if (kind === 'widget') expect(sentBody).toContain('Content-Security-Policy')
      else expect(sentBody).toBe('body')
      expect(create).not.toHaveBeenCalled()
    } finally {
      click.mockRestore()
      ua.mockRestore()
      URL.createObjectURL = origCreate
    }
  })

  it('in an Android in-app browser a failed hand-off shows an error and builds no blob', async () => {
    const ua = vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(WEBVIEW_UA)
    vi.mocked(api).artifactDownloadUrl = vi.fn().mockRejectedValue(new Error('offline'))
    const cap = captureDownload()
    try {
      await mount(mkArtifact({ kind: 'markdown', content: 'body', name: 'CR Queue' }))
      await chooseMore('Download')
      expect(await screen.findByText('Download failed')).toBeInTheDocument()
      expect(cap.seen).toEqual([])
    } finally {
      cap.restore()
      ua.mockRestore()
    }
  })

  // ── publish + popout toolbar branches ─────────────────────────────────────
  it('the Publish button toggles the publish panel', async () => {
    await mount(mkArtifact())
    await chooseMore('Publish')
    expect(await screen.findByText('publish hub stub')).toBeInTheDocument()
    fireEvent.click(screen.getByText('close hub'))
    await waitFor(() => expect(screen.queryByText('publish hub stub')).toBeNull())
  })

  it('a popped-out artifact swaps the pop-out control for Focus + Bring back', async () => {
    poppedOut = true
    await mount(mkArtifact())
    await chooseMore('Focus popped-out window')
    await chooseMore('Bring artifact back to this window')
    expect(popoutCalls).toEqual([`focus:${SLUG}`, `back:${SLUG}`])
    expect(await hasMoreItem('Pop out to window')).toBe(false)
  })

  // ── toolbar row: at most two actions, the rest in "More" ──────────────────
  /** Action buttons in the toolbar row itself (the version select is a combobox). */
  const rowButtons = () => {
    const row = document.querySelector('.mc-art-toolbar') as HTMLElement
    return within(row).getAllByRole('button').map((b) => b.getAttribute('aria-label') ?? b.textContent?.trim())
  }

  it('keeps Edit and the companion chat in the row and everything else in More', async () => {
    await mount(mkArtifact())
    expect(rowButtons()).toEqual(['Edit content', 'Toggle agent chat', 'More actions'])
  })

  it('keeps Save and Cancel in the row while editing', async () => {
    await mount(mkArtifact())
    await typeIntoEditor('# x')
    expect(rowButtons()).toEqual([expect.stringMatching(/^Save/), expect.stringMatching(/Cancel/), 'More actions'])
  })

  it('puts Revert in the Edit slot on a historical version', async () => {
    vi.mocked(api).artifactVersion = vi.fn().mockResolvedValue(mkArtifact({ version: 1, content: '# old' }))
    await mount(mkArtifact({ version: 2 }))
    await pickVersion('v1')
    await screen.findByRole('button', { description: 'Revert to v1' })
    expect(rowButtons()).toEqual(['Revert to v1', 'Toggle agent chat', 'More actions'])
  })

  it('opens More from the keyboard and moves focus into the menu', async () => {
    await mount(mkArtifact())
    const trigger = moreButton()
    act(() => { trigger.focus() })
    fireEvent.keyDown(trigger, { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    expect(trigger).toHaveAttribute('aria-expanded', 'true')
    await waitFor(() => expect(menu.contains(document.activeElement)).toBe(true))
    fireEvent.keyDown(menu, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    expect(document.activeElement).toBe(trigger)
  })

  it('Pop out to window opens the artifact in its own window from More', async () => {
    await mount(mkArtifact())
    await chooseMore('Pop out to window')
    expect(popoutCalls).toEqual([`open:${SLUG}`])
  })

  it('Full width toggles the reading width from More and keeps the menu open', async () => {
    await mount(mkArtifact())
    const item = await findMoreItem('Full width')
    expect(item).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(item)
    await waitFor(() => expect(screen.getByRole('menuitemcheckbox', { name: 'Full width' })).toHaveAttribute('aria-checked', 'true'))
  })

  it('Publish reports its open state on the menu item', async () => {
    await mount(mkArtifact())
    await chooseMore('Publish')
    await screen.findByText('publish hub stub')
    expect(await findMoreItem('Publish')).toHaveAttribute('aria-checked', 'true')
  })

  // ── comments ──────────────────────────────────────────────────────────────
  it('adds a document-level comment from the sidebar', async () => {
    vi.mocked(api).postArtifactComment = vi.fn().mockResolvedValue({})
    await mount(mkArtifact())
    await chooseMore(/(Show|Hide) comments/)
    fireEvent.click(await screen.findByText('Add comment'))
    const box = await screen.findByPlaceholderText(/Add a comment on the whole artifact/i)
    fireEvent.change(box, { target: { value: 'needs a summary' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() =>
      expect(vi.mocked(api).postArtifactComment).toHaveBeenCalledWith(SLUG, {
        text: 'needs a summary',
        scope: 'private',
      }),
    )
  })

  it('drives review / resolve / delete / edit from the comment sidebar', async () => {
    vi.mocked(api).artifactComments = vi
      .fn()
      .mockResolvedValue({ comments: [mkComment()] })
    vi.mocked(api).markCommentReview = vi.fn().mockResolvedValue({})
    vi.mocked(api).resolveComment = vi.fn().mockResolvedValue({})
    vi.mocked(api).deleteArtifactComment = vi.fn().mockResolvedValue({})
    vi.mocked(api).editArtifactComment = vi.fn().mockResolvedValue({})
    await mount(mkArtifact())
    // The sidebar auto-reveals once the artifact has a comment.
    await screen.findByText('first review note')
    fireEvent.click(screen.getByTitle('Advance to Review'))
    await waitFor(() => expect(vi.mocked(api).markCommentReview).toHaveBeenCalledWith(SLUG, 'c1'))
    fireEvent.click(screen.getByTitle('Resolve (human-only)'))
    await waitFor(() => expect(vi.mocked(api).resolveComment).toHaveBeenCalledWith(SLUG, 'c1'))
    fireEvent.click(screen.getByTitle('Edit comment'))
    const editor = await screen.findByPlaceholderText('Edit comment…')
    fireEvent.change(editor, { target: { value: 'revised note' } })
    fireEvent.keyDown(editor, { key: 'Enter' })
    await waitFor(() =>
      expect(vi.mocked(api).editArtifactComment).toHaveBeenCalledWith(SLUG, 'c1', {
        text: 'revised note',
      }),
    )
    fireEvent.click(screen.getByTitle('Delete'))
    await waitFor(() =>
      expect(vi.mocked(api).deleteArtifactComment).toHaveBeenCalledWith(SLUG, 'c1'),
    )
  })

  it('replying to a resolved thread reopens it; replying to an open one does not', async () => {
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [mkComment({ id: 'r1', status: 'resolved', body: 'closed note' })],
    })
    vi.mocked(api).replyArtifactComment = vi.fn().mockResolvedValue({})
    vi.mocked(api).reopenComment = vi.fn().mockResolvedValue({})
    await mount(mkArtifact())
    // Resolved threads are collapsed behind a reveal toggle.
    fireEvent.click(await screen.findByText(/1 resolved/))
    fireEvent.click(await screen.findByTitle('Reply'))
    const box = await screen.findByPlaceholderText('Reply…')
    fireEvent.change(box, { target: { value: 'one more thing' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() =>
      expect(vi.mocked(api).replyArtifactComment).toHaveBeenCalledWith(SLUG, 'r1', {
        text: 'one more thing',
      }),
    )
    // The auto-reopen is what keeps a resolved thread from swallowing a reply.
    await waitFor(() => expect(vi.mocked(api).reopenComment).toHaveBeenCalledWith(SLUG, 'r1'))
  })

  it('reopens a resolved thread from its own control', async () => {
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [mkComment({ id: 'r2', status: 'resolved', body: 'done note' })],
    })
    vi.mocked(api).reopenComment = vi.fn().mockResolvedValue({})
    await mount(mkArtifact())
    fireEvent.click(await screen.findByText(/1 resolved/))
    fireEvent.click(await screen.findByTitle('Reopen this thread'))
    await waitFor(() => expect(vi.mocked(api).reopenComment).toHaveBeenCalledWith(SLUG, 'r2'))
  })

  it('refetches comments when a mutation fails', async () => {
    const comments = vi.fn().mockResolvedValue({ comments: [mkComment()] })
    vi.mocked(api).artifactComments = comments
    vi.mocked(api).resolveComment = vi.fn().mockRejectedValue(new Error('nope'))
    await mount(mkArtifact())
    await screen.findByText('first review note')
    const before = comments.mock.calls.length
    fireEvent.click(screen.getByTitle('Resolve (human-only)'))
    // A failed mutation didn't change server state, so it only refetches locally.
    await waitFor(() => expect(comments.mock.calls.length).toBeGreaterThan(before))
  })

  it('clicking an anchored comment in the body opens its thread and marks it read', async () => {
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [
        mkComment({ id: 'a1', anchor: { quote: 'Doc' } }),
        mkComment({ id: 'a2', parent_id: 'a1', thread_id: 'a1', body: 'a reply' }),
      ],
    })
    await mount(mkArtifact())
    fireEvent.click(await screen.findByText('activate a1'))
    // Both the root and its reply are marked read together.
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem(`mc-cmt-read:${SLUG}`) || '[]').sort())
        .toEqual(['a1', 'a2']),
    )
  })

  it('scrolls the body to an anchored comment clicked in the sidebar', async () => {
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [mkComment({ id: 's1', anchor: { quote: 'Doc' } })],
    })
    await mount(mkArtifact())
    const row = await screen.findByTitle('Scroll to the highlighted text')
    fireEvent.click(row)
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem(`mc-cmt-read:${SLUG}`) || '[]'))
        .toEqual(['s1']),
    )
  })

  it('routes an iframe artifact comment click through the iframe scroll bridge', async () => {
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [mkComment({ id: 'w1', anchor: { quote: 'hi' } })],
    })
    await mount(mkArtifact({ kind: 'widget', content: '<b>hi</b>' }))
    fireEvent.click(await screen.findByTitle('Scroll to the highlighted text'))
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem(`mc-cmt-read:${SLUG}`) || '[]'))
        .toEqual(['w1']),
    )
  })

  it('recovers from a corrupt read-marker entry in local storage', async () => {
    localStorage.setItem(`mc-cmt-read:${SLUG}`, 'not-json')
    vi.mocked(api).artifactComments = vi
      .fn()
      .mockResolvedValue({ comments: [mkComment()] })
    await mount(mkArtifact())
    // A corrupt marker must not take the page down — it just reads as "unread".
    expect(await screen.findByText('first review note')).toBeInTheDocument()
  })

  // ── not-found ─────────────────────────────────────────────────────────────
  it('reports a snapshot fetch that yields no record as a load failure, with a way back', async () => {
    // The detail query succeeds but the snapshot query settles in error (a
    // record-less answer is one, not an absence) — the page used to fall through
    // to the bare "Not found." as if the snapshot simply did not exist. It now
    // renders the shared notice with the agent hand-off plus Back to Live.
    vi.mocked(api).artifactVersion = vi.fn().mockResolvedValue(undefined)
    await mount(mkArtifact({ version: 2 }))
    await pickVersion('v1')
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent(/Failed to load artifact/i)
    expect(screen.queryByText('Not found.')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Back to Live' })).toBeInTheDocument()
  })

  // ── nav guards while dirty ────────────────────────────────────────────────
  it('Back and the version picker both confirm before discarding a buffer', async () => {
    vi.mocked(api).artifactVersion = vi
      .fn()
      .mockResolvedValue(mkArtifact({ version: 1, content: '# old' }))
    await mount(mkArtifact({ version: 2 }))
    await typeIntoEditor('# in progress')
    const confirmSpy = vi.spyOn(window, 'confirm')
    fireEvent.click(screen.getByText('Back'))
    const backDialog = await screen.findByRole('dialog')
    expect(within(backDialog).getByText('Discard unsaved changes?')).toBeInTheDocument()
    fireEvent.click(within(backDialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    // Declined — still on the artifact, buffer intact.
    expect(screen.queryByText('library page')).toBeNull()
    expect(screen.getByLabelText('body editor')).toBeInTheDocument()
    await pickVersion('v1')
    // The picker is gated the same way, so the buffer survives that too.
    const pickerDialog = await screen.findByRole('dialog')
    fireEvent.click(within(pickerDialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByLabelText('body editor')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Back'))
    const confirmedDialog = await screen.findByRole('dialog')
    fireEvent.click(within(confirmedDialog).getByRole('button', { name: 'Discard changes' }))
    expect(await screen.findByText('library page')).toBeInTheDocument()
    expect(confirmSpy).not.toHaveBeenCalled()
  })

  // ── companion chat ────────────────────────────────────────────────────────
  it('the sidebar ask-agent action stages the address prompt on a new session', async () => {
    vi.mocked(api).artifactComments = vi
      .fn()
      .mockResolvedValue({ comments: [mkComment()] })
    vi.mocked(api).createChatSlot = vi
      .fn()
      .mockResolvedValue({ key: 'slot-new', title: 'Artifact: CR Queue' })
    vi.mocked(api).chatSlotContext = vi.fn().mockResolvedValue({ ok: true })
    await mount(mkArtifact())
    fireEvent.click(await screen.findByText('Draft a prompt in chat'))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    // The prompt is STAGED, never auto-sent — the embedded composer picks it up.
    await waitFor(() =>
      expect(sessionStorage.getItem('kirocrew_prefill')).toMatch(/open comment/),
    )
  })

  it('surfaces a failure to create the companion session', async () => {
    vi.mocked(api).createChatSlot = vi.fn().mockRejectedValue(new Error('no slot capacity'))
    await mount(mkArtifact())
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByText('no slot capacity')).toBeInTheDocument())
  })

  it('a failed Send to a session create shows the cause on its own line under the title', async () => {
    vi.mocked(api).createChatSlot = vi.fn().mockRejectedValue(new Error('Kiro Crew is restarting'))
    await mount(mkArtifact())
    fireEvent.click(await findMoreItem('Send to a session'))
    fireEvent.click(await screen.findByRole('menuitem', { name: 'New session' }))
    const cause = await screen.findByText('Kiro Crew is restarting')
    expect(cause.tagName).toBe('SPAN')
    expect(cause.className).toContain('block')
    expect(cause.closest('[role="alert"]')?.textContent).toContain('Could not start a session')
  })

  it('closing the chat panel keeps the session and does not reopen it', async () => {
    vi.mocked(api).createChatSlot = vi
      .fn()
      .mockResolvedValue({ key: 'slot-new', title: 'Artifact: CR Queue' })
    vi.mocked(api).chatSlotContext = vi.fn().mockResolvedValue({ ok: true })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([
      { key: 'slot-new', title: 'Artifact: CR Queue', messages: 0, running: false, artifact: SLUG },
    ])
    await mount(mkArtifact())
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await screen.findByTestId('chat-page')
    fireEvent.click(screen.getByLabelText('Close chat panel'))
    await waitFor(() => expect(screen.queryByTestId('chat-page')).toBeNull())
    expect(vi.mocked(api).deleteChatSlot).not.toHaveBeenCalled()
  })

  it('the full-page escape hatch routes to the bound session', async () => {
    vi.mocked(api).createChatSlot = vi
      .fn()
      .mockResolvedValue({ key: 'slot-new', title: 'Artifact: CR Queue' })
    vi.mocked(api).chatSlotContext = vi.fn().mockResolvedValue({ ok: true })
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([
      { key: 'slot-new', title: 'Artifact: CR Queue', messages: 0, running: false, artifact: SLUG },
    ])
    await mount(mkArtifact())
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await screen.findByTestId('chat-page')
    fireEvent.click(screen.getByLabelText('Open in chat page'))
    expect(await screen.findByText('chat page')).toBeInTheDocument()
  })

  it('re-opening a stale session nudges instead of silently taking a baseline', async () => {
    vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([
      { key: 'slot-bound', title: 'Artifact: CR Queue', messages: 3, running: false,
        artifact: SLUG, last_activity_ts: '2026-05-21T22:00:00.000000+00:00' },
    ])
    vi.mocked(api).chatSlotContext = vi.fn().mockResolvedValue({ ok: true })
    // The claim map is memory-only, so a fresh mount holds no claim and the nudge must fire;
    // suppressing on a missing claim left a resumed agent on a stale version for good.
    sessionStorage.clear()
    await mount(mkArtifact({ updated_at: '2026-05-22T09:00:00.000000+00:00' }))
    fireEvent.click(screen.getByLabelText('Toggle agent chat'))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toBeInTheDocument())
    await waitFor(() => expect(vi.mocked(api).chatSlotContext).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
  })

  it('closes the floating comment thread popover', async () => {
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [mkComment({ id: 't1', anchor: { quote: 'Doc' } })],
    })
    await mount(mkArtifact())
    fireEvent.click(await screen.findByText('activate t1'))
    const popover = await screen.findByLabelText('Comment thread')
    fireEvent.click(within(popover).getByLabelText('Close'))
    await waitFor(() => expect(screen.queryByLabelText('Comment thread')).toBeNull())
  })

  it('asks before Send to a session drops a reply typed in the thread popover; Cancel keeps it', async () => {
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [mkComment({ id: 't1', anchor: { quote: 'Doc' } })],
    })
    vi.mocked(api).createChatSlot = vi.fn().mockResolvedValue({ key: 'chat-new' })
    await mount(mkArtifact())
    fireEvent.click(await screen.findByText('activate t1'))
    const popover = await screen.findByLabelText('Comment thread')
    fireEvent.change(within(popover).getByPlaceholderText('Reply…'), { target: { value: 'unsent reply' } })
    fireEvent.click(await findMoreItem('Send to a session'))
    fireEvent.click(await screen.findByRole('menuitem', { name: 'New session' }))
    const dialog = await screen.findByRole('dialog', { name: /Discard your unsaved comment/ })
    // A real click starts with a mousedown, which the popover's outside-dismiss
    // listener sees; answering the prompt must not close the popover.
    const cancel = within(dialog).getByRole('button', { name: 'Cancel' })
    pressMouse(cancel)
    fireEvent.click(cancel)
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /Discard your unsaved comment/ })).toBeNull())
    expect(vi.mocked(api).createChatSlot).not.toHaveBeenCalled()
    expect(within(screen.getByLabelText('Comment thread')).getByPlaceholderText('Reply…')).toHaveValue('unsent reply')
  })

  it('a confirmed discard closes the thread popover and the hand-off goes ahead', async () => {
    vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({
      comments: [mkComment({ id: 't1', anchor: { quote: 'Doc' } })],
    })
    vi.mocked(api).createChatSlot = vi.fn().mockResolvedValue({ key: 'chat-new' })
    await mount(mkArtifact())
    fireEvent.click(await screen.findByText('activate t1'))
    const popover = await screen.findByLabelText('Comment thread')
    fireEvent.change(within(popover).getByPlaceholderText('Reply…'), { target: { value: 'unsent reply' } })
    fireEvent.click(await findMoreItem('Send to a session'))
    fireEvent.click(await screen.findByRole('menuitem', { name: 'New session' }))
    const dialog = await screen.findByRole('dialog', { name: /Discard your unsaved comment/ })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Discard comment' }))
    await waitFor(() => expect(vi.mocked(api).createChatSlot).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('chat page')).toBeInTheDocument()
  })

  // ── anchored-selection guards ─────────────────────────────────────────────
  /** Back `window.getSelection` with a real Range, the object the page reads. */
  function stubSelection(opts: {
    text: string
    isCollapsed?: boolean
    anchorNode: Node | null
    rangeNode?: Node
  }) {
    const range = document.createRange()
    const target = opts.rangeNode ?? opts.anchorNode
    if (target) range.selectNodeContents(target)
    range.getBoundingClientRect = () => ({
      left: 10, top: 10, bottom: 30, right: 60, width: 50, height: 20, x: 10, y: 10,
      toJSON: () => ({}),
    }) as DOMRect
    vi.spyOn(window, 'getSelection').mockReturnValue({
      isCollapsed: opts.isCollapsed ?? false,
      anchorNode: opts.anchorNode,
      rangeCount: 1,
      getRangeAt: () => range,
      removeAllRanges: () => undefined,
      // The composer's Escape hands the selection back through `addRange`.
      addRange: () => undefined,
      toString: () => opts.text,
    } as unknown as Selection)
  }

  /** The text node of the mocked native body, and the wrapper mouseup lands on. */
  function bodyNodes() {
    const pre = screen.getByText('# Doc body')
    return { node: pre.firstChild as Node, host: pre }
  }

  it('ignores a whitespace-only or collapsed selection', async () => {
    await mount(mkArtifact())
    const { node, host } = bodyNodes()
    stubSelection({ text: '   ', anchorNode: node })
    fireEvent.mouseDown(host)
    fireEvent.mouseUp(host)
    // Nothing to anchor to, so no comment composer opens.
    expect(screen.queryByPlaceholderText('Write a comment…')).toBeNull()
  })

  it('ignores a selection that starts outside the rendered body', async () => {
    await mount(mkArtifact())
    const { host } = bodyNodes()
    // Anchored in the toolbar, not the document body.
    stubSelection({ text: 'More', anchorNode: moreButton() })
    fireEvent.mouseDown(host)
    fireEvent.mouseUp(host)
    expect(screen.queryByPlaceholderText('Write a comment…')).toBeNull()
  })

  it('ignores a selection whose range escapes the rendered body', async () => {
    await mount(mkArtifact())
    const { node, host } = bodyNodes()
    // anchorNode is inside the body but the range spans out of it.
    stubSelection({ text: 'Doc', anchorNode: node, rangeNode: document.body })
    fireEvent.mouseDown(host)
    fireEvent.mouseUp(host)
    expect(screen.queryByPlaceholderText('Write a comment…')).toBeNull()
  })

  it('opens the anchored comment composer on a real selection and cancels cleanly', async () => {
    await mount(mkArtifact())
    const { node, host } = bodyNodes()
    stubSelection({ text: 'Doc', anchorNode: node })
    fireEvent.mouseDown(host)
    fireEvent.mouseUp(host)
    const composer = await screen.findByPlaceholderText('Write a comment…')
    expect(composer).toBeInTheDocument()
    fireEvent.keyDown(composer, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByPlaceholderText('Write a comment…')).toBeNull())
  })
})

describe('ArtifactDetailPage — upstream sync banner', () => {
  const PROVIDERS = {
    providers: [{ name: 'companion', display_name: 'Companion Cloud' }],
    kind: 'markdown',
  }

  beforeEach(() => {
    vi.clearAllMocks()
    poppedOut = false
    localStorage.clear()
    vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: SLUG, events: [] })
    vi.mocked(api.artifactComments).mockResolvedValue({ comments: [] })
    vi.mocked(api.chatSlots).mockResolvedValue([])
    vi.mocked(api).artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
    vi.mocked(api.updateArtifact).mockResolvedValue({})
    vi.mocked(api.getArtifactPublishProviders).mockResolvedValue(PROVIDERS)
    vi.mocked(api.upstreamStatus).mockResolvedValue({})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  /** Bound for every wait on what the published-copy line renders. The banner
   *  is a chained query: it mounts only once the artifact query has answered,
   *  renders nothing until the publish-providers query lists a provider, and
   *  only then enables the upstream-status query. */
  const PUBLISHED_LINE_WAIT = { timeout: 5000 }

  const publication = {
    artifact_id: 'pub-1',
    view_url: 'https://remote.example.com/artifact/pub-1',
    provider: 'companion',
    visibility: 'SHARED' as const,
    shared_with: [],
    auto_sync: false,
    last_synced_kirocrew_version: 1,
    version_map: {},
    published_at: '2026-07-01T00:00:00Z',
    published_by: 'joe',
    last_error: '',
  }

  const forkMetadata = {
    upstream_artifact_id: 'up-1',
    upstream_url: 'https://remote.example.com/artifact/up-1',
    upstream_owner: 'someone',
    upstream_version: 4,
    forked_at: '2026-06-01T00:00:00Z',
  }

  it('offers a publish snapshot when local edits are unpublished', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ live_dirty: true })
    await mount(mkArtifact({ publication, live_dirty: true }))
    const btn = await screen.findByTitle(/Snapshot the current content as a new version/i)
    expect(screen.getByText(/Local changes not yet published to/)).toBeInTheDocument()
    expect(screen.getByText(/Companion Cloud/)).toBeInTheDocument()
    fireEvent.click(btn)
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, { snapshot: true }),
    )
  })

  it('reports a failed publish snapshot inside the banner', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ live_dirty: true })
    vi.mocked(api).updateArtifact = vi.fn().mockRejectedValue(new Error('cloud down'))
    await mount(mkArtifact({ publication, live_dirty: true }))
    fireEvent.click(await screen.findByTitle(/Snapshot the current content as a new version/i))
    await waitFor(() => expect(screen.getByText('cloud down')).toBeInTheDocument())
  })

  it('surfaces an error field returned by the publish snapshot', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ live_dirty: true })
    vi.mocked(api).updateArtifact = vi.fn().mockResolvedValue({ error: 'quota exceeded' })
    await mount(mkArtifact({ publication, live_dirty: true }))
    fireEvent.click(await screen.findByTitle(/Snapshot the current content as a new version/i))
    await waitFor(() => expect(screen.getByText('quota exceeded')).toBeInTheDocument())
  })

  it('a benign no-op pull reads as a neutral notice, not a failure', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({})
    vi.mocked(api).pullLatest = vi
      .fn()
      .mockResolvedValue({ pull_result: { pulled: false, reason: 'already current' } })
    await mount(mkArtifact({ fork_metadata: forkMetadata }))
    fireEvent.click(await screen.findByTitle(/Pull the latest remote content/i))
    await waitFor(() => expect(screen.getByText('already current')).toBeInTheDocument())
  })

  it('a failed pull surfaces the error', async () => {
    vi.mocked(api).pullLatest = vi.fn().mockRejectedValue(new Error('remote unreachable'))
    await mount(mkArtifact({ fork_metadata: forkMetadata }))
    fireEvent.click(await screen.findByTitle(/Pull the latest remote content/i))
    await waitFor(() => expect(screen.getByText('remote unreachable')).toBeInTheDocument())
  })

  it('an error field on the pull response is surfaced as an error, not a notice', async () => {
    vi.mocked(api).pullLatest = vi.fn().mockResolvedValue({ error: 'upstream 500' })
    await mount(mkArtifact({ fork_metadata: forkMetadata }))
    fireEvent.click(await screen.findByTitle(/Pull the latest remote content/i))
    await waitFor(() => expect(screen.getByText('upstream 500')).toBeInTheDocument())
  })

  it('an error field on the overwrite response is surfaced', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ upstream_ahead: true })
    vi.mocked(api).overwriteRemote = vi.fn().mockResolvedValue({ error: 'conflict' })
    await mount(mkArtifact({ publication }))
    fireEvent.click(await screen.findByTitle(/Push your local version up/i))
    await waitFor(() => expect(screen.getByText('conflict')).toBeInTheDocument())
  })

  it('a successful overwrite refetches the record', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ upstream_ahead: true })
    vi.mocked(api).overwriteRemote = vi
      .fn()
      .mockResolvedValue({ overwrite_result: { overwritten: true } })
    const detail = vi.fn().mockResolvedValue(mkArtifact({ publication }))
    vi.mocked(api).artifact = detail
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: SLUG, versions: [1, 2] })
    renderRoute()
    await waitFor(() => expect(screen.getByText('CR Queue')).toBeInTheDocument())
    const before = detail.mock.calls.length
    fireEvent.click(await screen.findByTitle(/Push your local version up/i))
    await waitFor(() => expect(detail.mock.calls.length).toBeGreaterThan(before))
  })

  it('a successful pull refetches the record', async () => {
    vi.mocked(api).pullLatest = vi.fn().mockResolvedValue({ pull_result: { pulled: true } })
    const detail = vi.fn().mockResolvedValue(mkArtifact({ fork_metadata: forkMetadata }))
    vi.mocked(api).artifact = detail
    vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: SLUG, versions: [1, 2] })
    renderRoute()
    await waitFor(() => expect(screen.getByText('CR Queue')).toBeInTheDocument())
    const before = detail.mock.calls.length
    fireEvent.click(await screen.findByTitle(/Pull the latest remote content/i))
    await waitFor(() => expect(detail.mock.calls.length).toBeGreaterThan(before))
  })

  it('overwrite pushes the local version up and reports a refusal', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ upstream_ahead: true, cloud_version: 7 })
    vi.mocked(api).overwriteRemote = vi
      .fn()
      .mockResolvedValueOnce({ overwrite_result: { overwritten: false, reason: 'remote locked' } })
    await mount(mkArtifact({ publication }))
    const btn = await screen.findByTitle(/Push your local version up/i)
    expect(screen.getByText(/v7/)).toBeInTheDocument()
    fireEvent.click(btn)
    await waitFor(() => expect(screen.getByText('remote locked')).toBeInTheDocument())
  })

  it('a thrown overwrite surfaces its message', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ upstream_ahead: true })
    vi.mocked(api).overwriteRemote = vi.fn().mockRejectedValue(new Error('push rejected'))
    await mount(mkArtifact({ publication }))
    fireEvent.click(await screen.findByTitle(/Push your local version up/i))
    await waitFor(() => expect(screen.getByText('push rejected')).toBeInTheDocument())
  })

  it('flushes an open edit buffer before pulling so it is checkpointed', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ upstream_ahead: true })
    vi.mocked(api).pullLatest = vi.fn().mockResolvedValue({ pull_result: { pulled: true } })
    await mount(mkArtifact({ fork_metadata: forkMetadata }))
    await typeIntoEditor('# mid-edit body')
    await act(async () => {
      fireEvent.click(screen.getByTitle(/Pull the latest remote content/i))
    })
    // The buffer becomes live_dirty server-side FIRST, so the pull versions it.
    await waitFor(() =>
      expect(vi.mocked(api).updateArtifact).toHaveBeenCalledWith(SLUG, {
        content: '# mid-edit body',
        snapshot: false,
      }),
    )
    // Flushing also closes the editor so the pulled content is what renders.
    await waitFor(() => expect(screen.queryByLabelText('body editor')).toBeNull())
  })

  it('renders nothing when no publish provider is registered', async () => {
    vi.mocked(api).getArtifactPublishProviders = vi
      .fn()
      .mockResolvedValue({ providers: [], kind: 'markdown' })
    await mount(mkArtifact({ fork_metadata: forkMetadata }))
    await waitFor(() => expect(screen.getByText('CR Queue')).toBeInTheDocument())
    expect(screen.queryByTitle(/Pull the latest remote content/i)).toBeNull()
  })

  it('stays silent for a published artifact with nothing to sync', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({})
    await mount(mkArtifact({ publication }))
    await waitFor(() => expect(screen.getByText('CR Queue')).toBeInTheDocument())
    expect(screen.queryByText(/Local changes not yet published to/)).toBeNull()
    expect(screen.queryByTitle(/Pull the latest remote content/i)).toBeNull()
  })

  it('links the published copy when the artifact is neither a fork nor behind', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({})
    await mount(mkArtifact({ publication }))
    const link = await screen.findByRole('link', { name: /Open published page/i }, PUBLISHED_LINE_WAIT)
    expect(link).toHaveAttribute('href', publication.view_url)
    expect(link).toHaveAttribute('target', '_blank')
    // Names where the copy lives, as the unpublished-edits prompt does.
    expect(screen.getByText(/Published to Companion Cloud/)).toBeInTheDocument()
  })

  // A dated publication: the gateway's `expired` decides "Expired"; the warning in the
  // last 7 days reads the browser clock, frozen here so the window is exact.
  describe('a dated publication', () => {
    const NOW = '2026-11-25T12:00:00Z'
    const banner = () => screen.getByTestId('publication-banner')
    beforeEach(() => {
      vi.useFakeTimers({ toFake: ['Date'] })
      vi.setSystemTime(new Date(NOW))
      vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({})
    })
    afterEach(() => { vi.useRealTimers() })

    it('shows the date it expires on beside the live link', async () => {
      const expiresAt = '2026-12-25T12:00:00+00:00'
      await mount(mkArtifact({ publication: { ...publication, expires_at: expiresAt, expired: false } }))
      await screen.findByRole('link', { name: /Open published page/i }, PUBLISHED_LINE_WAIT)
      expect(banner().textContent).toContain(`Expires on ${fmtDate(expiresAt)}`)
      expect(banner().className).toContain('bg-info-subtle')
      expect(within(banner()).queryByRole('button')).toBeNull()
    })

    it('says it expires soon, in words and the warning style, within its last 7 days', async () => {
      const expiresAt = '2026-12-01T12:00:00+00:00'
      await mount(mkArtifact({ publication: { ...publication, expires_at: expiresAt, expired: false } }))
      await screen.findByRole('link', { name: /Open published page/i }, PUBLISHED_LINE_WAIT)
      expect(banner().textContent).toContain(`Expires soon, on ${fmtDate(expiresAt)}`)
      expect(banner().className).toContain('bg-warn-subtle')
      expect(within(banner()).queryByRole('button')).toBeNull()
    })

    it('says it expired and offers no live link once the gateway says so', async () => {
      const expiresAt = '2026-11-20T12:00:00+00:00'
      await mount(mkArtifact({ publication: { ...publication, expires_at: expiresAt, expired: true } }))
      expect(await screen.findByText(
        `Publication on Companion Cloud expired on ${fmtDate(expiresAt)}`, {}, PUBLISHED_LINE_WAIT,
      )).toBeInTheDocument()
      expect(screen.queryByRole('link', { name: /Open published page/i })).toBeNull()
      expect(banner().textContent).not.toMatch(/Expires on/)
      expect(banner().className).toContain('bg-warn-subtle')
    })

    it('offers Publish on the expired line, opening the Publish panel, only where the page has one', async () => {
      const expiresAt = '2026-11-20T12:00:00+00:00'
      const expired = { ...publication, expires_at: expiresAt, expired: true }
      const expiredLine = `Publication on Companion Cloud expired on ${fmtDate(expiresAt)}`
      // An image page renders no Publish panel, so it passes no callback.
      const imagePage = await mount(mkArtifact({
        kind: 'image', content: undefined, publication: expired,
        image: { mime: 'image/png', ext: 'png', original_filename: 'chart.png' },
      }))
      await screen.findByText(expiredLine, {}, PUBLISHED_LINE_WAIT)
      expect(within(banner()).queryByRole('button')).toBeNull()
      imagePage.unmount()

      await mount(mkArtifact({ publication: expired }))
      await screen.findByText(expiredLine, {}, PUBLISHED_LINE_WAIT)
      expect(screen.queryByText('publish hub stub')).toBeNull()
      const publish = within(banner()).getByRole('button', { name: 'Publish' })
      fireEvent.click(publish)
      expect(await screen.findByText('publish hub stub')).toBeInTheDocument()
      // A second press keeps it open: the button opens the panel, never toggles it.
      fireEvent.click(publish)
      expect(screen.getByText('publish hub stub')).toBeInTheDocument()
    })

    it.each([
      ['outside', '2026-12-25T12:00:00+00:00', 'Expires on'],
      ['within', '2026-12-01T12:00:00+00:00', 'Expires soon, on'],
    ])('shows the date it expires on beside the unpublished-edits prompt, %s its last 7 days', async (_label, expiresAt, words) => {
      vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ local_ahead: true })
      await mount(mkArtifact({ publication: { ...publication, expires_at: expiresAt, expired: false }, live_dirty: true }))
      const prompt = await screen.findByText(/Local changes not yet published to/, {}, PUBLISHED_LINE_WAIT)
      expect(prompt.textContent).toContain(`${words} ${fmtDate(expiresAt)}`)
    })

    it('says it expired, not that local edits await publishing, after an edit', async () => {
      vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ local_ahead: true })
      const expiresAt = '2026-11-20T12:00:00+00:00'
      await mount(mkArtifact({ publication: { ...publication, expires_at: expiresAt, expired: true }, live_dirty: true }))
      expect(await screen.findByText(
        `Publication on Companion Cloud expired on ${fmtDate(expiresAt)}`, {}, PUBLISHED_LINE_WAIT,
      )).toBeInTheDocument()
      expect(screen.queryByText(/Local changes not yet published to/)).toBeNull()
      expect(screen.queryByTitle(/Snapshot the current content as a new version/i)).toBeNull()
    })

    it.each([
      ['a sync error', { last_error: 'sync failed: 404 Not Found' }, /Publication sync issue/],
      ['a notice', { notice: 'rolling out', notice_code: 'rolling_out' }, /Still rolling out/],
    ])('shows no stored %s once it expired', async (_label, stored, text) => {
      const expiresAt = '2026-11-20T12:00:00+00:00'
      await mount(mkArtifact({ publication: { ...publication, ...stored, expires_at: expiresAt, expired: true } }))
      await screen.findByText(`Publication on Companion Cloud expired on ${fmtDate(expiresAt)}`, {}, PUBLISHED_LINE_WAIT)
      expect(screen.queryByText(text)).toBeNull()
      expect(screen.queryByRole('button', { name: /Re-check this publication's status/i })).toBeNull()
    })

    it.each([
      ['a published fork', { fork_metadata: forkMetadata }, {}],
      ['a publication the remote copy is ahead of', {}, { upstream_ahead: true }],
    ])('says %s expired and offers Publish, not Pull or Overwrite', async (_label, provenance, upstream) => {
      vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue(upstream)
      const expiresAt = '2026-11-20T12:00:00+00:00'
      const { queryClient } = await mount(mkArtifact({
        ...provenance, publication: { ...publication, expires_at: expiresAt, expired: true },
      }))
      // The remote-ahead branch reads the upstream status, which lands after the line first renders.
      await waitFor(() => expect(queryClient.getQueryState(['upstream-status', SLUG])?.status).toBe('success'), PUBLISHED_LINE_WAIT)
      expect(within(banner()).getByText(`Publication on Companion Cloud expired on ${fmtDate(expiresAt)}`)).toBeInTheDocument()
      expect(within(banner()).getByRole('button', { name: 'Publish' })).toBeInTheDocument()
      expect(screen.queryByRole('link', { name: /Open published page/i })).toBeNull()
      expect(screen.queryByTitle(/Pull the latest remote content/i)).toBeNull()
      expect(screen.queryByTitle(/Push your local version up/i)).toBeNull()
    })

    it('names the destination and the date a live published fork expires on, in its last 7 days', async () => {
      const expiresAt = '2026-12-01T12:00:00+00:00'
      await mount(mkArtifact({
        fork_metadata: forkMetadata, publication: { ...publication, expires_at: expiresAt, expired: false },
      }))
      const pull = await screen.findByTitle(/Pull the latest remote content/i, {}, PUBLISHED_LINE_WAIT)
      const text = screen.getByText(/Forked from/).closest('span') as HTMLElement
      expect(text.textContent).toContain(`Published to Companion Cloud · Expires soon, on ${fmtDate(expiresAt)}`)
      expect(text.parentElement?.className).toContain('bg-warn-subtle')
      expect(pull).toBeInTheDocument()
    })
  })

  it('renders a publication with no expiry fields exactly as before', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({})
    await mount(mkArtifact({ publication }))
    await screen.findByRole('link', { name: /Open published page/i }, PUBLISHED_LINE_WAIT)
    const banner = screen.getByTestId('publication-banner')
    expect(banner.textContent).toBe('Published to Companion Cloud · Open published page')
    expect(banner.className).toContain('bg-info-subtle')
  })

  it('links the published copy beside the unpublished-edits prompt', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ live_dirty: true })
    await mount(mkArtifact({ publication, live_dirty: true }))
    await screen.findByText(/Local changes not yet published to/, {}, PUBLISHED_LINE_WAIT)
    expect(screen.getByRole('link', { name: /Open published page/i }))
      .toHaveAttribute('href', publication.view_url)
  })

  it('never links a published copy whose URL is not http(s)', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({})
    await mount(mkArtifact({ publication: { ...publication, view_url: 'javascript:alert(1)' } }))
    await waitFor(() => expect(vi.mocked(api).upstreamStatus).toHaveBeenCalled(), PUBLISHED_LINE_WAIT)
    await waitFor(() => expect(screen.getByText('CR Queue')).toBeInTheDocument(), PUBLISHED_LINE_WAIT)
    expect(screen.queryByRole('link', { name: /Open published page/i })).toBeNull()
    expect(screen.queryByText(/Published to/)).toBeNull()
  })

  // PublishProvider.source_problem: the provider's reason the remote copy could
  // not be read reaches the page inline, and the local copy stays open.
  it('shows why the remote copy cannot be read', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({
      source_notice: 'The remote copy is in the trash.',
      source_notice_code: 'remote_trashed',
    })
    await mount(mkArtifact({ publication }))
    expect(await screen.findByText('The remote copy is in the trash.', {}, PUBLISHED_LINE_WAIT)).toBeInTheDocument()
    expect(screen.getByText('CR Queue')).toBeInTheDocument()
  })

  it('gives the publication notice\'s re-check a resting fill and a strong edge on its tint', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({})
    await mount(mkArtifact({ publication: { ...publication, notice: 'still rolling out', notice_code: 'rolling_out' } }))
    const recheck = await screen.findByRole('button', { name: "Re-check this publication's status" }, PUBLISHED_LINE_WAIT)
    expect(recheck).toHaveClass('bg-bg-elevated', 'border-border-strong')
    expect(recheck).not.toHaveClass('bg-transparent')
    expect(recheck).not.toHaveClass('border-border')
  })

  it('shows no published link when the publication carries no URL', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({})
    await mount(mkArtifact({ publication: { ...publication, view_url: '' } }))
    await waitFor(() => expect(vi.mocked(api).upstreamStatus).toHaveBeenCalled(), PUBLISHED_LINE_WAIT)
    expect(screen.queryByRole('link', { name: /Open published page/i })).toBeNull()
  })

  it('links the remote copy through the safe-URL guard', async () => {
    vi.mocked(api).upstreamStatus = vi.fn().mockResolvedValue({ upstream_ahead: true })
    await mount(mkArtifact({ fork_metadata: forkMetadata }))
    const link = await screen.findByRole('link', { name: /View remote/i })
    expect(link).toHaveAttribute('href', forkMetadata.upstream_url)
    expect(within(screen.getByText(/Forked from/).closest('span') as HTMLElement)
      .getByText('someone')).toBeInTheDocument()
  })
})

/**
 * The STALE context notice needs its own body.
 *
 * Both notice titles shared one body promising the agent would "see it". In the refresh case the
 * agent already holds an older version, so that body names the wrong outcome — a reader who
 * follows it expects a first share rather than an update. The stale case therefore has to select
 * a different key, and the two values have to differ in the promise they make.
 *
 * Pinned on the KEYS the component selects between, not on any comment: a docstring claiming the
 * branch exists cannot satisfy this, because the second key must be present in the module and the
 * two catalog values must differ.
 */
describe('stale context notice body', () => {
  const catalog = JSON.parse(
    readFileSync(resolve(__dirname, '../i18n/locales/en.manual.json'), 'utf8'),
  )
  const page = catalog.pages.artifactDetailPage

  it('promises the LATEST version rather than a first share', () => {
    const fresh = page.chat_context_not_attached as string
    const stale = page.chat_context_stale_not_attached as string
    expect(stale).toBeTruthy()
    expect(stale).not.toBe(fresh)
    // The stale body must name the version, or it repeats the claim that is wrong for this case.
    expect(stale.toLowerCase()).toContain('latest version')
    expect(fresh.toLowerCase()).not.toContain('latest version')
  })

  it('selects the stale key in the component, not only the shared one', () => {
    const src = readFileSync(resolve(__dirname, '../pages/useArtifactDetailPageDocument.ts'), 'utf8')
    expect(src).toContain('chat_context_stale_not_attached')
    // CONTROL: the fresh key must survive too, or the non-refresh case now names the wrong body.
    expect(src).toContain('chat_context_not_attached')
  })
})
