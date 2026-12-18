/**
 * A conductor mode root's crew in the folder view: the person's list leaves its
 * crew members out (`crewModeSplit`), and the root's row carries a fold that
 * draws them under it, collapsed until the person opens it. The fold rules are
 * pinned in pages/chat-sidebar/codeChannelCrew.test.ts; this file pins them on
 * the real sidebar, in a folder and among unfiled rows, and their absence from
 * every other view.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { ChatFolder, ChatSlot } from '../types'
import type { RootState } from '../store'
import { turnOffCrewModeAsLts } from './crewModeOff'

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, hideEmptyFolderBody: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({ folders: [] as unknown[] }))

vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, p: string) => {
      if (p === 'chatFolders') return vi.fn().mockImplementation(() => Promise.resolve(mocks.folders))
      // The root row's own summary reads the crew route; nothing on it is asserted here.
      if (p === 'crewWorkers') return vi.fn().mockResolvedValue({ root: 'root', workers: [] })
      return vi.fn().mockResolvedValue([])
    },
  }),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import { sessionListDrawsCrewMember } from '../lib/crewMode'

const FOLDER = 'folder-goal'
const FOLDERS: ChatFolder[] = [{ id: FOLDER, name: 'goal', order: 0 }]

const row = (key: string, extra: Partial<ChatSlot> = {}): ChatSlot =>
  ({ key, title: `${key} title`, messages: 1, running: false, ...extra }) as ChatSlot
const root = (extra: Partial<ChatSlot> = {}) => row('root', { agent: 'kirocrew-conductor', crew_mode_root: true, modified: 5000, ...extra } as Partial<ChatSlot>)
const member = (key: string, modified: number, extra: Partial<ChatSlot> = {}) =>
  row(key, { crew_root: 'root', created_by: 'root', modified, ...extra } as Partial<ChatSlot>)
const CREW = [root(), member('m-old', 2000), member('m-new', 3000), row('plain', { modified: 1000 } as Partial<ChatSlot>)]

function renderSidebar(slots: ChatSlot[], folders: ChatFolder[] = [], active: string | null = null) {
  mocks.folders = folders
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null, slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: active, slotStatusDetail: {}, subagents: {}, slotActivity: {} } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], folders)
  qc.setQueryData(['kirocrewConfig'], { dashboard: {} })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar slots={slots} activeSlot={active} unreadSlots={[]} history={[]} historyHasMore={false}
              defaultAgent="" installedAgents={[]} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

/** The row's outer box, which carries `data-slot-key`. */
const rowOf = (key: string): HTMLElement | null => document.querySelector(`[data-slot-key="${key}"]`)
const toggleOf = (key: string) => within(rowOf(key)!).queryByTestId('code-channel-crew-toggle')
const shownKeys = () => Array.from(document.querySelectorAll('[data-slot-key]')).map(el => el.getAttribute('data-slot-key'))

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
})

