import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, fireEvent, screen, waitFor } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { ChatRunsHereCtx } from '../components/markdown/contexts'
import MessageContextMenu from '../pages/chat/MessageContextMenu'
import { __resetPathKindCache } from '../hooks/usePathKind'
import { stubPathKinds } from './pathKindStub'

// ── Mocks ────────────────────────────────────────────────────────────────────

const brandingEnv = vi.hoisted(() => ({ directLocal: true, desktopLauncher: true }))

vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({
    botName: 'Test', avatar: '',
    directLocal: brandingEnv.directLocal,
    desktopLauncher: brandingEnv.desktopLauncher,
  }),
}))

vi.mock('../api/client', () => ({
  api: {
    revealPath: vi.fn().mockResolvedValue({ ok: true }),
  },
  // `revealOrOpen` (the shared helper the chip now routes through) references
  // `ApiError` in its failure branch, so the whole-module mock must export it.
  ApiError: class ApiError extends Error {
    status: number
    authRequired: boolean
    constructor(status = 0, message = '', _body = '', authRequired = false) {
      super(message)
      this.status = status
      this.authRequired = authRequired
    }
  },
}))

vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn(),
}))

import { api } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import { waitForMenuFocusRestore } from './focusRestore'

// ── Helpers ──────────────────────────────────────────────────────────────────

const realFetch = globalThis.fetch

function stubKind(kind: 'file' | 'dir', _ok = true) {
  stubPathKinds(() => kind)
}

function rightClick(el: Element) {
  fireEvent.contextMenu(el)
}

beforeEach(() => {
  vi.clearAllMocks()
  brandingEnv.directLocal = true
  brandingEnv.desktopLauncher = true
  __resetPathKindCache()
})

afterEach(() => {
  globalThis.fetch = realFetch
  vi.restoreAllMocks()
})

// ── Right-click context menu on file chips ───────────────────────────────────

