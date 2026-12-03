/**
 * Menus, popovers and app overlays that answer Escape from their own listener
 * answer it through the Escape stack (issue #25202).
 *
 * Each used to close from its own page-wide listener: the companion and mochi
 * context menus on window CAPTURE (ahead of the stack, so one Escape closed
 * the menu AND the layer under it), the Dev Fleet row menu, the mochi slot
 * popover and the connections warning bubble on document BUBBLE, and the
 * breathing exercise on window BUBBLE (behind the stack, so a lower layer took
 * the press and the surface stayed open). Now each is the newest layer: one
 * Escape closes only it, and the next one reaches the layer below.
 * The companion gallery's PetDex import dialog has its case beside the bridge
 * mocks it needs (CrewCompanionGallery.coverage.test.tsx), and the Dev Fleet
 * row menu has its own inside the app's directory, which its UI boundary
 * requires (apps/dev-fleet/DevFleetPageMenus.escapeStack.test.tsx).
 */
import { useState, type ReactNode } from 'react'
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { ContextMenu, type ContextMenuEntry } from '../apps/crew-companion/ContextMenu'
import { ContextMenu as MochiContextMenu } from '../apps/mochi/src/renderer/ContextMenu'
import { PackEditor } from '../apps/mochi/src/renderer/PackEditor'
import { PrerequisiteTip } from '../pages/connections/ConnectionsPageCard'
import BreathingOverlay from '../apps/crew-companion/BreathingOverlay'

vi.mock('../apps/mochi/src/mochiApi', () => ({ api: {} }))

/** A lower layer, as the sidebar flyout or a list menu registers one. It is
 *  rendered before the surface, so it registers first, as a layer open
 *  before the surface. */
function Below({ log, priority }: { log: string[]; priority: number }) {
  useEscapeLayer(true, () => { log.push('below'); return 'take' }, priority)
  return null
}

const LOWER = [
  { name: 'flyout', priority: ESCAPE_PRIORITY.flyout },
  { name: 'list menu', priority: ESCAPE_PRIORITY.menu },
]

const press = (target: Element = document.activeElement ?? document.body) =>
  act(async () => { fireEvent.keyDown(target, { key: 'Escape' }) })

const items: ContextMenuEntry[] = [{ label: 'Change avatar', action: 'gallery' }]

/** Mounts `surface(close)` over a lower layer until the surface closes. */
function Host({ log, priority, surface }: {
  log: string[]
  priority: number
  surface: (close: () => void) => ReactNode
}) {
  const [open, setOpen] = useState(true)
  return <><Below log={log} priority={priority} />{open && surface(() => { log.push('top'); setOpen(false) })}</>
}

const SURFACES: { name: string; surface: (close: () => void) => ReactNode; isOpen: () => boolean }[] = [
  {
    name: 'companion context menu',
    surface: close => <ContextMenu x={10} y={10} items={items} onAction={() => {}} onClose={close} />,
    isOpen: () => screen.queryByRole('menu') != null,
  },
  {
    name: 'mochi context menu',
    surface: close => <MochiContextMenu x={10} y={10} items={items} onAction={() => {}} onClose={close} />,
    isOpen: () => screen.queryByRole('menu') != null,
  },
  {
    name: 'breathing exercise',
    surface: close => <BreathingOverlay onDone={() => {}} onEnd={close} />,
    isOpen: () => screen.queryByRole('dialog') != null,
  },
]

describe('one Escape closes only the top menu or overlay', () => {
  for (const { name, surface, isOpen } of SURFACES) {
    it.each(LOWER)(`the ${name} closes first, then the $name below hears Escape`, async ({ priority }) => {
      const log: string[] = []
      render(<Host log={log} priority={priority} surface={surface} />)
      expect(isOpen()).toBe(true)

      await press()
      expect(log).toEqual(['top'])
      expect(isOpen()).toBe(false)

      await press()
      expect(log).toEqual(['top', 'below'])
    })
  }

  it.each(LOWER)('the mochi slot popover closes first, then the $name below hears Escape', async ({ priority }) => {
    const log: string[] = []
    render(<><Below log={log} priority={priority} /><PackEditor onSave={() => {}} onCancel={() => {}} /></>)
    fireEvent.click(await screen.findByRole('button', { name: 'Idle' }))
    expect(screen.getByRole('menu')).toBeInTheDocument()

    await press()
    expect(screen.queryByRole('menu')).toBeNull()
    expect(log).toEqual([])

    await press()
    expect(log).toEqual(['below'])
  })

  it.each(LOWER)('the connections warning bubble closes first, then the $name below hears Escape', async ({ priority }) => {
    const log: string[] = []
    render(<><Below log={log} priority={priority} /><PrerequisiteTip label="Before you connect" heading="Before you connect" text="Turn on the API first." /></>)
    fireEvent.click(screen.getByRole('button', { name: 'Before you connect' }))
    expect(screen.getByRole('tooltip')).toBeInTheDocument()

    await press()
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(log).toEqual([])

    await press()
    expect(log).toEqual(['below'])
  })
})
