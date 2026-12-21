/**
 * What the submenu triggers hand their Radix primitive while offline.
 *
 * A native `disabled` is answered by the menu primitive with
 * `pointer-events-none` and removal from roving focus, so the row is skipped in
 * silence with its reason unreachable. These submenus must gate the way their
 * sibling rows do — aria-disabled and dimmed, with the flyout left openable so a
 * mid-browse disconnect cannot snatch it away — which is a claim about the PROPS
 * they pass, so the primitives are captured here rather than rendered.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import React from 'react'
import { render } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import en from '../i18n/locales/en.manual.json'

const seen = { sub: {} as Record<string, unknown>, trigger: {} as Record<string, unknown> }

function capture(prefix: string) {
  const Sub = (props: Record<string, unknown>) => {
    seen.sub = props
    return <div>{props.children as React.ReactNode}</div>
  }
  const Trigger = (props: Record<string, unknown>) => {
    seen.trigger = props
    return <div>{props.children as React.ReactNode}</div>
  }
  const Pass = ({ children }: { children?: React.ReactNode }) => <div>{children}</div>
  return {
    [`${prefix}Sub`]: Sub,
    [`${prefix}SubTrigger`]: Trigger,
    [`${prefix}SubContent`]: Pass,
    [`${prefix}Item`]: Pass,
  }
}

vi.mock('../components/ui/dropdown-menu', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ...capture('DropdownMenu'),
}))
vi.mock('../components/ui/context-menu', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ...capture('ContextMenu'),
}))

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: () => vi.fn().mockResolvedValue([]),
  }),
}))

import FolderMoveSubmenu from '../components/FolderMoveSubmenu'

function mount(connected: boolean | 'connecting') {
  const store = createTestStore()
  // Offline is an outage: the first socket has closed. The boot state reads as connecting.
  if (connected !== 'connecting') store.dispatch(connected ? sseConnected() : sseDisconnected())
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <Provider store={store}>
        <FolderMoveSubmenu folders={[]} onPick={() => {}} variant="dropdown" />
      </Provider>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  seen.sub = {}
  seen.trigger = {}
})

describe('the folder-move submenu trigger, while the first socket opens (#53269)', () => {
  it('keeps its name and says what the top bar says, while still refused', () => {
    mount('connecting')
    expect(seen.trigger['aria-disabled']).toBe(true)
    expect(seen.trigger['aria-label']).toBe('Move to folder')
    expect(seen.trigger.title).toBe(en.app.gateway_connecting)
  })
})

describe('the folder-move submenu trigger, offline', () => {
  it('passes NO native disabled, and leaves the flyout openable', () => {
    mount(false)
    expect(seen.trigger.disabled).toBeUndefined()
    expect(seen.trigger['aria-disabled']).toBe(true)
    expect(seen.trigger.title).toMatch(/Gateway offline/)
    expect(String(seen.trigger.className)).toContain('opacity-40')
    // Closing it mid-browse yanked the flyout from under the pointer, so the
    // container stays uncontrolled and the refusal lives on its items.
    expect(seen.sub.open).toBeUndefined()
  })

  it('carries the reason inside the flyout, where the rows are', () => {
    const { container } = mount(false)
    const reason = container.querySelector('[data-testid="folder-move-offline-reason"]')
    expect(reason).not.toBeNull()
    expect(reason!.textContent).toContain('move folders')
    expect(reason!.textContent).not.toContain('session changes')
    // LAST, like the top-level menu: above the destinations a reconnect unmounts
    // it and shifts every row up under a mid-aim pointer.
    const content = reason!.parentElement!
    expect(content.children.length).toBeGreaterThan(1)
    expect(content.lastElementChild).toBe(reason)
  })

  it('names the caller\u2019s own verb when one is supplied', () => {
    const store = createTestStore()
    store.dispatch(sseDisconnected())
    const { container } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Provider store={store}>
          <FolderMoveSubmenu folders={[]} onPick={() => {}} variant="dropdown" offlineVerb="move sessions" />
        </Provider>
      </QueryClientProvider>,
    )
    const reason = container.querySelector('[data-testid="folder-move-offline-reason"]')
    expect(reason!.textContent).toContain('move sessions')
  })

  it('leaves the flyout uncontrolled when connected \u2014 the control', () => {
    mount(true)
    expect(seen.trigger.disabled).toBeUndefined()
    expect(seen.trigger['aria-disabled']).toBe(false)
    expect(seen.sub.open).toBeUndefined()
  })
})