describe('MarkdownRenderer path chips — context menu (FilePathMenu)', () => {
  const TEST_PATH = '/home/user/project/main.py'

  it('right-click on a confirmed file chip opens the context menu', async () => {
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })

    rightClick(chip)

    await waitFor(() => {
      expect(document.querySelector('[role="menu"]')).not.toBeNull()
    })
  })

  it('context menu shows all three items when directLocal is true', async () => {
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })

    rightClick(chip)

    await waitFor(() => {
      const menu = document.querySelector('[role="menu"]')
      expect(menu).not.toBeNull()
      expect(menu!.textContent).toContain('Open with default app')
      expect(menu!.textContent).toContain('Show in file manager')
      expect(menu!.textContent).toContain('Copy path')
    })
  })

  it('"Open with default app" calls revealPath with action "open"', async () => {
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })

    rightClick(chip)

    await waitFor(() => {
      expect(document.querySelector('[role="menu"]')).not.toBeNull()
    })

    const items = document.querySelectorAll('[role="menuitem"]')
    const openItem = Array.from(items).find(el => el.textContent?.includes('Open with default app'))
    expect(openItem).toBeDefined()
    fireEvent.click(openItem!)

    await waitFor(() => {
      expect(api.revealPath).toHaveBeenCalledWith(TEST_PATH, 'open')
    })
  })

  it('"Show in file manager" calls revealPath with action "reveal"', async () => {
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })

    rightClick(chip)

    await waitFor(() => {
      expect(document.querySelector('[role="menu"]')).not.toBeNull()
    })

    const items = document.querySelectorAll('[role="menuitem"]')
    const revealItem = Array.from(items).find(el => el.textContent?.includes('Show in file manager'))
    expect(revealItem).toBeDefined()
    fireEvent.click(revealItem!)

    await waitFor(() => {
      expect(api.revealPath).toHaveBeenCalledWith(TEST_PATH, 'reveal')
    })
  })

  it('"Copy path" calls copyToClipboard with the chip path', async () => {
    vi.mocked(copyToClipboard).mockResolvedValueOnce(true)
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })

    rightClick(chip)

    await waitFor(() => {
      expect(document.querySelector('[role="menu"]')).not.toBeNull()
    })

    const items = document.querySelectorAll('[role="menuitem"]')
    const copyItem = Array.from(items).find(el => el.textContent?.includes('Copy path'))
    expect(copyItem).toBeDefined()
    fireEvent.click(copyItem!)

    expect(copyToClipboard).toHaveBeenCalledWith(TEST_PATH)
    // The write settles after the click (the menu stays open); wait for the row to confirm it.
    await waitFor(() => expect(document.querySelector('[role="menu"]')?.textContent).toContain('Path copied'))
  })

  it('hides open/reveal when directLocal is false (remote session)', async () => {
    brandingEnv.directLocal = false
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })

    rightClick(chip)

    await waitFor(() => {
      const menu = document.querySelector('[role="menu"]')
      expect(menu).not.toBeNull()
      expect(menu!.textContent).toContain('Copy path')
      expect(menu!.textContent).not.toContain('Open with default app')
      expect(menu!.textContent).not.toContain('Show in file manager')
    })
  })

  it('chip tooltip promises reveal when directLocal is true', async () => {
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })
    // The gateway platform is unseeded (generic arm), so the shift+click clause
    // names the generic file manager rather than Finder/Explorer.
    expect(chip.getAttribute('title')).toContain('Shift+click to show in file manager')
    expect(chip.getAttribute('title')).not.toContain('copy path')
  })

  it('chip tooltip promises a path copy — not a reveal — when directLocal is false', async () => {
    // Item 2: on a remote session /api/reveal degrades shift+click to a
    // clipboard copy, so the hover must stop promising a Finder/Explorer reveal.
    brandingEnv.directLocal = false
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
    )
    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })
    const title = chip.getAttribute('title') ?? ''
    expect(title).toContain('Shift+click to copy path')
    expect(title).not.toContain('reveal in Finder')
    expect(title).not.toContain('file manager')
  })

  // The reported case: a browser that reads as direct-local (an `ssh -L` tunnel)
  // on a gateway host with no desktop launcher. A directory chip in a bubble
  // that wires no in-app opener offered "Show in file manager" and "Copy path",
  // and the first one copied the path. Neither the menu nor the hover may
  // promise a file manager there.
  describe('on a direct-local session whose gateway host has no desktop launcher', () => {
    beforeEach(() => { brandingEnv.desktopLauncher = false })

    it('a directory chip menu offers Copy path, and no file manager', async () => {
      stubKind('dir')
      const { container } = render(
        <MarkdownRenderer content={'`/home/user/project/reports`'} />,
      )
      const chip = await waitFor(() => {
        const c = container.querySelector('code[data-path-kind="dir"]')
        expect(c).not.toBeNull()
        return c!
      })

      rightClick(chip)

      await waitFor(() => {
        const menu = document.querySelector('[role="menu"]')
        expect(menu).not.toBeNull()
        const rows = Array.from(menu!.querySelectorAll('[role="menuitem"]'))
          .map(r => r.getAttribute('aria-label'))
        expect(rows).toEqual(['Copy path'])
      })
      expect(api.revealPath).not.toHaveBeenCalled()
    })

    it('the hover promises a path copy, not a file manager', async () => {
      stubKind('file')
      const { container } = render(
        <MarkdownRenderer content={`\`${TEST_PATH}\``} />,
      )
      const chip = await waitFor(() => {
        const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
        expect(c).not.toBeNull()
        return c!
      })
      const title = chip.getAttribute('title') ?? ''
      expect(title).toContain('Shift+click to copy path')
      expect(title).not.toContain('file manager')
    })

    it('shift+click copies the path, without its line, and asks the gateway for nothing', async () => {
      vi.mocked(copyToClipboard).mockResolvedValue(true)
      stubPathKinds(asked => (/:\d+$/.test(asked) ? null : 'file'))
      const onFileOpen = vi.fn()
      const { container } = render(
        <MarkdownRenderer content={`\`${TEST_PATH}:12\``} onFileOpen={onFileOpen} />,
      )
      const chip = await waitFor(() => {
        const c = container.querySelector('code[data-path-kind="file"]') as HTMLElement | null
        expect(c).not.toBeNull()
        return c!
      })

      fireEvent.click(chip, { shiftKey: true })

      expect(copyToClipboard).toHaveBeenCalledWith(TEST_PATH)
      expect(api.revealPath).not.toHaveBeenCalled()
      expect(onFileOpen).not.toHaveBeenCalled()
      // Acknowledged the way the chip's other copy gesture is: the title.
      await waitFor(() => expect(chip.getAttribute('title')).toBe('Copied!'))
    })
  })

  it('right-click on a directory chip opens the menu WITHOUT "Open with default app"', async () => {
    stubKind('dir', false)
    const dirPath = '/Users/me/workspace/project'
    const { container } = render(
      <MarkdownRenderer content={`\`${dirPath}\``} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind="dir"]')
      expect(c).not.toBeNull()
      return c!
    })

    rightClick(chip)

    await waitFor(() => {
      const menu = document.querySelector('[role="menu"]')
      expect(menu).not.toBeNull()
      // Reveal + copy still apply to a directory; only Open (which the reveal
      // endpoint 400s on a dir) is suppressed.
      expect(menu!.textContent).toContain('Show in file manager')
      expect(menu!.textContent).toContain('Copy path')
      expect(menu!.textContent).not.toContain('Open with default app')
    })
  })
})

