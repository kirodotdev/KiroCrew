/**
 * The permission guide's page (`/desktop-agent/guide?grant=<word>`): a heading
 * naming the grant, the app's tile with a caption that says to turn on the
 * app's switch in that grant's list in System Settings, or to drag the tile in
 * when the list does not show the app, and a close button. The tile's drag is the desktop app's own
 * (`permissionGuideAPI.drag`, which takes no argument), so the page's own drag
 * is dropped. A failed tile read offers "Ask the agent", which this window's
 * hard exit hands to the main window (`permissionGuide.handoff`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createEvent, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { consumeChatHandoff, handoffToChat, hardNavigate, setGatewayConnected } from '../../utils/errorReport'
import { ISLAND_DOCUMENT_ATTR } from './useIslandWindow'
import PermissionGuidePage, { guideGrantOf, readGuideTile } from './PermissionGuidePage'
import { handOffToMainWindow, PermissionGuideHardExit } from './permissionGuideHandoff'

const ICON = 'data:image/png;base64,AAAA'
const GUIDE = '/desktop-agent/guide?grant=accessibility'

function withGuide(tile: unknown = { name: 'Kiro Crew', icon: ICON }) {
  const api = {
    tile: vi.fn(async () => tile),
    drag: vi.fn(),
    close: vi.fn(),
    handoff: vi.fn(async (_prompts: string[]) => true),
    onHandoff: vi.fn(() => () => {}),
  }
  window.permissionGuideAPI = api
  return api
}

beforeEach(() => {
  sessionStorage.clear()
})

afterEach(() => {
  delete window.permissionGuideAPI
})

describe('PermissionGuidePage', () => {
  it.each([
    ['accessibility', 'Turn on Accessibility'],
    ['screen_recording', 'Turn on Screen Recording'],
  ])('for %s, names the grant, and its tile says to turn on its switch, or to drag it in, on a clear document', async (grant, heading) => {
    withGuide()
    renderWithProviders(<PermissionGuidePage />, { route: `/desktop-agent/guide?grant=${grant}` })
    const tile = await screen.findByTestId('permission-guide-tile')
    expect(screen.getByTestId('permission-guide-heading')).toHaveTextContent(new RegExp(`^${heading}$`))
    // The guide sits docked under the System Settings window, so the list is
    // above it, and macOS has already listed the app there, switched off: the
    // switch comes first, and the drag only when the list does not show the app.
    expect(tile.textContent).toBe('Kiro CrewTurn on its switch above. Not listed? Drag this in.')
    expect(tile).toHaveAttribute('draggable', 'true')
    const img = tile.querySelector('img')
    expect(img).toHaveAttribute('src', ICON)
    expect(img).toHaveAttribute('alt', '')
    expect(document.documentElement.hasAttribute(ISLAND_DOCUMENT_ATTR)).toBe(true)
  })

  it.each(['accessibility', 'screen_recording'])('for %s, the tile reads as something to drag up into the list', async grant => {
    withGuide()
    renderWithProviders(<PermissionGuidePage />, { route: `/desktop-agent/guide?grant=${grant}` })
    const tile = await screen.findByTestId('permission-guide-tile')
    // A grip at the tile's leading edge, before the icon, for the eye only.
    const grip = screen.getByTestId('permission-guide-grip')
    expect(tile.firstElementChild).toBe(grip)
    expect(grip).toHaveAttribute('aria-hidden', 'true')
    expect(grip).toBeVisible()
    expect(grip).toHaveAttribute('width', '16')
    expect(grip).toHaveClass('lucide-grip-vertical')
    // A raised card that takes the accent under the pointer and presses flatter on a grab.
    expect(tile).toHaveClass('cursor-grab', 'shadow-md', 'hover:border-accent', 'active:cursor-grabbing', 'active:shadow-sm', 'motion-reduce:transition-none')
    // An arrow before the heading, pointing up at System Settings' list.
    const up = screen.getByTestId('permission-guide-up')
    expect(up).toHaveAttribute('aria-hidden', 'true')
    expect(up.nextElementSibling).toBe(screen.getByTestId('permission-guide-heading'))
    expect(up.querySelector('svg')).toHaveClass('lucide-arrow-up')
    // No words beyond the heading, the name and the caption.
    expect(screen.getByTestId('permission-guide').textContent).toBe(`${screen.getByTestId('permission-guide-heading').textContent}${tile.textContent}`)
  })

  it('for a word that names no grant, shows the tile with no heading or caption', async () => {
    withGuide()
    renderWithProviders(<PermissionGuidePage />, { route: '/desktop-agent/guide?grant=camera' })
    const tile = await screen.findByTestId('permission-guide-tile')
    expect(screen.getByTestId('permission-guide-heading')).toHaveTextContent(/^$/)
    expect(tile).toHaveTextContent(/^Kiro Crew$/)
  })

  it('a drag of the tile is the desktop app\'s, with no argument, and the page\'s own is dropped', async () => {
    const api = withGuide()
    renderWithProviders(<PermissionGuidePage />)
    const tile = await screen.findByTestId('permission-guide-tile')
    const drag = createEvent.dragStart(tile)
    fireEvent(tile, drag)
    expect(drag.defaultPrevented).toBe(true)
    expect(api.drag).toHaveBeenCalledTimes(1)
    expect(api.drag).toHaveBeenCalledWith()
  })

  it('the close button, named Close, closes the guide', async () => {
    const api = withGuide()
    renderWithProviders(<PermissionGuidePage />)
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }))
    expect(api.close).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['main could not read one', (api: ReturnType<typeof withGuide>) => api.tile.mockResolvedValueOnce(null)],
    ['the call was refused', (api: ReturnType<typeof withGuide>) => api.tile.mockRejectedValueOnce(new Error('No handler registered for permission-guide:tile'))],
  ])('a tile read that fails (%s) says so in the tile\'s place, with Retry, which reads again', async (_case, fail) => {
    const api = withGuide()
    fail(api)
    renderWithProviders(<PermissionGuidePage />, { route: GUIDE })
    const notice = await screen.findByTestId('permission-guide-error')
    expect(notice).toHaveTextContent(/^Could not load the icon to drag/)
    expect(notice).toHaveAttribute('role', 'alert')
    // The hand-off takes the neutral link colour, so it does not read as part of the error.
    expect(screen.getByRole('button', { name: 'Ask the agent' }).parentElement).toHaveClass('text-minor-link')
    expect(screen.queryByTestId('permission-guide-tile')).toBeNull()
    expect(screen.getByTestId('permission-guide-heading')).toHaveTextContent(/^Turn on Accessibility$/)
    expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('permission-guide-retry'))
    expect(await screen.findByTestId('permission-guide-tile')).toBeInTheDocument()
    expect(screen.queryByTestId('permission-guide-error')).toBeNull()
    expect(api.tile).toHaveBeenCalledTimes(2)
  })

  it('a failed read\'s "Ask the agent" hands its prompt to the main window and loads nothing here', async () => {
    const api = withGuide(null)
    renderWithProviders(<><PermissionGuideHardExit /><PermissionGuidePage /></>, { route: GUIDE })
    fireEvent.click(await screen.findByRole('button', { name: 'Ask the agent' }))
    expect(api.handoff).toHaveBeenCalledTimes(1)
    expect(api.handoff).toHaveBeenCalledWith([expect.stringContaining('Could not load the icon to drag')])
    // Spent here: the main window stages it.
    expect(consumeChatHandoff()).toBeNull()
    expect(screen.getByTestId('permission-guide-error')).toBeInTheDocument()
  })

  it('offers no hand-off while the gateway is unreachable', async () => {
    withGuide(null)
    setGatewayConnected(false)
    renderWithProviders(<PermissionGuidePage />, { route: GUIDE })
    expect(await screen.findByTestId('permission-guide-error')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Ask the agent' })).toBeNull()
    expect(screen.getByTestId('permission-guide-retry')).toBeInTheDocument()
  })

  it('reads nothing and shows no error without the guide\'s bridge', async () => {
    renderWithProviders(<PermissionGuidePage />)
    await Promise.resolve()
    expect(screen.queryByTestId('permission-guide-error')).toBeNull()
    expect(screen.queryByTestId('permission-guide-tile')).toBeNull()
  })
})

describe('guideGrantOf', () => {
  it('names the two grants and nothing else', () => {
    expect(guideGrantOf('accessibility')).toBe('accessibility')
    expect(guideGrantOf('screen_recording')).toBe('screen_recording')
    for (const word of [null, '', 'Accessibility', 'camera', 'screen-recording']) expect(guideGrantOf(word)).toBeNull()
  })
})

describe('the guide window\'s hard exit', () => {
  it('hands every prompt staged in this window to the main window, in order, and loads nothing', () => {
    const api = withGuide()
    renderWithProviders(<PermissionGuideHardExit />)
    handoffToChat(['first', 'second'])
    hardNavigate('/chat')
    expect(api.handoff).toHaveBeenCalledTimes(1)
    expect(api.handoff).toHaveBeenCalledWith(['first', 'second'])
    expect(consumeChatHandoff()).toBeNull()
  })

  it('sends nothing with nothing staged, and leaves the prompts staged without the bridge', () => {
    const api = withGuide()
    handOffToMainWindow()
    expect(api.handoff).not.toHaveBeenCalled()
    delete window.permissionGuideAPI
    handoffToChat('kept')
    handOffToMainWindow()
    expect(consumeChatHandoff()).toBe('kept')
  })

  it('a refused hand-off leaves the guide as it was', async () => {
    const api = withGuide()
    api.handoff.mockRejectedValueOnce(new Error('No handler registered for permission-guide:handoff'))
    handoffToChat('refused')
    handOffToMainWindow()
    await Promise.resolve()
    expect(api.handoff).toHaveBeenCalledWith(['refused'])
  })
})

describe('readGuideTile', () => {
  it('keeps a name and an image data URL only', async () => {
    withGuide({ name: 'Kiro Crew', icon: 'https://example.com/icon.png' })
    expect(await readGuideTile()).toEqual({ name: 'Kiro Crew', icon: '' })
    withGuide({ name: 'Kiro Crew', icon: ICON })
    expect(await readGuideTile()).toEqual({ name: 'Kiro Crew', icon: ICON })
  })

  it('rejects no name, an answer that is not a tile, a refusal and no bridge, so the page can say so', async () => {
    for (const answer of [{ name: '', icon: ICON }, { icon: ICON }]) {
      withGuide(answer)
      await expect(readGuideTile()).rejects.toThrow('answered no name')
    }
    for (const answer of ['Kiro Crew', null]) {
      withGuide(answer)
      await expect(readGuideTile()).rejects.toThrow('answered no tile')
    }
    const api = withGuide()
    api.tile.mockRejectedValue(new Error('refused'))
    await expect(readGuideTile()).rejects.toThrow('refused')
    delete window.permissionGuideAPI
    await expect(readGuideTile()).rejects.toThrow('not offered here')
  })
})
