/**
 * Research Lab buttons keep keyboard focus while their own action runs.
 *
 * A natively disabled button leaves the tab order, so the keyboard user who
 * pressed one lost focus to <body> until the request settled. Each button is
 * now `aria-disabled` + `aria-busy` while busy and refuses a second press.
 * When the success itself takes the button away, focus moves on: to the
 * element that replaces it, or to the heading of the view the user lands on.
 *
 * The fork button's label is one catalog message with a count plural.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, waitFor, fireEvent, act, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import '../../i18n/all'
import { i18nT } from '../../i18n/t'
import { store } from '../../store'

vi.mock('../../api/client', () => ({
  api: {
    researchCampaigns: vi.fn(),
    researchCampaign: vi.fn(),
    researchValidate: vi.fn(),
    researchGrillExpand: vi.fn(),
    researchCreate: vi.fn(),
    researchAction: vi.fn(),
    researchNudge: vi.fn(),
    researchReport: vi.fn(),
    researchDelete: vi.fn(),
    researchAddQuestion: vi.fn(),
    researchToKnowledge: vi.fn(),
    researchToArtifact: vi.fn(),
    researchKnowledgeStatus: vi.fn(),
    researchReportStatus: vi.fn(),
  },
}))

import { api } from '../../api/client'
import ResearchLabPage from './ResearchLabPage'

/** Keeps the page's latest stream, so a test can deliver a message on it. */
class StubEventSource {
  static last: StubEventSource | null = null
  onmessage: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor() { StubEventSource.last = this }
  close() {}
}

const L = (key: string, vars?: Record<string, unknown>) => i18nT(`apps.autoResearch.researchLabPage.${key}`, vars)

const base = { sub_questions: '[]', sources: '["web"]', max_cycles: 10, idle_secs: 60, total_cycles: 2, findings: [] }
const RUNNING = { ...base, id: 'aaaa1111', name: 'Rate limiting research', question: 'How do other teams handle API rate limiting?', status: 'running' }
const DONE = { ...base, id: 'bbbb2222', name: 'Old campaign', question: 'A finished question about caching strategies', status: 'complete' }
const READY = { ...base, id: 'cccc3333', name: 'Queued campaign', question: 'A campaign created but never started', status: 'ready', total_cycles: 0 }
const WAITING = { ...base, id: 'dddd4444', name: 'Waiting campaign', question: 'A campaign waiting on the reader', status: 'needs_input', pending_question: 'Which region?' }

const FORK_TREE_KEY = `mc-fork-tree:${DONE.id}`
const researchNode = (id: string, text: string) => ({ id, parent: null, kind: 'research', text, recommended: '', answer: '', origin: 'grill', status: 'promoted' })

/** A request that stays in flight until the test settles it. */
function pending<T>() {
  let settle!: (value: T) => void
  const promise = new Promise<T>(resolve => { settle = resolve })
  return { promise, settle }
}

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <Provider store={store}>
        <MemoryRouter initialEntries={['/auto-research']}>
          <ResearchLabPage />
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>,
  )
}

type User = ReturnType<typeof userEvent.setup>

async function openDetail(user: User, campaign: typeof base & { question: string }) {
  vi.mocked(api.researchCampaigns).mockResolvedValue([campaign])
  vi.mocked(api.researchCampaign).mockResolvedValue(campaign)
  renderPage()
  await user.click(await screen.findByText(campaign.question))
  await screen.findByRole('heading', { name: (campaign as { name: string }).name })
}

/** Press with the keyboard user's focus on the button, as Enter or Space does. */
function press(btn: HTMLElement) {
  btn.focus()
  fireEvent.click(btn)
}

