import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { createConnectedTestStore, renderWithProviders } from '../../test/helpers'
import { __resetPanelTabs } from '../../hooks/usePanelTabs'
import { i18nT } from '../../i18n/t'
import { waitForMenuFocusRestore } from '../../test/focusRestore'

/* A file link in a crewmate's reply pops the file out for THAT crewmate's chat,
 * the chat the page's side panel opens it for: the window's reads and saves are
 * judged for the chat it names. The thread pane is a stub that renders the real
 * file-path menu on a link, the way a reply's file link does; the page, its
 * pop-out host and the menu are real. */

const { DOC } = vi.hoisted(() => ({ DOC: '/ws/release-notes.md' }))

vi.mock('../../api/client', () => ({
  api: {
    members: vi.fn(),
    // The owner check behind Import from file (`useViewerIsNotOwner`): the owner.
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
    teams: { list: vi.fn(() => Promise.resolve({ teams: [] })) },
    crewBoard: vi.fn(() => Promise.reject(Object.assign(new Error('no_ledger'), { status: 404 }))),
    memberThread: vi.fn(),
    memberActivity: vi.fn(() => Promise.resolve({ slug: '', member: '', capped: false, entries: [] })),
    memberBriefing: vi.fn(() => Promise.resolve({ slug: '', member: '', supported: true, text: '', updated_ts: null, redacted: false, truncated: false })),
    sessionCrewLogProjections: vi.fn(() => Promise.resolve({ folds: {}, resolved: true, writesDrained: true })),
    autonudgeList: vi.fn(() => Promise.resolve({ enabled: true, loops: [] })),
    fileDiff: vi.fn(() => Promise.resolve({ diff: '', original: '', status: 'clean' })),
    artifacts: vi.fn(() => Promise.resolve({ artifacts: [] })),
    // The side panel reads the slot's session environment; this file is about comments.
    chatSlotEnvironment: vi.fn(() => Promise.resolve({ profile: null, profiles: [] })),
    // The dashboard wire under `sendTurn`: every send from the page lands here.
    sendChat: vi.fn(),
  },
}))

/* The panel bodies this file is not about. MarkdownPanel stays real. */
vi.mock('../chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../chat/FilesHomePanel', () => ({ default: () => null }))
vi.mock('../chat/FolderPanel', () => ({ default: () => null }))
vi.mock('../../components/DiffPanel', () => ({ default: () => null }))
vi.mock('../../components/ArtifactPanel', () => ({ default: () => null }))
vi.mock('../../components/WebPreviewPanel', () => ({ default: () => null }))
vi.mock('../../components/McpAppFrame', () => ({ default: () => null }))
vi.mock('../../components/LazyCliPanel', () => ({
  default: () => null,
}))
vi.mock('../../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))
vi.mock('../../utils/terminalRegistry', () => ({
  useTerminalEnabled: () => true,
  useTerminalTitle: () => 'Terminal',
}))

vi.mock('../../utils/filePopout', async importOriginal => ({
  ...(await importOriginal<typeof import('../../utils/filePopout')>()),
  openFilePopout: vi.fn(),
}))

vi.mock('../../components/ChatPane', async () => {
  const { default: FilePathMenu } = await import('../../components/FilePathMenu')
  return {
    default: ({ slotKey, onFileOpen }: { slotKey: string; onFileOpen?: (path: string) => void }) => (
      <div data-testid="chat-pane-stub">
        {slotKey}
        <FilePathMenu filePath={DOC} onFileOpen={onFileOpen}>
          <span data-testid="doc-link">release-notes.md</span>
        </FilePathMenu>
      </div>
    ),
  }
})

import { api } from '../../api/client'
import { openFilePopout } from '../../utils/filePopout'
import MembersPage from './MembersPage'

function row(overrides: Record<string, unknown> = {}) {
  return {
    name: 'oncall', slug: 'oncall', bound: false, slot_key: '', running: false,
    kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', model: '',
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  __resetPanelTabs()
  Object.defineProperty(window, 'innerWidth', { value: 1440, configurable: true, writable: true })
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 404 })))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('MembersPage: a file link pops its file out', () => {
  it('for the crewmate\'s own chat', async () => {
    ;(api.members as ReturnType<typeof vi.fn>).mockResolvedValue({ members: [row()], default_agent: 'kirocrew' })
    ;(api.memberThread as ReturnType<typeof vi.fn>).mockResolvedValue({ slot_key: 'member-oncall', slug: 'oncall', member: 'oncall', created: true })
    renderWithProviders(<MembersPage />, { store: createConnectedTestStore() })
    fireEvent.click(await screen.findByText('oncall'))
    await waitFor(() => expect(screen.getByTestId('chat-pane-stub')).toHaveTextContent('member-oncall'))

    fireEvent.contextMenu(screen.getByTestId('doc-link'))
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('components.markdownPanel.pop_out_to_window') }))
    expect(vi.mocked(openFilePopout).mock.calls).toEqual([[DOC, 'member-oncall']])
    await waitForMenuFocusRestore()
  })
})
