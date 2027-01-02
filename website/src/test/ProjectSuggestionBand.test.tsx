/**
 * The project-suggestion card in the composer band: above the folder card, and
 * its answers go through the project pill's own `setProject`.
 */
import { describe, it, expect, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'

vi.mock('../components/VoicePlaybackBar', () => ({ default: () => null }))

import { useComposerAboveBand } from '../pages/chat/page/composerDock'

type BandOptions = Parameters<typeof useComposerAboveBand>[0]

function renderBand(rest: Partial<BandOptions>) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: React.ReactNode }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  const { result } = renderHook(() => useComposerAboveBand({
    langGen: 0,
    controls: {
      sessionControls: [], sessionControlsError: null, sessionControlStatusError: null,
      chatFolders: [], chatFoldersError: null, folderSortMode: 'manual', folderSortError: null,
    } as unknown as BandOptions['controls'],
    folderSuggestion: undefined,
    activeSlot: 'slot-1',
    sidebarOnScreen: true,
    folderSuggestionAccept: () => {},
    folderSuggestionUndo: () => {},
    folderSuggestionDecline: () => {},
    projectSuggestion: undefined,
    projectSuggestionDone: () => {},
    slotFolderId: undefined,
    slotProject: '/ws',
    setProject: async () => null,
    projectLocked: false,
    activeTip: null,
    dismissTip: () => {},
    tipError: null,
    onSendNow: () => {},
    ...rest,
  }), { wrapper })
  render(result.current, { wrapper })
}

const card = { path: '/r/app', previous: '/ws', ts: 11, turns: 0 }

describe('project suggestion in the composer band', () => {
  it('sits above the folder card', () => {
    renderBand({
      projectSuggestion: card,
      folderSuggestion: { folderId: 'f', folderName: 'Work', breadcrumb: 'Work', ts: 3, turns: 0 },
    })
    const project = screen.getByTestId('project-suggestion-card')
    const folder = screen.getByTestId('folder-suggestion-card')
    expect(project.compareDocumentPosition(folder) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('Yes posts the path through setProject, quietly, then takes the card away', async () => {
    const setProject = vi.fn(async () => null)
    const projectSuggestionDone = vi.fn()
    renderBand({ projectSuggestion: card, setProject, projectSuggestionDone })
    fireEvent.click(screen.getByTestId('project-suggestion-accept'))
    await waitFor(() => expect(projectSuggestionDone).toHaveBeenCalled())
    expect(setProject).toHaveBeenCalledWith('/r/app', { quiet: true })
  })

  it('Undo of an applied move posts the birth project back', async () => {
    const setProject = vi.fn(async () => null)
    renderBand({ projectSuggestion: { ...card, ts: 12, applied: true }, setProject })
    fireEvent.click(await screen.findByTestId('project-suggestion-undo'))
    await waitFor(() => expect(setProject).toHaveBeenCalledWith('/ws', { quiet: true }))
    expect(setProject).toHaveBeenNthCalledWith(1, '/r/app', { quiet: true })
  })
})