async function expectHeldBusy(btn: HTMLElement) {
  await waitFor(() => expect(btn).toHaveAttribute('aria-busy', 'true'))
  expect(btn).toHaveAttribute('aria-disabled', 'true')
  expect(btn).not.toBeDisabled()
  expect(btn).toHaveFocus()
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  StubEventSource.last = null
  vi.stubGlobal('EventSource', StubEventSource as unknown as typeof EventSource)
  vi.mocked(api.researchCampaigns).mockResolvedValue([])
  vi.mocked(api.researchKnowledgeStatus).mockResolvedValue({ in_library: false })
  vi.mocked(api.researchReportStatus).mockResolvedValue({ slug: null })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('Research Lab busy buttons keep focus', () => {
  it('Grill me', async () => {
    const grill = pending<{ nodes: unknown[] }>()
    vi.mocked(api.researchGrillExpand).mockReturnValue(grill.promise)
    const user = userEvent.setup()
    renderPage()
    await user.click((await screen.findAllByRole('button', { name: L('new_campaign_2') }))[0])
    fireEvent.change(await screen.findByLabelText(L('what_do_you_want_to_research')), { target: { value: 'How should we design the caching layer?' } })
    const btn = screen.getByRole('button', { name: L('grill_me') })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(api.researchGrillExpand).toHaveBeenCalledTimes(1)
    await act(async () => { grill.settle({ nodes: [] }) })
    expect(api.researchGrillExpand).toHaveBeenCalledTimes(1)
    expect(btn).not.toHaveAttribute('aria-disabled')
    expect(btn).toHaveFocus()
  })

  it('Start Campaign in the wizard, then the list heading takes focus', async () => {
    const create = pending<{ id: string }>()
    vi.mocked(api.researchValidate).mockResolvedValue({ can_start: true, errors: [], warnings: [], estimated_cycles: 5, estimated_duration_min: 5 })
    vi.mocked(api.researchCreate).mockReturnValue(create.promise)
    vi.mocked(api.researchAction).mockResolvedValue({ ok: true })
    const user = userEvent.setup()
    renderPage()
    await user.click((await screen.findAllByRole('button', { name: L('new_campaign_2') }))[0])
    fireEvent.change(await screen.findByLabelText(L('what_do_you_want_to_research')), { target: { value: 'How should we design the caching layer?' } })
    await user.click(screen.getByRole('button', { name: L('next') }))
    await user.click(screen.getByRole('button', { name: L('next') }))
    const btn = await screen.findByRole('button', { name: L('start_campaign') })
    await waitFor(() => expect(btn).toBeEnabled())
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(api.researchCreate).toHaveBeenCalledTimes(1)
    await act(async () => { create.settle({ id: 'eeee5555' }) })
    await waitFor(() => expect(screen.getByRole('heading', { name: L('research_lab') })).toHaveFocus())
    expect(api.researchCreate).toHaveBeenCalledTimes(1)
  })

  it('Challenge Findings, then the challenge hint takes focus', async () => {
    const grill = pending<{ nodes: unknown[] }>()
    vi.mocked(api.researchGrillExpand).mockReturnValue(grill.promise)
    const user = userEvent.setup()
    await openDetail(user, DONE)
    await user.click(screen.getByRole('button', { name: L('fork_challenge') }))
    const btn = await screen.findByRole('button', { name: L('challenge_findings') })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(api.researchGrillExpand).toHaveBeenCalledTimes(1)
    await act(async () => { grill.settle({ nodes: [researchNode('r1', 'What contradicts the finding?')] }) })
    expect(api.researchGrillExpand).toHaveBeenCalledTimes(1)
    expect(screen.getByText(L('answer_challenges_to_refine_or_just_pick_sub_que'))).toHaveFocus()
  })

  it('Fork with N sub-questions pluralises, then the list heading takes focus', async () => {
    sessionStorage.setItem(FORK_TREE_KEY, JSON.stringify([researchNode('r1', 'What contradicts the finding?')]))
    const fork = pending<{ id: string }>()
    vi.mocked(api.researchAction).mockImplementation((_id: string, action: string) =>
      action === 'fork' ? fork.promise : Promise.resolve({ ok: true }))
    const user = userEvent.setup()
    await openDetail(user, DONE)
    await user.click(screen.getByRole('button', { name: L('fork_challenge') }))
    expect(await screen.findByRole('button', { name: 'Fork with 1 sub-question →' })).toBeInTheDocument()
    const box = screen.getByLabelText(L('add_your_own_sub_question_or_guidance'))
    fireEvent.change(box, { target: { value: 'Re-check the 2024 data' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    const btn = await screen.findByRole('button', { name: 'Fork with 2 sub-questions →' })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(vi.mocked(api.researchAction).mock.calls.filter(c => c[1] === 'fork')).toHaveLength(1)
    await act(async () => { fork.settle({ id: 'ffff6666' }) })
    await waitFor(() => expect(screen.getByRole('heading', { name: L('research_lab') })).toHaveFocus())
    expect(vi.mocked(api.researchAction).mock.calls.filter(c => c[1] === 'fork')).toHaveLength(1)
  })

  it('Export as Artifact, then the report link takes focus; Regenerate keeps it', async () => {
    const first = pending<{ slug: string }>()
    const again = pending<{ slug: string }>()
    vi.mocked(api.researchToArtifact).mockReturnValueOnce(first.promise).mockReturnValueOnce(again.promise)
    const user = userEvent.setup()
    await openDetail(user, DONE)
    const btn = await screen.findByRole('button', { name: L('export_as_artifact') })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(api.researchToArtifact).toHaveBeenCalledTimes(1)
    await act(async () => { first.settle({ slug: 'report-1' }) })
    expect(api.researchToArtifact).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('link', { name: L('view_report') })).toHaveFocus()

    const regen = screen.getByRole('button', { name: L('regenerate') })
    press(regen)
    await expectHeldBusy(regen)
    fireEvent.click(regen)
    expect(api.researchToArtifact).toHaveBeenCalledTimes(2)
    await act(async () => { again.settle({ slug: 'report-1' }) })
    expect(api.researchToArtifact).toHaveBeenCalledTimes(2)
    expect(regen).not.toHaveAttribute('aria-disabled')
    expect(regen).toHaveFocus()
  })

  it('Add to Knowledge, then its status line takes focus', async () => {
    const add = pending<{ ok: boolean }>()
    vi.mocked(api.researchToKnowledge).mockReturnValue(add.promise)
    const user = userEvent.setup()
    await openDetail(user, DONE)
    const btn = await screen.findByRole('button', { name: L('add_to_knowledge') })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(api.researchToKnowledge).toHaveBeenCalledTimes(1)
    await act(async () => { add.settle({ ok: true }) })
    expect(api.researchToKnowledge).toHaveBeenCalledTimes(1)
    expect(screen.getByText(L('added_to_knowledge'))).toHaveFocus()
  })

  it('Add to Knowledge leaves focus where the reader moved it while it ran', async () => {
    const add = pending<{ ok: boolean }>()
    const exported = pending<{ slug: string }>()
    vi.mocked(api.researchToKnowledge).mockReturnValue(add.promise)
    vi.mocked(api.researchToArtifact).mockReturnValue(exported.promise)
    const user = userEvent.setup()
    await openDetail(user, DONE)
    const btn = await screen.findByRole('button', { name: L('add_to_knowledge') })
    press(btn)
    await expectHeldBusy(btn)
    const exportBtn = screen.getByRole('button', { name: L('export_as_artifact') })
    exportBtn.focus()
    await act(async () => { add.settle({ ok: true }) })
    expect(screen.getByText(L('added_to_knowledge'))).toBeInTheDocument()
    expect(exportBtn).toHaveFocus()

    press(exportBtn)
    await expectHeldBusy(exportBtn)
    await act(async () => { exported.settle({ slug: 'report-1' }) })
    expect(screen.getByRole('link', { name: L('view_report') })).toHaveFocus()
    expect(screen.getByText(L('added_to_knowledge'))).not.toHaveFocus()
  })

  it('the guidance Add button, then the guidance box takes focus', async () => {
    const add = pending<{ ok: boolean }>()
    vi.mocked(api.researchAddQuestion).mockReturnValue(add.promise)
    const user = userEvent.setup()
    await openDetail(user, RUNNING)
    await user.click(screen.getByText(/Sub-questions/))
    const box = screen.getByLabelText(L('add_guidance_or_a_sub_question'))
    fireEvent.change(box, { target: { value: 'Look at gateway-level limits too' } })
    const btn = screen.getByRole('button', { name: L('add') })
    press(btn)
    await expectHeldBusy(btn)
    expect(btn).toHaveAccessibleName(L('add'))
    fireEvent.click(btn)
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(api.researchAddQuestion).toHaveBeenCalledTimes(1)
    await act(async () => { add.settle({ ok: true }) })
    expect(api.researchAddQuestion).toHaveBeenCalledTimes(1)
    expect(box).toHaveFocus()
  })

  it('Answer & resume, then the campaign name takes focus', async () => {
    const nudge = pending<{ ok: boolean }>()
    vi.mocked(api.researchNudge).mockReturnValue(nudge.promise)
    const user = userEvent.setup()
    await openDetail(user, WAITING)
    fireEvent.change(screen.getByLabelText(L('your_answer')), { target: { value: 'EU first' } })
    const btn = screen.getByRole('button', { name: L('answer_resume') })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(api.researchNudge).toHaveBeenCalledTimes(1)
    await act(async () => { nudge.settle({ ok: true }) })
    expect(api.researchNudge).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('heading', { name: WAITING.name })).toHaveFocus()
  })

  it('Send in the nudge panel, then the campaign name takes focus', async () => {
    const nudge = pending<{ ok: boolean }>()
    vi.mocked(api.researchNudge).mockReturnValue(nudge.promise)
    const user = userEvent.setup()
    await openDetail(user, RUNNING)
    await user.click(screen.getByRole('button', { name: L('nudge') }))
    fireEvent.change(screen.getByLabelText(L('nudge_direction_2')), { target: { value: 'Focus on retries' } })
    const btn = screen.getByRole('button', { name: L('send') })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(api.researchNudge).toHaveBeenCalledTimes(1)
    await act(async () => { nudge.settle({ ok: true }) })
    expect(api.researchNudge).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('heading', { name: RUNNING.name })).toHaveFocus()
  })

  it('Start Campaign on a ready campaign, then the campaign name takes focus', async () => {
    const start = pending<{ ok: boolean }>()
    vi.mocked(api.researchAction).mockReturnValue(start.promise)
    const user = userEvent.setup()
    await openDetail(user, READY)
    const btn = screen.getByRole('button', { name: L('start_campaign') })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    await waitFor(() => expect(api.researchAction).toHaveBeenCalledTimes(1))
    expect(api.researchAction).toHaveBeenCalledWith(READY.id, 'start')
    const running = { ...READY, status: 'running' }
    vi.mocked(api.researchCampaign).mockResolvedValue(running)
    vi.mocked(api.researchCampaigns).mockResolvedValue([running])
    await act(async () => { start.settle({ ok: true }) })
    await waitFor(() => expect(screen.queryByRole('button', { name: L('start_campaign') })).not.toBeInTheDocument())
    expect(screen.getByRole('heading', { name: READY.name })).toHaveFocus()
    expect(api.researchAction).toHaveBeenCalledTimes(1)
  })

  it('Start Campaign that a stream re-read takes away while it runs, then the campaign name takes focus', async () => {
    const start = pending<{ ok: boolean }>()
    vi.mocked(api.researchAction).mockReturnValue(start.promise)
    const user = userEvent.setup()
    await openDetail(user, READY)
    const btn = screen.getByRole('button', { name: L('start_campaign') })
    press(btn)
    await expectHeldBusy(btn)
    await waitFor(() => expect(api.researchAction).toHaveBeenCalledTimes(1))
    const running = { ...READY, status: 'running' }
    vi.mocked(api.researchCampaign).mockResolvedValue(running)
    vi.mocked(api.researchCampaigns).mockResolvedValue([running])
    await act(async () => { StubEventSource.last?.onmessage?.() })
    await waitFor(() => expect(screen.queryByRole('button', { name: L('start_campaign') })).not.toBeInTheDocument())
    expect(screen.getByRole('heading', { name: READY.name })).toHaveFocus()
    await act(async () => { start.settle({ ok: true }) })
    expect(api.researchAction).toHaveBeenCalledTimes(1)
  })

  it('Delete campaign in the confirm dialog, then the list heading takes focus', async () => {
    const del = pending<{ ok: boolean }>()
    vi.mocked(api.researchDelete).mockReturnValue(del.promise as ReturnType<typeof api.researchDelete>)
    const user = userEvent.setup()
    await openDetail(user, DONE)
    await user.click(screen.getByRole('button', { name: L('delete') }))
    const dialog = await screen.findByRole('dialog')
    const btn = within(dialog).getByRole('button', { name: L('delete_campaign_button') })
    press(btn)
    await expectHeldBusy(btn)
    fireEvent.click(btn)
    expect(api.researchDelete).toHaveBeenCalledTimes(1)
    vi.mocked(api.researchCampaigns).mockResolvedValue([])
    await act(async () => { del.settle({ ok: true }) })
    await waitFor(() => expect(screen.getByRole('heading', { name: L('research_lab') })).toHaveFocus())
    expect(api.researchDelete).toHaveBeenCalledTimes(1)
  })
})