// ── Right-click context menu on file links ───────────────────────────────────

describe('MarkdownRenderer file links — context menu (FilePathMenu)', () => {
  const FILE = '/home/user/project/report.md'

  afterEach(() => {
    delete (window as { fileOpenAPI?: unknown }).fileOpenAPI
    delete (window as { folderPickAPI?: unknown }).folderPickAPI
  })

  it('right-click on a confirmed file link opens the path menu, headed by the path the link points at', async () => {
    stubKind('file')
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open: vi.fn() }
    ;(window as { folderPickAPI?: unknown }).folderPickAPI = { available: async () => true, pick: vi.fn() }
    const onFileOpen = vi.fn()
    const { getByRole } = render(
      <ChatRunsHereCtx.Provider value><MarkdownRenderer content={`See [the report](${FILE}).`} onFileOpen={onFileOpen} /></ChatRunsHereCtx.Provider>,
    )

    // The link's menu turns on once its probe confirms the file, so the
    // right-click is tried again until it opens.
    const menu = await waitFor(() => {
      rightClick(getByRole('link', { name: 'the report' }))
      const m = document.querySelector('[role="menu"]')
      expect(m).not.toBeNull()
      return m!
    })
    // The link's text is not the path, so the menu shows the file its rows act
    // on first, and is named by it for a screen reader.
    expect(menu.textContent?.startsWith(FILE)).toBe(true)
    expect(document.getElementById(menu.getAttribute('aria-labelledby') ?? '')?.textContent).toBe(FILE)
    expect(menu.textContent).not.toContain('the report')
    expect(menu.textContent).toContain('Open in side panel')
    expect(menu.textContent).toContain('Open with default app')
    expect(menu.textContent).toContain('Show in file manager')
    expect(menu.textContent).toContain('Open in editor')
    // The row waits for the desktop shell's answer that the gateway runs here.
    await waitFor(() => expect(menu.textContent).toContain('Open in Kiro IDE'))
    expect(menu.textContent).toContain('Copy path')
    // The menu takes the long press on touch, so the platform's callout is off
    // (the open menu hides the page from the accessibility tree).
    expect((getByRole('link', { name: 'the report', hidden: true }).style as unknown as Record<string, string>).WebkitTouchCallout).toBe('none')

    const openInPanel = Array.from(document.querySelectorAll('[role="menuitem"]'))
      .find(el => el.textContent?.includes('Open in side panel'))
    fireEvent.click(openInPanel!)
    expect(onFileOpen).toHaveBeenCalledWith(FILE)
    await waitForMenuFocusRestore()
  })

  it('a confirmed path chip used as the link label opens its own menu on right-click', async () => {
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`See [\`${FILE}\`](${FILE}).`} onFileOpen={vi.fn()} />,
    )

    // Both triggers are live: the link's wrapper and the chip inside its label.
    const chip = await waitFor(() => {
      expect(container.querySelector('a[data-state]:not([data-disabled])')).not.toBeNull()
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })

    rightClick(chip)

    await waitFor(() => {
      expect(document.querySelectorAll('[role="menu"]')).toHaveLength(1)
    })
    // The chip's menu, not the link's: no path heading, since the chip's own
    // text is the path.
    const menu = document.querySelector('[role="menu"]')!
    expect(menu.textContent).not.toContain(FILE)
    expect(menu.textContent).toContain('Open with default app')
  })

  it('a touch hold on a path chip used as the link label opens only the chip menu', async () => {
    stubKind('file')
    const { container } = render(
      <MarkdownRenderer content={`See [\`${FILE}\`](${FILE}).`} onFileOpen={vi.fn()} />,
    )
    const chip = await waitFor(() => {
      expect(container.querySelector('a[data-state]:not([data-disabled])')).not.toBeNull()
      const c = container.querySelector('code[data-path-kind="file"]')
      expect(c).not.toBeNull()
      return c!
    })

    vi.useFakeTimers()
    try {
      // Radix opens a menu 700 ms into a touch hold on its trigger; the link's
      // trigger must leave a hold on the chip to the chip.
      fireEvent.pointerDown(chip, { pointerType: 'touch', button: 0, clientX: 10, clientY: 10 })
      act(() => { vi.advanceTimersByTime(700) })
      expect(document.querySelectorAll('[role="menu"]')).toHaveLength(1)
      expect(document.querySelector('[role="menu"]')!.textContent).not.toContain(FILE)
    } finally {
      vi.useRealTimers()
    }
  })

  it('a home-relative link gets no native row that is sure to fail', async () => {
    stubKind('file')
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open: vi.fn() }
    const { getByRole } = render(
      <MarkdownRenderer content={'See [notes](~/notes.md).'} onFileOpen={vi.fn()} />,
    )
    const menu = await waitFor(() => {
      rightClick(getByRole('link', { name: 'notes' }))
      const m = document.querySelector('[role="menu"]')
      expect(m).not.toBeNull()
      return m!
    })
    // Neither `/api/reveal` nor the shell's open-file handler expands `~`, so
    // no launch row is offered; the in-app rows and Copy path are.
    expect(menu.textContent?.startsWith('~/notes.md')).toBe(true)
    expect(menu.textContent).toContain('Open in side panel')
    expect(menu.textContent).toContain('Copy path')
    expect(menu.textContent).not.toContain('Open with default app')
    expect(menu.textContent).not.toContain('Show in file manager')
    expect(menu.textContent).not.toContain('Open in editor')
    expect(menu.textContent).not.toContain('Open in Kiro IDE')
  })

  it('a link the probe reads as missing opens no path menu and keeps the long-press callout', async () => {
    stubPathKinds(() => null)
    const { getByRole } = render(
      <MarkdownRenderer content={'See [gone](/home/user/project/gone.md).'} onFileOpen={vi.fn()} />,
    )
    const link = getByRole('link', { name: 'gone' })
    await waitFor(() => expect(link.getAttribute('class')).toContain('text-muted'))

    rightClick(link)
    expect(document.querySelector('[role="menu"]')).toBeNull()
    // On touch the platform's own long-press stays, as on any other link
    // (happy-dom keeps this vendor style as a property only, not in the
    // style attribute).
    expect((link.style as unknown as Record<string, string>).WebkitTouchCallout).not.toBe('none')
  })

  it('a link in the text still streaming keeps its element when its menu turns on', async () => {
    stubKind('file')
    const onFileOpen = vi.fn()
    const content = `Still typing [the report](${FILE})`
    const { getByRole, rerender } = render(<MarkdownRenderer content={content} streaming glow onFileOpen={onFileOpen} />)
    const link = getByRole('link', { name: 'the report' })
    // The reply ends, so the link is probed and its menu turns on.
    rerender(<MarkdownRenderer content={content} onFileOpen={onFileOpen} />)
    await waitFor(() => expect(link.matches('a[data-state]:not([data-disabled])')).toBe(true))
    expect(link.isConnected).toBe(true)
  })

  it('inside a chat bubble, a right-click on a confirmed file link opens only the path menu', async () => {
    stubKind('file')
    const { container, getByRole } = render(
      <MessageContextMenu items={[{ id: 'quote', label: 'Quote message', icon: null, onSelect: vi.fn() }]}>
        <div>
          <MarkdownRenderer content={`See [the report](${FILE}).`} onFileOpen={vi.fn()} />
        </div>
      </MessageContextMenu>,
    )
    // The bubble itself is a trigger too, so the link is right-clicked only
    // once its own menu is wired.
    await waitFor(() => {
      expect(container.querySelector('a[data-state]:not([data-disabled])')).not.toBeNull()
    })

    rightClick(getByRole('link', { name: 'the report' }))

    await waitFor(() => {
      expect(document.querySelectorAll('[role="menu"]')).toHaveLength(1)
    })
    const menu = document.querySelector('[role="menu"]')!
    expect(menu.textContent?.startsWith(FILE)).toBe(true)
    expect(menu.textContent).not.toContain('Quote message')
  })
})

