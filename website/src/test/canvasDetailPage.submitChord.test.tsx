import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Route, Routes } from 'react-router-dom'
import ArtifactDetailPage from '../pages/ArtifactDetailPage'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import { emptyCanvas, serializeCanvas } from '../components/canvas/canvasModel'
import { api } from '../api/client'
import { IS_MAC } from '../hooks/useKeyboardShortcuts'
import { sseConnected, sseSlots } from '../store/dashboardSlice'
import type { Artifact, ArtifactComment, ChatSlot } from '../types'
import { createTestStore, renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'

// happy-dom has no layout, so the submit chord's hit test of its list is
// stubbed: on screen, unless a test draws something over the list.
vi.mock('../hooks/paneVisibility', async importOriginal => ({ ...(await importOriginal<typeof import('../hooks/paneVisibility')>()), elementOnScreen: vi.fn(() => true) }))

// The canvas page keeps its comments column mounted, hidden, while it holds a
// draft. The submit chord (`useSubmitCommentsChord`) answers only while that
// column is the one shown: a bar the user cannot see must not send.

vi.mock('../api/client')
vi.mock('../pages/ChatPage', () => ({ default: () => <div />, PREFILL_STORAGE_KEY: 'kirocrew_prefill' }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

const canvas: Artifact = {
  slug: 'board', name: 'Board', kind: 'canvas', source: 'manual', description: 'Sprint plan', tags: [],
  version: 1, content_token: 't1', content: serializeCanvas(emptyCanvas()),
  created_at: '2026-11-13T12:00:00Z', updated_at: '2026-11-13T12:00:00Z',
}
const BOUND = { key: 'chat-bound', title: 'Artifact: Board', messages: 3, running: false, artifact: 'board' } as ChatSlot
const comment = { id: 'h1', thread_id: 'h1', body: 'note h1', author: 'zoe', created_at: '2026-11-13T12:05:00Z', status: 'open' } as ArtifactComment
const BOARD_READY = namedCeiling('BOARD_READY', 5000)

const submitChord = () => fireEvent.keyDown(document.body, { key: 'Enter', code: 'Enter', ...(IS_MAC ? { metaKey: true } : { ctrlKey: true }) })
const openMore = () => fireEvent.keyDown(screen.getByRole('button', { name: 'More actions' }), { key: 'Enter' })

async function renderBoardWithComments() {
  vi.mocked(api).artifact = vi.fn().mockResolvedValue(canvas)
  vi.mocked(api).artifactVersions = vi.fn().mockResolvedValue({ slug: canvas.slug, versions: [1] })
  vi.mocked(api).artifactVersion = vi.fn().mockResolvedValue(canvas)
  vi.mocked(api).artifactEvents = vi.fn().mockResolvedValue({ slug: canvas.slug, events: [] })
  vi.mocked(api).artifactComments = vi.fn().mockResolvedValue({ comments: [comment] })
  vi.mocked(api).chatSlots = vi.fn().mockResolvedValue([BOUND])
  vi.mocked(api).chatSlotDetail = vi.fn().mockResolvedValue({ messages: [], has_more: false, total: 0 })
  vi.mocked(api).sendChat = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) })
  const store = createTestStore()
  act(() => { store.dispatch(sseConnected()); store.dispatch(sseSlots([BOUND])) })
  renderWithProviders(
    <NavigationLeaveGuardProvider>
      <Routes>
        <Route path="/artifacts/:slug" element={<ArtifactDetailPage />} />
      </Routes>
    </NavigationLeaveGuardProvider>,
    { route: `/artifacts/${canvas.slug}`, store },
  )
  await screen.findByRole('button', { name: 'More actions' }, undefined, BOARD_READY)
  await screen.findByTestId('canvas-artifact', undefined, BOARD_READY)
  if (!screen.queryByTestId('canvas-page-comments')) {
    openMore()
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Show comments' }))
  }
  const column = await screen.findByTestId('canvas-page-comments')
  await within(column).findByText(/to send to this chat/)
  return column
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  vi.mocked(api).artifactFolders = vi.fn().mockResolvedValue({ folders: [] })
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('canvas detail page submit chord', () => {
  it('sends the pending comments while the comments column is shown', async () => {
    await renderBoardWithComments()
    submitChord()
    await waitFor(() => expect(vi.mocked(api).sendChat).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api).sendChat.mock.calls[0][0]).toContain('note h1')
  })

  it('sends nothing while the column is hidden behind the chat, kept mounted for its draft', async () => {
    const column = await renderBoardWithComments()
    fireEvent.click(within(column).getByRole('button', { name: 'Add comment' }))
    fireEvent.change(within(column).getByRole('textbox', { name: 'Add comment' }), { target: { value: 'an unfinished thought' } })
    fireEvent.click(screen.getByRole('button', { name: 'Toggle agent chat', exact: true }))
    await screen.findByTestId('canvas-page-chat-panel')
    expect(column).toHaveClass('hidden')
    expect(within(column).getByText(/to send to this chat/)).toBeInTheDocument()

    submitChord()
    expect(vi.mocked(api).sendChat).not.toHaveBeenCalled()
  })
})
