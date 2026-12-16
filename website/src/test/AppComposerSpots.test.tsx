/**
 * `useComposerSpots` and the region the docked composer draws it in
 * (`components/chat-input/AppComposerSpots`), against the real `ChatInput`: which
 * app gets which box, what each entry reports, and what the host does to each box.
 *
 * A probe stands in for a startup component: it sits under the same
 * `ComposerSpotCallerContext` `StartupModules` publishes and portals one button into
 * each box it is handed, as an app would.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import ChatInput from '../components/ChatInput'
import AppComposerSpots from '../components/chat-input/AppComposerSpots'
import {
  ComposerSpotCallerContext,
  useComposerSpots,
  type ComposerSpot,
} from '../app-sdk/composerSpots'
import { renderWithProviders } from './helpers'
import { clickOptimize } from './optimizeRow'

vi.mock('../api/client', () => ({ api: {} }))

const mobile = vi.hoisted(() => ({ on: false }))
vi.mock('../hooks/useIsMobile', async (orig) => ({
  ...(await orig<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => mobile.on,
}))

const spots = new Map<string, readonly ComposerSpot[]>()
const appKeys = vi.fn()

function Probe({ name, children }: { name: string; children?: ReactNode }) {
  const seen = useComposerSpots()
  spots.set(name, seen)
  return (
    <>
      {seen.map((spot, i) => spot.box && createPortal(
        children ?? (
          <button type="button" data-testid={`${name}-control`} onKeyDown={e => appKeys(name, e.key)}>
            {name}
          </button>
        ),
        spot.box,
        `${name}-${i}`,
      ))}
    </>
  )
}

function StartupApp({ name, children }: { name: string; children?: ReactNode }) {
  return (
    <ComposerSpotCallerContext.Provider value={{ name, displayName: `${name} app` }}>
      <Probe name={name}>{children}</Probe>
    </ComposerSpotCallerContext.Provider>
  )
}

type ChatProps = Partial<Parameters<typeof ChatInput>[0]>

function Dock({ apps = [], sessionKey = 'chat-1', initial = '', chat = {}, spotsOn = true }: {
  apps?: readonly (string | { name: string; children: ReactNode })[]
  sessionKey?: string
  initial?: string
  chat?: ChatProps
  spotsOn?: boolean
}) {
  const [value, setValue] = useState(initial)
  return (
    <>
      {apps.map(app => typeof app === 'string'
        ? <StartupApp key={app} name={app} />
        : <StartupApp key={app.name} name={app.name}>{app.children}</StartupApp>)}
      <ChatInput
        value={value}
        onChange={setValue}
        onSend={() => setValue('')}
        connected
        appSpots={spotsOn ? state => <AppComposerSpots sessionKey={sessionKey} {...state} /> : undefined}
        {...chat}
      />
    </>
  )
}

/** Commits, then the store's one decision per commit (a microtask). */
async function settle() {
  await act(async () => { await Promise.resolve() })
}

async function renderDock(props: Parameters<typeof Dock>[0] = {}) {
  const view = renderWithProviders(<Dock {...props} />)
  await settle()
  return view
}

function spotOf(name: string): ComposerSpot {
  const seen = spots.get(name)
  expect(seen).toHaveLength(1)
  return seen![0]
}

function boxOrder(): (string | null)[] {
  return [...screen.getByTestId('composer-app-spots').querySelectorAll('[data-app-spot]')]
    .map(el => el.getAttribute('data-app-spot'))
}

/** `useId` counts across renders in one process, so two renders differ only there. */
function withoutReactIds(html: string): string {
  return html.replace(/:r[0-9a-z]+:/g, ':id:')
}

function editor(): HTMLTextAreaElement {
  return screen.getByLabelText('Message input') as HTMLTextAreaElement
}

