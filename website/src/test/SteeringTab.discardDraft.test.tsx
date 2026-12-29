import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react'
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

/** The "Discard unsaved changes?" dialog, when it is open. */
const discardDialog = () => screen.queryAllByRole('dialog').find(d => d.querySelector('[data-guide-confirm]')) ?? null

const editorText = () => (screen.getByRole('textbox', { name: /Edit/ }) as HTMLTextAreaElement).value

// The rendered body sits behind two chained queries: the list, then the
// selected file's detail once the selection effect has picked a row.
const DETAIL_READY = namedCeiling('DETAIL_READY', 5000)

async function enterEditor() {
  renderTab()
  await waitFor(() => expect(screen.getByTestId('md')).toBeInTheDocument(), DETAIL_READY)
  fireEvent.click(screen.getByText('Edit'))
  return screen.getByRole('textbox', { name: /Edit/ }) as HTMLTextAreaElement
}

describe('SteeringTab: an edited file is not discarded without asking', () => {
  it('asks before Cancel throws away an edit, and keeps it on Cancel', async () => {
    const box = await enterEditor()
    fireEvent.change(box, { target: { value: '# Personal\nmy rewrite' } })
    fireEvent.click(screen.getByText('Cancel'))
    await waitFor(() => expect(discardDialog()).not.toBeNull())
    fireEvent.click(within(discardDialog() as HTMLElement).getAllByText('Cancel')[0])
    await waitFor(() => expect(discardDialog()).toBeNull())
    expect(editorText()).toBe('# Personal\nmy rewrite')
    fireEvent.click(screen.getByText('Cancel'))
    await confirmAction('Discard')
    await waitFor(() => expect(screen.queryByRole('textbox', { name: /Edit/ })).not.toBeInTheDocument())
  })

  it('asks before picking another file throws away an edit, and keeps it on Cancel', async () => {
    const box = await enterEditor()
    fireEvent.change(box, { target: { value: '# Personal\nmy rewrite' } })
    fireEvent.click(screen.getByText('api.md'))
    await waitFor(() => expect(discardDialog()).not.toBeNull())
    fireEvent.click(within(discardDialog() as HTMLElement).getAllByText('Cancel')[0])
    await waitFor(() => expect(discardDialog()).toBeNull())
    expect(editorText()).toBe('# Personal\nmy rewrite')
  })

  it('asks when only the inclusion mode was changed', async () => {
    await enterEditor()
    fireEvent.click(screen.getByRole('radio', { name: 'manual' }))
    fireEvent.click(screen.getByText('Cancel'))
    await waitFor(() => expect(discardDialog()).not.toBeNull())
  })

  it('asks when only the file pattern was changed', async () => {
    mockApi.steeringFiles.mockResolvedValue({
      ...FILES,
      files: [{ ...FILES.files[0], inclusion: 'fileMatch', inclusion_declared: 'fileMatch', file_match_pattern: 'a/**/*.ts' }, FILES.files[1]],
    })
    await enterEditor()
    fireEvent.change(screen.getByLabelText('File pattern'), { target: { value: 'b/**/*.ts' } })
    fireEvent.click(screen.getByText('Cancel'))
    await waitFor(() => expect(discardDialog()).not.toBeNull())
  })

  it('keeps the edit when the open file\'s own row is clicked, without asking', async () => {
    const box = await enterEditor()
    fireEvent.change(box, { target: { value: '# Personal\nmy rewrite' } })
    fireEvent.click(screen.getByLabelText('Select personal.md'))
    expect(discardDialog()).toBeNull()
    expect(editorText()).toBe('# Personal\nmy rewrite')
  })

  it('on a phone, the open file\'s row leads back to the kept edit', async () => {
    viewport.mobile = true
    renderTab()
    await waitFor(() => expect(screen.getByLabelText('Select personal.md')).toBeInTheDocument(), DETAIL_READY)
    fireEvent.click(screen.getByLabelText('Select personal.md'))
    await screen.findByTestId('md', undefined, DETAIL_READY)
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(screen.getByRole('textbox', { name: /Edit/ }), { target: { value: '# Personal\nmy rewrite' } })
    fireEvent.click(screen.getByRole('button', { name: 'Steering files' }))
    await waitFor(() => expect(screen.queryByRole('textbox', { name: /Edit/ })).not.toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Select api.md'))
    await waitFor(() => expect(discardDialog()).not.toBeNull())
    fireEvent.click(within(discardDialog() as HTMLElement).getAllByText('Cancel')[0])
    await waitFor(() => expect(discardDialog()).toBeNull())
    fireEvent.click(screen.getByLabelText('Select personal.md'))
    expect(discardDialog()).toBeNull()
    expect(editorText()).toBe('# Personal\nmy rewrite')
  })

  it('opens the picked file once the edit is discarded', async () => {
    const box = await enterEditor()
    fireEvent.change(box, { target: { value: '# Personal\nmy rewrite' } })
    fireEvent.click(screen.getByLabelText('Select api.md'))
    await confirmAction('Discard')
    await waitFor(() => expect(screen.queryByRole('textbox', { name: /Edit/ })).not.toBeInTheDocument())
    expect(screen.getByLabelText('Select api.md')).toHaveAttribute('aria-current', 'true')
  })

  it('keeps the editor open after a failed save, and still asks on Cancel', async () => {
    mockApi.updateSteering.mockRejectedValue(new Error('zz-save-refused'))
    const box = await enterEditor()
    fireEvent.change(box, { target: { value: '# Personal\nmy rewrite' } })
    fireEvent.click(screen.getByText('Save'))
    await screen.findByText('zz-save-refused')
    expect(editorText()).toBe('# Personal\nmy rewrite')
    fireEvent.click(screen.getByText('Cancel'))
    await waitFor(() => expect(discardDialog()).not.toBeNull())
  })

  it('keeps a 200 KB edit behind the same question', async () => {
    const box = await enterEditor()
    const big = 'rule line\n'.repeat(20_000)
    fireEvent.change(box, { target: { value: big } })
    fireEvent.click(screen.getByText('api.md'))
    await waitFor(() => expect(discardDialog()).not.toBeNull())
    expect(editorText()).toBe(big)
  })

  it('does not ask when nothing was changed', async () => {
    await enterEditor()
    fireEvent.click(screen.getByText('Cancel'))
    expect(discardDialog()).toBeNull()
    await waitFor(() => expect(screen.queryByText('Save')).not.toBeInTheDocument())
  })

  it('does not ask when picking another file after an untouched edit session', async () => {
    await enterEditor()
    fireEvent.click(screen.getByText('api.md'))
    expect(discardDialog()).toBeNull()
    await waitFor(() => expect(screen.queryByText('Save')).not.toBeInTheDocument())
  })
})
