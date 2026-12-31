/**
 * AgentTemplatesTab — the Custom agents tab under Customize.
 *
 * Pins what a management page must not get wrong: the roster groups by origin
 * (Mine / Private copies / From packages / Built-in), a read-only row explains
 * why and offers "Duplicate to edit" instead of Delete, an owned row saves the
 * definition keys through the detail PATCH and refuses to leave a dirty draft
 * silently (including under a background refetch), a delete that the server
 * refuses as referenced opens the reference list instead of a bare error, create
 * sends `from` only for a duplicate, and "Chat with this custom agent" creates a
 * slot in the TEMPLATE namespace. The secondary actions live in one overflow
 * menu (the row holds two controls), so the tests open it the way Radix lets
 * jsdom: keyboard activation of the trigger.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

const mockApi = vi.hoisted(() => ({
  agentTemplates: vi.fn(),
  agentDetail: vi.fn(),
  agentPatch: vi.fn(),
  agentTemplateCreate: vi.fn(),
  agentTemplateDelete: vi.fn(),
  createKirocrewAgent: vi.fn(),
  kirocrewAgents: vi.fn(),
  defaultAgent: vi.fn(),
  setDefaultAgent: vi.fn(),
  skillsCatalog: vi.fn(),
  skills: vi.fn(),
}))
/** Mirrors the real `ApiError`: `body` is the RAW response text, so a test that
 *  hands it an object would pass where the real client fails. */
const StubApiError = vi.hoisted(() => class ApiError extends Error {
  status: number
  body: string
  constructor(status: number, message: string, body: unknown = '') {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = typeof body === 'string' ? body : JSON.stringify(body)
  }
})
const mockDispatch = vi.hoisted(() => vi.fn())
const mockNavigate = vi.hoisted(() => vi.fn())
const mockCreateSlot = vi.hoisted(() => vi.fn((opts: unknown) => ({ type: 'chat/createSlot', payload: opts })))

vi.mock('../api/client', () => ({ api: mockApi, ApiError: StubApiError }))
// The Enroll dialog's second step is the bot editor's reviewed add.
const mockKit = vi.hoisted(() => ({
  get: vi.fn(() => Promise.resolve({ member: 'reviewer-bot', revision: 'r0' })),
  preview: vi.fn(() => Promise.resolve({ member: 'reviewer-bot', template: 'reviewer', revision: 'rev-1', runs_unasked: false, changes: [] })),
  apply: vi.fn(),
}))
vi.mock('../api/crewCapabilities', async (orig) => ({
  ...(await orig<typeof import('../api/crewCapabilities')>()),
  crewWorkerKitApi: mockKit,
}))
vi.mock('../store', () => ({ useAppDispatch: () => mockDispatch, useAppSelector: () => [] }))
vi.mock('../store/chatSlice', () => ({ createSlot: mockCreateSlot }))
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})
vi.mock('../hooks/useAvailableModels', () => ({ useAvailableModels: () => [{ name: 'claude-x' }, { name: 'gpt-y' }] }))
let mobile = false
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => mobile }))
// The shell's leave gate: every in-app link this tab owns must route through it
// (with its target, so a link to the current page skips the ask).
const mockLeave = vi.fn((perform: () => void, _to?: string) => perform())
vi.mock('../components/NavigationLeaveGuard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../components/NavigationLeaveGuard')>()),
  useGuardedLeave: () => mockLeave,
}))
// The stub exposes the editor's `onChange(name, skills)` as a button, so a
// test can play a completed skill save without the real popover.
vi.mock('../components/AgentSkillsEditor', () => ({
  default: (p: { skills: string[]; onChange: (name: string, skills: string[]) => void }) => (
    <div data-testid="skills-editor" data-skills={p.skills.join(',')}>
      <button onClick={() => p.onChange('reviewer', [...p.skills, 'added'])}>stub-save-skill</button>
    </div>
  ),
}))

import AgentTemplatesTab from '../pages/overview/AgentTemplatesTab'
import { i18next } from '../i18n/all'
import { defaultAgentQuery, type DefaultAgentReadout } from '../api/defaultAgentQuery'
import type { TemplateRow } from '../pages/overview/AgentTemplatesTab'
import { MORE_BELOW_MASK } from '../components/ModelEffortDropdown'
import { namedCeiling } from './namedCeiling'

const row = (over: Partial<TemplateRow>): TemplateRow => ({
  name: 'x', filename: 'x.json', description: '', model: '', skills: [], mcp_servers: [],
  source: 'builtin', package: '', scope: 'global', kirocrew_owned: false, forked_from: '', private_to: '',
  read_only: null, default_eligible: true, used_by: [], ...over,
})
const MINE = row({ name: 'reviewer', filename: 'reviewer.json', description: 'Careful reviewer', model: 'claude-x', used_by: [{ kind: 'crew', id: 'pr-bot', label: 'pr-bot' }, { kind: 'private_copy', id: 'pr-bot', label: 'pr-bot' }] })
// The same template with nothing pointing at it: the row a delete can go through for.
const FREE = { ...MINE, used_by: [] }
const PKG = row({ name: 'atlas', filename: 'Pkg-atlas.json', source: 'package', package: 'Pkg', read_only: 'package' })
const RUNTIME = row({ name: 'kirocrew-worker', filename: 'kirocrew-worker.json', kirocrew_owned: true, read_only: 'runtime' })
const COPY = row({ name: 'pr-bot', filename: 'pr-bot.json', forked_from: 'reviewer', private_to: 'pr-bot', read_only: 'private_copy', default_eligible: false })

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter><AgentTemplatesTab /></MemoryRouter>
    </QueryClientProvider>,
  )
}

/** The spawn tests wait on a CHAINED load: the roster query, the auto-select
 *  effect, the detail query, then the draft effect that seeds the editor (and,
 *  after Save, the patch mutation). Each of those waits is bounded by this rather
 *  than RTL's 1000ms default, which a loaded coverage shard can exceed. */
const EDITOR_CHAIN_TIMEOUT_MS = 5000
const EDITOR_CHAIN = { timeout: EDITOR_CHAIN_TIMEOUT_MS }

/** The seven background-subagent refs the one-click button adds, in order. */
const SPAWN_FAMILY = ['spawn_run', 'spawn_list', 'spawn_status', 'spawn_steer', 'spawn_continue', 'spawn_release', 'spawn_stop'].map(t => `@kirocrew-core/${t}`)

const option = (name: string) => screen.getByRole('option', { name: new RegExp(`^${name}\\b`) })

/** Open the detail pane's overflow menu. Radix opens on keyboard activation, a
 *  path jsdom handles, unlike the PointerEvent-driven mouse open. */
const openMore = () => {
  fireEvent.keyDown(screen.getByRole('button', { name: 'More actions' }), { key: 'Enter' })
  return screen.findAllByRole('menuitem')
}

// Where KIRO_HOME puts the agents folder: the copy must name it, not ~/.kiro/agents.
const AGENTS_FOLDER = '/srv/kiro-home/agents'

beforeEach(() => {
  Object.values(mockApi).forEach(m => m.mockReset())
  mockDispatch.mockReset(); mockNavigate.mockReset(); mockCreateSlot.mockClear()
  mockApi.agentTemplates.mockResolvedValue({ templates: [MINE, PKG, RUNTIME, COPY], agents_folder: AGENTS_FOLDER })
  mockApi.agentDetail.mockImplementation(async (name: string) => ({
    name, description: name === 'reviewer' ? 'Careful reviewer' : 'shipped', model: 'claude-x',
    prompt: `prompt of ${name}`, tools: ['fs_read', '@docs/search'], allowedTools: ['@docs/search'],
    resources: ['file://AGENTS.md', 'skill://x'], mcpServers: { docs: { command: 'docs-mcp' } }, skills: ['adversarial-review'],
  }))
  mockApi.agentPatch.mockResolvedValue({ ok: true })
  mockApi.agentTemplateCreate.mockResolvedValue({ ok: true, name: 'pr-summarizer', filename: 'pr-summarizer.json' })
  mockApi.agentTemplateDelete.mockResolvedValue({ ok: true })
  mockApi.createKirocrewAgent.mockResolvedValue({ ok: true })
  mockApi.kirocrewAgents.mockResolvedValue({ agents: [], default_agent: 'kirocrew' })
  mockApi.defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'kirocrew', overridden: false })
  mockApi.setDefaultAgent.mockResolvedValue({ ok: true, default_agent: 'default' })
  mockDispatch.mockImplementation(() => ({ unwrap: () => Promise.resolve({ key: 'chat-1' }) }))
})

