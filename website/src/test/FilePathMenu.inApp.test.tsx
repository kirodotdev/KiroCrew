/**
 * The file-path menu's in-app rows: "Open in side panel", "Pop out to window"
 * and "Show folder in side panel".
 *
 * A browser on another machine than the gateway cannot use the native rows
 * (they act on the gateway host), and an `ssh -L` viewer is indistinguishable
 * from a local one, so `directLocal` cannot be trusted to hide them. The in-app
 * rows are the menu's guaranteed working action: they render whenever the host
 * passes its handlers, in every deployment, and leave every native gate as it
 * is.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { stubPathKinds } from './pathKindStub'
import FilePathMenu from '../components/FilePathMenu'
import { FilePopoutHost } from '../components/FilePopoutHost'
import { SlotProvider } from '../providers/SlotContext'
import { __resetPanelTabs, fileTabId, usePanelTabs } from '../hooks/usePanelTabs'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { __resetPathKindCache } from '../hooks/usePathKind'
import { i18nT } from '../i18n/t'

// ── Mocks ────────────────────────────────────────────────────────────────────

const brandingEnv = vi.hoisted(() => ({ directLocal: false, desktopLauncher: true }))
const platformEnv = vi.hoisted(() => ({ value: 'other' as 'other' | 'darwin' | 'windows' }))

vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({
    botName: 'Test', avatar: '',
    directLocal: brandingEnv.directLocal,
    desktopLauncher: brandingEnv.desktopLauncher,
  }),
}))

vi.mock('../hooks/useGatewayPlatform', () => ({
  useGatewayPlatform: () => platformEnv.value,
}))

vi.mock('../lib/electron', () => ({
  canOpenFileInEditor: () => false,
  canPickFolderNatively: () => Promise.resolve(false),
  openFileInEditor: vi.fn(),
}))

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, revealPath: vi.fn().mockResolvedValue({ ok: true }) } }
})

vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn().mockResolvedValue(true),
}))

vi.mock('../utils/filePopout', async importOriginal => ({
  ...(await importOriginal<typeof import('../utils/filePopout')>()),
  openFilePopout: vi.fn(),
}))

import { api } from '../api/client'
import { openFilePopout } from '../utils/filePopout'
import { waitForMenuFocusRestore } from './focusRestore'

// ── Helpers ──────────────────────────────────────────────────────────────────

const FILE = '/home/user/project/docs/report.md'
const DIR = '/home/user/project/docs'
const PARENT_OF_FILE = '/home/user/project/docs'

const OPEN_IN_PANEL = () => i18nT('components.filePathMenu.open_in_side_panel')
const OPEN_FOLDER = () => i18nT('components.filePathMenu.show_folder_in_side_panel')
const POP_OUT = () => i18nT('components.markdownPanel.pop_out_to_window')
const SAVE_FIRST = () => i18nT('components.markdownPanel.save_or_discard_changes_first')

const realFetch = globalThis.fetch

beforeEach(() => {
  vi.clearAllMocks()
  brandingEnv.directLocal = false
  brandingEnv.desktopLauncher = true
  platformEnv.value = 'other'
  __resetPathKindCache()
  __resetPanelTabs()
})

afterEach(() => {
  globalThis.fetch = realFetch
})

async function openMenu(ui: React.ReactElement) {
  renderWithProviders(ui)
  fireEvent.contextMenu(screen.getByTestId('trigger'))
  return waitFor(() => {
    const menu = document.querySelector('[role="menu"]')
    expect(menu).not.toBeNull()
    return menu as HTMLElement
  })
}

function item(label: string): HTMLElement {
  const el = Array.from(document.querySelectorAll('[role="menuitem"]'))
    .find(n => n.textContent?.includes(label))
  expect(el).toBeDefined()
  return el as HTMLElement
}

// ── FilePathMenu ─────────────────────────────────────────────────────────────

describe('FilePathMenu in-app rows', () => {
  it('offers both in-app rows for a file on a remote session, where the native rows are hidden', async () => {
    const menu = await openMenu(
      <FilePathMenu filePath={FILE} onFileOpen={vi.fn()} onFolderOpen={vi.fn()}>
        <span data-testid="trigger">report.md</span>
      </FilePathMenu>,
    )
    expect(menu.textContent).toContain(OPEN_IN_PANEL())
    expect(menu.textContent).toContain(OPEN_FOLDER())
    expect(menu.textContent).toContain('Copy path')
    expect(menu.textContent).not.toContain('Open with default app')
    expect(menu.textContent).not.toContain('Show in file manager')
  })

  it('"Open in side panel" hands the file to onFileOpen; the folder row hands its folder to onFolderOpen', async () => {
    const onFileOpen = vi.fn()
    const onFolderOpen = vi.fn()
    await openMenu(
      <FilePathMenu filePath={FILE} onFileOpen={onFileOpen} onFolderOpen={onFolderOpen}>
        <span data-testid="trigger">report.md</span>
      </FilePathMenu>,
    )
    fireEvent.click(item(OPEN_IN_PANEL()))
    expect(onFileOpen).toHaveBeenCalledWith(FILE)
    expect(onFolderOpen).not.toHaveBeenCalled()

    fireEvent.contextMenu(screen.getByTestId('trigger'))
    await waitFor(() => expect(document.querySelector('[role="menu"]')).not.toBeNull())
    fireEvent.click(item(OPEN_FOLDER()))
    expect(onFolderOpen).toHaveBeenCalledWith(PARENT_OF_FILE)
    // Neither in-app row touches the gateway's native opener.
    expect(api.revealPath).not.toHaveBeenCalled()
    await waitForMenuFocusRestore()
  })

  it('offers "Open in side panel" for a directory, opening that directory itself as a folder tab', async () => {
    const onFileOpen = vi.fn()
    const onFolderOpen = vi.fn()
    const menu = await openMenu(
      <FilePathMenu filePath={DIR} kind="dir" onFileOpen={onFileOpen} onFolderOpen={onFolderOpen}>
        <span data-testid="trigger">docs</span>
      </FilePathMenu>,
    )
    // One in-app row, and it names the directory itself: a parent-folder row
    // beside it would leave the reader unsure which of the two folders opens.
    expect(menu.textContent).not.toContain(OPEN_FOLDER())
    fireEvent.click(item(OPEN_IN_PANEL()))
    expect(onFolderOpen).toHaveBeenCalledWith(DIR)
    expect(onFileOpen).not.toHaveBeenCalled()
    await waitForMenuFocusRestore()
  })

  it('offers no in-app row for a directory when the host passes only a file opener', async () => {
    const menu = await openMenu(
      <FilePathMenu filePath={DIR} kind="dir" onFileOpen={vi.fn()}>
        <span data-testid="trigger">docs</span>
      </FilePathMenu>,
    )
    expect(menu.textContent).not.toContain(OPEN_IN_PANEL())
    expect(menu.textContent).not.toContain(OPEN_FOLDER())
  })

  it('opens the containing folder of a Windows gateway path with its own separator', async () => {
    const onFolderOpen = vi.fn()
    await openMenu(
      <FilePathMenu filePath={'C:\\Users\\me\\report.md'} onFolderOpen={onFolderOpen}>
        <span data-testid="trigger">report.md</span>
      </FilePathMenu>,
    )
    fireEvent.click(item(OPEN_FOLDER()))
    expect(onFolderOpen).toHaveBeenCalledWith('C:\\Users\\me')
    await waitForMenuFocusRestore()
  })

  it('offers no folder row for a path with no containing folder', async () => {
    const menu = await openMenu(
      <FilePathMenu filePath="report.md" onFolderOpen={vi.fn()}>
        <span data-testid="trigger">report.md</span>
      </FilePathMenu>,
    )
    expect(menu.textContent).not.toContain(OPEN_FOLDER())
    expect(menu.textContent).toContain('Copy path')
  })

  it('renders each in-app row only for the handler the host passed', async () => {
    const menu = await openMenu(
      <FilePathMenu filePath={FILE} onFileOpen={vi.fn()}>
        <span data-testid="trigger">report.md</span>
      </FilePathMenu>,
    )
    expect(menu.textContent).toContain(OPEN_IN_PANEL())
    expect(menu.textContent).not.toContain(OPEN_FOLDER())
  })

  it('adds no in-app rows when the host passes no handlers', async () => {
    const menu = await openMenu(
      <FilePathMenu filePath={FILE}>
        <span data-testid="trigger">report.md</span>
      </FilePathMenu>,
    )
    expect(menu.textContent).not.toContain(OPEN_IN_PANEL())
    expect(menu.textContent).not.toContain(OPEN_FOLDER())
    expect(menu.textContent).toContain('Copy path')
    // No in-app group, so no separator for one.
    expect(menu.querySelector('[role="separator"]')).toBeNull()
  })

  describe('native rows keep their own gates', () => {
    it('a direct-local session shows the native rows beside the in-app rows', async () => {
      brandingEnv.directLocal = true
      const menu = await openMenu(
        <FilePathMenu filePath={FILE} onFileOpen={vi.fn()} onFolderOpen={vi.fn()}>
          <span data-testid="trigger">report.md</span>
        </FilePathMenu>,
      )
      expect(menu.textContent).toContain(OPEN_IN_PANEL())
      expect(menu.textContent).toContain(OPEN_FOLDER())
      expect(menu.textContent).toContain('Open with default app')
      expect(menu.textContent).toContain('Show in file manager')
      // The in-app rows are their own group, ahead of the native rows.
      const children = Array.from(menu.children)
      const separator = children.findIndex(el => el.getAttribute('role') === 'separator')
      const nativeOpen = children.findIndex(el => el.textContent?.includes('Open with default app'))
      const inAppFolder = children.findIndex(el => el.textContent?.includes(OPEN_FOLDER()))
      expect(inAppFolder).toBeGreaterThanOrEqual(0)
      expect(separator).toBeGreaterThan(inAppFolder)
      expect(nativeOpen).toBeGreaterThan(separator)
      fireEvent.click(item('Show in file manager'))
      await waitFor(() => expect(api.revealPath).toHaveBeenCalledWith(FILE, 'reveal'))
    })

    it('a direct-local session on a host with no desktop launcher keeps only the in-app rows and Copy path', async () => {
      // The reported case: an `ssh -L` browser reads as direct-local, and the
      // headless gateway host can answer a reveal only with a clipboard copy.
      // The rows that act on the viewer's own screen are what is left to offer.
      brandingEnv.directLocal = true
      brandingEnv.desktopLauncher = false
      const menu = await openMenu(
        <FilePathMenu filePath={FILE} onFileOpen={vi.fn()} onFolderOpen={vi.fn()}>
          <span data-testid="trigger">report.md</span>
        </FilePathMenu>,
      )
      expect(menu.textContent).toContain(OPEN_IN_PANEL())
      expect(menu.textContent).toContain(OPEN_FOLDER())
      expect(menu.textContent).toContain('Copy path')
      expect(menu.textContent).not.toContain('Open with default app')
      expect(menu.textContent).not.toContain('Show in file manager')
    })

    it('a Windows gateway still hides "Open with default app" when in-app handlers are passed', async () => {
      brandingEnv.directLocal = true
      platformEnv.value = 'windows'
      const menu = await openMenu(
        <FilePathMenu filePath={FILE} onFileOpen={vi.fn()} onFolderOpen={vi.fn()}>
          <span data-testid="trigger">report.md</span>
        </FilePathMenu>,
      )
      expect(menu.textContent).toContain(OPEN_IN_PANEL())
      expect(menu.textContent).not.toContain('Open with default app')
      expect(menu.textContent).toContain('Open in File Explorer')
    })
  })
})

// ── Pop out to window ────────────────────────────────────────────────────────

/** The labels of the menu's rows, top to bottom. */
function rowLabels(menu: HTMLElement): string[] {
  return Array.from(menu.querySelectorAll('[role="menuitem"]')).map(n => n.textContent ?? '')
}