beforeEach(() => {
  spots.clear()
  appKeys.mockReset()
  mobile.on = false
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('the composer with no app calling the hook', () => {
  it('renders the same HTML as a composer given no region at all', async () => {
    const without = await renderDock({ spotsOn: false })
    const before = without.container.innerHTML
    without.unmount()

    const withRegion = await renderDock()

    expect(screen.queryByTestId('composer-app-spots')).toBeNull()
    expect(withoutReactIds(withRegion.container.innerHTML)).toBe(withoutReactIds(before))
  })
})

describe('which box an app gets', () => {
  it('gives one calling app one box at the end of the send cluster', async () => {
    await renderDock({ apps: ['alpha'] })

    const box = spotOf('alpha').box!
    const cluster = screen.getByRole('button', { name: 'Send' }).parentElement!
    expect(cluster.lastElementChild).toBe(screen.getByTestId('composer-app-spots'))
    expect(box.closest('[data-app-spot]')).toHaveAttribute('data-app-spot', 'alpha')
    expect(box).toContainElement(screen.getByTestId('alpha-control'))
  })

  it('never hands an app a box another app holds', async () => {
    await renderDock({ apps: ['alpha', 'beta'] })

    const alpha = spotOf('alpha').box!
    const beta = spotOf('beta').box!
    expect(alpha).not.toBe(beta)
    expect(alpha.closest('[data-app-spot]')).toHaveAttribute('data-app-spot', 'alpha')
    expect(beta.closest('[data-app-spot]')).toHaveAttribute('data-app-spot', 'beta')
  })

  it('drops a third app that calls later, even when its name sorts first, and the first two keep their boxes', async () => {
    const view = await renderDock({ apps: ['beta', 'gamma'] })
    const betaBox = spotOf('beta').box
    const gammaBox = spotOf('gamma').box

    view.rerender(<Dock apps={['beta', 'gamma', 'aardvark']} />)
    await settle()

    expect(spotOf('aardvark')).toMatchObject({ box: null, dropped: 'cap' })
    expect(spotOf('beta').box).toBe(betaBox)
    expect(spotOf('gamma').box).toBe(gammaBox)
    expect(spotOf('beta').dropped).toBeUndefined()
  })

  it('orders apps that first call in the same commit by name', async () => {
    await renderDock({ apps: ['zeta', 'beta', 'alpha'] })

    expect(boxOrder()).toEqual(['alpha', 'beta'])
    expect(spotOf('zeta')).toMatchObject({ box: null, dropped: 'cap' })
  })
})

describe('what an entry reports', () => {
  it('follows the session the composer shows', async () => {
    const view = await renderDock({ apps: ['alpha'], sessionKey: 'chat-1' })
    expect(spotOf('alpha').sessionKey).toBe('chat-1')

    view.rerender(<Dock apps={['alpha']} sessionKey="chat-2" />)
    await settle()

    expect(spotOf('alpha').sessionKey).toBe('chat-2')
  })

  it('turns empty false after one typed character and true again after a send', async () => {
    await renderDock({ apps: ['alpha'] })
    expect(spotOf('alpha').empty).toBe(true)

    fireEvent.change(editor(), { target: { value: 'h' } })
    await settle()
    expect(spotOf('alpha').empty).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await settle()
    expect(spotOf('alpha').empty).toBe(true)
  })

  it('keeps empty false while an IME composition is open in the editor', async () => {
    await renderDock({ apps: ['alpha'] })

    fireEvent.compositionStart(editor())
    await settle()
    expect(spotOf('alpha').empty).toBe(false)

    fireEvent.compositionEnd(editor())
    await settle()
    expect(spotOf('alpha').empty).toBe(true)
  })

  it.each<[string, ChatProps, string]>([
    ['send', {}, ''],
    ['Resume', { continuable: true, onContinue: () => {} }, ''],
    ['Stop', { isRunning: true, onStop: () => {} }, ''],
    ['steer', { isRunning: true, onStop: () => {}, canSteer: true, onSteer: () => {} }, 'more'],
  ])('reports canSend true while the send slot holds %s', async (_slot, chat, initial) => {
    await renderDock({ apps: ['alpha'], chat, initial })

    expect(spotOf('alpha').canSend).toBe(true)
  })

  it('reports canSend false while a terminal command is in the composer', async () => {
    await renderDock({ apps: ['alpha'], initial: '! pwd', chat: { terminalCommands: 'local' } })

    expect(spotOf('alpha').canSend).toBe(false)
  })

  it('reports canSend false while another tab holds the typing lock', async () => {
    await renderDock({ apps: ['alpha'], chat: { typingLock: { holderName: 'Alice' } } })

    expect(spotOf('alpha').canSend).toBe(false)
  })
})

describe('where the hook answers nothing', () => {
  it('returns an empty list outside a startup component', async () => {
    function Outside() {
      spots.set('outside', useComposerSpots())
      return null
    }
    renderWithProviders(<><Outside /><Dock /></>)
    await settle()

    expect(spots.get('outside')).toEqual([])
  })

  it('returns an empty list with no docked composer on screen', async () => {
    renderWithProviders(<StartupApp name="alpha" />)
    await settle()

    expect(spots.get('alpha')).toEqual([])
  })

  it('returns an empty list for a composer with no session yet', async () => {
    await renderDock({ apps: ['alpha'], sessionKey: '' })

    expect(spots.get('alpha')).toEqual([])
  })

  it('returns an empty list on the phone layout', async () => {
    mobile.on = true
    await renderDock({ apps: ['alpha'] })

    expect(spots.get('alpha')).toEqual([])
    expect(screen.queryByTestId('composer-app-spots')).toBeNull()
  })
})

describe('what the host does to each box', () => {
  it('clips what the app draws, a position: fixed layer and oversized content included', async () => {
    await renderDock({
      apps: [{ name: 'alpha', children: <div data-testid="alpha-overlay" style={{ position: 'fixed', inset: 0, width: 4000 }} /> }],
    })

    const box = spotOf('alpha').box!
    expect(box.style.overflow).toBe('hidden')
    expect(box.style.contain).toContain('paint')
    expect(box.style.contain).toContain('layout')
    expect(box).toContainElement(screen.getByTestId('alpha-overlay'))
  })

  it('is at most 32px wide and named for the app', async () => {
    await renderDock({ apps: ['alpha'] })

    const box = spotOf('alpha').box!
    expect(box.style.maxWidth).toBe('32px')
    expect(box.style.width).toBe('32px')
    expect(screen.getByRole('group', { name: 'alpha app controls' })).toContainElement(box)
  })

  it('shows the app name on hover', async () => {
    await renderDock({ apps: ['alpha'] })
    const group = screen.getByRole('group', { name: 'alpha app controls' })
    expect(screen.queryByTestId('composer-app-spot-name')).toBeNull()

    fireEvent.mouseEnter(group)

    expect(screen.getByTestId('composer-app-spot-name')).toHaveTextContent('alpha app')
    fireEvent.mouseLeave(group)
    expect(screen.queryByTestId('composer-app-spot-name')).toBeNull()
  })

  it('shows the app name while its control has focus', async () => {
    await renderDock({ apps: ['alpha'] })

    act(() => { screen.getByTestId('alpha-control').focus() })

    expect(screen.getByTestId('composer-app-spot-name')).toHaveTextContent('alpha app')
  })

  it("delivers a key to the app's own handler and never to the editor or the composer's handlers", async () => {
    const onSend = vi.fn()
    await renderDock({ apps: ['alpha'], initial: 'draft', chat: { onSend } })
    const outside = vi.fn()
    document.addEventListener('keydown', outside)

    fireEvent.keyDown(screen.getByTestId('alpha-control'), { key: 'Enter' })
    document.removeEventListener('keydown', outside)

    expect(appKeys).toHaveBeenCalledWith('alpha', 'Enter')
    expect(outside).not.toHaveBeenCalled()
    expect(onSend).not.toHaveBeenCalled()
    expect(editor().value).toBe('draft')
  })

  it("delivers Escape to the app while the prompt optimizer is running", async () => {
    const signals: AbortSignal[] = []
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.includes('/api/optimizer/optimize')) {
        const signal = init?.signal
        if (signal) signals.push(signal)
        return new Promise((_resolve, reject) => {
          signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
        })
      }
      return Promise.resolve({ ok: true, json: async () => [] })
    }))
    await renderDock({ apps: ['alpha'], initial: 'draft' })
    clickOptimize()
    await screen.findByRole('button', { name: 'Cancel optimizing' })
    const control = screen.getByTestId('alpha-control')
    act(() => { control.focus() })

    fireEvent.keyDown(control, { key: 'Escape' })

    expect(appKeys).toHaveBeenCalledWith('alpha', 'Escape')
    expect(signals).toHaveLength(1)
    expect(signals[0].aborted).toBe(false)
    expect(screen.getByRole('button', { name: 'Cancel optimizing' })).toBeInTheDocument()
    expect(document.activeElement).toBe(control)
  })
})

describe('focus after an app control acts', () => {
  function SelfRemoving() {
    const [shown, setShown] = useState(true)
    return shown ? <button type="button" data-testid="once" onClick={() => setShown(false)}>once</button> : null
  }

  it('goes back to the editor when the editor had it before', async () => {
    await renderDock({ apps: [{ name: 'alpha', children: <SelfRemoving /> }] })
    act(() => { editor().focus() })
    const control = screen.getByTestId('once')

    fireEvent.pointerDown(control)
    act(() => { control.focus() })
    fireEvent.click(control)

    await waitFor(() => expect(document.activeElement).toBe(editor()))
  })

  it('stays off the editor when the editor did not have it', async () => {
    await renderDock({ apps: [{ name: 'alpha', children: <SelfRemoving /> }] })
    const control = screen.getByTestId('once')

    fireEvent.pointerDown(control)
    act(() => { control.focus() })
    fireEvent.click(control)
    await act(async () => { await new Promise(requestAnimationFrame) })

    expect(document.activeElement).not.toBe(editor())
  })
})
