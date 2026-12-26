/**
 * Gateway actions on screen when an embedded pane goes offline are held: each
 * is marked unavailable and its press does nothing, while the local actions
 * next to it (Keep, closing a plain tab, Stop reading) still work.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { RestartGatewayButton } from '../pages/settings/AboutPanelUpdateFlow'
import FolderSuggestionCard from '../pages/chat/FolderSuggestionCard'
import FollowUpCard from '../components/FollowUpCard'
import { TabChip } from '../pages/chat/SidePanelTabChip'
import SpeakMenuItem from '../pages/chat/SpeakMenuItem'
import { DropdownMenu, DropdownMenuContent } from '../components/ui/dropdown-menu'
import { setVoicePlaying } from '../store/chatSlice'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

/** Render, connect, then drop the link: the pane reads offline. */
function offline(ui: React.ReactElement) {
  const r = renderWithProviders(ui)
  act(() => { r.store.dispatch(sseConnected()); r.store.dispatch(sseDisconnected()) })
  return r
}

describe('gateway actions held offline', () => {
  it('holds Restart gateway, and restarts once the pane is back', () => {
    const onConfirm = vi.fn()
    const { store } = offline(<RestartGatewayButton pending={false} restarting={false} onConfirm={onConfirm} testId="restart" />)
    const btn = screen.getByTestId('restart')
    expect(btn.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(btn); fireEvent.click(btn)
    expect(onConfirm).not.toHaveBeenCalled()
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(btn); fireEvent.click(btn)
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('holds a folder suggestion\'s move and Undo, and keeps Keep and Not now local', () => {
    const onAccept = vi.fn(); const onUndo = vi.fn(); const onDecline = vi.fn()
    const card = (applied: boolean) => (
      <FolderSuggestionCard suggestedFolderId="f1" suggestedFolderName="work" suggestedFolderBreadcrumb="work" folders={[]}
        onAccept={onAccept} onUndo={onUndo} onDecline={onDecline} applied={applied} />
    )
    const { unmount } = offline(card(false))
    const accept = screen.getByTestId('folder-suggestion-accept')
    expect(accept.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(accept)
    expect(onAccept).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('folder-suggestion-decline'))
    expect(onDecline).toHaveBeenCalledTimes(1)
    unmount()
    offline(card(true))
    fireEvent.click(screen.getByTestId('folder-suggestion-undo'))
    expect(onUndo).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('folder-suggestion-keep'))
    expect(onDecline).toHaveBeenCalledTimes(2)
  })

  it('holds a follow-up\'s Start and keeps Skip', () => {
    const onStartInWorktree = vi.fn(async () => {}); const onSkip = vi.fn()
    offline(<FollowUpCard items={[{ title: 'Next', description: 'd', prompt: 'p' }]} onAddToSession={vi.fn()}
      onStartInWorktree={onStartInWorktree} onStartInNewChat={vi.fn(async () => {})} onSkip={onSkip} projectDir="/work/repo" projectIsRepo />)
    const start = screen.getAllByRole('button').find(b => b.getAttribute('aria-disabled') === 'true')
    expect(start).toBeTruthy()
    // The reconnect tooltip says why it is held, over the button's own title.
    expect(start!.getAttribute('title')).toMatch(/reconnect/i)
    fireEvent.click(start!)
    expect(onStartInWorktree).not.toHaveBeenCalled()
  })

  it('holds closing a terminal tab, whose close stops its shell, and leaves a file tab closable', () => {
    offline(<>
      <TabChip tab={{ title: 'zsh', kind: 'terminal', sessionId: 's1' }} active onSelect={vi.fn()} onClose={vi.fn()} testId="term" />
      <TabChip tab={{ title: 'a.md', kind: 'file', path: '/a.md' }} active onSelect={vi.fn()} onClose={vi.fn()} testId="file" />
    </>)
    const [termClose, fileClose] = screen.getAllByRole('button', { name: /close tab/i })
    expect(termClose.getAttribute('aria-disabled')).toBe('true')
    expect(fileClose.hasAttribute('aria-disabled')).toBe(false)
  })

  it('holds Read aloud and keeps Stop reading', () => {
    const onSelect = vi.fn()
    const { store } = offline(<DropdownMenu open><DropdownMenuContent><SpeakMenuItem onSelect={onSelect} /></DropdownMenuContent></DropdownMenu>)
    const row = screen.getByTestId('speak-message')
    expect(row.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(row)
    expect(onSelect).not.toHaveBeenCalled()
    act(() => { store.dispatch(setVoicePlaying(true)) })
    fireEvent.click(screen.getByTestId('speak-message'))
    expect(onSelect).toHaveBeenCalledTimes(1)
  })
})