// ── Shift-click behavior preserved ──────────────────────────────────────────

describe('MarkdownRenderer path chips — shift-click reveal preserved with context menu', () => {
  it('shift-click still reveals via revealPath (not the context menu)', async () => {
    stubKind('file')
    const onFileOpen = vi.fn()
    const reveal = vi.spyOn(api, 'revealPath').mockResolvedValue({ ok: true } as never)
    const { container } = render(
      <MarkdownRenderer content={'`/home/user/a.md`'} onFileOpen={onFileOpen} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind]')
      expect(c).not.toBeNull()
      return c!
    })

    fireEvent.click(chip, { shiftKey: true })
    // Shift+click now routes through the shared `revealOrOpen` helper, which
    // calls `api.revealPath(path, 'reveal')` — still the transport call, now
    // with the explicit action argument the helper always passes.
    expect(reveal).toHaveBeenCalledWith('/home/user/a.md', 'reveal')
    expect(onFileOpen).not.toHaveBeenCalled()
  })

  it('plain click still routes to onFileOpen (not intercepted by menu)', async () => {
    stubKind('file')
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/home/user/a.md`'} onFileOpen={onFileOpen} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind]')
      expect(c).not.toBeNull()
      return c!
    })

    fireEvent.click(chip)
    expect(onFileOpen).toHaveBeenCalledWith('/home/user/a.md')
  })
})

// ── Keyboard accessibility ───────────────────────────────────────────────────

describe('MarkdownRenderer path chips — keyboard access with context menu', () => {
  it('chip remains keyboard-accessible: role=button, tabIndex=0, Enter activates', async () => {
    stubKind('file')
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/home/user/a.md`'} onFileOpen={onFileOpen} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })

    expect(chip.getAttribute('role')).toBe('button')
    expect(chip.tabIndex).toBe(0)
    fireEvent.keyDown(chip, { key: 'Enter' })
    expect(onFileOpen).toHaveBeenCalledWith('/home/user/a.md')
  })

  it('Space key also activates the chip', async () => {
    stubKind('file')
    const onFileOpen = vi.fn()
    const { container } = render(
      <MarkdownRenderer content={'`/home/user/a.md`'} onFileOpen={onFileOpen} />,
    )

    const chip = await waitFor(() => {
      const c = container.querySelector('code[data-path-kind]') as HTMLElement | null
      expect(c).not.toBeNull()
      return c!
    })

    fireEvent.keyDown(chip, { key: ' ' })
    expect(onFileOpen).toHaveBeenCalledWith('/home/user/a.md')
  })
})

