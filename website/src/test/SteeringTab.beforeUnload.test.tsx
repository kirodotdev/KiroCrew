/**
 * The steering editor asks before Cancel or a click on another file discards an
 * edit, but a reload or a tab close throws the edit away too. The Skills tab
 * (`useSkillDraftGuard`) and the Prompts and Memory tabs arm `beforeunload`
 * while they hold an edit; this pins the same question for the steering editor.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { confirmAction } from './confirmAction'
import { namedCeiling } from './namedCeiling'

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
const viewport = vi.hoisted(() => ({ mobile: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => viewport.mobile }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))

import SteeringTab from '../pages/overview/SteeringTab'
import { store } from '../store'
import { setActiveSlot } from '../store/chatSlice'

const FILES = {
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

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  return render(<QueryClientProvider client={qc}><SteeringTab /></QueryClientProvider>)
}

beforeEach(() => {
  // The tab reads `chat.activeSlot` off the real store at mount, so every test
  // starts from "no chat open" and opts in explicitly.
  store.dispatch(setActiveSlot(null))
  viewport.mobile = false
  Object.values(mockApi).forEach(m => m.mockReset())
  mockApi.steeringFiles.mockResolvedValue(FILES)
  mockApi.steeringFile.mockResolvedValue({ key: 'user/personal.md', content: '# Personal\nbody', path: '~/.kiro/steering/personal.md', source: 'user' })
  mockApi.createSteering.mockResolvedValue({ ok: true, key: 'workspace/new.md' })
  mockApi.updateSteering.mockResolvedValue({ ok: true })
  mockApi.deleteSteering.mockResolvedValue({ ok: true })
})

// The rendered body sits behind two chained queries: the list, then the
// selected file's detail once the selection effect has picked a row.
const DETAIL_READY = namedCeiling('DETAIL_READY', 5000)

async function enterEditor() {
  renderTab()
  await waitFor(() => expect(screen.getByTestId('md')).toBeInTheDocument(), DETAIL_READY)
  fireEvent.click(screen.getByText('Edit'))
  return screen.getByRole('textbox', { name: /Edit/ }) as HTMLTextAreaElement
}

/** A reload or tab close fires `beforeunload`; the page asks when the handler cancels it. */
const unload = () => {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}

describe('SteeringTab: a reload does not throw away an edit unasked', () => {
  it('asks before a reload while the file holds a typed edit', async () => {
    const box = await enterEditor()
    expect(unload()).toBe(false)
    fireEvent.change(box, { target: { value: '# Personal\nmy rewrite' } })
    expect(unload()).toBe(true)
  })

  it('asks before a reload when only the inclusion mode was changed', async () => {
    await enterEditor()
    fireEvent.click(screen.getByRole('radio', { name: 'manual' }))
    expect(unload()).toBe(true)
  })

  it('asks before a reload when only the file pattern was changed', async () => {
    mockApi.steeringFiles.mockResolvedValue({
      ...FILES,
      files: [{ ...FILES.files[0], inclusion: 'fileMatch', inclusion_declared: 'fileMatch', file_match_pattern: 'a/**/*.ts' }, FILES.files[1]],
    })
    await enterEditor()
    expect(unload()).toBe(false)
    fireEvent.change(screen.getByLabelText('File pattern'), { target: { value: 'b/**/*.ts' } })
    expect(unload()).toBe(true)
  })

  it('does not ask once the edit is saved', async () => {
    const box = await enterEditor()
    fireEvent.change(box, { target: { value: '# Personal\nmy rewrite' } })
    expect(unload()).toBe(true)
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(screen.queryByRole('textbox', { name: /Edit/ })).not.toBeInTheDocument())
    expect(unload()).toBe(false)
  })

  it('does not ask for an untouched editor, and stops asking once the edit is reverted', async () => {
    const box = await enterEditor()
    expect(unload()).toBe(false)
    fireEvent.change(box, { target: { value: 'x' } })
    expect(unload()).toBe(true)
    fireEvent.change(box, { target: { value: '# Personal\nbody' } })
    expect(unload()).toBe(false)
  })

  it('does not ask after Cancel discarded the edit', async () => {
    const box = await enterEditor()
    fireEvent.change(box, { target: { value: 'x' } })
    fireEvent.click(screen.getByText('Cancel'))
    await confirmAction('Discard')
    await waitFor(() => expect(screen.queryByRole('textbox', { name: /Edit/ })).not.toBeInTheDocument())
    expect(unload()).toBe(false)
  })
})
