/**
 * A file dragged over the Side Chat composer follows the same drag lifecycle
 * as the main chat pane: the panel's `useChatFileDrop` counts every enter and
 * leave inside the composer band, so crossing the composer's own children
 * neither ends the drag nor forgets an Escape that cancelled it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import reducer from '../store/chatSlice'
import { clearSideChatDrafts, useSideChatDraft } from '../chat-core/composer/sideChatDrafts'
import { __resetComposerSendHoldsForTests } from '../utils/composerSendHolds'
import { renderWithProviders, createTestStore } from './helpers'
import dashboardReducer from '../store/dashboardSlice'

vi.mock('../api/client', () => ({
  api: {
    sideState: vi.fn().mockResolvedValue({ open: false }),
    sideOpen: vi.fn().mockResolvedValue({ ok: true, open: true, messages: 0, last_run_id: '', created_at: '2026-01-01T00:00:00.000Z' }),
    sideTurn: vi.fn().mockResolvedValue({ ok: true, run_id: 'r1', messages: 1 }),
    sideClose: vi.fn().mockResolvedValue({ ok: true, was_open: true }),
    sideTools: vi.fn().mockResolvedValue({ read_only_tools: true, claude_adapter_outdated: false, config_unavailable: false }),
    dashboardConfig: vi.fn().mockResolvedValue({ upload_max_mb: 25 }),
    uploadFiles: vi.fn(),
  },
  SEARCH_MIN_CHARS: 2,
}))

import SideChat from '../pages/chat/SideChat'
import { api } from '../api/client'

const dashInitial = { ...dashboardReducer(undefined, { type: '@@INIT' }), connected: true }
const SLOT = 'side-drag-slot'
const UPLOADED = '/home/user/.kiro/crew/uploads/abc_notes.txt'
const initial = reducer(undefined, { type: '@@INIT' })

function idleSide() {
  return createTestStore({
    dashboard: dashInitial,
    chat: {
      ...initial,
      activeSlot: SLOT,
      slotSide: { [SLOT]: { messages: [], lastRunId: '', pending: false, streaming: false, openedAtTurnCount: 0, createdAt: '2026-05-20T00:00:00Z' } },
    },
  })
}

function fileTransfer(): DataTransfer {
  const file = new File(['hello'], 'notes.txt', { type: 'text/plain' })
  return {
    types: ['Files'],
    items: [{ kind: 'file', type: file.type, getAsFile: () => file }],
    files: [file],
    dropEffect: 'none',
  } as unknown as DataTransfer
}

const band = () => document.querySelector(`[data-side-chat-slot="${SLOT}"]`) as HTMLElement
const wrapper = () => band().querySelector('[data-testid="input-wrapper"]') as HTMLElement
const box = () => screen.getByLabelText('Ask a side question') as HTMLTextAreaElement
const pressEscape = () => act(() => { fireEvent.keyDown(document.body, { key: 'Escape' }) })

/** The browser's order for one crossing: enter the new element, then leave the old one. */
function cross(from: HTMLElement, to: HTMLElement, dataTransfer: DataTransfer) {
  fireEvent.dragEnter(to, { dataTransfer })
  fireEvent.dragLeave(from, { dataTransfer })
  fireEvent.dragOver(to, { dataTransfer })
}

/** A drag from outside the page into the band, then onto the composer box and its textarea. */
function dragIntoTextarea(dataTransfer: DataTransfer) {
  fireEvent.dragEnter(band(), { dataTransfer })
  fireEvent.dragOver(band(), { dataTransfer })
  cross(band(), wrapper(), dataTransfer)
  cross(wrapper(), box(), dataTransfer)
}

function sideFiles() {
  let files: string[] = []
  function Probe() { files = useSideChatDraft(SLOT).files; return null }
  return { Probe, read: () => files }
}

beforeEach(() => {
  localStorage.clear()
  clearSideChatDrafts()
  __resetComposerSendHoldsForTests()
  vi.clearAllMocks()
  vi.mocked(api.uploadFiles).mockResolvedValue({ paths: [UPLOADED] })
})

describe('SideChat file drag', () => {
  it('a file dropped on the side composer after crossing its children attaches once', async () => {
    const probe = sideFiles()
    renderWithProviders(<><SideChat slot={SLOT} /><probe.Probe /></>, { store: idleSide() })
    await screen.findByLabelText('Ask a side question')
    const dataTransfer = fileTransfer()
    dragIntoTextarea(dataTransfer)
    fireEvent.drop(box(), { dataTransfer })
    await waitFor(() => expect(probe.read()).toEqual([UPLOADED]))
    expect(api.uploadFiles).toHaveBeenCalledTimes(1)
  })

  it('Escape cancels the drag, so the drop that follows attaches nothing', async () => {
    renderWithProviders(<SideChat slot={SLOT} />, { store: idleSide() })
    await screen.findByLabelText('Ask a side question')
    const dataTransfer = fileTransfer()
    dragIntoTextarea(dataTransfer)
    pressEscape()
    fireEvent.drop(box(), { dataTransfer })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
    expect(api.uploadFiles).not.toHaveBeenCalled()
  })

  it('Escape cancels the drag, and crossing the composer children does not undo it', async () => {
    renderWithProviders(<SideChat slot={SLOT} />, { store: idleSide() })
    await screen.findByLabelText('Ask a side question')
    const dataTransfer = fileTransfer()
    dragIntoTextarea(dataTransfer)
    pressEscape()
    // Back out to the box and in again: each crossing is a leave inside the band.
    cross(box(), wrapper(), dataTransfer)
    cross(wrapper(), box(), dataTransfer)
    fireEvent.drop(box(), { dataTransfer })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
    expect(api.uploadFiles).not.toHaveBeenCalled()
  })

  it('a drag that left the band and came back after Escape attaches again', async () => {
    const probe = sideFiles()
    renderWithProviders(<><SideChat slot={SLOT} /><probe.Probe /></>, { store: idleSide() })
    await screen.findByLabelText('Ask a side question')
    const cancelled = fileTransfer()
    dragIntoTextarea(cancelled)
    pressEscape()
    // Out of the band to the page, as the browser reports a crossing onto <body>.
    cross(box(), wrapper(), cancelled)
    cross(wrapper(), band(), cancelled)
    cross(band(), document.body, cancelled)
    const dataTransfer = fileTransfer()
    dragIntoTextarea(dataTransfer)
    fireEvent.drop(box(), { dataTransfer })
    await waitFor(() => expect(probe.read()).toEqual([UPLOADED]))
    expect(api.uploadFiles).toHaveBeenCalledTimes(1)
  })
})