// ── "Open in editor" affordance (fileOpenAPI shell bridge) ───────────────────

describe('MarkdownRenderer path chips — Open in editor (shell.openPath bridge)', () => {
  const TEST_PATH = '/home/user/project/notes.md'

  afterEach(() => {
    delete (window as { fileOpenAPI?: unknown }).fileOpenAPI
  })

  async function openMenu(path = TEST_PATH, kind: 'file' | 'dir' = 'file') {
    stubKind(kind, kind === 'file')
    const { container } = render(<MarkdownRenderer content={`\`${path}\``} />)
    const chip = await waitFor(() => {
      const c = container.querySelector(`code[data-path-kind="${kind}"]`)
      expect(c).not.toBeNull()
      return c!
    })
    rightClick(chip)
    await waitFor(() => { expect(document.querySelector('[role="menu"]')).not.toBeNull() })
  }

  it('shows "Open in editor" and calls fileOpenAPI.open with the chip path when the bridge is present', async () => {
    const open = vi.fn().mockResolvedValue({ ok: true })
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open }

    await openMenu()

    const menu = document.querySelector('[role="menu"]')!
    expect(menu.textContent).toContain('Open in editor')

    const item = Array.from(document.querySelectorAll('[role="menuitem"]'))
      .find(el => el.textContent?.includes('Open in editor'))
    expect(item).toBeDefined()
    fireEvent.click(item!)

    await waitFor(() => { expect(open).toHaveBeenCalledWith(TEST_PATH) })
  })

  it('hides "Open in editor" when no shell bridge is present (plain browser)', async () => {
    // No window.fileOpenAPI — the browser/PWA case. The built-in viewer stays
    // the only handoff, so the row must not appear.
    await openMenu()
    const menu = document.querySelector('[role="menu"]')!
    expect(menu.textContent).not.toContain('Open in editor')
    // The existing rows are unaffected.
    expect(menu.textContent).toContain('Copy path')
  })

  it('hides "Open in editor" for a directory even with the bridge present', async () => {
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open: vi.fn() }
    await openMenu('/Users/me/workspace/project', 'dir')
    const menu = document.querySelector('[role="menu"]')!
    expect(menu.textContent).not.toContain('Open in editor')
    expect(menu.textContent).toContain('Copy path')
  })

  it('surfaces the bridge error when the shell refuses to open the file', async () => {
    const open = vi.fn().mockResolvedValue({ ok: false, error: 'no application to open .md' })
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open }

    await openMenu()
    const item = Array.from(document.querySelectorAll('[role="menuitem"]'))
      .find(el => el.textContent?.includes('Open in editor'))!
    fireEvent.click(item)

    await waitFor(() => {
      const err = document.querySelector('[data-testid="file-path-menu-editor-error"]')
      expect(err).not.toBeNull()
      expect(err!.textContent).toContain('no application to open .md')
    })
  })
})