describe('conductor mode crew in the folder view', () => {
  it('collapsed by default: the root row carries a fold naming its crew, and no member is a row', () => {
    renderSidebar(CREW)
    expect(shownKeys()).toEqual(['root', 'plain'])
    const toggle = toggleOf('root')!
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle).toHaveAccessibleName('Show 2 worker sessions')
    // An Ultra Mode row draws no session total (2026-11-02), so the chevron draws no count.
    expect(toggle.textContent).toBe('')
    // The root's own summary speaks for its crew: the fold adds no line or marker.
    expect(within(rowOf('root')!).queryByTestId('code-channel-crew-state')).toBeNull()
    expect(within(rowOf('root')!).queryByTestId('code-channel-crew-attention')).toBeNull()
  })

  it('opening the fold draws the members under the root in lane order, and the open state persists', () => {
    renderSidebar(CREW)
    fireEvent.click(toggleOf('root')!)
    expect(shownKeys()).toEqual(['root', 'm-new', 'm-old', 'plain'])
    const crew = rowOf('m-new')!.closest('[data-code-channel-crew]')
    expect(crew).toHaveAttribute('data-code-channel-crew', 'root')
    expect(toggleOf('root')).toHaveAttribute('aria-expanded', 'true')
    expect(toggleOf('root')).toHaveAccessibleName('Hide 2 worker sessions')
    expect(JSON.parse(localStorage.getItem('mc-sidebar-conductor-expanded') ?? '[]')).toEqual(['root'])
    cleanup()
    renderSidebar(CREW)
    expect(shownKeys()).toEqual(['root', 'm-new', 'm-old', 'plain'])
    fireEvent.click(toggleOf('root')!)
    expect(shownKeys()).toEqual(['root', 'plain'])
  })

  it('folds the same way inside a folder, wherever the members are filed', () => {
    renderSidebar([root({ folder_id: FOLDER } as Partial<ChatSlot>), member('m-old', 2000), member('m-new', 3000, { folder_id: 'elsewhere' } as Partial<ChatSlot>)], FOLDERS)
    const folder = document.querySelector(`[data-folder-drop="${FOLDER}"]`) as HTMLElement
    expect(within(folder).queryByText('m-new title')).toBeNull()
    fireEvent.click(toggleOf('root')!)
    const crew = rowOf('m-new')!.closest('[data-code-channel-crew]') as HTMLElement
    expect(folder.contains(crew)).toBe(true)
    expect(within(crew).getByText('m-old title')).toBeInTheDocument()
  })

  it('a member row under the fold takes no drag, while its root and the other rows still do', () => {
    // Every drop handler looks the dragged row up in the person's list, which
    // leaves members out, and conductor mode keeps them out of folders.
    renderSidebar(CREW)
    fireEvent.click(toggleOf('root')!)
    expect(rowOf('m-new')!.querySelector('[data-draggable]')).toHaveAttribute('data-draggable', 'false')
    expect(rowOf('m-new')!.querySelector('.session-row')).not.toHaveAttribute('draggable', 'true')
    expect(rowOf('root')!.querySelector('[data-draggable]')).toHaveAttribute('data-draggable', 'true')
    expect(rowOf('plain')!.querySelector('[data-draggable]')).toHaveAttribute('data-draggable', 'true')
  })

  it('a member row under the fold offers no Pin or Move to folder, while its root still does', () => {
    // A pin or a folder would change saved state that the member's row never shows.
    const openMenu = (key: string) =>
      fireEvent.keyDown(within(rowOf(key)!).getAllByLabelText('More options')[0], { key: 'Enter' })
    renderSidebar(CREW, FOLDERS)
    openMenu('root')
    expect(screen.getByRole('menuitem', { name: 'Pin' })).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: 'Move to folder…' })).toBeInTheDocument()
    cleanup()
    renderSidebar(CREW, FOLDERS)
    fireEvent.click(toggleOf('root')!)
    openMenu('m-new')
    expect(screen.getByRole('menuitem', { name: 'Tags…' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: 'Pin' })).toBeNull()
    expect(screen.queryByRole('menuitem', { name: 'Move to folder…' })).toBeNull()
  })

  it('the open member is highlighted under its root, and a root with no live member has no fold', () => {
    localStorage.setItem('mc-sidebar-conductor-expanded', JSON.stringify(['root']))
    renderSidebar(CREW, [], 'm-old')
    expect(rowOf('m-old')!.querySelector('.session-row')).toHaveAttribute('aria-current', 'true')
    cleanup()
    renderSidebar([root(), row('plain')])
    expect(toggleOf('root')).toBeNull()
  })

  it('no other view draws the members: the flat list keeps them out, with no fold', () => {
    // Flat view needs a folder to explode; without one the tree is drawn.
    localStorage.setItem('mc-sidebar-lane', 'flat')
    localStorage.setItem('mc-sidebar-conductor-expanded', JSON.stringify(['root']))
    renderSidebar([root({ folder_id: FOLDER } as Partial<ChatSlot>), member('m-old', 2000), member('m-new', 3000), row('plain', { modified: 1000 } as Partial<ChatSlot>)], FOLDERS)
    expect(shownKeys()).toEqual(['root', 'plain'])
    expect(screen.queryByTestId('code-channel-crew-toggle')).toBeNull()
    expect(sessionListDrawsCrewMember('m-new')).toBe(false)
  })

  it('tells the sessions drawer which members it draws, so picking one never steps the list aside', () => {
    renderSidebar(CREW)
    expect(sessionListDrawsCrewMember('m-new')).toBe(false)
    fireEvent.click(toggleOf('root')!)
    expect(sessionListDrawsCrewMember('m-new')).toBe(true)
    expect(sessionListDrawsCrewMember('m-old')).toBe(true)
    expect(sessionListDrawsCrewMember('plain')).toBe(false)
    cleanup()
    expect(sessionListDrawsCrewMember('m-new')).toBe(false)
  })

  it('a dormant root has no fold, so the drawer is told none of its members is drawn', () => {
    // The open state alone draws nothing: only a root drawn at the top of its
    // container folds, and a dormant one sits behind the dormant expander.
    localStorage.setItem('mc-session-stale-collapse-ms', String(60_000))
    localStorage.setItem('mc-sidebar-conductor-expanded', JSON.stringify(['root']))
    renderSidebar(CREW, [], 'm-old')
    expect(rowOf('m-old')).toBeNull()
    expect(sessionListDrawsCrewMember('m-old')).toBe(false)
    cleanup()
    // The open root is exempt from the dormant split, so its fold is drawn.
    renderSidebar(CREW, [], 'root')
    expect(rowOf('m-old')).not.toBeNull()
    expect(sessionListDrawsCrewMember('m-old')).toBe(true)
  })

  it('a shut folder or parent hides an open fold, so the drawer is told none of its members is drawn', () => {
    // The fold stays open in the stored set, and a shut folder keeps its body
    // mounted but inert, so the member rows are in the page and not drawn.
    localStorage.setItem('mc-sidebar-conductor-expanded', JSON.stringify(['root']))
    const PARENT = 'folder-parent'
    const filed = [root({ folder_id: FOLDER } as Partial<ChatSlot>), member('m-old', 2000), member('m-new', 3000)]
    renderSidebar(filed, [{ ...FOLDERS[0], collapsed: true }])
    expect(rowOf('m-new')).not.toBeNull()
    expect(sessionListDrawsCrewMember('m-new')).toBe(false)
    cleanup()
    renderSidebar(filed, [{ id: PARENT, name: 'parent', order: 0, collapsed: true }, { ...FOLDERS[0], parent_id: PARENT }])
    expect(rowOf('m-new')).not.toBeNull()
    expect(sessionListDrawsCrewMember('m-new')).toBe(false)
    cleanup()
    renderSidebar(filed, [{ id: PARENT, name: 'parent', order: 0 }, { ...FOLDERS[0], parent_id: PARENT }])
    expect(sessionListDrawsCrewMember('m-new')).toBe(true)
  })

  it('with conductor mode off (LTS) a crew member is an ordinary row, and nothing folds', () => {
    turnOffCrewModeAsLts()
    renderSidebar(CREW)
    expect(shownKeys()).toEqual(['root', 'm-new', 'm-old', 'plain'])
    expect(screen.queryByTestId('code-channel-crew-toggle')).toBeNull()
  })
})