describe('AgentTemplatesTab roster', () => {
  it('groups rows by origin and marks read-only rows', async () => {
    renderTab()
    await screen.findByRole('option', { name: /^reviewer/ })
    const groups = screen.getAllByRole('group').map(g => g.getAttribute('aria-label'))
    expect(groups).toEqual(['Mine', 'Bots with their own copy', 'From packages', 'Built-in'])
    expect(within(screen.getByRole('group', { name: 'Mine' })).getByRole('option', { name: /^reviewer/ })).toBeInTheDocument()
    // The own-copy group is glossed, and its row is described in the tab's
    // own word rather than the fork-written "private copy" sentence.
    const overrides = screen.getByRole('group', { name: 'Bots with their own copy' })
    expect(within(overrides).getByText(/One bot’s edited version/)).toBeInTheDocument()
    expect(within(overrides).getByRole('option', { name: /^pr-bot/ })).toHaveTextContent('Bot pr-bot’s own copy of reviewer')
    // One fact, one phrase: the count badge uses the same own-copy term as
    // the group heading and the banner.
    expect(within(screen.getByRole('group', { name: 'Mine' })).getByText('1 bot with its own copy')).toBeInTheDocument()
    expect(within(screen.getByRole('group', { name: 'From packages' })).getByRole('option', { name: /atlas/ })).toBeInTheDocument()
    // The first row is auto-selected and its detail read fires.
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
  })

  it('offers Delete on an owned template and Duplicate to edit on a package one', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    // The row itself holds two controls: the primary action and the menu.
    const row = screen.getByRole('button', { name: 'More actions' }).parentElement!
    expect(within(row).getAllByRole('button')).toHaveLength(2)
    let items = await openMore()
    expect(items.map(i => i.textContent)).toEqual([
      expect.stringContaining('Enroll as bot'), 'Duplicate', 'Delete',
    ])
    // The enroll item says what enrolling starts. `pr-bot` runs this template
    // under its own name, so a crewmate NAMED reviewer can still be enrolled.
    expect(items[0]).toHaveTextContent('Adds a bot with its own memory')
    expect(items[0]).not.toHaveAttribute('data-disabled')
    fireEvent.keyDown(items[0], { key: 'Escape' })

    fireEvent.click(option('atlas'))
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('atlas'))
    items = await openMore()
    expect(items.map(i => i.textContent)).toEqual([
      expect.stringContaining('Adds a bot with its own memory'), 'Duplicate to edit',
    ])
    fireEvent.keyDown(items[0], { key: 'Escape' })
    // The read-only banner carries the reason once and the remedy beside it;
    // the header subtitle only says "Read-only".
    expect(screen.getAllByText(/Installed by a package/)).toHaveLength(1)
    expect(screen.getByText((_, el) => el?.tagName === 'DIV' && el.textContent === 'Read-only · /srv/kiro-home/agents/Pkg-atlas.json')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Duplicate to edit/ })).toBeInTheDocument()
    // The banner leads with a bold two-word reason so the four read-only
    // states can be told apart at a glance.
    expect(screen.getByText('From a package').tagName).toBe('STRONG')
    // Read-only tags are inert, so the Tools caption must not tell the reader
    // to click one; it says read-only, like Resources. Both captions render
    // from atlas's own detail read, which lands after the call waited on
    // above, so wait for the captions themselves before reading the pane.
    await waitFor(() => expect(screen.getAllByText('read-only here').length).toBeGreaterThanOrEqual(2))
    expect(screen.queryByText(/Click a tool’s tag/)).toBeNull()
    // A read-only prompt is a visibly locked block, not a disabled textbox
    // that looks like a normal editor.
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Prompt' })).toBeNull())
    const locked = screen.getByLabelText('Prompt')
    expect(locked.tagName).toBe('PRE')
    expect(locked).toHaveTextContent('prompt of atlas')
  })

  it('names a chat folder among the references, and still offers Enroll on a template a bot runs', async () => {
    mockApi.agentTemplates.mockResolvedValue({
      templates: [row({ name: 'reviewer', filename: 'reviewer.json', used_by: [
        { kind: 'folder', id: 'f-1', label: 'Reviews' }, { kind: 'crew', id: 'reviewer', label: 'reviewer' },
        { kind: 'webhook', id: 'wht_1', label: 'ci-hook' }, { kind: 'private_copy', id: 'pr-bot-copy', label: 'pr-bot' },
      ] })],
    })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    confirm.mockClear()
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    // The usage line names every holder kind the guard counts, up front, and
    // each is a drill-in to where that holder lives. One fact, one phrasing:
    // the line says "Runs 1 crewmate" exactly as the list badge does.
    expect(screen.getAllByText(/Runs 1 bot/).length).toBeGreaterThanOrEqual(2)
    expect(screen.queryByText(/Runs as/)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '1 chat folder' }))
    expect(mockNavigate).toHaveBeenLastCalledWith('/chat')
    // ...and each one asks the shell's leave gate first, naming its target.
    expect(mockLeave).toHaveBeenLastCalledWith(expect.any(Function), '/chat')
    fireEvent.click(screen.getByRole('button', { name: '1 webhook' }))
    expect(mockNavigate).toHaveBeenLastCalledWith('/webhooks')
    const items = await openMore()
    // A bot never carries the template's name, so no holder means "already
    // enrolled": the row stays available and the dialog picks a free name.
    // The row promises what enrolling gives: the agent's abilities, which
    // later changes to the agent do not reach. It never says "copy": on this
    // page that word counts bots that forked the agent's file.
    expect(items[0]).toHaveTextContent('its own memory and this agent\'s abilities')
    expect(items[0]).not.toHaveTextContent(/cop(y|ies)/i)
    expect(items[0]).toHaveTextContent('Later changes to this agent do not reach that bot')
    expect(items[0]).not.toHaveAttribute('data-disabled')
    fireEvent.click(items.find(i => i.textContent === 'Delete')!)
    // The row already shows holders, so the "nothing points at it" confirm is
    // never asked and no request is sent: the reference list opens directly.
    const dialog = await screen.findByRole('dialog', { name: /Can’t delete reviewer yet/ })
    expect(confirm).not.toHaveBeenCalled()
    expect(mockApi.agentTemplateDelete).not.toHaveBeenCalled()
    expect(within(dialog).getByText('Chat folder')).toBeInTheDocument()
    expect(within(dialog).getByText('Reviews')).toBeInTheDocument()
    // A private copy is named by the copy with its crew as a gloss, and links to
    // that crew's pane -- it is not a dead end.
    expect(within(dialog).getByText('pr-bot-copy')).toBeInTheDocument()
    expect(within(dialog).getByText('Bot pr-bot')).toBeInTheDocument()
    fireEvent.click(within(dialog).getAllByRole('button', { name: /Open/ }).at(-1)!)
    expect(mockNavigate).toHaveBeenCalledWith('/members?member=pr-bot')
  })

  it('names the conductor-mode use before a delete and in the refusal', async () => {
    mockApi.agentTemplates.mockResolvedValue({
      templates: [row({ name: 'reviewer', filename: 'reviewer.json', used_by: [
        { kind: 'conductor', id: 'crew_mode_agent', label: 'conductor mode' },
      ] })],
    })
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    expect(screen.getByText('Used by conductor mode')).toBeInTheDocument()
    const items = await openMore()
    fireEvent.click(items.find(i => i.textContent === 'Delete')!)
    const dialog = await screen.findByRole('dialog', { name: /Can’t delete reviewer yet/ })
    expect(mockApi.agentTemplateDelete).not.toHaveBeenCalled()
    // The row names its kind and the config key that holds it; no Settings
    // control edits that key, so there is no Open link to follow.
    expect(within(dialog).getByText('Conductor mode agent')).toBeInTheDocument()
    expect(within(dialog).getByText('agent.crew_mode_agent')).toBeInTheDocument()
    expect(within(dialog).queryByRole('button', { name: /Open/ })).toBeNull()
  })

  it('titles an unpinned model badge as one sentence in English', async () => {
    renderTab()
    expect((await screen.findAllByTitle('Model: auto (backend default)')).length).toBeGreaterThan(0)
  })

  it('titles an unpinned model badge in Japanese with no English colon', async () => {
    await act(async () => { await i18next.changeLanguage('ja') })
    try {
      renderTab()
      expect((await screen.findAllByTitle('モデル：auto（バックエンドのデフォルト）')).length).toBeGreaterThan(0)
      expect(screen.queryAllByTitle(/モデル: /)).toHaveLength(0)
    } finally {
      await act(async () => { await i18next.changeLanguage('en') })
    }
  })

  it('finds an agent by the name of an MCP server its spec lists', async () => {
    mockApi.agentTemplates.mockResolvedValue({
      templates: [MINE, row({ name: 'weather-helper', filename: 'weather-helper.json', description: 'helps with forecasts', mcp_servers: ['weather-tools'] })],
    })
    renderTab()
    await screen.findByRole('option', { name: /^weather-helper/ })
    fireEvent.change(screen.getByPlaceholderText(/filter/i), { target: { value: 'Weather-Tools' } })
    await waitFor(() => expect(screen.queryByRole('option', { name: /^reviewer/ })).toBeNull())
    expect(screen.getByRole('option', { name: /^weather-helper/ })).toBeInTheDocument()
    expect(screen.queryByText(/No custom agents match/)).toBeNull()
  })

  // #62953: a space behind the word, as a phone keyboard adds, hides nothing.
  it('ignores the spaces around the filter text', async () => {
    mockApi.agentTemplates.mockResolvedValue({
      templates: [MINE, row({ name: 'weather-helper', filename: 'weather-helper.json', description: 'helps with forecasts', mcp_servers: [] })],
    })
    renderTab()
    await screen.findByRole('option', { name: /^weather-helper/ })
    fireEvent.change(screen.getByPlaceholderText(/filter/i), { target: { value: ' weather ' } })
    await waitFor(() => expect(screen.queryByRole('option', { name: /^reviewer/ })).toBeNull())
    expect(screen.getByRole('option', { name: /^weather-helper/ })).toBeInTheDocument()
  })

  it('says plainly when no mate runs a template', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    fireEvent.click(option('atlas'))
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('atlas'))
    expect((await screen.findAllByText('No bot runs this')).length).toBeGreaterThan(0)
  })

  it('sends a private copy to its mate instead of offering Duplicate to edit', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    fireEvent.click(option('pr-bot'))
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('pr-bot'))
    expect(screen.queryByRole('button', { name: /Duplicate to edit/ })).toBeNull()
    // Said as what it is, not as a template nobody enrolled -- in the list row
    // and again in the detail's usage line.
    expect(screen.getAllByText('Bot pr-bot’s own copy of reviewer')).toHaveLength(2)
    expect(screen.queryByText('No bot runs this')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Open Bot/ }))
    expect(mockNavigate).toHaveBeenCalledWith('/members?member=pr-bot')
    expect(mockLeave).toHaveBeenLastCalledWith(expect.any(Function), '/members?member=pr-bot')
  })
})