/** Give chat `slot`'s side panel a tab for `path` whose buffer holds `edited`
 *  where disk holds `disk`; `edited === disk` leaves it clean. */
function openPanelTab(slot: string, path: string, disk: string, edited: string) {
  const { result } = renderHook(() => usePanelTabs(slot))
  act(() => { result.current.openFile(path, disk, slot) })
  act(() => { result.current.patchTab(fileTabId(path), { content: edited }) })
}

describe('FilePathMenu "Pop out to window"', () => {
  it('sits directly under "Open in side panel" and pops the file out for the host\'s chat', async () => {
    const onFileOpen = vi.fn()
    const menu = await openMenu(
      <FilePopoutHost slot="chat-a">
        <FilePathMenu filePath={FILE} onFileOpen={onFileOpen} onFolderOpen={vi.fn()}>
          <span data-testid="trigger">report.md</span>
        </FilePathMenu>
      </FilePopoutHost>,
    )
    const labels = rowLabels(menu)
    expect(labels.slice(0, 3)).toEqual([OPEN_IN_PANEL(), POP_OUT(), OPEN_FOLDER()])
    fireEvent.click(item(POP_OUT()))
    expect(vi.mocked(openFilePopout).mock.calls).toEqual([[FILE, 'chat-a']])
    expect(onFileOpen).not.toHaveBeenCalled()
    expect(api.revealPath).not.toHaveBeenCalled()
    await waitForMenuFocusRestore()
  })

  it('waits while the chat\'s side panel holds unsaved edits for the file, as the panel\'s own row does', async () => {
    openPanelTab('chat-a', FILE, 'saved', 'edited')
    // Another chat's unsaved buffer for the same file does not hold this one.
    openPanelTab('chat-b', PARENT_OF_FILE + '/other.md', 'saved', 'edited')
    await openMenu(
      <FilePopoutHost slot="chat-a">
        <FilePathMenu filePath={FILE} onFileOpen={vi.fn()}>
          <span data-testid="trigger">report.md</span>
        </FilePathMenu>
      </FilePopoutHost>,
    )
    const row = item(POP_OUT())
    expect(row.getAttribute('aria-disabled')).toBe('true')
    expect(row.getAttribute('title')).toBe(SAVE_FIRST())
    expect(row.textContent).toContain(SAVE_FIRST())
    fireEvent.click(row)
    expect(openFilePopout).not.toHaveBeenCalled()
  })

  it('greys out while the menu is open, as soon as the chat\'s panel starts holding unsaved edits', async () => {
    const { result } = renderHook(() => usePanelTabs('chat-a'))
    act(() => { result.current.openFile(FILE, 'saved', 'chat-a') })
    await openMenu(
      <FilePopoutHost slot="chat-a">
        <FilePathMenu filePath={FILE} onFileOpen={vi.fn()}>
          <span data-testid="trigger">report.md</span>
        </FilePathMenu>
      </FilePopoutHost>,
    )
    expect(item(POP_OUT()).getAttribute('aria-disabled')).toBeNull()
    act(() => { result.current.patchTab(fileTabId(FILE), { content: 'edited' }) })
    expect(item(POP_OUT()).getAttribute('aria-disabled')).toBe('true')
  })

  it('stays offered when only another chat\'s panel, or a saved buffer, holds the file', async () => {
    openPanelTab('chat-b', FILE, 'saved', 'edited')
    openPanelTab('chat-a', FILE, 'saved', 'saved')
    await openMenu(
      <FilePopoutHost slot="chat-a">
        <FilePathMenu filePath={FILE} onFileOpen={vi.fn()}>
          <span data-testid="trigger">report.md</span>
        </FilePathMenu>
      </FilePopoutHost>,
    )
    const row = item(POP_OUT())
    expect(row.getAttribute('aria-disabled')).toBeNull()
    expect(row.getAttribute('title')).toBeNull()
    fireEvent.click(row)
    expect(vi.mocked(openFilePopout).mock.calls).toEqual([[FILE, 'chat-a']])
    await waitForMenuFocusRestore()
  })

  it('inside a chat\'s pane, pops out for and waits on that pane\'s chat, not the host\'s', async () => {
    const openPaneMenu = () => openMenu(
      <FilePopoutHost slot="chat-a">
        <SlotProvider slotId="pane-p">
          <FilePathMenu filePath={FILE} onFileOpen={vi.fn()}>
            <span data-testid="trigger">report.md</span>
          </FilePathMenu>
        </SlotProvider>
      </FilePopoutHost>,
    )
    // The host's chat holding unsaved edits does not hold the pane's row.
    openPanelTab('chat-a', FILE, 'saved', 'edited')
    await openPaneMenu()
    fireEvent.click(item(POP_OUT()))
    expect(vi.mocked(openFilePopout).mock.calls).toEqual([[FILE, 'pane-p']])
    await waitForMenuFocusRestore()
    cleanup()
    // The pane's own chat holding them does.
    openPanelTab('pane-p', FILE, 'saved', 'edited')
    await openPaneMenu()
    expect(item(POP_OUT()).getAttribute('aria-disabled')).toBe('true')
  })

  it('under a host that names no chat, pops out for no chat even inside a chat\'s pane', async () => {
    await openMenu(
      <FilePopoutHost slot={null}>
        <SlotProvider slotId="pane-p">
          <FilePathMenu filePath={FILE} onFileOpen={vi.fn()}>
            <span data-testid="trigger">report.md</span>
          </FilePathMenu>
        </SlotProvider>
      </FilePopoutHost>,
    )
    fireEvent.click(item(POP_OUT()))
    expect(vi.mocked(openFilePopout).mock.calls).toEqual([[FILE, null]])
    await waitForMenuFocusRestore()
  })

  it('is not offered where no host can pop a file out, such as the file pop-out window', async () => {
    const menu = await openMenu(
      <FilePathMenu filePath={FILE} onFileOpen={vi.fn()} onFolderOpen={vi.fn()}>
        <span data-testid="trigger">report.md</span>
      </FilePathMenu>,
    )
    expect(menu.textContent).toContain(OPEN_IN_PANEL())
    expect(menu.textContent).not.toContain(POP_OUT())
  })

  it('is not offered for a directory, which has no window to pop out to', async () => {
    const menu = await openMenu(
      <FilePopoutHost slot="chat-a">
        <FilePathMenu filePath={DIR} kind="dir" onFileOpen={vi.fn()} onFolderOpen={vi.fn()}>
          <span data-testid="trigger">docs</span>
        </FilePathMenu>
      </FilePopoutHost>,
    )
    expect(menu.textContent).toContain(OPEN_IN_PANEL())
    expect(menu.textContent).not.toContain(POP_OUT())
  })

  it('is not offered beside "Show folder in side panel" alone, with no side panel to open the file in', async () => {
    const menu = await openMenu(
      <FilePopoutHost slot="chat-a">
        <FilePathMenu filePath={FILE} onFolderOpen={vi.fn()}>
          <span data-testid="trigger">report.md</span>
        </FilePathMenu>
      </FilePopoutHost>,
    )
    expect(menu.textContent).toContain(OPEN_FOLDER())
    expect(menu.textContent).not.toContain(POP_OUT())
  })
})

