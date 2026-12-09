/**
 * Regression for #45832: the browser live view's full-screen sheet covers the
 * whole window, and it is portaled to <body>, outside the shell div whose
 * `.mac-electron` rule insets the header. On a macOS desktop window its header
 * row must clear the native traffic lights at the top-left, or they cover the
 * Live badge and the start of the URL field. These cases pin where the inset
 * applies:
 *   - macOS desktop window, not fullscreen                  -> 84px
 *   - macOS desktop window, fullscreen (lights are hidden)  -> none
 *   - embedded pane under a macOS host (.embedded-mac-inset on <html>) -> 84px
 *   - plain browser tab, Windows, frameless Linux           -> none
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
const INSET_CLASS = '[&_[data-stage-header]]:pl-[var(--traffic-light-inset)]'
const INSET_VAR = '--traffic-light-inset'

/** Stands in for the App shell's root grid, which carries the mac classes. */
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
  // Both imports are awaited above, so opening the stage renders the sheet
  // inside this act: there is nothing left to wait for.
  const body = screen.getByTestId('browser-live-sheet-body')
  expect(body).toContainElement(screen.getByTestId('stage-header'))
  return body
}

function expectInset(body: HTMLElement, px: number | null) {
  if (px === null) {
    expect(body.className).not.toContain(INSET_CLASS)
    expect(body.style.getPropertyValue(INSET_VAR)).toBe('')
  } else {
    expect(body.className).toContain(INSET_CLASS)
    expect(body.style.getPropertyValue(INSET_VAR)).toBe(`${px}px`)
  }
  // The close button's clearance on the right is the same everywhere.
  expect(body.className).toContain('[&_[data-stage-header]]:pr-12')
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
    addShell('mac-electron')
    expectInset(await sheetBody(MAC), 84)
  })

  it('leaves the header row alone in a window already fullscreen when the sheet opens', async () => {
    addShell('mac-electron mac-fullscreen')
    expectInset(await sheetBody(MAC), null)
  })

  it('follows the window into and out of fullscreen while the sheet stays open', async () => {
    const shell = addShell('mac-electron')
    const body = await sheetBody(MAC)
    expectInset(body, 84)
    act(() => { shell.classList.add('mac-fullscreen') })
    await waitFor(() => expectInset(body, null))
    act(() => { shell.classList.remove('mac-fullscreen') })
    await waitFor(() => expectInset(body, 84))
  })

  it('insets the header row in an embedded pane whose host is a macOS desktop window', async () => {
    document.documentElement.classList.add('embedded-mac-inset')
    expectInset(await sheetBody(undefined), 84)
  })

  it('follows the embedded host turning its inset on and off while the sheet stays open', async () => {
    const body = await sheetBody(undefined)
    expectInset(body, null)
    act(() => { document.documentElement.classList.add('embedded-mac-inset') })
    await waitFor(() => expectInset(body, 84))
    act(() => { document.documentElement.classList.remove('embedded-mac-inset') })
    await waitFor(() => expectInset(body, null))
  })

  it.each<[string, Shell]>([
    ['a plain browser tab', undefined],
    ['Windows', { isElectron: true, platform: 'win32' }],
    ['frameless Linux', { isElectron: true, platform: 'linux', linuxFrameless: true }],
  ])('leaves the header row alone on %s', async (_name, shell) => {
    expectInset(await sheetBody(shell), null)
  })
})
