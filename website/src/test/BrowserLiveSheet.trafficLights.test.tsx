/**
 * The browser live view's full-screen sheet covers the whole window, and it is
 * portaled to <body>, outside the shell div whose `.mac-electron` rule insets
 * the header. On a macOS desktop window its header row must clear the native
 * traffic lights at the top-left, or they cover the Live badge and the URL.
 *
 * The platform consts in src/lib/electron.ts are captured once at module load
 * from `window.kirocrew`, so each case sets it, resets the module registry and
 * re-imports the sheet and its store fresh.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'

// The stage itself has its own tests; here only its header row matters.
vi.mock('../pages/chat/BrowserLiveStage', () => ({
  default: () => <div data-stage-header="" data-testid="stage-header" />,
}))

type Shell = Record<string, unknown> | undefined
const S = 'slot:abc'
const INSET = '[&_[data-stage-header]]:pl-[84px]'
const DYNAMIC_IMPORT_TIMEOUT_MS = 5000

function addShell(className: string): HTMLElement {
  const shell = document.createElement('div')
  shell.className = className
  shell.dataset.testid = 'shell-stub'
  document.body.appendChild(shell)
  return shell
}

async function sheetBody(kirocrew: Shell): Promise<HTMLElement> {
  if (kirocrew === undefined) delete (window as unknown as { kirocrew?: unknown }).kirocrew
  else (window as unknown as { kirocrew: unknown }).kirocrew = kirocrew
  vi.resetModules()
  const { default: BrowserLiveSheet } = await import('../pages/chat/BrowserLiveSheet')
  const { browserStageStore } = await import('../hooks/useBrowserLive.stage')
  render(<BrowserLiveSheet sessionKey={S} />)
  act(() => { browserStageStore.open(S, { turnId: null, mode: 'live', preferSheet: true }) })
  // The sheet and its store come through fresh dynamic imports (vi.resetModules),
  // so the find crosses that import chain: past Testing Library's 1 s default.
  const body = await screen.findByTestId('browser-live-sheet-body', undefined, { timeout: DYNAMIC_IMPORT_TIMEOUT_MS })
  expect(body).toContainElement(screen.getByTestId('stage-header'))
  return body
}

afterEach(() => {
  cleanup()
  delete (window as unknown as { kirocrew?: unknown }).kirocrew
  document.documentElement.classList.remove('embedded-mac-inset')
  document.querySelectorAll('[data-testid="shell-stub"]').forEach(el => el.remove())
})

const MAC: Shell = { isElectron: true, platform: 'darwin' }

describe('the browser live sheet clears the macOS traffic lights', () => {
  it('insets the header row on a macOS desktop window', async () => {
    expect((await sheetBody(MAC)).className).toContain(INSET)
  })

  it('drops the inset in a window already fullscreen when the sheet opens', async () => {
    addShell('mac-electron mac-fullscreen')
    expect((await sheetBody(MAC)).className).not.toContain(INSET)
  })

  it('follows the window into and out of fullscreen while the sheet stays open', async () => {
    const shell = addShell('mac-electron')
    const body = await sheetBody(MAC)
    expect(body.className).toContain(INSET)
    act(() => { shell.classList.add('mac-fullscreen') })
    await waitFor(() => expect(body.className).not.toContain(INSET))
    act(() => { shell.classList.remove('mac-fullscreen') })
    await waitFor(() => expect(body.className).toContain(INSET))
  })

  it('follows the embedded host relaying its macOS inset while the sheet stays open', async () => {
    const body = await sheetBody(undefined)
    expect(body.className).not.toContain(INSET)
    act(() => { document.documentElement.classList.add('embedded-mac-inset') })
    await waitFor(() => expect(body.className).toContain(INSET))
    act(() => { document.documentElement.classList.remove('embedded-mac-inset') })
    await waitFor(() => expect(body.className).not.toContain(INSET))
  })

  it.each<[string, Shell]>([
    ['a plain browser tab', undefined],
    ['Windows', { isElectron: true, platform: 'win32' }],
    ['frameless Linux', { isElectron: true, platform: 'linux', linuxFrameless: true }],
  ])('leaves the header row alone on %s', async (_name, shell) => {
    const body = await sheetBody(shell)
    expect(body.className).not.toContain(INSET)
    expect(body.className).toContain('[&_[data-stage-header]]:pr-12')
  })
})
