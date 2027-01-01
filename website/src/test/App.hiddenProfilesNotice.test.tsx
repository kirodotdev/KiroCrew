/**
 * A sign-in made with a code can leave Kiro profiles out, and its own screen is gone
 * once it lands. So every window with a chat a person can sign in from shows the
 * number itself, and so does a page without a chat.
 */
import { act, fireEvent, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => ({
    colorTheme: 'kiro', theme: 'dark', mode: 'dark',
    onboarded: true, importOnboarded: true,
    themeBootReady: true, themeBootRead: true, themes: [], allThemes: [],
    markOnboarded: vi.fn(), markImportOnboarded: vi.fn(),
    setColorTheme: vi.fn(), setMode: vi.fn(),
  }),
  ThemeProvider: ({ children }: { children: ReactNode }) => children,
}))
vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="page" /> }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => <div data-testid="page" /> }))
vi.mock('../pages/ArtifactDetailPage', () => ({ default: () => <div data-testid="page" /> }))

import App from '../App'
import { setHiddenProfiles } from '../lib/hiddenProfilesNotice'
import { renderWithProviders } from './helpers'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

beforeEach(() => {
  localStorage.clear()
})

describe('the notice about hidden Kiro profiles', () => {
  it.each([
    ['the main window', '/chat'],
    ['a page without a chat', '/projects'],
    ['an embedded chat', '/embed/chat/chat-7?sid=chat-7'],
    ['a chat in its own window', '/popout/chat/chat-7?sid=chat-7'],
    ['an artifact in its own window', '/popout/artifact/artifact-7'],
    ['an app in its own window', '/popout/app/projects'],
  ])('shows in %s when a sign-in lands, until dismissed', async (_name, route) => {
    // The shell tells a pop-out from the document path it loaded at, not the router's.
    const original = window.location.pathname + window.location.search
    window.history.replaceState(null, '', route)
    onTestFinished(() => window.history.replaceState(null, '', original))
    // App pop-outs receive app-space routes from their /popout/app router basename.
    renderWithProviders(<App />, { route: route.replace(/^\/popout\/app(?=\/)/, '') })
    // The page mounts only once the route's lazy chunk has loaded.
    await screen.findByTestId('page', undefined, LAZY_ROUTE_CHUNK)
    expect(screen.queryByTestId('hidden-profiles-notice')).not.toBeInTheDocument()

    act(() => setHiddenProfiles(2))
    const notice = screen.getByTestId('hidden-profiles-notice')
    expect(notice).toHaveTextContent('2')

    fireEvent.click(within(notice).getByRole('button', { name: /dismiss/i }))
    expect(screen.queryByTestId('hidden-profiles-notice')).not.toBeInTheDocument()
  })
})