describe('AgentTemplatesTab editing', () => {
  it('saves the definition keys through the detail PATCH and clears the dirty bar', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    fireEvent.change(prompt, { target: { value: 'Review carefully.' } })
    expect(screen.getByText(/Unsaved changes/)).toBeInTheDocument()
    // Toggle auto-approval on fs_read: the worded state tag is the toggle, the
    // remove control is a separate button.
    fireEvent.click(screen.getByRole('button', { name: 'fs_read: asks first', pressed: false }))
    expect(screen.getByRole('button', { name: 'fs_read: auto-approve ✓', pressed: true })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove fs_read' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    // Only the keys that changed travel: tools and their marks together, the
    // prompt, and NOT the untouched description or model.
    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', {
      prompt: 'Review carefully.',
      tools: ['fs_read', '@docs/search'],
      allowedTools: ['@docs/search', 'fs_read'],
    }))
    await waitFor(() => expect(screen.queryByText(/Unsaved changes/)).toBeNull())
    expect(screen.getByRole('status')).toHaveTextContent('Custom agent saved.')
  })

  it('never resends an unchanged model, which the server would read as a pin', async () => {
    // A managed template carries a concrete model string on disk; the server
    // treats any non-empty `model` in a PATCH as an explicit pin and flips
    // model_managed off. A prompt-only save must therefore not mention it.
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    fireEvent.change(prompt, { target: { value: 'prompt only' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledTimes(1))
    expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', { prompt: 'prompt only' })
    expect(mockApi.agentPatch.mock.calls[0][1]).not.toHaveProperty('model')
  })

  // Line breaks in a stored description (#52239): the field holds them, and Save sends them.
  const withDescription = (description: string) => {
    const detail = mockApi.agentDetail.getMockImplementation()!
    mockApi.agentDetail.mockImplementation(async (name: string) => ({ ...(await detail(name)), description }))
  }

  it('keeps a multi-line description\'s line breaks through an edit, and a typed Enter adds one', async () => {
    withDescription('zzq-line-one\nzzq-line-two')
    renderTab()
    const box = await screen.findByRole('textbox', { name: 'Description' })
    await waitFor(() => expect(box).toHaveValue('zzq-line-one\nzzq-line-two'), EDITOR_CHAIN)
    await userEvent.type(box, '{Enter}zzq-line-three')
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))

    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', {
      description: 'zzq-line-one\nzzq-line-two\nzzq-line-three',
    }))
  })

  it('never resends an untouched multi-line description, Windows line breaks included', async () => {
    withDescription('zzq-line-one\r\nzzq-line-two')
    renderTab()
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'), EDITOR_CHAIN)
    fireEvent.change(prompt, { target: { value: 'prompt only' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))

    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledTimes(1))
    expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', { prompt: 'prompt only' })
  })

  it('writes a saved skill list into the detail cache before the refetch lands', async () => {
    // The editor reads `skills` from the detail query; if a save only
    // invalidated, a second toggle inside the invalidate-to-refetch window
    // would start from the stale list and PATCH the first edit away.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><MemoryRouter><AgentTemplatesTab /></MemoryRouter></QueryClientProvider>)
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    await waitFor(() => expect(screen.getByTestId('skills-editor')).toHaveAttribute('data-skills', 'adversarial-review'))
    // Hold the refetch open so the window is observable.
    let release!: () => void
    mockApi.agentDetail.mockImplementation(() => new Promise(resolve => { release = () => resolve({
      name: 'reviewer', prompt: 'prompt of reviewer', tools: ['fs_read'], allowedTools: [], resources: [], skills: ['adversarial-review', 'added'],
    }) }))
    fireEvent.click(screen.getByText('stub-save-skill'))
    // Synchronously after the save the cache holds the new list, and the
    // editor reads it on its next render -- while the refetch is still open.
    expect(qc.getQueryData<{ skills: string[] }>(['agent-templates', 'detail', 'reviewer'])?.skills).toEqual(['adversarial-review', 'added'])
    await waitFor(() => expect(screen.getByTestId('skills-editor')).toHaveAttribute('data-skills', 'adversarial-review,added'))
    expect(qc.isFetching()).toBeGreaterThan(0)
    release()
    await waitFor(() => expect(qc.isFetching()).toBe(0))
    expect(screen.getByTestId('skills-editor')).toHaveAttribute('data-skills', 'adversarial-review,added')
  })

  it('keeps a dirty draft through a background refetch of the detail', async () => {
    // The skills editor saves on its own and invalidates ['agent-templates'],
    // a prefix the detail key shares; the refetch must not reseed the editor
    // over what the user is still typing.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><MemoryRouter><AgentTemplatesTab /></MemoryRouter></QueryClientProvider>)
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    fireEvent.change(prompt, { target: { value: 'still typing' } })
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, prompt: `prompt of ${name}`, tools: ['fs_read'], allowedTools: [], resources: ['skill://y'], skills: ['y'],
    }))
    await qc.invalidateQueries({ queryKey: ['agent-templates'] })
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('textbox', { name: 'Prompt' })).toHaveValue('still typing')
    expect(screen.getByText(/Unsaved changes · affects 1 bot/)).toBeInTheDocument()
    // No restart control on Customize: the hint names the limit and points at
    // the remedy where it now lives (Apply & Restart on Connections) instead of
    // at a header button here.
    expect(screen.getByText(/New chats use them at once; chats already running keep what they started with — relaunch them with Apply & Restart on Connections/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /apply & restart/i })).not.toBeInTheDocument()
  })

  it('asks before a row switch discards a dirty draft', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    fireEvent.change(prompt, { target: { value: 'changed' } })
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    fireEvent.click(option('atlas'))
    expect(confirmSpy).toHaveBeenCalled()
    expect(mockApi.agentDetail).not.toHaveBeenCalledWith('atlas')
    confirmSpy.mockRestore()
  })

  it('reports a refused save inside the save bar, beside the Save button', async () => {
    mockApi.agentPatch.mockRejectedValue(new StubApiError(409, 'read only', { code: 'template_read_only' }))
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    fireEvent.change(prompt, { target: { value: 'x' } })
    const saveBtn = screen.getByRole('button', { name: 'Save custom agent' })
    fireEvent.click(saveBtn)
    // The pane above scrolls and the bar does not: the error must share the
    // bar with the button that produced it, not sit at the top of the pane.
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/read-only here\. Duplicate it/)
    expect(alert.closest('div')).toBe(saveBtn.closest('div'))
    // Discard asks first (one click must not erase a long edit for good), then
    // clears the error along with the draft. Declined, both stay.
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(confirm).toHaveBeenLastCalledWith('Discard unsaved changes?')
    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(prompt).toHaveValue('x')
    confirm.mockReturnValue(true)
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(screen.queryByRole('alert')).toBeNull()
    expect(prompt).toHaveValue('prompt of reviewer')
  })

  it('lists resources as plain rows, not chips', async () => {
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, prompt: 'p', tools: [], allowedTools: [], skills: [],
      resources: ['file://~/.kiro/steering/**/*.md', 'skill://x'],
    }))
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const item = await screen.findByText('file://~/.kiro/steering/**/*.md')
    expect(item.tagName).toBe('LI')
    expect(screen.queryByText('skill://x')).toBeNull()
  })
})

describe('AgentTemplatesTab detail robustness', () => {
  it('shows the detail error instead of Loading when the detail read is rejected', async () => {
    mockApi.agentDetail.mockRejectedValue(new StubApiError(500, 'boom'))
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    await screen.findByText('This custom agent could not be read.')
    expect(screen.queryByText('Loading…')).toBeNull()
  })

  it('renders only string-valued MCP fields from a hand-edited spec', async () => {
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, prompt: 'p', tools: [], allowedTools: [], resources: [], skills: [],
      mcpServers: {
        docs: { command: { bin: 'docs-mcp' }, url: 42, type: 'stdio' },
        broken: 'not an object',
        remote: { url: 'https://mcp.example.test' },
      },
    }))
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const rows = await screen.findAllByRole('row')
    expect(rows.map(r => r.textContent)).toEqual(['docsstdio', 'broken', 'remotehttps://mcp.example.test'])
  })

  it("says MCP Servers page servers reach a custom agent only through Kiro's global mcp.json", async () => {
    const KIROCREW = row({ name: 'kirocrew', filename: 'kirocrew.json', source: 'kirocrew', kirocrew_owned: true, read_only: 'runtime' })
    mockApi.agentTemplates.mockResolvedValue({ templates: [MINE, KIROCREW] })
    renderTab()
    // Chained: roster -> auto-select -> detail -> draft seed, then the hint renders.
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'), EDITOR_CHAIN)
    await screen.findByText(/reach this agent only through Kiro's global mcp\.json, if the agent loads it/, undefined, EDITOR_CHAIN)
    expect(screen.queryByText(/manage servers under MCP Servers/)).toBeNull()
    fireEvent.click(option('kirocrew'))
    await screen.findByText(/manage servers under MCP Servers/, undefined, EDITOR_CHAIN)
    expect(screen.queryByText(/only through Kiro's global mcp\.json/)).toBeNull()
  })

  it('says why a read-only template has no prompt instead of showing an empty editor', async () => {
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, prompt: '', tools: [], allowedTools: [], resources: [], skills: [],
    }))
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    fireEvent.click(option('kirocrew-worker'))
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('kirocrew-worker'))
    await screen.findByText(/prompt is not stored in its file/)
    expect(screen.queryByRole('textbox', { name: 'Prompt' })).toBeNull()
    // No "0 characters" beside a note saying the prompt exists elsewhere.
    expect(screen.queryByText(/0 characters/)).toBeNull()
  })

  it('shows one Skills heading on an owned template', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    await screen.findByTestId('skills-editor')
    expect(screen.queryByRole('heading', { name: 'Skills' })).toBeNull()
  })
})