// ── Path chips (InlineCode host) ─────────────────────────────────────────────

/** Answer the batched kind probe (`POST /api/file-kinds`) with `kind` for every
 *  path. A `path:12` citation probes the literal spelling too; only the split
 *  path exists, so the chip resolves to the file plus its line. */
function stubKind(kind: 'file' | 'dir') {
  stubPathKinds(asked => (/:\d+$/.test(asked) ? null : kind))
}

async function rightClickChip(container: HTMLElement, kind: 'file' | 'dir') {
  const chip = await waitFor(() => {
    const c = container.querySelector(`code[data-path-kind="${kind}"]`)
    expect(c).not.toBeNull()
    return c!
  })
  fireEvent.contextMenu(chip)
  return waitFor(() => {
    const menu = document.querySelector('[role="menu"]')
    expect(menu).not.toBeNull()
    return menu as HTMLElement
  })
}

describe('path chip hint names the gateway platform', () => {
  it('a file chip on a macOS gateway hints Shift+click reveals in Finder', async () => {
    stubKind('file')
    platformEnv.value = 'darwin'
    brandingEnv.directLocal = true
    const { container } = render(<MarkdownRenderer content={`\`${FILE}\``} onFileOpen={vi.fn()} />)
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })
    expect(chip.getAttribute('title')).toContain(i18nT('components.markdownRenderer.click_to_open_shift_click_to_reveal_in_finder'))
  })
})

