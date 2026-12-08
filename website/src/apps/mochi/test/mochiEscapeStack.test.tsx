/**
 * Mochi's desktop windows answer Escape through core's Escape stack
 * (hooks/useEscapeLayer.ts, issue #25202), so one press closes only the top
 * layer.
 *
 * Before, each kept its own page-wide listener: the context menu on window
 * capture (it never consumed the press), the pack editor's slot popover on
 * document bubble, and the watch panel on window bubble. So one Escape over
 * the chat's context menu closed the menu AND the watch panel beside it, and a
 * stack layer under the slot popover took the press while the popover stayed.
 */
import { useState, type ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'

import { ESCAPE_PRIORITY, useEscapeLayer } from '../../../hooks/useEscapeLayer'
import { slotLabel } from '../i18nKeys'
import { REQUIRED_STATES } from '../src/shared/appearanceTypes'

vi.mock('../src/mochiApi', () => ({
  api: {
    getWatchlist: async () => [],
    onWatchlistChanged: () => () => {},
  },
}))

// The slot previews draw on a canvas, which jsdom does not provide.
vi.mock('../src/renderer/SpriteRenderer', () => ({ SpriteRenderer: () => null }))

const { ContextMenu } = await import('../src/renderer/ContextMenu')
const { PackEditor } = await import('../src/renderer/PackEditor')
const { WatchlistPanel } = await import('../src/renderer/WatchlistPanel')

const ITEMS = [{ action: 'a', label: 'Alpha' }, { action: 'b', label: 'Beta' }]

/** A lower layer, as a flyout or another surface under the menu registers one. */
function Below({ log, priority }: { log: string[]; priority: number }) {
  useEscapeLayer(true, () => { log.push('below'); return 'take' }, priority)
  return null
}

/** The menu unmounts on close, as ChatPanel and PetContextMenu render it. */
function MenuHost({ log, children }: { log: string[]; children?: ReactNode }) {
  const [open, setOpen] = useState(true)
  return (
    <>
      {children}
      {open && <ContextMenu x={0} y={0} items={ITEMS} onAction={() => {}} onClose={() => { log.push('menu'); setOpen(false) }} />}
    </>
  )
}

async function pressEscape() {
  await act(async () => { fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' }) })
}

/** The menu arms its outside-click and blur listeners after 50 ms; step fake
 *  timers past it so the old window listener, armed on the same timer, would
 *  hear the press. */
async function settle() {
  await act(async () => { await vi.advanceTimersByTimeAsync(60) })
}

afterEach(() => { vi.useRealTimers() })

describe('mochi windows on the Escape stack (#25202)', () => {
  it('closes the chat context menu first and leaves the watch panel beside it open', async () => {
    vi.useFakeTimers()
    const log: string[] = []
    render(
      <MenuHost log={log}>
        <WatchlistPanel visible onClose={() => log.push('watch')} petName="Mochi" />
      </MenuHost>,
    )
    await settle()
    await pressEscape()
    expect(screen.queryByRole('menu')).toBeNull()
    expect(log).toEqual(['menu'])

    await pressEscape()
    expect(log).toEqual(['menu', 'watch'])
  })

  it('closes the context menu before a flyout layer under it', async () => {
    vi.useFakeTimers()
    const log: string[] = []
    render(<MenuHost log={log}><Below log={log} priority={ESCAPE_PRIORITY.flyout} /></MenuHost>)
    await settle()
    await pressEscape()
    expect(log).toEqual(['menu'])

    await pressEscape()
    expect(log).toEqual(['menu', 'below'])
  })

  it('closes the pack editor slot popover before a layer under it', async () => {
    const log: string[] = []
    render(
      <>
        <Below log={log} priority={ESCAPE_PRIORITY.flyout} />
        <PackEditor onSave={() => {}} onCancel={() => {}} />
      </>,
    )
    const key = REQUIRED_STATES[0]
    const slot = screen.getByRole('button', { name: slotLabel(key) })
    slot.focus()
    fireEvent.click(slot)
    expect(screen.getByRole('menu', { name: slotLabel(key) })).toBeTruthy()

    await pressEscape()
    expect(screen.queryByRole('menu')).toBeNull()
    expect(slot).toHaveFocus()
    expect(log).toEqual([])

    await pressEscape()
    expect(log).toEqual(['below'])
  })
})