describe('AgentTemplatesTab actions', () => {
  it('starts a chat in the template namespace', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    fireEvent.click(screen.getByRole('button', { name: /Chat with this custom agent/ }))
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/chat'))
    expect(mockCreateSlot).toHaveBeenCalledWith({ agent: 'reviewer', agent_kind: 'template', startModeDefault: true })
  })

  it('keeps Chat enabled while dirty and asks first, instead of a disabled button', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    fireEvent.change(prompt, { target: { value: 'dirty' } })
    const chat = screen.getByRole('button', { name: /Chat with this custom agent/ })
    expect(chat).toBeEnabled()
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    fireEvent.click(chat)
    expect(confirmSpy).toHaveBeenCalled()
    expect(mockCreateSlot).not.toHaveBeenCalled()
    confirmSpy.mockReturnValue(true)
    fireEvent.click(chat)
    await waitFor(() => expect(mockCreateSlot).toHaveBeenCalledWith({ agent: 'reviewer', agent_kind: 'template', startModeDefault: true }))
  })

  it('shows the reference list when the server refuses a delete as referenced', async () => {
    // The roster showed no holder (so the confirm IS asked), but one landed
    // before the request: the server's refusal opens the same list.
    mockApi.agentTemplates.mockResolvedValue({ templates: [FREE, PKG, RUNTIME, COPY] })
    mockApi.agentTemplateDelete.mockRejectedValue(new StubApiError(409, 'referenced', {
      code: 'template_referenced',
      references: [{ kind: 'crew', id: 'pr-bot', label: 'pr-bot' }, { kind: 'schedule', id: 'job-1', label: 'nightly triage' }],
    }))
    // The spy is shared across this file's tests; count from here.
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    confirm.mockClear()
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const items = await openMore()
    fireEvent.click(items.find(i => i.textContent === 'Delete')!)
    const dialog = await screen.findByRole('dialog', { name: /Can’t delete reviewer yet/ })
    expect(confirm).toHaveBeenCalledTimes(1)
    expect(within(dialog).getByText('nightly triage')).toBeInTheDocument()
    expect(within(dialog).getByText('pr-bot')).toBeInTheDocument()
    // The roster is untouched: the row is still listed.
    expect(option('reviewer')).toBeInTheDocument()
  })

  it('names the agents folder the server reports in the delete confirm and the New dialog', async () => {
    mockApi.agentTemplates.mockResolvedValue({ templates: [FREE, PKG, RUNTIME, COPY], agents_folder: AGENTS_FOLDER })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    confirm.mockClear()
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const items = await openMore()
    fireEvent.click(items.find(i => i.textContent === 'Delete')!)
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('from “/srv/kiro-home/agents”? Chats that used it keep their history.'))
    fireEvent.click(screen.getByRole('button', { name: /New custom agent/ }))
    const dialog = await screen.findByRole('dialog', { name: 'New custom agent' })
    expect(dialog).toHaveTextContent('Saved to /srv/kiro-home/agents/<name>.json and offered in the chat picker right away.')
    expect(confirm.mock.calls.flat().join(' ')).not.toContain('~/.kiro/agents')
    expect(document.body).not.toHaveTextContent('~/.kiro/agents')
  })

  it('leaves the New dialog intro out when the roster read failed, as it names no folder', async () => {
    mockApi.agentTemplates.mockRejectedValue(new StubApiError(503, 'unavailable', { code: 'templates_unavailable' }))
    renderTab()
    fireEvent.click(await screen.findByRole('button', { name: /New custom agent/ }))
    const dialog = await screen.findByRole('dialog', { name: 'New custom agent' })
    expect(within(dialog).getByRole('textbox', { name: 'Name' })).toBeInTheDocument()
    expect(dialog).not.toHaveTextContent('Saved to')
  })

  it('names a reserved template id in the create dialog when the server refuses it', async () => {
    // The KAS engine keeps `default`, `vibe`, `plan`, ... for itself; the
    // server refuses them as 400 template_name_reserved_by_engine and the dialog must
    // say which word to change rather than relay the server's English text.
    mockApi.agentTemplateCreate.mockRejectedValue(
      new StubApiError(400, "'plan' is reserved", { error: "'plan' is reserved", code: 'template_name_reserved_by_engine' }),
    )
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    fireEvent.click(screen.getByRole('button', { name: /New custom agent/ }))
    const dialog = await screen.findByRole('dialog', { name: 'New custom agent' })
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Name' }), { target: { value: 'plan' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create and edit' }))
    await waitFor(() => expect(mockApi.agentTemplateCreate).toHaveBeenCalledWith({ name: 'plan', description: '' }))
    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent('“plan” is reserved for a built-in agent. Pick another name.')
    // Still open with the typed name: nothing was created, nothing to reopen.
    expect(within(dialog).getByRole('textbox', { name: 'Name' })).toHaveValue('plan')
    // Editing the name clears the refusal: the live "Create and edit" button then
    // reads as a fresh attempt, not as a press that would fail the same way.
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Name' }), { target: { value: 'planner' } })
    await waitFor(() => expect(within(dialog).queryByRole('alert')).toBeNull())
    expect(within(dialog).getByRole('button', { name: 'Create and edit' })).toBeEnabled()
  })

  it('does not blame the engine for a runtime-owned reserved name', async () => {
    // `kirocrew` and the Windows device names answer the plain
    // template_name_reserved code; that refusal keeps the server's own text
    // rather than the engine sentence, which would name the wrong owner.
    mockApi.agentTemplateCreate.mockRejectedValue(
      new StubApiError(400, "'kirocrew' is reserved", { error: "'kirocrew' is reserved", code: 'template_name_reserved' }),
    )
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    fireEvent.click(screen.getByRole('button', { name: /New custom agent/ }))
    const dialog = await screen.findByRole('dialog', { name: 'New custom agent' })
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Name' }), { target: { value: 'kirocrew' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create and edit' }))
    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent("'kirocrew' is reserved")
    expect(alert).not.toHaveTextContent('built-in agent')
  })

  it('creates a blank template, and a duplicate sends `from`', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    // After the create the roster lists the new row; the tab must open THAT
    // row, not fall back to the first one because the stale roster lacked it.
    const CREATED = row({ name: 'pr-summarizer', filename: 'pr-summarizer.json', description: 'Sums up PRs' })
    mockApi.agentTemplateCreate.mockImplementation(async () => {
      mockApi.agentTemplates.mockResolvedValue({ templates: [MINE, CREATED, PKG, RUNTIME, COPY] })
      return { ok: true, name: 'pr-summarizer', filename: 'pr-summarizer.json' }
    })
    fireEvent.click(screen.getByRole('button', { name: /New custom agent/ }))
    const dialog = await screen.findByRole('dialog', { name: 'New custom agent' })
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Name' }), { target: { value: 'pr-summarizer' } })
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Description' }), { target: { value: 'Sums up PRs' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create and edit' }))
    await waitFor(() => expect(mockApi.agentTemplateCreate).toHaveBeenCalledWith({ name: 'pr-summarizer', description: 'Sums up PRs' }))
    await waitFor(() => expect(option('pr-summarizer')).toHaveAttribute('aria-selected', 'true'))
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('pr-summarizer'))
    // Now the duplicate path, seeded from the selected template.
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    const items = await openMore()
    fireEvent.click(items.find(i => i.textContent === 'Duplicate')!)
    const dup = await screen.findByRole('dialog', { name: 'Duplicate pr-summarizer' })
    // Opened from Duplicate: no blank/duplicate choice, the source is preselected.
    expect(within(dup).queryByRole('radiogroup')).toBeNull()
    expect(within(dup).getByRole('combobox', { name: 'Duplicate of' })).toHaveTextContent('pr-summarizer')
    fireEvent.change(within(dup).getByRole('textbox', { name: 'Name' }), { target: { value: 'reviewer-2' } })
    fireEvent.click(within(dup).getByRole('button', { name: 'Create and edit' }))
    await waitFor(() => expect(mockApi.agentTemplateCreate).toHaveBeenLastCalledWith({ name: 'reviewer-2', description: '', from: 'pr-summarizer' }))
  })

  it('does not carry a dirty draft into a newly created template', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    fireEvent.change(prompt, { target: { value: 'edited reviewer prompt' } })
    // New template is a row switch: the dirty guard asks first.
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    fireEvent.click(screen.getByRole('button', { name: /New custom agent/ }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(confirmSpy).toHaveBeenCalled()
    confirmSpy.mockReturnValue(true)
    const CREATED = row({ name: 'fresh', filename: 'fresh.json' })
    mockApi.agentTemplateCreate.mockImplementation(async () => {
      mockApi.agentTemplates.mockResolvedValue({ templates: [MINE, CREATED, PKG, RUNTIME, COPY] })
      return { ok: true, name: 'fresh', filename: 'fresh.json' }
    })
    fireEvent.click(screen.getByRole('button', { name: /New custom agent/ }))
    const dialog = await screen.findByRole('dialog', { name: 'New custom agent' })
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Name' }), { target: { value: 'fresh' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create and edit' }))
    await waitFor(() => expect(option('fresh')).toHaveAttribute('aria-selected', 'true'))
    // The editor reseeds from the NEW template; the abandoned draft is gone and
    // nothing is dirty, so a Save here could not write reviewer's edits as fresh.
    await waitFor(() => expect(screen.getByRole('textbox', { name: 'Prompt' })).toHaveValue('prompt of fresh'))
    expect(screen.queryByRole('button', { name: 'Save custom agent' })).toBeNull()
  })

  it('confirms a save where the bar stood, and the Add tool label stays visible while typing', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    fireEvent.change(prompt, { target: { value: 'edited' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    // The bar unmounts on success; the confirmation takes its place rather
    // than landing at the top of the scrolling pane.
    const status = await screen.findByRole('status')
    expect(status).toHaveTextContent('Custom agent saved.')
    expect(status.className).toContain('bottom-4')
    // Opening the Add tool input keeps its words on screen.
    fireEvent.click(screen.getByRole('button', { name: /Add tool/ }))
    const input = screen.getByRole('combobox', { name: 'Add tool' })
    expect(input.closest('label')).toHaveTextContent('Add tool')
    expect(input).toHaveAttribute('placeholder', 'e.g. fs_write or @github/…')
  })

  it('names the spawn tool on an editable template until the template grants it', async () => {
    renderTab()
    // roster -> detail -> draft: the editor is seeded only at the end of the chain.
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'), EDITOR_CHAIN)
    const hint = await screen.findByText(/run other agents in the background/, {}, EDITOR_CHAIN)
    expect(hint).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Add tool' }))
    const input = screen.getByRole('combobox', { name: 'Add tool' })
    // The datalist offers the spawn refs beside kiro-cli's own tool names.
    const listId = input.getAttribute('list')
    expect(listId).toBeTruthy()
    const values = Array.from(document.getElementById(listId!)!.querySelectorAll('option')).map(o => o.getAttribute('value'))
    expect(values).toEqual(expect.arrayContaining(['fs_read', '@kirocrew-core/spawn_run', '@kirocrew-core/spawn_list']))
    // One click on the hint's button grants the whole spawn family, so the
    // agent can also check on and release what it started; the hint then goes.
    // The refs are the tooltip, not part of the label.
    const add = screen.getByRole('button', { name: 'Allow background agents' })
    expect(add).toHaveAttribute('title', '@kirocrew-core/spawn_*')
    fireEvent.click(add)
    for (const ref of SPAWN_FAMILY) {
      expect(screen.getByRole('button', { name: `${ref}: asks first`, pressed: false })).toBeInTheDocument()
    }
    await waitFor(() => expect(screen.queryByText(/run other agents in the background/)).toBeNull(), EDITOR_CHAIN)
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', {
      tools: ['fs_read', '@docs/search', ...SPAWN_FAMILY],
      allowedTools: ['@docs/search'],
    }), EDITOR_CHAIN)
  })

  it('adds only the spawn refs a template still lacks', async () => {
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, description: '', model: '', prompt: '', tools: ['fs_read', '@kirocrew-core/spawn_run'], allowedTools: [],
      resources: [], mcpServers: { 'kirocrew-core': { command: 'kirocrew' } }, skills: [],
    }))
    renderTab()
    // roster -> detail -> draft: the editor is seeded only at the end of the chain.
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'), EDITOR_CHAIN)
    fireEvent.click(await screen.findByRole('button', { name: /Allow background agents/ }, EDITOR_CHAIN))
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', {
      tools: ['fs_read', '@kirocrew-core/spawn_run', ...SPAWN_FAMILY.slice(1)],
      allowedTools: [],
    }), EDITOR_CHAIN)
  })

  it('offers the spawn family under * only while the spec does not declare the server', async () => {
    // `*` grants every DECLARED server: with kirocrew-core undeclared it mounts
    // nothing, so the button stays and its explicit refs make the save declare it.
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, description: '', model: '', prompt: '', tools: ['*'], allowedTools: [],
      resources: [], mcpServers: {}, skills: [],
    }))
    const { unmount } = renderTab()
    // roster -> detail -> draft: the editor is seeded only at the end of the chain.
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'), EDITOR_CHAIN)
    fireEvent.click(await screen.findByRole('button', { name: /Allow background agents/ }, EDITOR_CHAIN))
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', {
      tools: ['*', ...SPAWN_FAMILY],
      allowedTools: [],
    }), EDITOR_CHAIN)
    unmount()
    // Declared, `*` already mounts the whole server: nothing to offer.
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, description: '', model: '', prompt: '', tools: ['*'], allowedTools: [],
      resources: [], mcpServers: { 'kirocrew-core': { command: 'kirocrew' } }, skills: [],
    }))
    renderTab()
    await screen.findByRole('button', { name: 'Add tool' }, EDITOR_CHAIN)
    expect(screen.queryByRole('button', { name: /Allow background agents/ })).toBeNull()
  })

  it.each([false, true])('offers every tool without auto-approval when session_lists_tools is %s', async (session_lists_tools) => {
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, description: '', model: '', prompt: '', tools: [], allowedTools: [],
      resources: [], mcpServers: {}, skills: [], session_lists_tools,
    }))
    renderTab()
    const add = await screen.findByTestId('tpl-allow-every-tool', {}, EDITOR_CHAIN)
    expect(add).toHaveTextContent(/^Allow every tool$/)
    const noToolsHint = "This agent lists no tools. It can't run commands or read and write files."
    const addedToolsHint = 'This agent file lists no tools of its own. Its sessions still get tools from added MCP servers.'
    expect(screen.getByText(session_lists_tools ? addedToolsHint : noToolsHint)).toBeInTheDocument()
    expect(screen.queryByText(session_lists_tools ? noToolsHint : addedToolsHint)).toBeNull()
    fireEvent.click(add)
    const toggle = screen.getByRole('button', { name: '*: not auto-approved', pressed: false })
    expect(toggle).toHaveTextContent('not auto-approved')
    expect(toggle).toHaveAttribute('title', 'not auto-approved')
    expect(screen.queryByTestId('tpl-allow-every-tool')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', {
      tools: ['*'],
      allowedTools: [],
    }), EDITOR_CHAIN)
  })

  it.each([
    ['a named tool', ['execute_bash'], '*: not auto-approved', 'not auto-approved'],
    ['every tool', ['*'], '*: auto-approve ✓', 'Auto-approved — click to ask first'],
  ])('preserves existing auto-approval for %s when allowing every tool', async (_name, allowedTools, stateLabel, title) => {
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, description: '', model: '', prompt: '', tools: [], allowedTools,
      resources: [], mcpServers: {}, skills: [],
    }))
    renderTab()
    const add = await screen.findByTestId('tpl-allow-every-tool', {}, EDITOR_CHAIN)
    expect(add).toHaveTextContent(/^Allow every tool$/)
    fireEvent.click(add)
    const toggle = screen.getByRole('button', { name: /^\*:/ })
    expect(toggle).toHaveAccessibleName(stateLabel)
    expect(toggle).toHaveAttribute('title', title)
    expect(toggle).toHaveAttribute('aria-pressed', String(allowedTools.includes('*')))
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', {
      tools: ['*'],
      allowedTools,
    }), EDITOR_CHAIN)
  })

  // The hint follows the backend's `spec_lists_tools`: `"*"` as the whole value
  // lists every tool, and a list lists tools only with a non-empty name in it.
  it.each([
    ['the whole-value "*"', '*', false],
    ['a list holding only an empty name', [''], true],
    ['a malformed value', { fs_read: true }, true],
  ])('reads %s the way the chat notice does', async (_name, tools, hinted) => {
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, description: '', model: '', prompt: '', tools, allowedTools: [],
      resources: [], mcpServers: {}, skills: [],
    }))
    renderTab()
    await screen.findByRole('button', { name: 'Add tool' }, EDITOR_CHAIN)
    expect(screen.queryByTestId('tpl-allow-every-tool') !== null).toBe(hinted)
  })

  it('keeps a whole-value "*" through an edit to the tool list', async () => {
    mockApi.agentDetail.mockImplementation(async (name: string) => ({
      name, description: '', model: '', prompt: '', tools: '*', allowedTools: [],
      resources: [], mcpServers: {}, skills: [],
    }))
    renderTab()
    expect(await screen.findByRole('button', { name: '*: not auto-approved' }, EDITOR_CHAIN)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Allow background agents/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Save custom agent' }))
    await waitFor(() => expect(mockApi.agentPatch).toHaveBeenCalledWith('reviewer', {
      tools: ['*', ...SPAWN_FAMILY],
      allowedTools: [],
    }), EDITOR_CHAIN)
  })

  it('reports a spawn grant the server cannot declare in the save bar', async () => {
    const reason = "Could not add kirocrew-core: the MCP servers section of this agent's file is malformed, so the tool would never load. Fix that section in the file, then save again."
    mockApi.agentPatch.mockRejectedValue(new StubApiError(409, reason, { error: reason, code: 'control_plane_not_declarable' }))
    renderTab()
    // roster -> detail -> draft: the editor is seeded only at the end of the chain.
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'), EDITOR_CHAIN)
    fireEvent.click(await screen.findByRole('button', { name: /Allow background agents/ }, EDITOR_CHAIN))
    const saveBtn = screen.getByRole('button', { name: 'Save custom agent' })
    fireEvent.click(saveBtn)
    // The refusal names the server and the fix beside the button that was
    // pressed, and the draft is kept so nothing looks saved.
    const alert = await screen.findByRole('alert', {}, EDITOR_CHAIN)
    expect(alert).toHaveTextContent(reason)
    expect(alert.closest('div')).toBe(saveBtn.closest('div'))
    expect(screen.getByRole('button', { name: '@kirocrew-core/spawn_run: asks first', pressed: false })).toBeInTheDocument()
  })

  it('names the deleted template in the closure line over the next row', async () => {
    mockApi.agentTemplates.mockResolvedValue({ templates: [FREE, PKG, RUNTIME, COPY] })
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    mockApi.agentTemplateDelete.mockImplementation(async () => {
      mockApi.agentTemplates.mockResolvedValue({ templates: [PKG, RUNTIME, COPY] })
      return { ok: true }
    })
    const items = await openMore()
    fireEvent.click(items.find(i => i.textContent === 'Delete')!)
    await waitFor(() => expect(mockApi.agentTemplateDelete).toHaveBeenCalledWith('reviewer'))
    // The list picks another row and the line rides over its detail, so it
    // names what went rather than reading as a verdict on the row on screen.
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Deleted “reviewer”.'))
    expect(screen.queryByRole('option', { name: /^reviewer/ })).toBeNull()
  })

  it('a template opened and edited while a delete is in flight keeps its draft when the delete lands', async () => {
    const OTHER = row({ name: 'writer', filename: 'writer.json', description: 'Writer' })
    mockApi.agentTemplates.mockResolvedValue({ templates: [FREE, OTHER] })
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'), EDITOR_CHAIN)
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    let land!: (v: { ok: boolean }) => void
    mockApi.agentTemplateDelete.mockImplementation(() => new Promise(resolve => { land = resolve }))
    const items = await openMore()
    fireEvent.click(items.find(i => i.textContent === 'Delete')!)
    await waitFor(() => expect(mockApi.agentTemplateDelete).toHaveBeenCalledWith('reviewer'))

    fireEvent.click(option('writer'))
    await waitFor(() => expect(screen.getByRole('textbox', { name: 'Prompt' })).toHaveValue('prompt of writer'), EDITOR_CHAIN)
    fireEvent.change(screen.getByRole('textbox', { name: 'Prompt' }), { target: { value: 'dirty' } })

    mockApi.agentTemplates.mockResolvedValue({ templates: [OTHER] })
    await act(async () => { land({ ok: true }) })
    expect(screen.getByRole('textbox', { name: 'Prompt' })).toHaveValue('dirty')
  })

  it('returns to the list after deleting a dirty template on a narrow viewport', async () => {
    mobile = true
    mockApi.agentTemplates.mockResolvedValue({ templates: [FREE, PKG, RUNTIME, COPY] })
    try {
      renderTab()
      // Narrow: the list shows first; pick the owned row to open its detail.
      fireEvent.click(await screen.findByRole('option', { name: /^reviewer/ }))
      await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
      const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
      await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
      fireEvent.change(prompt, { target: { value: 'dirty' } })
      expect(screen.queryByRole('listbox')).toBeNull()
      vi.spyOn(window, 'confirm').mockReturnValue(true)
      mockApi.agentTemplateDelete.mockImplementation(async () => {
        mockApi.agentTemplates.mockResolvedValue({ templates: [PKG, RUNTIME, COPY] })
        return { ok: true }
      })
      const items = await openMore()
      fireEvent.click(items.find(i => i.textContent === 'Delete')!)
      await waitFor(() => expect(mockApi.agentTemplateDelete).toHaveBeenCalledWith('reviewer'))
      // Back on the list, with the deleted template's draft gone -- not a
      // detail pane over a hidden list with nothing selected.
      await waitFor(() => expect(screen.getByRole('listbox')).toBeInTheDocument())
      expect(screen.queryByRole('textbox', { name: 'Prompt' })).toBeNull()
    } finally {
      mobile = false
    }
  })

  it('arms beforeunload only while the draft is dirty', async () => {
    const added = vi.spyOn(window, 'addEventListener')
    const removed = vi.spyOn(window, 'removeEventListener')
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    const prompt = await screen.findByRole('textbox', { name: 'Prompt' })
    await waitFor(() => expect(prompt).toHaveValue('prompt of reviewer'))
    const armedBefore = added.mock.calls.filter(c => c[0] === 'beforeunload').length
    expect(armedBefore).toBe(0)
    fireEvent.change(prompt, { target: { value: 'dirty' } })
    await waitFor(() => expect(added.mock.calls.filter(c => c[0] === 'beforeunload').length).toBe(1))
    // Discard (confirmed) cleans the draft; the reload warning goes with it.
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    await waitFor(() => expect(removed.mock.calls.filter(c => c[0] === 'beforeunload').length).toBe(1))
    added.mockRestore(); removed.mockRestore()
  })

  it('refuses a name the server would refuse before sending it', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    fireEvent.click(screen.getByRole('button', { name: /New custom agent/ }))
    const dialog = await screen.findByRole('dialog', { name: 'New custom agent' })
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Name' }), { target: { value: 'has space' } })
    expect(within(dialog).getByRole('button', { name: 'Create and edit' })).toBeDisabled()
  })
})

