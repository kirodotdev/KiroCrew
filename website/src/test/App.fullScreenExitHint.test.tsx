/**
 * The Windows and Linux fullscreen hint is about the window, so it stays on
 * screen while a Remote Crew tab hides the local pane, and every other shell
 * notice stays hidden with that pane.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen } from '@testing-library/react'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))

import { renderWithProviders } from './helpers'
import App from '../App'
import { setActiveId } from '../store/instancesSlice'
import { setAgentSwitchNotice } from '../store/chatSlice'
import { i18nT } from '../i18n/t'

// The local pane hides with `display: none`, so a notice inside it is off screen.
const noticesOnScreen = () =>
  screen.queryAllByTestId('agent-switch-notice').filter(el => el.closest('[style*="display: none"]') === null)

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('mc-onboarded', '1')
  localStorage.setItem('mc-import-onboarded', '1')
})

describe('App – the fullscreen hint over a Remote Crew tab', () => {
  it('shows the hint once while a Remote Crew tab is active, and once again on Local', async () => {
    const { store } = renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    act(() => { store.dispatch(setActiveId('cd-1')) })
    act(() => { store.dispatch(setAgentSwitchNotice(i18nT('app.fullscreen_exit_hint'))) })
    expect(noticesOnScreen()).toHaveLength(1)
    expect(noticesOnScreen()[0]).toHaveTextContent(i18nT('app.fullscreen_exit_hint'))
    act(() => { store.dispatch(setActiveId(null)) })
    expect(noticesOnScreen()).toHaveLength(1)
    expect(noticesOnScreen()[0]).toHaveTextContent(i18nT('app.fullscreen_exit_hint'))
  })

  it('keeps any other notice with the hidden local pane', async () => {
    const { store } = renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    act(() => { store.dispatch(setActiveId('cd-1')) })
    act(() => { store.dispatch(setAgentSwitchNotice('Switched to the reviewer')) })
    expect(screen.getAllByTestId('agent-switch-notice')).toHaveLength(1)
    expect(noticesOnScreen()).toHaveLength(0)
  })
})
