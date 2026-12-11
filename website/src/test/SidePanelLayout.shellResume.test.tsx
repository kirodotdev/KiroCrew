/**
 * A pane that refuses a leave so it can ask in the app's own dialog calls its
 * `proceed` once the person confirms. For a leave the layout owns (a rail tab,
 * the mobile back bar) the layout hands the pane that `proceed`. For a leave the
 * app shell owns (a sidebar row, a command-palette navigation) the shell's
 * channel hands the layout's guard a `resume`, and the layout passes it on to
 * the panes, so a confirmed Discard lands where the person clicked.
 *
 * What these pin, through the real layout inside the real provider, asked the way
 * an exit asks (`useMayLeaveForNavigation`):
 *  - the exit's continuation runs once, and only after the pane proceeds;
 *  - a second pane guard still gets its own question first;
 *  - a guard registered with the shell outside the layout can still refuse;
 *  - an exit that passes no continuation hands the pane no `proceed`, and a
 *    guard that answers at once decides the exit by itself.
 */
import React from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, cleanup, fireEvent, act } from '@testing-library/react'
import { MemoryRouter, Routes, Route, useLocation, useNavigate } from 'react-router-dom'
import SidePanelLayout, { useSidePanelLeaveGuard, type SidePanelLeaveGuard, type SidePanelTab } from '../components/SidePanelLayout'
import {
  NavigationLeaveGuardProvider,
  useMayLeaveForNavigation,
  useRegisterNavigationLeaveGuard,
  type NavigationLeaveGuard,
} from '../components/NavigationLeaveGuard'

vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

const TABS: SidePanelTab[] = [
  { key: 'drafts', label: 'Drafts', icon: null },
  { key: 'other', label: 'Other', icon: null },
]

type Proceed = (() => void) | undefined

/** A pane guard that refuses and keeps the `proceed` it was handed, the way a
 *  pane raising its own dialog does. */
function holdingGuard(held: Proceed[]): SidePanelLeaveGuard {
  return vi.fn((proceed?: () => void) => { held.push(proceed); return false })
}

function Pane({ guard }: { guard: SidePanelLeaveGuard }) {
  useSidePanelLeaveGuard(guard)
  return null
}

function OutsideGuard({ guard }: { guard: NavigationLeaveGuard }) {
  useRegisterNavigationLeaveGuard(guard)
  return null
}

/** The app shell's sidebar row, reduced to what it does: ask with the click's own
 *  continuation, and run it when the ask answers true. */
function SidebarRow({ withResume, onGo }: { withResume: boolean; onGo: () => void }) {
  const navigate = useNavigate()
  const mayLeave = useMayLeaveForNavigation()
  const go = () => { onGo(); navigate('/schedule') }
  return (
    <button onClick={() => {
      if (withResume ? !mayLeave(go) : !mayLeave()) return
      go()
    }}>{withResume ? 'Schedule' : 'Schedule without continuation'}</button>
  )
}

function LocationProbe() {
  const loc = useLocation()
  return <div data-testid="loc">{loc.pathname + loc.search}</div>
}

function renderApp(panes: React.ReactNode, outside?: NavigationLeaveGuard) {
  const onGo = vi.fn()
  render(
    <NavigationLeaveGuardProvider>
      <MemoryRouter initialEntries={['/capabilities']}>
        <SidebarRow withResume onGo={onGo} />
        <SidebarRow withResume={false} onGo={onGo} />
        <Routes>
          <Route
            path="/capabilities"
            element={
              <SidePanelLayout title="Capabilities" tabs={TABS}>
                {tab => (tab === 'drafts' ? panes : <div data-testid="plain">{tab}</div>)}
              </SidePanelLayout>
            }
          />
          <Route path="/schedule" element={<div data-testid="page">schedule</div>} />
        </Routes>
        {outside && <OutsideGuard guard={outside} />}
        <LocationProbe />
      </MemoryRouter>
    </NavigationLeaveGuardProvider>,
  )
  return { onGo }
}

const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const loc = () => screen.getByTestId('loc').textContent
const proceedOf = (held: Proceed[], at: number) => () => act(() => { held[at]?.() })

describe('a pane finishing a leave the app shell owns', () => {
  beforeEach(() => { sessionStorage.clear() })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  it('runs the exit continuation once, and only after the pane proceeds', () => {
    const held: Proceed[] = []
    const { onGo } = renderApp(<Pane guard={holdingGuard(held)} />)
    click('Schedule')
    expect(held).toHaveLength(1)
    expect(typeof held[0]).toBe('function')
    expect(onGo).not.toHaveBeenCalled()
    expect(loc()).toBe('/capabilities')
    proceedOf(held, 0)()
    expect(onGo).toHaveBeenCalledTimes(1)
    expect(loc()).toBe('/schedule')
    expect(screen.getByTestId('page').textContent).toBe('schedule')
  })

  it('asks the second pane guard before it runs the continuation', () => {
    const firstHeld: Proceed[] = []
    const secondHeld: Proceed[] = []
    const first = holdingGuard(firstHeld)
    const second = holdingGuard(secondHeld)
    const { onGo } = renderApp(<><Pane guard={first} /><Pane guard={second} /></>)
    click('Schedule')
    expect(first).toHaveBeenCalledTimes(1)
    expect(second).not.toHaveBeenCalled()
    expect(typeof firstHeld[0]).toBe('function')
    proceedOf(firstHeld, 0)()
    expect(second).toHaveBeenCalledTimes(1)
    expect(onGo).not.toHaveBeenCalled()
    expect(loc()).toBe('/capabilities')
    expect(typeof secondHeld[0]).toBe('function')
    proceedOf(secondHeld, 0)()
    expect(onGo).toHaveBeenCalledTimes(1)
    expect(loc()).toBe('/schedule')
  })

  it('keeps a shell guard outside the layout able to refuse after the pane proceeds', () => {
    const held: Proceed[] = []
    const outside = vi.fn((resume?: () => void) => { void resume; return false })
    const { onGo } = renderApp(<Pane guard={holdingGuard(held)} />, outside)
    click('Schedule')
    expect(outside).not.toHaveBeenCalled()
    expect(typeof held[0]).toBe('function')
    proceedOf(held, 0)()
    expect(outside).toHaveBeenCalledTimes(1)
    expect(onGo).not.toHaveBeenCalled()
    expect(loc()).toBe('/capabilities')
  })

  it('control: an exit with no continuation hands the pane no proceed', () => {
    const held: Proceed[] = []
    const { onGo } = renderApp(<Pane guard={holdingGuard(held)} />)
    click('Schedule without continuation')
    expect(held).toEqual([undefined])
    expect(onGo).not.toHaveBeenCalled()
    expect(loc()).toBe('/capabilities')
  })

  it('control: a guard that allows at once lets the exit run its own continuation once', () => {
    const allow = vi.fn(() => true)
    const { onGo } = renderApp(<Pane guard={allow} />)
    click('Schedule')
    expect(allow).toHaveBeenCalledTimes(1)
    expect(onGo).toHaveBeenCalledTimes(1)
    expect(loc()).toBe('/schedule')
  })

  it('control: a guard that refuses without a dialog keeps the page and never runs the continuation', () => {
    const refuse = vi.fn(() => false)
    const { onGo } = renderApp(<Pane guard={refuse} />)
    click('Schedule')
    expect(refuse).toHaveBeenCalledTimes(1)
    expect(onGo).not.toHaveBeenCalled()
    expect(loc()).toBe('/capabilities')
  })
})