describe('AgentTemplatesTab — enrolling reaches the crew registry', () => {
  /* Enrolling POSTs /api/agents: the same config.json write the Crews tab's own
     create makes, which #12740 paired with `['kirocrewConfig']` because both
     records land together. This tab is the Crews tab's SIBLING under
     Agent Capabilities (CapabilitiesPage.tsx renders `crews` and `templates`
     off one rail), and the dashboard's QueryClient sets `staleTime: Infinity`
     (api/queryClient.ts) — "queries never go stale on their own. Freshness is
     driven exclusively by WebSocket push". `POST /api/agents` pushes nothing:
     the only `push_refresh("agents")` in the backend is the MCP capability
     install. So while the registry entry is live -- another consumer mounted,
     or within its `gcTime` of the Crews tab unmounting, which is what opening
     Capabilities on Crews and coming back here buys -- nothing refetches it,
     and a remount serves the cached roster rather than asking again.

     The consumer mounted beside the tab is the Crews tab's own query, spelled
     exactly as KiroCrewAgentsPage.tsx:810-813 spells it. */
  const CrewsRosterProbe = () => {
    const { data } = useQuery({ queryKey: ['kirocrew-agents'], queryFn: () => mockApi.kirocrewAgents() })
    return <ul data-testid="crews-roster">{(data?.agents ?? []).map((a: { name: string }) => <li key={a.name}>{a.name}</li>)}</ul>
  }

  function renderWithCrews() {
    // Production defaults, not the per-test client the other blocks use: with
    // the library default (staleTime 0) a remount would refetch and hide this.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    return render(
      <QueryClientProvider client={qc}>
        <MemoryRouter><AgentTemplatesTab /><CrewsRosterProbe /></MemoryRouter>
      </QueryClientProvider>,
    )
  }

  it('shows the enrolled mate on the Crews roster', async () => {
    // Pre-write world first, post-write world after: only a second registry
    // read can reach the crewmate the enroll just created (#12740's idiom).
    mockApi.kirocrewAgents
      .mockResolvedValueOnce({ agents: [{ name: 'pr-bot' }], default_agent: 'kirocrew' })
      .mockResolvedValue({ agents: [{ name: 'pr-bot' }, { name: 'reviewer-bot' }], default_agent: 'kirocrew' })
    mockApi.agentTemplates.mockResolvedValue({ templates: [FREE, PKG, RUNTIME, COPY] })
    mockApi.createKirocrewAgent.mockResolvedValue({ ok: true, name: 'reviewer-bot' })

    renderWithCrews()
    await waitFor(() => expect(mockApi.agentDetail).toHaveBeenCalledWith('reviewer'))
    await waitFor(() => expect(screen.getByTestId('crews-roster')).toHaveTextContent('pr-bot'))

    const items = await openMore()
    fireEvent.click(items[0])
    // Enroll asks for the bot's name first, with a free one filled in: a bot
    // cannot be created under the template's own name (409
    // `template_name_in_use`), nor from any template but the built-in worker.
    const dialog = await screen.findByRole('dialog', { name: 'Enroll reviewer as a bot' })
    expect(within(dialog).getByLabelText('Bot name')).toHaveValue('reviewer-bot')
    expect(mockApi.createKirocrewAgent).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByTestId('enroll-create'))
    await waitFor(() => expect(mockApi.createKirocrewAgent).toHaveBeenCalled())
    // Enrolling defaults the crewmate to a name-seeded ICON, the same default
    // the New-crewmate dialog applies — never the trait ghost a missing avatar
    // falls back to on render (#18616). Headless create paths (CLI, raw API)
    // are tracked separately for backend seeding.
    expect(mockApi.createKirocrewAgent).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'reviewer-bot', kiro_agent: 'kirocrew', avatar: expect.objectContaining({ kind: 'icon' }) }),
    )

    await waitFor(() => expect(screen.getByTestId('crews-roster')).toHaveTextContent('reviewer-bot'))
    // The second step: the template's abilities, previewed for the new bot.
    // Behind a real chain (create settles, the pane reads the kit, its effect
    // picks the agent, the preview request goes out), so the wait is named.
    await waitFor(
      () => expect(mockKit.preview).toHaveBeenCalledWith('reviewer-bot', { template: 'reviewer' }),
      namedCeiling('ENROLL_PREVIEW_REQUESTED', 5000),
    )
  })
})

