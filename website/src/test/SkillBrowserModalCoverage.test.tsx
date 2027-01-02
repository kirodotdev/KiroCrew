/**
 * SkillBrowserModalCoverage — behaviour coverage for the multi-provider skill
 * discovery modal: the debounced search gate, the two-pane list/detail layout,
 * the per-skill install lifecycle (installing / done / conflict / error),
 * keyboard navigation, and the detail pane's lazy SKILL.md preview.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { DiscoveredSkill, DiscoverInstallResult, DiscoverSkillPreview } from '../types'
import { ApiError as RealApiError } from '../api/apiError'

/* ── Mocks: must be registered before the component is imported ── */
const { mockApi, MockApiError } = vi.hoisted(() => {
  class MockApiError extends Error {
    readonly status: number
    constructor(status: number, message: string) {
      super(message)
      this.name = 'ApiError'
      this.status = status
    }
  }
  return {
    mockApi: {
      discoverSkills: vi.fn(),
      previewDiscoveredSkill: vi.fn(),
      installDiscoveredSkill: vi.fn(),
    },
    MockApiError,
  }
})
vi.mock('../api/client', () => ({ api: mockApi, ApiError: MockApiError }))

// jsdom draws the wide form; a test that needs the narrow one sets this.
const viewport = vi.hoisted(() => ({ narrow: false }))
vi.mock('../hooks/useIsMobile', async importOriginal => ({
  ...(await importOriginal<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => viewport.narrow,
}))

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))

// The meta strip belongs to SkillDirectoryBrowser, whose module graph pulls in
// the syntax-highlight worker client. Stub it and expose the three values the
// MODAL derives (frontmatter > preview > search result) as data attributes —
// that derivation is the behaviour under test, not the strip's own markup.
vi.mock('../components/SkillDirectoryBrowser', () => ({
  SkillMetaStrip: ({ description, triggers, tags }: {
    description?: string
    triggers?: string
    tags?: string
  }) => (
    <div
      data-testid="meta-strip"
      data-description={description ?? ''}
      data-triggers={triggers ?? ''}
      data-tags={tags ?? ''}
    />
  ),
}))

import SkillBrowserModal, { formatInstalls } from '../components/SkillBrowserModal'

/* ── Fixtures ── */
const aSkill = (over: Partial<DiscoveredSkill> = {}): DiscoveredSkill => ({
  id: 'acme/widget-wrangler',
  name: 'widget-wrangler',
  description: 'Wrangles widgets from end to end',
  provider: 'skillsh',
  display_provider: 'skills.sh',
  repo_url: 'https://github.com/acme/widget-wrangler',
  author: 'acme',
  installed: false,
  tags: ['widgets', 'ops'],
  installs: 557834,
  ...over,
})

const anInstall = (over: Partial<DiscoverInstallResult> = {}): DiscoverInstallResult => ({
  ok: true,
  key: 'skillsh:acme/widget-wrangler',
  slug: 'widget-wrangler',
  provider: 'skillsh',
  kind: 'created',
  file_count: 1,
  ...over,
})

const SKILL_MD = [
  '---',
  'name: widget-wrangler',
  'description: Frontmatter description wins',
  'triggers: wrangle widgets, tidy widgets',
  'tags: widgets, ops',
  '---',
  '# Wrangling widgets',
].join('\n')

/** findBy* budget for a render that waits on a mocked search or install answer. */
const ANSWER_MS = 5000

function deferred<T>() {
  let settle!: (value: T) => void
  const promise = new Promise<T>(res => { settle = res })
  return { promise, settle }
}

function makeClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
}

function renderModal(opts: { open?: boolean; qc?: QueryClient; onClose?: () => void } = {}) {
  const qc = opts.qc ?? makeClient()
  const utils = render(
    <QueryClientProvider client={qc}>
      <SkillBrowserModal open={opts.open ?? true} onClose={opts.onClose ?? (() => {})} />
    </QueryClientProvider>,
  )
  return { qc, ...utils }
}

/** Type into the combobox and step past the 300ms query debounce. */
async function search(text: string) {
  fireEvent.change(screen.getByRole('combobox', { name: 'Search skills' }), {
    target: { value: text },
  })
  await act(async () => { await vi.advanceTimersByTimeAsync(350) })
}

// The modal debounces the query behind a 300ms setTimeout. Fake timers keep
// that callback on a clock this file controls, and clearAllTimers drops any
// pending one at teardown so it cannot fire into a torn-down document.
// `shouldAdvanceTime` keeps react-query's own timers behaving as they do on
// the real clock.
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.discoverSkills.mockResolvedValue({ results: [], providers: ['skillsh'] })
  mockApi.previewDiscoveredSkill.mockResolvedValue({
    name: 'widget-wrangler',
    description: 'Preview description',
  } satisfies DiscoverSkillPreview)
})
afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
  viewport.narrow = false
})