describe('path chip menu threads the renderer handlers', () => {
  it('a remote file chip opens itself in the side panel, keeping its cited line', async () => {
    stubKind('file')
    const onFileOpen = vi.fn()
    const onFolderOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={`\`${FILE}:12\``} onFileOpen={onFileOpen} onFolderOpen={onFolderOpen} />,
    )
    const menu = await rightClickChip(container, 'file')
    expect(menu.textContent).toContain(OPEN_IN_PANEL())
    expect(menu.textContent).not.toContain('Open with default app')

    fireEvent.click(item(OPEN_IN_PANEL()))
    expect(onFileOpen).toHaveBeenCalledWith(FILE, { line: 12 })
    await waitForMenuFocusRestore()
  })

  it('a remote file chip opens its containing folder in the side panel', async () => {
    stubKind('file')
    const onFolderOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={`\`${FILE}\``} onFileOpen={vi.fn()} onFolderOpen={onFolderOpen} />,
    )
    await rightClickChip(container, 'file')
    fireEvent.click(item(OPEN_FOLDER()))
    expect(onFolderOpen).toHaveBeenCalledWith(PARENT_OF_FILE)
    await waitForMenuFocusRestore()
  })

  it('a remote directory chip opens that directory in the side panel', async () => {
    stubKind('dir')
    const onFolderOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={`\`${DIR}\``} onFileOpen={vi.fn()} onFolderOpen={onFolderOpen} />,
    )
    const menu = await rightClickChip(container, 'dir')
    expect(menu.textContent).not.toContain(OPEN_FOLDER())
    fireEvent.click(item(OPEN_IN_PANEL()))
    expect(onFolderOpen).toHaveBeenCalledWith(DIR)
    await waitForMenuFocusRestore()
  })

  it('a remote file chip pops its file out for the host\'s chat, without the cited line', async () => {
    stubKind('file')
    const { container } = render(
      <FilePopoutHost slot="chat-a">
        <MarkdownRenderer content={`\`${FILE}:12\``} onFileOpen={vi.fn()} onFolderOpen={vi.fn()} />
      </FilePopoutHost>,
    )
    await rightClickChip(container, 'file')
    fireEvent.click(item(POP_OUT()))
    expect(vi.mocked(openFilePopout).mock.calls).toEqual([[FILE, 'chat-a']])
    await waitForMenuFocusRestore()
  })

  it('a chip in a renderer with no handlers keeps the native-only menu', async () => {
    stubKind('file')
    const { container } = render(<MarkdownRenderer content={`\`${FILE}\``} />)
    const menu = await rightClickChip(container, 'file')
    expect(menu.textContent).not.toContain(OPEN_IN_PANEL())
    expect(menu.textContent).not.toContain(OPEN_FOLDER())
    expect(menu.textContent).toContain('Copy path')
  })
})
