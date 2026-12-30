/**
 * The desktop agent panel (`/desktop-agent`) and `open_in_app`: while the panel
 * is mounted, a `desktop_agent_open` frame goes to the app's bridge and the
 * gateway gets the answer, and the panel draws nothing for it. The fakes and
 * helpers are `src/test/desktopAgentPageSetup.tsx`'s; the hook itself is
 * `useDesktopAgentOpen.test.ts`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, waitFor } from '@testing-library/react'
import { api } from '../../api/client'
import { handleDesktopAgentOpenFrame } from '../../hooks/useWebSocket'
import { bridge, endDesktopAgentPageCase, mount, panel, ready, resetDesktopAgentPageCase, state } from '../../test/desktopAgentPageSetup'

const FRAME = { id: 'open-1', route: '/chat?sid=fix-login', expires_at: 4_102_444_800_000 }

/** What the panel draws: each element, its test id, and the text. The mark's
 *  own breathing (an inline style) is left out. */
const drawn = () => ({
  elements: [...panel().querySelectorAll('*')].map(el => `${el.tagName}:${el.getAttribute('data-testid') ?? ''}`),
  text: panel().textContent,
})

beforeEach(() => {
  resetDesktopAgentPageCase()
})

afterEach(() => {
  endDesktopAgentPageCase()
})

describe('desktop agent panel: open_in_app', () => {
  it('opens through the bridge, answers the gateway and draws nothing', async () => {
    const opened = vi.spyOn(api, 'desktopAgentOpened').mockResolvedValue({ ok: true })
    mount(state('idle'))
    await ready()
    const before = drawn()

    act(() => handleDesktopAgentOpenFrame(FRAME))

    await waitFor(() => expect(opened).toHaveBeenCalledWith('open-1', true))
    expect(bridge.openInApp).toHaveBeenCalledTimes(1)
    expect(bridge.openInApp).toHaveBeenCalledWith({ id: 'open-1', route: '/chat?sid=fix-login', expiresAt: FRAME.expires_at })
    expect(drawn()).toEqual(before)
  })

  it('takes no frame once the panel is gone', async () => {
    const opened = vi.spyOn(api, 'desktopAgentOpened').mockResolvedValue({ ok: true })
    const { unmount } = mount(state('idle'))
    await ready()
    unmount()

    act(() => handleDesktopAgentOpenFrame(FRAME))

    await Promise.resolve()
    expect(bridge.openInApp).not.toHaveBeenCalled()
    expect(opened).not.toHaveBeenCalled()
  })
})
