import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { createElement } from 'react'
import { render, act, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { installFrameWindows } from './LinkPreviewFramesTestUtils'

const listApps = vi.fn()
vi.mock('../api/client', () => ({ api: { listApps: () => listApps() } }))

const APP = {
  name: 'cards-app',
  enabled: true,
  manifest: { contributes: { linkPreviews: [{ id: 'cards', entry: 'dist/lp.mjs', hosts: ['tickets.example.com'] }] } },
}
installFrameWindows()

function link() {
  const a = document.createElement('a')
  a.href = 'https://tickets.example.com/t/TK-1'
  a.textContent = 'TK-1'
  a.getBoundingClientRect = () => ({ left: 100, top: 50, width: 40, height: 16, right: 140, bottom: 66, x: 100, y: 50, toJSON() {} })
  const holder = document.createElement('div')
  holder.setAttribute('data-link-preview-scope', '')
  holder.append(a)
  document.body.append(holder)
  return a
}
const card = () => document.querySelector<HTMLElement>('[data-testid="link-preview-failed"]')
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

/** The first read fails; the read the card asks for stays open until the test answers it. */
function secondReadHeld() {
  let settle: (ok: boolean) => void = () => {}
  listApps.mockRejectedValueOnce(new Error('HTTP 500'))
  listApps.mockReturnValueOnce(new Promise((resolve, reject) => { settle = (ok) => (ok ? resolve([APP]) : reject(new Error('HTTP 500'))) }))
  return (ok: boolean) => settle(ok)
}

/** A chat link is hovered while the list is unreadable: the card says so and the list is asked for again. */
async function hoverWithUnreadableList() {
  const mod = await import('../linkPreview/LinkPreviewLayer')
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(createElement(QueryClientProvider, { client: qc }, createElement(mod.default)))
  await tick(50)
  expect(listApps).toHaveBeenCalledTimes(1)
  const a = link()
  fireEvent.pointerOver(a)
  await tick(400)
  expect(card()?.dataset.cause).toBe('unavailable')
  expect(listApps).toHaveBeenCalledTimes(2)
  return { mod, a }
}
async function leave(mod: { LEAVE_GRACE_MS: number }, a: HTMLElement) {
  fireEvent.pointerOut(a, { relatedTarget: document.body })
  await tick(mod.LEAVE_GRACE_MS * 3)
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { listApps.mockReset(); document.body.replaceChildren(); vi.useRealTimers() })

describe('LinkPreviewLayer: the "couldn\'t load" card for an unreadable app list', () => {
  it('is gone once the list it asked for again reads fine', async () => {
    const settle = secondReadHeld()
    await hoverWithUnreadableList()
    settle(true)
    await tick(50)
    expect(card()).toBeNull()
  })

  it('does not stay on screen after the pointer leaves the link', async () => {
    const settle = secondReadHeld()
    const { mod, a } = await hoverWithUnreadableList()
    settle(true)
    await tick(50)
    await leave(mod, a)
    expect(card()).toBeNull()
  })

  it('closes when the pointer leaves while the list is still being read again', async () => {
    secondReadHeld()
    const { mod, a } = await hoverWithUnreadableList()
    await leave(mod, a)
    expect(card()).toBeNull()
  })

  it('stays under the link while the list is read again, and when that read fails too, until the pointer leaves', async () => {
    const settle = secondReadHeld()
    const { mod, a } = await hoverWithUnreadableList()
    settle(false)
    await tick(50)
    expect(card()?.dataset.cause).toBe('unavailable')
    await leave(mod, a)
    expect(card()).toBeNull()
  })

  it('asks for the list again at most once per RETRY_AFTER_MS, also after a read that failed', async () => {
    const settle = secondReadHeld()
    listApps.mockRejectedValue(new Error('HTTP 500'))
    const { mod, a } = await hoverWithUnreadableList()
    settle(false)
    await tick(50)
    await leave(mod, a)
    fireEvent.pointerOver(a)
    await tick(400)
    expect(card()?.dataset.cause).toBe('unavailable')
    expect(listApps).toHaveBeenCalledTimes(2)
    await leave(mod, a)
    await tick(mod.RETRY_AFTER_MS)
    fireEvent.pointerOver(a)
    await tick(400)
    expect(listApps).toHaveBeenCalledTimes(3)
  })
})
