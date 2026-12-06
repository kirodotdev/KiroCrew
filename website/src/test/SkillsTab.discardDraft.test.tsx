import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { ReactNode } from 'react'
import { confirmAction } from './confirmAction'

/* ── Mocks: must run before importing the component ── */
const mockApi = vi.hoisted(() => ({
  skills: vi.fn(),
  skill: vi.fn(),
  skillTree: vi.fn(),
  skillFile: vi.fn(),
  createSkill: vi.fn(),
  updateSkill: vi.fn(),
  deleteSkill: vi.fn(),
  skillsBudget: vi.fn(),
  skillsAudit: vi.fn(),
}))
// A stub ApiError declared inside vi.hoisted so the mock factory (hoisted above
// the imports) can close over it: createSkill.onError branches on
// `instanceof ApiError` before reading the coded body, so the mock has to
// export something that branch recognizes. Same shape as PromptsTab.test.tsx.
const StubApiError = vi.hoisted(() => class ApiError extends Error {
  status: number
  body: string
  constructor(status: number, message: string, body = '') {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
})
vi.mock('../api/client', () => ({ api: mockApi, ApiError: StubApiError }))

vi.mock('../providers', () => ({
  useProvider: () => ({ labels: { pluginRegistryName: 'Packages' } }),
}))

// Controllable viewport: the narrow-viewport back control only renders under
// useIsMobile, and jsdom has no real matchMedia. Default is desktop; the
// mobile-specific tests flip it and restore it themselves.
const isMobileMock = vi.hoisted(() => ({ value: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => isMobileMock.value }))

// Exit animations off: a closed modal leaves the DOM in the same commit, so
// "it stayed open" is read right after the dismissal instead of waited out.
vi.mock('framer-motion', async importOriginal => ({
  ...await importOriginal<typeof import('framer-motion')>(),
  AnimatePresence: ({ children }: { children?: ReactNode }) => <>{children}</>,
}))

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))

// Skip the heavy SkillDirectoryBrowser internals in this tab-level test —
// other tests exercise that component directly.  Render the skill key +
// loaded_by_agents on the probe element so SkillsTab's wiring is testable.
vi.mock('../components/SkillDirectoryBrowser', () => ({
  default: ({ skillKey, skill }: { skillKey: string; skill?: { loaded_by_agents?: string[] } }) => (
    <div
      data-testid="dir-browser"
      data-skill={skillKey}
      data-agents={(skill?.loaded_by_agents || []).join(',')}
    >browser</div>
  ),
}))

import SkillsTab from '../pages/overview/SkillsTab'

function renderWithQuery() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  // MemoryRouter: the pending-review panel reads (and clears) the `?review=<slug>`
  // deep link a skill notification points at, so the tab needs a router.
  return {
    ...render(
      <QueryClientProvider client={qc}>
        <MemoryRouter><SkillsTab /></MemoryRouter>
      </QueryClientProvider>,
    ),
    qc,
  }
}

beforeEach(() => {
  vi.resetAllMocks()
  isMobileMock.value = false
})
afterEach(() => { vi.restoreAllMocks() })

/** The skills list, then the selected row's detail: two queries in a chain. */
const CHAIN = { timeout: 5000 }

const TWO_SKILLS = [
  { key: 'first-skill', name: 'first-skill', description: 'first', source: 'kirocrew', loaded_by_agents: [] },
  { key: 'second-skill', name: 'second-skill', description: 'second', source: 'kirocrew', loaded_by_agents: [] },
]

/** The instructions box of the open skill form. */
const instructions = () => document.querySelector('#skill-instructions') as HTMLTextAreaElement

/** The "Discard unsaved changes?" dialog, when it is open. */
const discardDialog = () => screen.queryAllByRole('dialog').find(d => d.querySelector('[data-guide-confirm]')) ?? null

const createOpen = () => screen.queryByTestId('modal-backdrop') !== null