describe('AgentTemplatesTab — the default custom agent bar (#18411)', () => {
  const BAR_LABEL = 'New sessions use'
  const trigger = () => within(screen.getByTestId('default-template-bar')).getByRole('combobox', { name: BAR_LABEL })
  afterEach(() => { vi.useRealTimers() })

  it('shows what actually starts, as the shared default-agent readout answers it', async () => {
    renderTab()
    await waitFor(() => expect(mockApi.defaultAgent).toHaveBeenCalled())
    // The route answers the effective name; the bar shows it as is.
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
  })

  it('offers only rows the server would accept, and writes the pick', async () => {
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    fireEvent.click(trigger())
    // The open Radix list is the one listbox that is not the roster.
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    const names = within(list).getAllByRole('option').map(o => o.textContent)
    // A private copy is never offered; a package template is (editability is a
    // different question from reachability).
    expect(names).toContain('reviewer')
    expect(names).toContain('atlas')
    expect(names).not.toContain('pr-bot')
    fireEvent.click(within(list).getByRole('option', { name: 'reviewer' }))
    await waitFor(() => expect(mockApi.setDefaultAgent).toHaveBeenCalledWith('reviewer', 'template'))
    // The roster carries the "Default custom agent" marker, so it is re-read.
    await waitFor(() => expect(mockApi.agentTemplates.mock.calls.length).toBeGreaterThan(1))
  })

  const pick = async (name: string) => {
    fireEvent.click(trigger())
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    fireEvent.click(within(list).getByRole('option', { name }))
  }

  it("sends every pick by its own name as a template, the runtime's own included", async () => {
    const MAIN = row({ name: 'kirocrew', filename: 'kirocrew.json', kirocrew_owned: true, read_only: 'runtime' })
    mockApi.agentTemplates.mockResolvedValue({ templates: [MINE, PKG, RUNTIME, MAIN] })
    mockApi.defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'reviewer', overridden: false })
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('reviewer'))
    // The re-read after each write answers what the server now holds.
    mockApi.defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'kirocrew', overridden: false })
    // Never "": on this route an empty name would write the default crewmate.
    await pick('kirocrew')
    await waitFor(() => expect(mockApi.setDefaultAgent).toHaveBeenLastCalledWith('kirocrew', 'template'))
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    await waitFor(() => expect(trigger()).not.toBeDisabled())
    mockApi.defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'atlas', overridden: false })
    await pick('atlas')
    await waitFor(() => expect(mockApi.setDefaultAgent).toHaveBeenLastCalledWith('atlas', 'template'))
    await waitFor(() => expect(trigger()).not.toBeDisabled())
    await pick('kirocrew-worker')
    await waitFor(() => expect(mockApi.setDefaultAgent).toHaveBeenLastCalledWith('kirocrew-worker', 'template'))
    expect(mockApi.setDefaultAgent).not.toHaveBeenCalledWith('', expect.anything())
  })

  it('shows the saved pick before the re-read lands', async () => {
    mockApi.defaultAgent
      .mockResolvedValueOnce({ default_agent: 'default', default_template: 'kirocrew', overridden: false })
      .mockImplementation(() => new Promise(() => {}))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    await pick('reviewer')
    await waitFor(() => expect(screen.getByTestId('default-template-saved')).toBeInTheDocument())
    // The refetch never answers here, and the write's answer carries no
    // `default_template`: the picked name seeded into the cache is what the select shows.
    expect(mockApi.defaultAgent.mock.calls.length).toBeGreaterThan(1)
    expect(mockApi.setDefaultAgent).toHaveBeenCalledWith('reviewer', 'template')
    expect(trigger()).toHaveTextContent('reviewer')
  })

  it('reads and seeds the one shared default-agent cache, no second key', async () => {
    // The bar reads GET /api/config/default-agent through `defaultAgentQuery`:
    // a readout already in that cache (another consumer fetched it) paints the
    // bar without a second request, and a pick seeds that same entry.
    mockApi.defaultAgent.mockImplementation(() => new Promise(() => {}))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    qc.setQueryData<DefaultAgentReadout>(defaultAgentQuery.queryKey, { default_agent: 'default', default_template: 'atlas', default_template_stamp: 'atlas', overridden: false })
    render(<QueryClientProvider client={qc}><MemoryRouter><AgentTemplatesTab /></MemoryRouter></QueryClientProvider>)
    await waitFor(() => expect(trigger()).toHaveTextContent('atlas'))
    expect(mockApi.defaultAgent).not.toHaveBeenCalled()
    await pick('reviewer')
    await waitFor(() => expect(screen.getByTestId('default-template-saved')).toBeInTheDocument())
    // The refetch never answers: the seeded shared entry is what the select shows,
    // and its stamp moved with it, so Save as favorite meanwhile reads the new default.
    expect(qc.getQueryData<DefaultAgentReadout>(defaultAgentQuery.queryKey)).toEqual({ default_agent: 'default', default_template: 'reviewer', default_template_stamp: 'reviewer', overridden: false })
    expect(trigger()).toHaveTextContent('reviewer')
    const defaultKeys = qc.getQueryCache().getAll().map(q => q.queryHash).filter(h => h.includes('default'))
    expect(defaultKeys).toEqual([JSON.stringify(defaultAgentQuery.queryKey)])
  })

  it('confirms a pick that saved beside the select, then clears it', async () => {
    // The write is held open so fake timers can be installed before it lands:
    // the confirmation's timer then starts on the fake clock.
    let land: (v: unknown) => void = () => {}
    mockApi.setDefaultAgent.mockImplementation(() => new Promise(resolve => { land = resolve }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    fireEvent.click(trigger())
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    fireEvent.click(within(list).getByRole('option', { name: 'reviewer' }))
    await waitFor(() => expect(mockApi.setDefaultAgent).toHaveBeenCalledWith('reviewer', 'template'))
    // Nothing claims success while the write is still in flight.
    expect(screen.queryByTestId('default-template-saved')).toBeNull()
    vi.useFakeTimers()
    await act(async () => {
      land({ ok: true, default_agent: 'default' })
      await vi.advanceTimersByTimeAsync(0)
    })
    const saved = within(screen.getByTestId('default-template-bar')).getByTestId('default-template-saved')
    expect(saved).toHaveTextContent(/^Saved$/)
    act(() => { vi.advanceTimersByTime(2400) })
    expect(screen.getByTestId('default-template-saved')).toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(200) })
    expect(screen.queryByTestId('default-template-saved')).toBeNull()
  })

  it('shows no confirmation when a pick is refused', async () => {
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(409, 'refused', { code: 'foreign_private_copy' }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    fireEvent.click(trigger())
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    fireEvent.click(within(list).getByRole('option', { name: 'reviewer' }))
    await screen.findByTestId('default-template-error')
    expect(screen.queryByTestId('default-template-saved')).toBeNull()
  })

  it('reports a refusal in the bar, in plain words', async () => {
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(409, 'refused', { code: 'foreign_private_copy' }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    fireEvent.click(trigger())
    // The open Radix list is the one listbox that is not the roster.
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    fireEvent.click(within(list).getByRole('option', { name: 'reviewer' }))
    const err = await screen.findByTestId('default-template-error')
    // Opens with the failed action, then names what still starts: the select
    // snaps back to it, so the sentence must not read as if reviewer had been
    // the default.
    expect(err).toHaveTextContent(/^Couldn’t switch to reviewer: it’s a bot’s private copy\. New sessions still use kirocrew\.$/)
  })

  it('lets the reader put a refusal away, and keeps the read failure without a dismiss', async () => {
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(409, 'refused', { code: 'foreign_private_copy' }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    fireEvent.click(trigger())
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    fireEvent.click(within(list).getByRole('option', { name: 'reviewer' }))
    const err = await screen.findByTestId('default-template-error')
    // A refusal is a one-time report: it has a dismiss and goes away on click.
    fireEvent.click(within(err).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(screen.queryByTestId('default-template-error')).toBeNull())
  })

  it('re-reads the roster after a refusal so the refused agent drops out of the picker', async () => {
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(409, 'refused', { code: 'foreign_private_copy' }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    const before = mockApi.agentTemplates.mock.calls.length
    fireEvent.click(trigger())
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    fireEvent.click(within(list).getByRole('option', { name: 'reviewer' }))
    await screen.findByTestId('default-template-error')
    // The list the pick came from was stale; it is fetched again, not trusted.
    await waitFor(() => expect(mockApi.agentTemplates.mock.calls.length).toBeGreaterThan(before))
  })

  it('shows a stored name that is no longer offered rather than the first option', async () => {
    mockApi.defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'gone', overridden: false })
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('gone'))
  })

  it('reports a failed read of the default in the bar and disables the picker', async () => {
    mockApi.defaultAgent.mockRejectedValue(new StubApiError(500, 'boom', { code: 'config_unreadable' }))
    renderTab()
    const err = await screen.findByTestId('default-template-error', {}, { timeout: 5000 })
    expect(err).toHaveTextContent(/^Couldn’t read which custom agent new sessions use\.$/)
    expect(trigger()).toBeDisabled()
  })

  it('re-reads the default from the Retry beside a failed read', async () => {
    // The shared default-agent query retries an answered failure once on its
    // own (`retryThroughRestart`), so the read fails twice before the notice.
    mockApi.defaultAgent
      .mockRejectedValueOnce(new StubApiError(500, 'boom', { code: 'config_unreadable' }))
      .mockRejectedValueOnce(new StubApiError(500, 'boom', { code: 'config_unreadable' }))
    renderTab()
    await screen.findByTestId('default-template-error', {}, { timeout: 5000 })
    expect(mockApi.defaultAgent).toHaveBeenCalledTimes(2)
    fireEvent.click(within(screen.getByTestId('default-template-bar')).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(mockApi.defaultAgent).toHaveBeenCalledTimes(3))
    // The second read lands: the notice and the Retry go, the picker opens up.
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    await waitFor(() => expect(trigger()).not.toBeDisabled())
    expect(screen.queryByTestId('default-template-error')).toBeNull()
    expect(within(screen.getByTestId('default-template-bar')).queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('keeps the read failure line up, and the picker disabled, while the failed read re-reads', async () => {
    // A re-read of a readout that never loaded clears `error` while it runs
    // (the failed read re-reads every 30s, and Retry starts one too).
    mockApi.defaultAgent.mockRejectedValue(new StubApiError(500, 'boom', { code: 'config_unreadable' }))
    renderTab()
    await screen.findByTestId('default-template-error', {}, { timeout: 5000 })
    const calls = mockApi.defaultAgent.mock.calls.length
    mockApi.defaultAgent.mockImplementation(() => new Promise(() => {}))
    fireEvent.click(within(screen.getByTestId('default-template-bar')).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(mockApi.defaultAgent).toHaveBeenCalledTimes(calls + 1))
    expect(screen.getByTestId('default-template-error')).toHaveTextContent(/^Couldn’t read which custom agent new sessions use\.$/)
    expect(trigger()).toBeDisabled()
  })

  it('says a config.local.json pin up front and disables the picker before any pick', async () => {
    mockApi.defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'atlas', overridden: true, override_path: '/home/u/.kiro/crew/config.local.json' })
    renderTab()
    const note = await screen.findByTestId('default-template-overridden')
    // The fact leads; the file is a second, smaller line under it.
    expect(note.firstElementChild).toHaveTextContent(/^A local config file sets this\. New sessions use atlas\.$/)
    expect(within(note).getByTestId('default-template-overridden-file')).toHaveTextContent(/^File: \/home\/u\/\.kiro\/crew\/config\.local\.json$/)
    expect(trigger()).toBeDisabled()
    expect(mockApi.setDefaultAgent).not.toHaveBeenCalled()
    expect(screen.queryByTestId('default-template-error')).toBeNull()
  })

  it('falls back to the bare file name when the pin carries no path', async () => {
    mockApi.defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'atlas', overridden: true })
    renderTab()
    const note = await screen.findByTestId('default-template-overridden')
    expect(within(note).getByTestId('default-template-overridden-file')).toHaveTextContent(/^File: config\.local\.json$/)
  })

  it('names the pinning file when a pick is refused as overridden', async () => {
    // The read said "not pinned" (stale), the write finds the pin: the refusal
    // carries the path the server reported.
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(409, 'pinned', { code: 'default_template_overlaid', override_path: '/home/u/.kiro/crew/config.local.json' }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    fireEvent.click(trigger())
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    fireEvent.click(within(list).getByRole('option', { name: 'reviewer' }))
    const err = await screen.findByTestId('default-template-error')
    expect(err).toHaveTextContent(/^Couldn’t switch to reviewer: a local config file sets this\. New sessions still use kirocrew\. File: \/home\/u\/\.kiro\/crew\/config\.local\.json$/)
  })

  it('names the pick in a refusal it has no specific words for', async () => {
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(500, 'boom', { code: 'config_write_failed' }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    fireEvent.click(trigger())
    const list = await waitFor(() => screen.getAllByRole('listbox').find(l => l.getAttribute('aria-label') !== 'Custom agents')!)
    fireEvent.click(within(list).getByRole('option', { name: 'reviewer' }))
    const err = await screen.findByTestId('default-template-error')
    expect(err).toHaveTextContent(/^Couldn’t switch to reviewer\. New sessions still use kirocrew\.$/)
  })

  it.each([
    ['default_template_not_installed', 400],
    ['stale_binding', 409],
  ])('names a deleted pick and what still runs (%s)', async (code, status) => {
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(status, 'gone', { code }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    await pick('reviewer')
    const err = await screen.findByTestId('default-template-error')
    expect(err).toHaveTextContent(/^Couldn’t switch to reviewer: it was deleted\. New sessions still use kirocrew\.$/)
  })

  it('names an app-installed pick and what still runs', async () => {
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(409, 'refused', { code: 'app_registered_template' }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    await pick('reviewer')
    const err = await screen.findByTestId('default-template-error')
    expect(err).toHaveTextContent(/^Couldn’t switch to reviewer: it was installed by an app\. New sessions still use kirocrew\.$/)
  })

  it('names a scheduled-job-only pick and what still runs', async () => {
    mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(409, 'refused', { code: 'default_template_background_only' }))
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    await pick('reviewer')
    const err = await screen.findByTestId('default-template-error')
    expect(err).toHaveTextContent(/^Couldn’t switch to reviewer: it only runs scheduled jobs\. New sessions still use kirocrew\.$/)
  })

  it.each(['lineage_unverifiable', 'config_unreadable', 'invalid_agent_type', 'invalid_agent_kind'])(
    'gives the generic sentence for a refusal with no specific words (%s)', async code => {
      mockApi.setDefaultAgent.mockRejectedValue(new StubApiError(409, 'refused', { code }))
      renderTab()
      await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
      await pick('reviewer')
      const err = await screen.findByTestId('default-template-error')
      expect(err).toHaveTextContent(/^Couldn’t switch to reviewer\. New sessions still use kirocrew\.$/)
    },
  )

  it('explains hidden picker rows only when the roster has some', async () => {
    renderTab()
    await waitFor(() => expect(trigger()).toHaveTextContent('kirocrew'))
    // The fixture roster carries a private copy, so the note shows.
    expect(screen.getByText('Not offered here: bots’ own copies, scheduled-job-only agents, agents an app installed. Agents under “From packages” can be picked.')).toBeInTheDocument()
  })
})

/**
 * The roster is capped at the pane's height, and the scrollbar hides until
 * scroll, so a long list looked complete. The roster carries the
 * MORE_BELOW_MASK fade while `useScrollEdgesY` reports rows below the fold, and
 * drops it when the list fits or a filter shortens it. The fade sits on the
 * inner scroller (the listbox), never on the bordered pane, whose border a mask
 * would erase. jsdom does no layout, so the listbox's geometry is stubbed.
 */
describe('AgentTemplatesTab roster scroll cue', () => {
  const MASK_CLASS = MORE_BELOW_MASK.split(' ')[0]
  class InertObserver { observe() {} unobserve() {} disconnect() {} }
  const proto = HTMLElement.prototype
  const saved = {
    scrollHeight: Object.getOwnPropertyDescriptor(proto, 'scrollHeight'),
    clientHeight: Object.getOwnPropertyDescriptor(proto, 'clientHeight'),
  }
  /** Pixels of the roster hidden below the fold, per visible option row. */
  let hiddenPerRow = 0

  beforeEach(() => {
    hiddenPerRow = 0
    vi.stubGlobal('ResizeObserver', InertObserver)
    Object.defineProperty(proto, 'clientHeight', { configurable: true, get() { return 200 } })
    Object.defineProperty(proto, 'scrollHeight', {
      configurable: true,
      get(this: HTMLElement) {
        if (this.getAttribute('role') !== 'listbox') return 200
        return 200 + hiddenPerRow * this.querySelectorAll('[role="option"]').length
      },
    })
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    for (const [k, d] of Object.entries(saved)) {
      if (d) Object.defineProperty(proto, k, d)
      else delete (proto as unknown as Record<string, unknown>)[k]
    }
  })

  const roster = () => screen.findByRole('listbox', { name: 'Custom agents' })

  it('fades the bottom while rows sit below the fold, never the bordered pane', async () => {
    hiddenPerRow = 40
    renderTab()
    const box = await roster()
    await waitFor(() => expect(box.className).toContain(MASK_CLASS))
    const pane = box.parentElement as HTMLElement
    expect(pane.className).toContain('border')
    expect(pane.className).not.toContain(MASK_CLASS)
  })

  it('shows no fade when the list fits', async () => {
    renderTab()
    const box = await roster()
    await waitFor(() => expect(within(box).getAllByRole('option').length).toBeGreaterThan(0))
    expect(box.className).not.toContain(MASK_CLASS)
  })

  it('drops the fade when a filter leaves no rows below', async () => {
    hiddenPerRow = 40
    renderTab()
    const box = await roster()
    await waitFor(() => expect(box.className).toContain(MASK_CLASS))
    fireEvent.change(screen.getByPlaceholderText(/filter/i), { target: { value: 'no-such-template' } })
    await waitFor(() => expect(box.className).not.toContain(MASK_CLASS))
  })
})
