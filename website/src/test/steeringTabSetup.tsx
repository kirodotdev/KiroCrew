/**
 * The API, viewport and markdown stubs, the listing fixture and the render
 * helpers that the Steering tab's test files share (`SteeringTab.test.tsx`,
 * `SteeringTab.staleSave.test.tsx`). Each imports this module first, ahead of
 * the tab: vitest hoists the vi.mock factories below, so they are registered
 * before any module they stub loads.
 */
import { expect, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

/** The edit base every mocked read hands out; a save sends it back. */
export const BASE = 'b'.repeat(64)

const mockApi = vi.hoisted(() => ({
  steeringFiles: vi.fn(),
  steeringFile: vi.fn(),
  createSteering: vi.fn(),
  updateSteering: vi.fn(),
  deleteSteering: vi.fn(),
}))
/** Stand-in for the real `ApiError`, hoisted because `vi.mock`'s factory is
 *  hoisted with it — a class declared at normal top level is still uninitialized
 *  when the factory runs. The component branches on `status` and reads the machine
 *  code out of `body`, so those two fields are what a fake has to carry. */
const FakeApiError = vi.hoisted(() => class FakeApiError extends Error {
  status: number
  body: string
  constructor(status: number, message: string, body = '') {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
})
vi.mock('../api/client', () => ({ api: mockApi, ApiError: FakeApiError }))
const phone = vi.hoisted(() => ({ on: false }))
vi.mock('../hooks/useIsMobile', async orig => ({ ...(await orig<object>()), useIsMobile: () => phone.on }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))

import SteeringTab from '../pages/overview/SteeringTab'
import { store } from '../store'
import { setActiveSlot } from '../store/chatSlice'

export { FakeApiError, mockApi, phone }

export const FILES = {
  files: [
    { key: 'user/personal.md', name: 'personal.md', rel: 'personal.md', source: 'user', path: '~/.kiro/steering/personal.md', size: 12, description: 'Personal', inclusion: 'always', inclusion_declared: '', file_match_pattern: '', linked: false, editable: true, target: '' },
    { key: 'workspace/api.md', name: 'api.md', rel: 'api.md', source: 'workspace', path: '~/proj/.kiro/steering/api.md', size: 20, description: 'API standards', inclusion: 'always', inclusion_declared: '', file_match_pattern: '', linked: false, editable: true, target: '' },
  ],
  roots: [
    { source: 'user', path: '~/.kiro/steering', exists: true },
    { source: 'workspace', path: '~/proj/.kiro/steering', exists: true },
  ],
  project: '~/proj',
  project_key: 'pk-listed',
  project_state: 'set' as const,
}

export function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  return render(<QueryClientProvider client={qc}><SteeringTab /></QueryClientProvider>)
}

/** Open the create dialog on a freshly-rendered tab.
 *
 *  The visible "New Steering File" button and the dialog's own "New steering
 *  file" title differ in case, so the button stays unambiguous once the dialog
 *  is up. */
export async function openCreateDialog() {
  await waitFor(() => expect(screen.getByText('New Steering File')).toBeInTheDocument())
  fireEvent.click(screen.getByText('New Steering File'))
  return screen.getByRole('dialog')
}

/** The answers every test starts from. Each file calls it in its own beforeEach,
 *  after `vi.resetAllMocks()`: CarriedMockAnswerRatchet reads the reset there. */
export function seedSteeringMocks() {
  // The tab reads `chat.activeSlot` off the real store at mount, so every test
  // starts from "no chat open" and opts in explicitly.
  store.dispatch(setActiveSlot(null))
  mockApi.steeringFiles.mockResolvedValue(FILES)
  mockApi.steeringFile.mockResolvedValue({ hash: BASE, key: 'user/personal.md', content: '# Personal\nbody', path: '~/.kiro/steering/personal.md', source: 'user' })
  mockApi.createSteering.mockResolvedValue({ ok: true, key: 'workspace/new.md' })
  mockApi.updateSteering.mockResolvedValue({ ok: true })
  mockApi.deleteSteering.mockResolvedValue({ ok: true })
}