describe('SkillsTab: typed work is not discarded without asking', () => {
  beforeEach(() => {
    mockApi.skills.mockResolvedValue(TWO_SKILLS)
    mockApi.skill.mockImplementation(async (key: string) => ({
      name: key, content: `---\nname: ${key}\n---\nbody of ${key}`, hash: `h-${key}`,
    }))
  })

  async function openCreateWithBody(body: string) {
    renderWithQuery()
    await screen.findByTestId('dir-browser', {}, CHAIN)
    fireEvent.click(screen.getByText('Create New Skill'))
    await screen.findByRole('dialog')
    fireEvent.change(instructions(), { target: { value: body } })
  }

  async function enterEditor() {
    renderWithQuery()
    const editBtn = await screen.findByText('Edit', {}, CHAIN)
    await waitFor(() => expect(editBtn).not.toBeDisabled())
    fireEvent.click(editBtn)
    await screen.findByText('Save')
  }

  const rewrite = () => fireEvent.change(screen.getByDisplayValue('body of first-skill'), { target: { value: 'my rewrite' } })
  const answerCancel = async () => {
    await waitFor(() => expect(discardDialog()).not.toBeNull())
    fireEvent.click(within(discardDialog() as HTMLElement).getAllByText('Cancel')[0])
    expect(discardDialog()).toBeNull()
  }

  describe('the create form', () => {
    it.each([
      ['Escape', () => fireEvent.keyDown(window, { key: 'Escape' })],
      ['a click on the backdrop', () => fireEvent.click(screen.getByTestId('modal-backdrop'))],
    ])('stays open with its text after %s', async (_name, dismiss) => {
      await openCreateWithBody('step one\nstep two')
      dismiss()
      expect(createOpen()).toBe(true)
      expect(discardDialog()).toBeNull()
      expect(instructions()).toHaveValue('step one\nstep two')
    })

    it.each([
      ['Cancel', () => fireEvent.click(within(screen.getByRole('dialog')).getByText('Cancel'))],
      ['the X button', () => fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Close' }))],
    ])('asks before %s throws the typed text away, and keeps it on Cancel', async (_name, dismiss) => {
      await openCreateWithBody('step one\nstep two')
      dismiss()
      await answerCancel()
      expect(createOpen()).toBe(true)
      expect(instructions()).toHaveValue('step one\nstep two')
      dismiss()
      await confirmAction('Discard')
      expect(createOpen()).toBe(false)
    })

    it('keeps a 200 KB body behind the same question', async () => {
      const big = 'line of instructions\n'.repeat(10_000)
      await openCreateWithBody(big)
      fireEvent.keyDown(window, { key: 'Escape' })
      fireEvent.click(within(screen.getByRole('dialog')).getByText('Cancel'))
      await answerCancel()
      expect(instructions().value).toBe(big)
    })

    it('treats text typed in the raw markdown editor as typed work', async () => {
      await openCreateWithBody('')
      fireEvent.click(screen.getByText('Edit raw markdown'))
      const raw = screen.getByLabelText('Raw YAML and Markdown')
      fireEvent.change(raw, { target: { value: '---\nname: pasted\n---\npasted body' } })
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(createOpen()).toBe(true)
      fireEvent.click(within(screen.getByRole('dialog')).getByText('Cancel'))
      await answerCancel()
      expect(raw).toHaveValue('---\nname: pasted\n---\npasted body')
    })

    it('treats a typed category alone as typed work', async () => {
      await openCreateWithBody('')
      fireEvent.change(document.querySelector('#skill-category') as HTMLInputElement, { target: { value: 'utils' } })
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(createOpen()).toBe(true)
      fireEvent.click(within(screen.getByRole('dialog')).getByText('Cancel'))
      await answerCancel()
      expect(document.querySelector('#skill-category')).toHaveValue('utils')
    })

    it('closes at once after only a switch to the raw editor', async () => {
      await openCreateWithBody('')
      fireEvent.click(screen.getByText('Edit raw markdown'))
      fireEvent.click(within(screen.getByRole('dialog')).getByText('Cancel'))
      expect(discardDialog()).toBeNull()
      expect(createOpen()).toBe(false)
    })

    it('closes an untouched form at once, without a question', async () => {
      renderWithQuery()
      await screen.findByTestId('dir-browser', {}, CHAIN)
      fireEvent.click(screen.getByText('Create New Skill'))
      fireEvent.click(within(await screen.findByRole('dialog')).getByText('Cancel'))
      expect(discardDialog()).toBeNull()
      expect(createOpen()).toBe(false)
    })
  })

  describe('the edit form', () => {
    it.each([
      ['Cancel', () => fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))],
      ['selecting another skill', () => fireEvent.click(screen.getByText('second-skill'))],
      ['selecting its own row again', () => fireEvent.click(document.getElementById('skill-row-first-skill') as HTMLElement)],
      ['Create New Skill', () => fireEvent.click(screen.getByText('Create New Skill'))],
    ])('asks before %s throws away an edit, and keeps it on Cancel', async (_name, leave) => {
      await enterEditor()
      rewrite()
      leave()
      await answerCancel()
      expect(screen.getByDisplayValue('my rewrite')).toBeInTheDocument()
      expect(createOpen()).toBe(false)
      leave()
      await confirmAction('Discard')
      expect(screen.queryByDisplayValue('my rewrite')).not.toBeInTheDocument()
      expect(screen.queryByText('Save')).not.toBeInTheDocument()
    })

    it('still asks after a save that failed, which keeps the form', async () => {
      mockApi.updateSkill.mockRejectedValue(new Error('disk full'))
      await enterEditor()
      rewrite()
      fireEvent.click(screen.getByText('Save'))
      await screen.findByText(/disk full/)
      expect(screen.getByDisplayValue('my rewrite')).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      await answerCancel()
      expect(screen.getByDisplayValue('my rewrite')).toBeInTheDocument()
    })

    it('warns the browser about an unsaved edit on reload or close, and stops once it is gone', async () => {
      const unload = () => {
        const event = new Event('beforeunload', { cancelable: true })
        window.dispatchEvent(event)
        return event.defaultPrevented
      }
      await enterEditor()
      expect(unload()).toBe(false)
      rewrite()
      expect(unload()).toBe(true)
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      await confirmAction('Discard')
      await waitFor(() => expect(unload()).toBe(false))
    })

    it.each([
      ['Cancel', () => fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))],
      ['selecting another skill', () => fireEvent.click(screen.getByText('second-skill'))],
    ])('does not ask before %s when nothing was changed', async (_name, leave) => {
      await enterEditor()
      leave()
      expect(discardDialog()).toBeNull()
      expect(screen.queryByText('Save')).not.toBeInTheDocument()
    })

    it('opens an empty Create form over an untouched editor and ends that edit', async () => {
      await enterEditor()
      fireEvent.click(screen.getByText('Create New Skill'))
      expect(discardDialog()).toBeNull()
      expect(createOpen()).toBe(true)
      expect(instructions()).toHaveValue('')
      expect(screen.queryByText('Save')).not.toBeInTheDocument()
    })
  })
})