describe('SkillBrowserModal', () => {
  it('formats install counts compactly', () => {
    expect(formatInstalls(557834)).toBe('557.8K')
    expect(formatInstalls(0)).toBe('0')
  })

  it('resets session state and refetches discovery results when it opens', () => {
    const qc = makeClient()
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')
    renderModal({ qc })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['discover-skills'] })
  })

  it('gates the provider query until two characters are typed', async () => {
    renderModal()
    await search('w')
    // Only the featured list was asked for: a 1-char query never searches.
    expect(mockApi.discoverSkills).toHaveBeenCalledTimes(1)
    expect(mockApi.discoverSkills).toHaveBeenCalledWith('', { featured: true })
  })

  describe('featured list before a search', () => {
    const featuredSkill = aSkill({ id: 'anthropics/skills/pdf', name: 'pdf', installs: 0, description: '' })
    const searchHit = aSkill()

    beforeEach(() => {
      mockApi.discoverSkills.mockImplementation((query: string, opts?: { featured?: boolean }) =>
        Promise.resolve(opts?.featured
          ? { results: [featuredSkill], providers: ['skillsh'], provider_outcomes: [] }
          : { results: query === 'zz' ? [] : [searchHit], providers: ['skillsh'], provider_outcomes: [] }))
    })

    it('opens on the popular skills instead of an empty type-to-search screen', async () => {
      renderModal()
      expect(await screen.findByRole('option', { name: 'pdf' })).toBeInTheDocument()
      expect(screen.getByText('Popular skills')).toBeInTheDocument()
      expect(screen.getByText('Type to search for more')).toBeInTheDocument()
      // No provider is searched for the bundled list, so the meta line names none.
      expect(screen.queryByText(/^Searching:/)).not.toBeInTheDocument()
      expect(screen.queryByText('Type at least 2 characters to search')).not.toBeInTheDocument()
    })

    it('keeps the featured list at one character, searches at two, and returns on clear', async () => {
      renderModal()
      await screen.findByRole('option', { name: 'pdf' })

      await search('w')
      expect(screen.getByRole('option', { name: 'pdf' })).toBeInTheDocument()

      await search('wi')
      expect(await screen.findByRole('option', { name: 'widget-wrangler' })).toBeInTheDocument()
      expect(mockApi.discoverSkills).toHaveBeenCalledWith('wi')
      expect(screen.queryByRole('option', { name: 'pdf' })).not.toBeInTheDocument()
      expect(screen.queryByText('Popular skills')).not.toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: 'Clear search' }))
      expect(await screen.findByRole('option', { name: 'pdf' })).toBeInTheDocument()
      expect(screen.getByText('Popular skills')).toBeInTheDocument()
    })

    it('a search with no hits still says so', async () => {
      renderModal()
      await screen.findByRole('option', { name: 'pdf' })
      await search('zz')
      expect(await screen.findByText(/No skills found for/)).toBeInTheDocument()
    })

    it('falls back to the type-to-search hint when there is no featured list', async () => {
      mockApi.discoverSkills.mockResolvedValue({ results: [], providers: [] })
      renderModal()
      expect(await screen.findByText('Type at least 2 characters to search')).toBeInTheDocument()
    })

    it('a failed featured request shows an error, not the type-to-search hint', async () => {
      mockApi.discoverSkills.mockRejectedValue(new Error('gateway down'))
      renderModal()
      expect(await screen.findByTestId('skill-browser-search-error')).toHaveTextContent('gateway down')
      expect(screen.queryByText('Type at least 2 characters to search')).not.toBeInTheDocument()
    })
  })

  it('renders debounced results with provider badge, install count and description', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill(), aSkill({ id: 'acme/gadget-gardener', name: 'gadget-gardener', installs: 0, description: '' })],
      providers: ['skillsh'],
    })
    renderModal()
    await search('widget')

    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    expect(mockApi.discoverSkills).toHaveBeenCalledWith('widget')
    expect(within(row).getByText('skills.sh')).toBeInTheDocument()
    expect(within(row).getByText('557.8K installs')).toBeInTheDocument()
    expect(within(row).getByText('Wrangles widgets from end to end')).toBeInTheDocument()
    expect(screen.getByText('2 results')).toBeInTheDocument()
    expect(screen.getByText('Searching: skillsh')).toBeInTheDocument()

    // installs === 0 suppresses the download line entirely.
    const bare = screen.getByRole('option', { name: 'gadget-gardener' })
    expect(within(bare).queryByText(/installs/)).not.toBeInTheDocument()
  })

  it('empty result set shows the no-results placeholder', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [], providers: [] })
    renderModal()
    await search('nothing-here')

    await waitFor(() => expect(mockApi.discoverSkills).toHaveBeenCalled())
    expect(screen.getByText(/found for/)).toBeInTheDocument()
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
  })

  it('an empty catalog that answered ok still reads as no results', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [],
      providers: ['github'],
      provider_outcomes: [{ name: 'github', display_name: 'GitHub repo', status: 'ok' }],
    })
    renderModal()
    await search('acme/empty')

    expect(await screen.findByText(/found for/)).toBeInTheDocument()
    expect(screen.queryByTestId('skill-browser-provider-error')).not.toBeInTheDocument()
  })

  it('a provider that could not search shows its reason instead of no results', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [],
      providers: ['github'],
      provider_outcomes: [{
        name: 'github',
        display_name: 'GitHub repo',
        status: 'error',
        message: 'Limit used up. Try again in about 12 minutes.',
      }],
    })
    renderModal()
    await search('acme/widgets')

    expect(await screen.findByText('Could not search GitHub repo: Limit used up. Try again in about 12 minutes.'))
      .toBeInTheDocument()
    expect(screen.queryByText(/found for/)).not.toBeInTheDocument()
  })

  it('a silent provider with nothing back is named instead of "no results"', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [],
      providers: ['skillsh'],
      provider_outcomes: [{ name: 'skillsh', display_name: 'skills.sh', status: 'timeout' }],
    })
    renderModal()
    await search('widget')

    expect(await screen.findByText('skills.sh did not answer.')).toBeInTheDocument()
    expect(screen.queryByText(/found for/)).not.toBeInTheDocument()
  })

  it('one failed provider beside results is named, and the results still show', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill()],
      providers: ['skillsh', 'github'],
      provider_outcomes: [
        { name: 'skillsh', display_name: 'skills.sh', status: 'ok' },
        { name: 'github', display_name: 'GitHub repo', status: 'timeout' },
      ],
    })
    renderModal()
    await search('widget')

    expect(await screen.findByRole('option', { name: 'widget-wrangler' })).toBeInTheDocument()
    expect(screen.getByText('GitHub repo did not answer.')).toBeInTheDocument()
  })

  it('the detail pane shows why a preview is empty when the provider said', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill({ description: '' })], providers: ['skillsh'] })
    mockApi.previewDiscoveredSkill.mockResolvedValue({
      name: '',
      description: '',
      error: 'skills.sh has no skill with that id.',
    } satisfies DiscoverSkillPreview)
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    expect(await screen.findByText('skills.sh has no skill with that id.')).toBeInTheDocument()
  })

  it('clearing the search drops the results and the selection', async () => {
    // No featured rows here, so clearing lands on the type-to-search hint.
    mockApi.discoverSkills.mockImplementation((_q: string, opts?: { featured?: boolean }) =>
      Promise.resolve({ results: opts?.featured ? [] : [aSkill()], providers: ['skillsh'] }))
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    fireEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(350) })

    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(screen.getByText('Type at least 2 characters to search')).toBeInTheDocument()
  })

  it('detail pane renders frontmatter meta, markdown body and provenance links', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    mockApi.previewDiscoveredSkill.mockResolvedValue({
      name: 'widget-wrangler',
      description: 'Preview description',
      author: 'preview-author',
      license: 'MIT',
      content: SKILL_MD,
      files: ['SKILL.md'],
      file_count: 3,
    } satisfies DiscoverSkillPreview)
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    await waitFor(() =>
      expect(mockApi.previewDiscoveredSkill).toHaveBeenCalledWith('skillsh', 'acme/widget-wrangler'))

    const strip = await screen.findByTestId('meta-strip')
    // Frontmatter beats the preview description, which beats the search row's.
    expect(strip).toHaveAttribute('data-description', 'Frontmatter description wins')
    expect(strip).toHaveAttribute('data-triggers', 'wrangle widgets, tidy widgets')
    expect(strip).toHaveAttribute('data-tags', 'widgets, ops')
    // Body is rendered without the YAML block.
    const body = screen.getByTestId('md')
    expect(body).toHaveTextContent('# Wrangling widgets')
    expect(body).not.toHaveTextContent('Frontmatter description wins')

    expect(screen.getByText('By preview-author')).toBeInTheDocument()
    expect(screen.getByText('License: MIT')).toBeInTheDocument()
    expect(screen.getByText('3 files')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Source/ }))
      .toHaveAttribute('href', 'https://github.com/acme/widget-wrangler')
  })

  it('falls back to the search-result tags and author when the preview omits them', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    mockApi.previewDiscoveredSkill.mockResolvedValue({
      name: 'widget-wrangler',
      description: '',
      content: '# No frontmatter here',
    } satisfies DiscoverSkillPreview)
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    const strip = await screen.findByTestId('meta-strip')
    expect(strip).toHaveAttribute('data-description', 'Wrangles widgets from end to end')
    expect(strip).toHaveAttribute('data-tags', 'widgets, ops')
    expect(strip).toHaveAttribute('data-triggers', '')
    expect(screen.getByText('By acme')).toBeInTheDocument()
  })

  it('refuses a non-http(s) repo_url as a Source link', async () => {
    // repo_url is provider-controlled data: a javascript: scheme must never
    // become a clickable href.
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill({ repo_url: 'javascript:alert(1)' })],
      providers: ['skillsh'],
    })
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    await waitFor(() => expect(mockApi.previewDiscoveredSkill).toHaveBeenCalled())
    expect(screen.queryByRole('link', { name: /Source/ })).not.toBeInTheDocument()
  })

  it('shows the preview spinner while SKILL.md is in flight', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    const pending = deferred<DiscoverSkillPreview>()
    mockApi.previewDiscoveredSkill.mockReturnValue(pending.promise)
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    expect(await screen.findByText('Loading preview...', undefined, { timeout: 5_000 })).toBeInTheDocument()

    await act(async () => {
      pending.settle({ name: 'widget-wrangler', description: 'Preview description' })
      await vi.advanceTimersByTimeAsync(0)
    })
    await waitFor(() => expect(screen.queryByText('Loading preview...')).not.toBeInTheDocument())
  })

  it('falls back to the description, then to a no-preview notice, without SKILL.md', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill({ description: '' })],
      providers: ['skillsh'],
    })
    mockApi.previewDiscoveredSkill.mockResolvedValue({
      name: 'widget-wrangler',
      description: '',
    } satisfies DiscoverSkillPreview)
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    expect(await screen.findByText('No preview available.')).toBeInTheDocument()
    expect(screen.queryByTestId('meta-strip')).not.toBeInTheDocument()
  })

  it('lists the bundle manifest when the skill ships more than one file', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    mockApi.previewDiscoveredSkill.mockResolvedValue({
      name: 'widget-wrangler',
      description: 'Preview description',
      content: SKILL_MD,
      files: ['SKILL.md', 'scripts/run.py'],
      file_count: 2,
    } satisfies DiscoverSkillPreview)
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    expect(await screen.findByText('Bundle contents (2 files)')).toBeInTheDocument()
    expect(screen.getByText('scripts/run.py')).toBeInTheDocument()
  })

  it('install flow: installing spinner, then Installed, and the skills list is invalidated', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    const pending = deferred<DiscoverInstallResult>()
    mockApi.installDiscoveredSkill.mockReturnValue(pending.promise)
    const qc = makeClient()
    renderModal({ qc })
    await search('widget')

    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')
    fireEvent.click(within(row).getByRole('button', { name: 'Install' }))

    expect(await within(row).findByText('Installing...')).toBeInTheDocument()
    expect(mockApi.installDiscoveredSkill)
      .toHaveBeenCalledWith('skillsh', 'acme/widget-wrangler', { overwrite: undefined })

    await act(async () => {
      pending.settle(anInstall())
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(await within(row).findByText('Installed')).toBeInTheDocument()
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['skills'] })
    // A new live skill can change pending rows' related-skill hints.
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['skills-audit'] })
    // Clicking the row after a local install must not re-offer Install.
    expect(within(row).queryByRole('button', { name: 'Install' })).not.toBeInTheDocument()
  })

  it('reports the file count when a bundle install writes several files', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    mockApi.installDiscoveredSkill.mockResolvedValue(anInstall({ file_count: 4, kind: 'updated' }))
    renderModal()
    await search('widget')

    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    fireEvent.click(within(row).getByRole('button', { name: 'Install' }))
    expect(await within(row).findByText('Installed 4 files')).toBeInTheDocument()
  })

  it('a 409 collision offers Overwrite, which retries with overwrite: true', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    mockApi.installDiscoveredSkill.mockRejectedValueOnce(new MockApiError(409, 'already exists'))
    renderModal()
    await search('widget')

    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    fireEvent.click(within(row).getByRole('button', { name: 'Install' }))

    expect(await within(row).findByText('Exists', undefined, { timeout: 5_000 })).toBeInTheDocument()
    mockApi.installDiscoveredSkill.mockResolvedValue(anInstall({ kind: 'updated' }))
    fireEvent.click(within(row).getByRole('button', { name: 'Overwrite' }))

    await waitFor(() => expect(mockApi.installDiscoveredSkill)
      .toHaveBeenLastCalledWith('skillsh', 'acme/widget-wrangler', { overwrite: true }))
    expect(await within(row).findByText('Installed')).toBeInTheDocument()
  })

  describe('an overwrite the gateway refuses', () => {
    const folder = 'skillsh/widget-wrangler-0123456789ab'
    const refusal = 'Not replaced. The folder skillsh/widget-wrangler-0123456789ab holds another skill, '
      + 'or one from an install that kept no record. Rename or remove that folder, then install again.'
    const exists = () => {
      const error = `Skill '${folder}' is already installed`
      return new RealApiError(409, error, JSON.stringify({ error, code: 'exists', key: folder }))
    }

    it('names the folder after Reinstall and offers no Overwrite', async () => {
      mockApi.discoverSkills.mockResolvedValue({ results: [aSkill({ installed: true })], providers: ['skillsh'] })
      mockApi.installDiscoveredSkill.mockRejectedValue(exists())
      renderModal()
      await search('widget')
      const row = await screen.findByRole('option', { name: 'widget-wrangler' }, { timeout: ANSWER_MS })
      fireEvent.click(row)
      fireEvent.click(await screen.findByRole('button', { name: 'Reinstall' }))

      expect(await within(row).findByRole('alert', undefined, { timeout: ANSWER_MS })).toHaveTextContent(refusal)
      // In the row and in the pane; the same button works again once the folder is moved.
      expect(screen.getAllByText(refusal)).toHaveLength(2)
      expect(screen.queryByRole('button', { name: 'Overwrite' })).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Reinstall' })).toBeInTheDocument()
    })

    it('names the folder when the Overwrite a plain install offered is refused', async () => {
      mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
      mockApi.installDiscoveredSkill.mockRejectedValueOnce(new MockApiError(409, 'already exists'))
      renderModal()
      await search('widget')
      const row = await screen.findByRole('option', { name: 'widget-wrangler' }, { timeout: ANSWER_MS })
      fireEvent.click(within(row).getByRole('button', { name: 'Install' }))
      const overwrite = await within(row).findByRole('button', { name: 'Overwrite' }, { timeout: ANSWER_MS })
      mockApi.installDiscoveredSkill.mockRejectedValueOnce(exists())
      fireEvent.click(overwrite)

      expect(await within(row).findByRole('alert', undefined, { timeout: ANSWER_MS })).toHaveTextContent(refusal)
      expect(mockApi.installDiscoveredSkill)
        .toHaveBeenLastCalledWith('skillsh', 'acme/widget-wrangler', { overwrite: true })
      expect(screen.queryByRole('button', { name: 'Overwrite' })).not.toBeInTheDocument()
      expect(within(row).getByRole('button', { name: 'Install' })).toBeInTheDocument()
    })
  })

  it('surfaces a non-409 install failure on the row', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    mockApi.installDiscoveredSkill.mockRejectedValue(new MockApiError(503, 'provider unavailable'))
    renderModal()
    await search('widget')

    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    fireEvent.click(within(row).getByRole('button', { name: 'Install' }))
    const notice = await within(row).findByRole('alert', undefined, { timeout: 5_000 })
    expect(notice).toHaveTextContent('provider unavailable')
    // Installing does not select the row, and the row hosts no hand-off: the
    // detail pane's notice carries it once the row is selected.
    expect(row).toHaveAttribute('aria-selected', 'false')
    expect(within(row).queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()
  })

  it('installs the previewed bundle, and re-reads the preview when the skill changed since', async () => {
    const digest = 'a'.repeat(64)
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    mockApi.previewDiscoveredSkill.mockResolvedValue({
      name: 'widget-wrangler', description: 'Preview description', content: SKILL_MD, bundle_sha256: digest,
    } satisfies DiscoverSkillPreview)
    const message = 'This skill changed after its preview, and nothing was installed. '
      + 'The preview has been reloaded; install the skill if it looks right.'
    mockApi.installDiscoveredSkill.mockRejectedValueOnce(
      new RealApiError(409, message, JSON.stringify({ error: message, code: 'bundle_changed' })))
    renderModal()
    await search('widget')
    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    fireEvent.click(row)
    await screen.findByTestId('meta-strip')
    fireEvent.click(screen.getByRole('button', { name: 'Install Skill' }))

    await waitFor(() => expect(mockApi.installDiscoveredSkill)
      .toHaveBeenCalledWith('skillsh', 'acme/widget-wrangler', { overwrite: undefined, bundleSha256: digest }))
    const notice = await within(row).findByRole('alert', undefined, { timeout: 5_000 })
    expect(notice).toHaveTextContent(message)
    // The preview was read again before Install came back, and no overwrite prompt: nothing is in the way.
    expect(mockApi.previewDiscoveredSkill).toHaveBeenCalledTimes(2)
    expect(screen.queryByRole('button', { name: 'Overwrite' })).not.toBeInTheDocument()
  })

  it('still checks the previewed files when the preview re-read after a change fails', async () => {
    const digest = 'a'.repeat(64)
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    mockApi.previewDiscoveredSkill.mockResolvedValue({
      name: 'widget-wrangler', description: 'Preview description', content: SKILL_MD, bundle_sha256: digest,
    } satisfies DiscoverSkillPreview)
    const message = 'This skill changed after its preview, and nothing was installed. '
      + 'The preview has been reloaded; install the skill if it looks right.'
    mockApi.installDiscoveredSkill.mockRejectedValueOnce(
      new RealApiError(409, message, JSON.stringify({ error: message, code: 'bundle_changed' })))
    mockApi.installDiscoveredSkill.mockResolvedValue(anInstall())
    renderModal()
    await search('widget')
    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    fireEvent.click(row)
    await screen.findByTestId('meta-strip')
    // The re-read fails: the server's empty shape, which carries no digest.
    const reason = 'Could not reach skills.sh.'
    mockApi.previewDiscoveredSkill.mockResolvedValue({
      description: '', name: '', content: '', files: [], file_count: 0, error: reason,
    } satisfies DiscoverSkillPreview)
    fireEvent.click(screen.getByRole('button', { name: 'Install Skill' }))
    await within(row).findByRole('alert', undefined, { timeout: 5_000 })
    expect(await screen.findByTestId('skill-preview-error')).toHaveTextContent(reason)

    fireEvent.click(screen.getByRole('button', { name: 'Install Skill' }))
    await waitFor(() => expect(mockApi.installDiscoveredSkill)
      .toHaveBeenNthCalledWith(2, 'skillsh', 'acme/widget-wrangler', { overwrite: undefined, bundleSha256: digest }))
    expect(await within(row).findByText('Installed')).toBeInTheDocument()
  })

  it('opens a skill whose row Install was refused because it changed, and installs the preview shown there', async () => {
    const seen = 'a'.repeat(64)
    const changed = 'b'.repeat(64)
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill(), aSkill({ id: 'acme/gadget-gardener', name: 'gadget-gardener' })], providers: ['skillsh'],
    })
    const previewWith = (digest: string, content: string) => (_provider: string, id: string) => Promise.resolve({
      name: id, description: 'Preview description', content: id === 'acme/widget-wrangler' ? content : SKILL_MD,
      bundle_sha256: id === 'acme/widget-wrangler' ? digest : 'c'.repeat(64),
    } satisfies DiscoverSkillPreview)
    mockApi.previewDiscoveredSkill.mockImplementation(previewWith(seen, SKILL_MD))
    const message = 'This skill changed after its preview, and nothing was installed. '
      + 'The preview has been reloaded; install the skill if it looks right.'
    mockApi.installDiscoveredSkill.mockRejectedValueOnce(
      new RealApiError(409, message, JSON.stringify({ error: message, code: 'bundle_changed' })))
    mockApi.installDiscoveredSkill.mockResolvedValue(anInstall())
    renderModal()
    await search('widget')
    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    fireEvent.click(row)
    await screen.findByTestId('meta-strip')
    // Another skill is opened, then the list is shown again: widget-wrangler's preview is off screen.
    fireEvent.click(screen.getByRole('option', { name: 'gadget-gardener' }))
    fireEvent.click(await screen.findByRole('button', { name: /Back to results/ }))
    const list = screen.getByRole('listbox', { name: 'Skill search results' })
    await waitFor(() => expect(list).not.toHaveClass('hidden'))
    mockApi.previewDiscoveredSkill.mockImplementation(previewWith(changed, `${SKILL_MD}, changed`))

    fireEvent.click(within(row).getByRole('button', { name: 'Install' }))
    await within(row).findByRole('alert', undefined, { timeout: 5_000 })
    // The refused skill is the one on screen, and its preview is read there.
    expect(row).toHaveAttribute('aria-selected', 'true')
    expect(list).toHaveClass('hidden')
    await waitFor(() => expect(screen.getByTestId('md')).toHaveTextContent('# Wrangling widgets, changed'))
    fireEvent.click(screen.getByRole('button', { name: 'Install Skill' }))
    await waitFor(() => expect(mockApi.installDiscoveredSkill)
      .toHaveBeenNthCalledWith(2, 'skillsh', 'acme/widget-wrangler', { overwrite: undefined, bundleSha256: changed }))
  })

  // Two skills; widget-wrangler's preview reads with the digest `widget` gives.
  const twoSkillsWithWidgetDigest = (widget: { digest: string }) => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill(), aSkill({ id: 'acme/gadget-gardener', name: 'gadget-gardener' })], providers: ['skillsh'],
    })
    mockApi.previewDiscoveredSkill.mockImplementation((_provider: string, id: string) => Promise.resolve({
      name: id, description: 'Preview description', content: SKILL_MD,
      bundle_sha256: id === 'acme/widget-wrangler' ? widget.digest : 'c'.repeat(64),
    } satisfies DiscoverSkillPreview))
    mockApi.installDiscoveredSkill.mockResolvedValue(anInstall())
  }

  it('installs the preview it showed when a re-read lands while another skill is open', async () => {
    const widget = { digest: 'a'.repeat(64) }
    twoSkillsWithWidgetDigest(widget)
    const { qc } = renderModal()
    await search('widget')
    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    fireEvent.click(row)
    await screen.findByTestId('meta-strip')
    fireEvent.click(screen.getByRole('option', { name: 'gadget-gardener' }))
    await waitFor(() => expect(mockApi.previewDiscoveredSkill).toHaveBeenCalledWith('skillsh', 'acme/gadget-gardener'))
    // widget-wrangler changes and is read again behind gadget-gardener's pane.
    widget.digest = 'b'.repeat(64)
    await act(async () => { await qc.refetchQueries({ queryKey: ['skill-preview', 'skillsh', 'acme/widget-wrangler'] }) })

    fireEvent.click(within(row).getByRole('button', { name: 'Install' }))
    await waitFor(() => expect(mockApi.installDiscoveredSkill)
      .toHaveBeenCalledWith('skillsh', 'acme/widget-wrangler', { overwrite: undefined, bundleSha256: 'a'.repeat(64) }))
  })

  it('on a narrow window, installs the preview it showed when a re-read lands behind the list', async () => {
    viewport.narrow = true
    const widget = { digest: 'a'.repeat(64) }
    twoSkillsWithWidgetDigest(widget)
    const { qc } = renderModal()
    await search('widget')
    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    fireEvent.click(row)
    await screen.findByTestId('meta-strip')
    fireEvent.click(await screen.findByRole('button', { name: /Back to results/ }))
    await waitFor(() => expect(screen.queryByTestId('meta-strip')).not.toBeInTheDocument())
    // The pane is closed, so a re-read of the selected skill lands where nobody sees it.
    widget.digest = 'b'.repeat(64)
    await act(async () => { await qc.refetchQueries({ queryKey: ['skill-preview', 'skillsh', 'acme/widget-wrangler'] }) })

    fireEvent.click(within(row).getByRole('button', { name: 'Install' }))
    await waitFor(() => expect(mockApi.installDiscoveredSkill)
      .toHaveBeenCalledWith('skillsh', 'acme/widget-wrangler', { overwrite: undefined, bundleSha256: 'a'.repeat(64) }))
  })

  it('an already-installed result renders as Installed with no Install action', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill({ installed: true })],
      providers: ['skillsh'],
    })
    renderModal()
    await search('widget')

    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    expect(within(row).getByText('Installed')).toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'Install' })).not.toBeInTheDocument()

    // Enter must not re-install what is already there.
    const input = screen.getByRole('combobox', { name: 'Search skills' })
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockApi.installDiscoveredSkill).not.toHaveBeenCalled()
  })

  it('the preview of an already-installed skill offers Reinstall, which overwrites it', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill({ installed: true })],
      providers: ['skillsh'],
    })
    mockApi.installDiscoveredSkill.mockResolvedValue(anInstall({ kind: 'updated' }))
    renderModal()
    await search('widget')

    const row = await screen.findByRole('option', { name: 'widget-wrangler' })
    // The row keeps the compact badge; the action lives in the preview.
    expect(within(row).queryByRole('button', { name: 'Reinstall' })).not.toBeInTheDocument()
    fireEvent.click(row)

    const reinstall = await screen.findByRole('button', { name: 'Reinstall' })
    // The button says, before the click, that it replaces the local copy. It promises no
    // newest version: an address that names a commit installs that commit again.
    expect(reinstall).toHaveAccessibleDescription(
      'Reinstall replaces your local copy with the one from skills.sh, including any edits you made.')
    fireEvent.click(reinstall)
    await waitFor(() => expect(mockApi.installDiscoveredSkill)
      .toHaveBeenCalledWith('skillsh', 'acme/widget-wrangler', { overwrite: true }))
    // The done state differs from the badge shown before the click.
    expect(await screen.findAllByText('Reinstalled')).not.toHaveLength(0)
    expect(screen.queryByText(/Reinstall replaces your local copy/)).not.toBeInTheDocument()
    // Reinstalling does not navigate away: the row stays selected.
    expect(row).toHaveAttribute('aria-selected', 'true')
  })

  it('Reinstall of a skill kept under its earlier key says that folder is still there', async () => {
    const earlierKey = 'skillsh/acme-widget-wrangler'
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill({ installed: true, earlier_key: earlierKey })],
      providers: ['skillsh'],
    })
    mockApi.installDiscoveredSkill.mockResolvedValue(anInstall({ earlier_key: earlierKey }))
    renderModal()
    await search('widget')

    // The row renders once the mocked search answers.
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }, { timeout: ANSWER_MS }))
    const reinstall = await screen.findByRole('button', { name: 'Reinstall' })
    // Reinstall writes a new copy and replaces nothing, so no hint says it does.
    expect(reinstall).not.toHaveAccessibleDescription()
    expect(screen.queryByText(/Reinstall replaces your local copy/)).not.toBeInTheDocument()
    fireEvent.click(reinstall)

    // The note renders once the mocked install answers, in the row and in the pane.
    const notes = await screen.findAllByText(
      'Installed as a new copy. The folder skillsh/acme-widget-wrangler from an earlier install is still there. Check what it holds before you delete it.',
      undefined,
      { timeout: ANSWER_MS },
    )
    expect(notes).toHaveLength(2)
  })

  it('keyboard: ArrowDown selects the first row and Enter installs it', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill(), aSkill({ id: 'acme/gadget-gardener', name: 'gadget-gardener' })],
      providers: ['skillsh'],
    })
    mockApi.installDiscoveredSkill.mockResolvedValue(anInstall())
    renderModal()
    await search('widget')
    await screen.findByRole('option', { name: 'widget-wrangler' })
    const input = screen.getByRole('combobox', { name: 'Search skills' })

    fireEvent.keyDown(input, { key: 'ArrowDown' })
    await waitFor(() => expect(screen.getByRole('option', { name: 'widget-wrangler' }))
      .toHaveAttribute('aria-selected', 'true'))
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    await waitFor(() => expect(screen.getByRole('option', { name: 'gadget-gardener' }))
      .toHaveAttribute('aria-selected', 'true'))
    // Clamped at the end of the list.
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    expect(screen.getByRole('option', { name: 'gadget-gardener' }))
      .toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(input, { key: 'ArrowUp' })
    await waitFor(() => expect(screen.getByRole('option', { name: 'widget-wrangler' }))
      .toHaveAttribute('aria-selected', 'true'))

    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(mockApi.installDiscoveredSkill)
      .toHaveBeenCalledWith('skillsh', 'acme/widget-wrangler', { overwrite: undefined }))
  })

  it('keyboard: ArrowUp with nothing selected wraps to the last row, and rows handle their own keys', async () => {
    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill(), aSkill({ id: 'acme/gadget-gardener', name: 'gadget-gardener' })],
      providers: ['skillsh'],
    })
    renderModal()
    await search('widget')
    const last = await screen.findByRole('option', { name: 'gadget-gardener' })
    const input = screen.getByRole('combobox', { name: 'Search skills' })

    fireEvent.keyDown(input, { key: 'ArrowUp' })
    await waitFor(() => expect(last).toHaveAttribute('aria-selected', 'true'))

    // The row itself is a keydown target once focusable.
    fireEvent.keyDown(last, { key: 'ArrowUp' })
    await waitFor(() => expect(screen.getByRole('option', { name: 'widget-wrangler' }))
      .toHaveAttribute('aria-selected', 'true'))
    // An unhandled key is a no-op.
    fireEvent.keyDown(input, { key: 'Escape' })
    expect(screen.getByRole('option', { name: 'widget-wrangler' }))
      .toHaveAttribute('aria-selected', 'true')
  })

  it('arrow keys are a no-op before any result arrives', async () => {
    renderModal()
    const input = screen.getByRole('combobox', { name: 'Search skills' })
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockApi.installDiscoveredSkill).not.toHaveBeenCalled()
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
  })

  it('a new result set drops a selection that is no longer present', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))
    await waitFor(() => expect(mockApi.previewDiscoveredSkill).toHaveBeenCalled())

    mockApi.discoverSkills.mockResolvedValue({
      results: [aSkill({ id: 'acme/gadget-gardener', name: 'gadget-gardener' })],
      providers: ['skillsh'],
    })
    await search('gadget')

    await screen.findByRole('option', { name: 'gadget-gardener' })
    expect(await screen.findByText('Select a skill to preview')).toBeInTheDocument()
  })

  it('the narrow-viewport Back button returns from the detail pane to the list', async () => {
    mockApi.discoverSkills.mockResolvedValue({ results: [aSkill()], providers: ['skillsh'] })
    renderModal()
    await search('widget')
    fireEvent.click(await screen.findByRole('option', { name: 'widget-wrangler' }))

    // Single-pane mode: the list is hidden below the md breakpoint.
    const list = screen.getByRole('listbox', { name: 'Skill search results' })
    await waitFor(() => expect(list).toHaveClass('hidden'))

    fireEvent.click(await screen.findByRole('button', { name: /Back to results/ }))
    await waitFor(() => expect(list).not.toHaveClass('hidden'))
  })

  it('unmounting with a pending debounce never fires a provider query', async () => {
    const { unmount } = renderModal()
    fireEvent.change(screen.getByRole('combobox', { name: 'Search skills' }), {
      target: { value: 'widget' },
    })
    unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    // The featured list may have been asked for on open; the typed query never is.
    expect(mockApi.discoverSkills).not.toHaveBeenCalledWith('widget')
  })
})