// ── "Open in Kiro IDE" affordance (fileOpenAPI shell bridge gate) ────────────

describe('MarkdownRenderer path chips — Open in Kiro IDE', () => {
  const TEST_PATH = '/home/user/project/notes.md'

  afterEach(() => {
    delete (window as { fileOpenAPI?: unknown }).fileOpenAPI
    delete (window as { folderPickAPI?: unknown }).folderPickAPI
    vi.restoreAllMocks()
  })

  async function openMenu(path = TEST_PATH, kind: 'file' | 'dir' = 'file') {
    stubKind(kind, kind === 'file')
    const { container } = render(<ChatRunsHereCtx.Provider value><MarkdownRenderer content={`\`${path}\``} /></ChatRunsHereCtx.Provider>)
    const chip = await waitFor(() => {
      const c = container.querySelector(`code[data-path-kind="${kind}"]`)
      expect(c).not.toBeNull()
      return c!
    })
    rightClick(chip)
    await waitFor(() => { expect(document.querySelector('[role="menu"]')).not.toBeNull() })
  }

  it.each([
    ['/home/user/project/notes.md', 'kiro://file/home/user/project/notes.md:1'],
    ['/home/user/project/service.py', 'kiro://file/home/user/project/service.py:1'],
  ])('shows "Open in Kiro IDE" for %s and opens its kiro link when the bridge is present', async (path, href) => {
    const open = vi.fn().mockResolvedValue({ ok: true })
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open }
    ;(window as { folderPickAPI?: unknown }).folderPickAPI = { available: async () => true, pick: vi.fn() }
    const winOpen = vi.spyOn(window, 'open').mockReturnValue(null)

    await openMenu(path)

    // The row waits for the desktop shell's answer that the gateway runs here.
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Open in Kiro IDE' }))

    expect(winOpen).toHaveBeenCalledWith(href, '_blank', 'noopener,noreferrer')
    expect(open).not.toHaveBeenCalled()
    await waitForMenuFocusRestore()
  })

  it('hides "Open in Kiro IDE" when no shell bridge is present (plain browser)', async () => {
    // No window.fileOpenAPI — the browser/PWA case, or a window whose gateway
    // runs on another machine. The built-in viewer stays the only handoff.
    await openMenu()
    const menu = document.querySelector('[role="menu"]')!
    expect(menu.textContent).not.toContain('Open in Kiro IDE')
    // The existing rows are unaffected.
    expect(menu.textContent).toContain('Copy path')
  })

  it('hides "Open in Kiro IDE" for a directory even with the bridge present', async () => {
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open: vi.fn() }
    await openMenu('/Users/me/workspace/project', 'dir')
    const menu = document.querySelector('[role="menu"]')!
    expect(menu.textContent).not.toContain('Open in Kiro IDE')
    expect(menu.textContent).toContain('Copy path')
  })
})
