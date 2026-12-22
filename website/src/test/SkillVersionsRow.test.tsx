import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

/* ── Mock api/client BEFORE the component imports ── */
const mockApi = vi.hoisted(() => ({
  skillVersions: vi.fn(),
  skillVersion: vi.fn(),
  restoreSkillVersion: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

vi.mock('../components/DiffBlock', () => ({
  default: ({ code, escapeHidden = false }: { code: string; escapeHidden?: boolean }) => (
    <pre data-testid="diff">{escapeHidden ? code.replace(/\u202e/gi, '[U+202E]') : code}</pre>
  ),
}))

import { ApiError } from '../api/apiError'
import SkillVersionsRow from '../pages/overview/SkillVersionsRow'
import type { Skill } from '../types'
import { namedCeiling } from './namedCeiling'

const LEARNED = { key: 'auto/deploy-check', name: 'auto/deploy-check', source: 'kirocrew' } as Skill

const LISTING = {
  current_version: 3,
  versions: [
    { version: 2, saved_at: '2026-12-20T09:30:00+00:00' },
    { version: 1, saved_at: '2026-12-01T08:00:00+00:00' },
  ],
}

const DETAIL = {
  diff: '--- live\n+++ restored\n@@ -1 +1 @@\n-new steps\n+old steps\n',
  base_hash: 'a'.repeat(64),
  restored_hash: 'b'.repeat(64),
  live: false,
  has_scripts: false,
}

const HINT = 'Restore saves the live text as a new version first, so you can undo it.'
const RESTORED = 'Restored v1 as v4. The text it replaced is saved as v3.'

/** Opening a row enables its version query, whose answer draws the diff or its notes. */
const VERSION_DRAWS = () => namedCeiling('VERSION_DRAWS', 5000)
/** The restore answers, then the list and the open version are read again and drawn. */
const RESTORE_SETTLES = () => namedCeiling('RESTORE_SETTLES', 5000)

function renderRow(skill: Skill = LEARNED) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <QueryClientProvider client={qc}>
      <SkillVersionsRow skill={skill} />
    </QueryClientProvider>,
  )
  return { qc, ...view }
}

/** Click a version's summary, as a person opens it; the toggle event fires inside act. */
function openVersion(label: string) {
  const summary = screen.getByText(label).closest('summary')!
  act(() => { summary.click() })
}

/** Render the list, open v1 and wait for its diff. */
async function openV1() {
  renderRow()
  await screen.findByText('v1')
  openVersion('v1')
  return screen.findByTestId('diff', {}, VERSION_DRAWS())
}

const restoreButton = () => screen.getByRole('button', { name: 'Restore v1' })

/** Focus sits on the notice itself, not on the page body that holds everything. */
function expectFocusOn(testId: string) {
  expect(document.activeElement).not.toBe(document.body)
  expect(document.activeElement).toContainElement(screen.getByTestId(testId))
}

beforeEach(() => {
  // A reset, not a clear: each test sets its own answers.
  vi.resetAllMocks()
})

describe('SkillVersionsRow', () => {
  it.each(['my-skill', 'auto/team/deploy-check'])(
    'renders nothing and reads nothing for %s, which is not a learned skill',
    key => {
      const { container } = renderRow({ key, name: key, source: 'kirocrew' } as Skill)
      expect(container).toBeEmptyDOMElement()
      expect(mockApi.skillVersions).not.toHaveBeenCalled()
    },
  )

  it('renders nothing for a learned skill with no saved version', async () => {
    mockApi.skillVersions.mockResolvedValue({ ...LISTING, versions: [] })
    const { container } = renderRow()
    await waitFor(() => expect(mockApi.skillVersions).toHaveBeenCalledWith('auto/deploy-check'))
    expect(container).toBeEmptyDOMElement()
  })

  it('names the live version and lists each saved one, newest first, with until when it was live', async () => {
    mockApi.skillVersions.mockResolvedValue(LISTING)
    renderRow()
    expect(await screen.findByText('Versions')).toBeInTheDocument()
    expect(screen.getByText('2')).toBeInTheDocument() // the count badge
    expect(screen.getByText('live v3')).toBeInTheDocument()
    const labels = screen.getAllByText(/^v\d+$/).map(el => el.textContent)
    expect(labels).toEqual(['v2', 'v1'])
    expect(screen.getByText('live until Dec 20, 2026, 9:30 AM')).toBeInTheDocument()
    expect(screen.getByText('live until Dec 1, 2026, 8:00 AM')).toBeInTheDocument()
    expect(mockApi.skillVersion).not.toHaveBeenCalled()
  })

  it('shows bidirectional controls before a version restore can be approved', async () => {
    const hidden = '\u202e'
    mockApi.skillVersions.mockResolvedValue(LISTING)
    mockApi.skillVersion.mockResolvedValue({
      ...DETAIL,
      diff: `${DETAIL.diff}+old ${hidden}steps\n`,
    })

    const diff = await openV1()

    expect(diff).toHaveTextContent('[U+202E]')
    expect(diff.textContent).not.toContain(hidden)
  })

  it('restores the diff it shows and says what the restore did above the list', async () => {
    mockApi.skillVersions.mockResolvedValue(LISTING)
    mockApi.skillVersion.mockResolvedValue(DETAIL)
    mockApi.restoreSkillVersion.mockResolvedValue({ ok: true, saved_as: 3, version: 4 })

    expect(await openV1()).toHaveTextContent('+old steps')
    expect(mockApi.skillVersion).toHaveBeenCalledWith('auto/deploy-check', 1)
    const listReads = mockApi.skillVersions.mock.calls.length
    fireEvent.click(restoreButton())
    expect(restoreButton()).toHaveAttribute('aria-busy', 'true')
    // One wait for the whole restore, so no update lands between two waits.
    await waitFor(() => expect(restoreButton()).not.toHaveAttribute('aria-busy'), RESTORE_SETTLES())

    // Both hashes of the read the diff came from go back with the restore.
    expect(mockApi.restoreSkillVersion).toHaveBeenCalledWith('auto/deploy-check', 1, DETAIL)
    expect(screen.getByTestId('skill-version-restored')).toHaveTextContent(RESTORED)
    expect(screen.getByTestId('skill-versions')).toBeInTheDocument()
    // The pressed Restore can leave with the next read, so the notice holds the focus.
    expectFocusOn('skill-version-restored')
    // The list and the diff were read again, so the text the restore replaced shows as a version.
    expect(mockApi.skillVersions.mock.calls.length).toBeGreaterThan(listReads)
    expect(mockApi.skillVersion).toHaveBeenCalledTimes(2)
    expect(screen.queryByTestId('skill-version-restore-failure')).not.toBeInTheDocument()
  })

  it('keeps the restore notice when the restored version leaves the list', async () => {
    // The list shows the 20 newest versions: restoring the oldest of 20 pushes its row out.
    mockApi.skillVersions.mockResolvedValueOnce(LISTING).mockResolvedValue({
      current_version: 4,
      versions: [
        { version: 3, saved_at: '2026-12-22T10:00:00+00:00' },
        { version: 2, saved_at: '2026-12-20T09:30:00+00:00' },
      ],
    })
    mockApi.skillVersion.mockResolvedValue(DETAIL)
    mockApi.restoreSkillVersion.mockResolvedValue({ ok: true, saved_as: 3, version: 4 })
    await openV1()

    fireEvent.click(restoreButton())

    await waitFor(() => expect(screen.queryByText('v1')).not.toBeInTheDocument(), RESTORE_SETTLES())
    expect(screen.getByTestId('skill-version-restored')).toHaveTextContent(RESTORED)
  })

  it('keeps the restore notice above a list read that fails after it', async () => {
    mockApi.skillVersions.mockResolvedValueOnce(LISTING).mockRejectedValue(new Error('500'))
    mockApi.skillVersion.mockResolvedValue(DETAIL)
    mockApi.restoreSkillVersion.mockResolvedValue({ ok: true, saved_as: 3, version: 4 })
    await openV1()

    fireEvent.click(restoreButton())

    expect(
      await screen.findByTestId('skill-versions-load-failure', {}, RESTORE_SETTLES()),
    ).toHaveTextContent('Could not load the saved versions.')
    expect(screen.getByTestId('skill-version-restored')).toHaveTextContent(RESTORED)
    expectFocusOn('skill-version-restored')
  })

  it('keeps the restore notice when the list reads back empty', async () => {
    mockApi.skillVersions.mockResolvedValueOnce(LISTING).mockResolvedValue({
      current_version: 4,
      versions: [],
    })
    mockApi.skillVersion.mockResolvedValue(DETAIL)
    mockApi.restoreSkillVersion.mockResolvedValue({ ok: true, saved_as: 3, version: 4 })
    await openV1()

    fireEvent.click(restoreButton())

    await waitFor(
      () => expect(screen.queryByTestId('skill-versions')).not.toBeInTheDocument(),
      RESTORE_SETTLES(),
    )
    expect(screen.getByTestId('skill-version-restored')).toHaveTextContent(RESTORED)
  })

  it('puts the line that the live text is saved first in a tip beside Restore', async () => {
    mockApi.skillVersions.mockResolvedValue(LISTING)
    mockApi.skillVersion.mockResolvedValue(DETAIL)
    await openV1()

    expect(screen.getByTitle(HINT)).toBeInTheDocument()
    expect(screen.queryByText(HINT)).not.toBeInTheDocument()
    expect(restoreButton()).toBeInTheDocument()
    expect(screen.queryByTestId('skill-version-scripts-note')).not.toBeInTheDocument()
  })

  it('says beside Restore that a skill with scripts keeps them', async () => {
    mockApi.skillVersions.mockResolvedValue(LISTING)
    mockApi.skillVersion.mockResolvedValueOnce({ ...DETAIL, has_scripts: true })
    renderRow()
    await screen.findByText('v1')
    openVersion('v1')

    expect(
      await screen.findByTestId('skill-version-scripts-note', {}, VERSION_DRAWS()),
    ).toHaveTextContent("The skill's scripts stay as they are.")
    expect(restoreButton()).toBeInTheDocument()
  })

  it('shows neither a diff nor Restore for a version whose text is live now', async () => {
    mockApi.skillVersions.mockResolvedValue(LISTING)
    mockApi.skillVersion.mockResolvedValue({ ...DETAIL, live: true })
    renderRow()
    await screen.findByText('v1')
    openVersion('v1')

    expect(
      await screen.findByTestId('skill-version-is-live', {}, VERSION_DRAWS()),
    ).toHaveTextContent('This text is live now.')
    expect(screen.queryByTestId('diff')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Restore v1' })).not.toBeInTheDocument()
  })

  it('keeps the diff and says to look again when the skill changed after it was read', async () => {
    mockApi.skillVersions.mockResolvedValue(LISTING)
    mockApi.skillVersion.mockResolvedValue(DETAIL)
    mockApi.restoreSkillVersion.mockRejectedValue(
      new ApiError(409, 'The skill changed', JSON.stringify({ code: 'content_conflict' })),
    )
    await openV1()
    fireEvent.click(restoreButton())
    await waitFor(() => expect(restoreButton()).not.toHaveAttribute('aria-busy'), RESTORE_SETTLES())

    // The step it names is on screen: the open version's changes, read again from the new text.
    expect(screen.getByTestId('skill-version-restore-failure')).toHaveTextContent(
      'v1 was not restored because the skill changed after you opened v1. The changes below are updated to the new text. Check them, then press Restore v1 again.',
    )
    expect(mockApi.skillVersion).toHaveBeenCalledTimes(2)
    expectFocusOn('skill-version-restore-failure')
    expect(screen.getByTestId('diff')).toBeInTheDocument()
    expect(screen.queryByTestId('skill-version-restored')).not.toBeInTheDocument()
  })

  it('keeps the failure notice when the version it named leaves the list', async () => {
    // Another tab pruned v1 first: the restore answers 404 and the next read drops the row.
    mockApi.skillVersions.mockResolvedValueOnce(LISTING).mockResolvedValue({
      current_version: 4,
      versions: [{ version: 2, saved_at: '2026-12-20T09:30:00+00:00' }],
    })
    mockApi.skillVersion.mockResolvedValue(DETAIL)
    mockApi.restoreSkillVersion.mockRejectedValue(new Error('404'))
    await openV1()

    fireEvent.click(restoreButton())

    await waitFor(() => expect(screen.queryByText('v1')).not.toBeInTheDocument(), RESTORE_SETTLES())
    const failure = screen.getByTestId('skill-version-restore-failure')
    expect(failure).toHaveTextContent('Could not restore v1.')
    // Only a changed skill earns a second press; this refusal would answer the same.
    expect(failure).not.toHaveTextContent(/press restore/i)
  })

  it('reports a failed version read in that version', async () => {
    mockApi.skillVersions.mockResolvedValue(LISTING)
    mockApi.skillVersion.mockRejectedValue(new Error('500'))
    renderRow()
    await screen.findByText('v1')
    openVersion('v1')

    expect(
      await screen.findByTestId('skill-version-load-failure', {}, VERSION_DRAWS()),
    ).toHaveTextContent('Could not load this version.')
  })

  it('reports a failed list read instead of rendering nothing', async () => {
    mockApi.skillVersions.mockRejectedValue(new Error('500'))
    renderRow()
    expect(await screen.findByTestId('skill-versions-load-failure')).toHaveTextContent(
      'Could not load the saved versions.',
    )
    expect(screen.queryByText('Versions')).not.toBeInTheDocument()
  })
})
