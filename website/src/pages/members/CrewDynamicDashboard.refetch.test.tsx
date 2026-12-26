import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'

/**
 * A GAP RECOVERY IS A ROUND TRIP, and the frame under it can be replaced while it is
 * open: the ordinary dashboard read remounts the document when the package changes.
 *
 * Posting a late answer into the document that replaced the asker hands it values
 * computed for a page it is not -- and the reply looks current to that bootstrap, which
 * sees only that the generation differs and accepts it. So the asking window and the
 * package it asked for are captured when the request goes out and compared on delivery.
 */

const memberDashboard = vi.fn()
const memberDashboardRefetch = vi.fn()

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  return {
    ...actual,
    api: {
      memberDashboard: (...a: unknown[]) => memberDashboard(...a),
      memberDashboardRefetch: (...a: unknown[]) => memberDashboardRefetch(...a),
    },
  }
})

vi.mock('../../hooks/websocket/dashboardFields', () => ({
  subscribeDashboardFields: () => () => {},
}))

// The mint state machine owns its own tests, and it is a round trip this one does not
// need: a stable document url is all the frame wants here.
vi.mock('../../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (srcdoc: string | null) => ({
    url: srcdoc ? 'https://localhost/sandbox/doc' : null,
    failed: false,
    pending: false,
    stalled: false,
    retry: () => {},
  }),
}))

/* The frame-alive hook pings the frame from a passive effect when it mounts, and on a
   busy runner that effect runs a task after the commit that put the frame in the DOM:
   after the test has found the frame and put its stand-in window under it. The real
   hook runs; this records each frame it armed on, from an effect declared right after
   the hook's own, so it runs once the mount ping has gone. */
const aliveArmed: HTMLIFrameElement[] = []
vi.mock('../../hooks/useFrameAliveRecovery', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../hooks/useFrameAliveRecovery')>()
  const { useEffect } = await import('react')
  return {
    ...actual,
    useFrameAliveRecovery: (...args: Parameters<typeof actual.useFrameAliveRecovery>) => {
      actual.useFrameAliveRecovery(...args)
      const [frameRef, url, armed] = args
      useEffect(() => {
        if (armed && url && frameRef.current) aliveArmed.push(frameRef.current)
      }, [frameRef, url, armed])
    },
  }
})

import CrewDynamicDashboard from './CrewDynamicDashboard'

/** The mounted frame, once its mount effects have run. A mounted element is not a
 *  settled state: the frame-alive ping above goes to whatever window is under the
 *  frame when its effect runs, so the stand-in window goes in only after it. */
const mountedFrame = async (container: HTMLElement) => {
  const frame = await waitFor(() => {
    const found = container.querySelector('iframe')
    if (!found) throw new Error('the frame never mounted')
    return found as HTMLIFrameElement
  })
  await waitFor(() => expect(aliveArmed).toContain(frame))
  return frame
}

/* The two wire types, spelled here the way the component spells them: they are module
   constants rather than exports, and `test_dashboard_frame_subscribe.py` already pins
   the component's own copy against `dashboard_frame`'s. */
const DATA_MESSAGE_TYPE = 'kirocrew-dashboard:data'
const REFETCH_MESSAGE_TYPE = 'kirocrew-dashboard:refetch'

/** The page asking for a whole read, as a message from THIS frame's window.
 *
 *  `source` is assigned after construction: jsdom validates the option against a real
 *  Window and silently drops a stand-in, and the handler's first test is that the
 *  sender is the frame it minted. */
/** Let every already-queued microtask run. A request settles through `then` ->
 *  `catch` -> `finally`, so one await reaches only the first link of the chain and the
 *  rest land after the test's barrier. */
const drain = async () => {
  for (let i = 0; i < 5; i++) await Promise.resolve()
}

const askForAWholeRead = (frame: HTMLIFrameElement) => {
  const event = new MessageEvent('message', { data: { type: REFETCH_MESSAGE_TYPE, held: 1 } })
  Object.defineProperty(event, 'source', { value: frame.contentWindow })
  window.dispatchEvent(event)
}

/** The read the route answers with. `html` is the crewmate's stored copy and
 *  `rendered_html` is what the gateway composed: the promote effect wants both, and
 *  only the composed one is ever mounted. */
const answer = (dashboard: string) => ({
  slug: 'atlas',
  member: 'Atlas',
  dashboard,
  state: 'ok',
  html: '<p>stored</p>',
  rendered_html: '<p>page</p>',
  manifest: { fields: {} },
  instance_version: 1,
  template: { id: 'project-report', version: 1 },
  read: { fields: { boards: 1 }, version: 1, generation: 'gen-a' },
})

describe('a late refetch reply', () => {
  beforeEach(() => {
    memberDashboard.mockReset()
    memberDashboardRefetch.mockReset()
    aliveArmed.length = 0
  })

  it('is not posted into the document that replaced the one that asked', async () => {
    memberDashboard.mockResolvedValue(answer('page-one'))
    // The answer never settles until the test releases it, which is the window the
    // document is replaced in.
    let release: (value: unknown) => void = () => {}
    memberDashboardRefetch.mockReturnValue(
      new Promise((resolve) => {
        release = resolve
      }),
    )
    const { container } = renderWithProviders(
      <CrewDynamicDashboard target={{ kind: 'member', slug: 'atlas', member: 'Atlas' }} displayName="Atlas" />,
    )
    const frame = await mountedFrame(container)
    const posted: unknown[] = []
    Object.defineProperty(frame, 'contentWindow', {
      configurable: true,
      value: { postMessage: (message: unknown) => posted.push(message) },
    })

    // The page cannot place a patch and asks for the whole read. In `act`, because the
    // ask sets the in-flight flag synchronously.
    await act(async () => {
      askForAWholeRead(frame)
      await drain()
    })
    await waitFor(() => expect(memberDashboardRefetch).toHaveBeenCalledTimes(1))

    // THE REPLACEMENT: a different window is under the frame by the time the answer
    // arrives, which is what a remount leaves behind.
    const replacement: unknown[] = []
    Object.defineProperty(frame, 'contentWindow', {
      configurable: true,
      value: { postMessage: (message: unknown) => replacement.push(message) },
    })
    await act(async () => {
      release({ read: { fields: { boards: 99 }, version: 7, generation: 'gen-a' } })
      await drain()
    })

    expect(replacement).toEqual([])
    expect(posted).toEqual([])
  })

  it('is posted when the same document is still there', async () => {
    memberDashboard.mockResolvedValue(answer('page-one'))
    memberDashboardRefetch.mockResolvedValue({
      read: { fields: { boards: 7 }, version: 7, generation: 'gen-a' },
    })
    const { container } = renderWithProviders(
      <CrewDynamicDashboard target={{ kind: 'member', slug: 'atlas', member: 'Atlas' }} displayName="Atlas" />,
    )
    const frame = await mountedFrame(container)
    const posted: Array<{ type?: string }> = []
    Object.defineProperty(frame, 'contentWindow', {
      configurable: true,
      value: { postMessage: (message: { type?: string }) => posted.push(message) },
    })
    await act(async () => {
      askForAWholeRead(frame)
      await drain()
    })
    await waitFor(() => expect(posted.map((m) => m.type)).toEqual([DATA_MESSAGE_TYPE]))
  })
})

/**
 * THE BAND'S RETRY REDOES WHAT FAILED.
 *
 * The band is raised by one thing only: the whole-read request the page asked for did
 * not arrive. So its button has to repeat THAT request. Repeating the record read
 * instead -- `refetch()` on the dashboard query -- answers a question nobody asked: the
 * page on screen is the right page, and only its numbers are behind. And clearing the
 * band at click time states the values are current again before anything has been
 * re-read, which is the one claim the band exists to stop.
 */
describe('the retry beside the stale-values band', () => {
  beforeEach(() => {
    memberDashboard.mockReset()
    memberDashboardRefetch.mockReset()
    aliveArmed.length = 0
  })

  /** Render, let the frame mount, stub its window, raise the band with a failed ask. */
  const bandUp = async () => {
    memberDashboard.mockResolvedValue(answer('page-one'))
    memberDashboardRefetch.mockRejectedValue(new Error('the fold could not be re-read'))
    const { container, getByTestId, queryByTestId } = renderWithProviders(
      <CrewDynamicDashboard target={{ kind: 'member', slug: 'atlas', member: 'Atlas' }} displayName="Atlas" />,
    )
    const frame = await mountedFrame(container)
    const posted: Array<{ type?: string }> = []
    Object.defineProperty(frame, 'contentWindow', {
      configurable: true,
      value: { postMessage: (message: { type?: string }) => posted.push(message) },
    })
    // In `act`, and drained: the ask sets the in-flight flag synchronously, and the
    // request it starts settles through a chain of microtasks (`then`, `catch`,
    // `finally`), each of which carries its own state update.
    await act(async () => {
      askForAWholeRead(frame)
      await drain()
    })
    await waitFor(() => getByTestId('crew-dashboard-refetch-error-band'))
    // The press is awaited to its own barrier here, not only in each test: the
    // pending flag it sets is the state update that would otherwise land after the
    // test's last assertion.
    const press = async () => {
      const calls = memberDashboardRefetch.mock.calls.length
      // Same reason as the ask above: the press sets the in-flight flag before the
      // request it starts can answer.
      await act(async () => {
        fireEvent.click(getByTestId('crew-dashboard-refetch-retry'))
        await drain()
      })
      await waitFor(() => expect(memberDashboardRefetch.mock.calls.length).toBe(calls + 1))
    }
    /** The press has settled: the button is pressable again, which is the last state
     *  update the request makes. Used where the band stays up, so the button is there
     *  to read; where it clears, the band going is the barrier instead. */
    const settled = async () =>
      waitFor(() => expect(getByTestId('crew-dashboard-refetch-retry')).not.toHaveAttribute('aria-disabled'))
    return { frame, posted, press, settled, getByTestId, queryByTestId }
  }

  it('asks for the whole read again rather than re-reading the record', async () => {
    const { press, settled } = await bandUp()
    expect(memberDashboardRefetch).toHaveBeenCalledTimes(1)
    const readsBefore = memberDashboard.mock.calls.length

    await press()
    await settled()

    expect(memberDashboardRefetch).toHaveBeenCalledTimes(2)
    expect(memberDashboardRefetch).toHaveBeenLastCalledWith('atlas', 'Atlas', 'page-one')
    // The record read is not what failed, so it is not what is repeated.
    expect(memberDashboard.mock.calls.length).toBe(readsBefore)
  })

  it('keeps the band up while the retried read fails again', async () => {
    const { press, settled, queryByTestId } = await bandUp()

    await press()
    await settled()

    // Still behind, so the notice still says so. A band that cleared here would have
    // told the reader the numbers caught up because they pressed a button.
    expect(queryByTestId('crew-dashboard-refetch-error-band')).not.toBeNull()
  })

  it('clears the band and fills the page when the retried read arrives', async () => {
    const { posted, press, queryByTestId } = await bandUp()
    memberDashboardRefetch.mockResolvedValue({
      read: { fields: { boards: 7 }, version: 7, generation: 'gen-a' },
    })

    await press()

    // The values reach the page that was behind, and only then does the notice go.
    await waitFor(() => expect(posted.map((m) => m.type)).toEqual([DATA_MESSAGE_TYPE]))
    await waitFor(() => expect(queryByTestId('crew-dashboard-refetch-error-band')).toBeNull())
  })
})

/**
 * THE BAND LEAVES WITH A LATER PAGE READ.
 *
 * Every page read (the fallback read, a write or fold frame's read, the reconnect
 * read) brings a whole, current read, which the tab posts into the open document. One
 * that started after the failed ask and landed is the read the band says never came,
 * so the band goes with it. A read already out when the ask failed may predate the
 * gap, and a read that fails brings nothing, so neither clears it.
 */
describe('the stale-values band after a later page read', () => {
  beforeEach(() => {
    memberDashboard.mockReset()
    memberDashboardRefetch.mockReset()
    aliveArmed.length = 0
  })

  /** A page read whose data island carries `boards`, as the gateway composes it. */
  const withValues = (boards: number, generation: string) => ({
    ...answer('page-one'),
    rendered_html: `<script type="application/json" id="kirocrew-dashboard-data">${JSON.stringify({ fields: { boards }, version: 1, generation })}</script><p>page</p>`,
  })

  /** Render a page that takes refills, and stub its window. */
  const pageUp = async () => {
    memberDashboard.mockResolvedValue(withValues(1, 'gen-a'))
    const rendered = renderWithProviders(
      <CrewDynamicDashboard target={{ kind: 'member', slug: 'atlas', member: 'Atlas' }} displayName="Atlas" />,
    )
    const frame = await mountedFrame(rendered.container)
    const posted: Array<{ type?: string; read?: { fields?: { boards?: number } } }> = []
    Object.defineProperty(frame, 'contentWindow', {
      configurable: true,
      value: { postMessage: (message: (typeof posted)[number]) => posted.push(message) },
    })
    await act(async () => {
      const ready = new MessageEvent('message', { data: { type: 'kirocrew-dashboard:ready', refill: true } })
      Object.defineProperty(ready, 'source', { value: frame.contentWindow })
      window.dispatchEvent(ready)
      await drain()
    })
    /** The dashboard query has no read out and its last read ended with `status`. */
    const readEnded = (status: 'success' | 'error') =>
      waitFor(() => {
        const [query] = rendered.queryClient.getQueryCache().findAll({ queryKey: ['member-dashboard', 'atlas'] })
        expect([query?.state.fetchStatus, query?.state.status]).toEqual(['idle', status])
      })
    /** Start a page read and hold it open; returns the function that ends it. */
    const startRead = async () => {
      const reads = memberDashboard.mock.calls.length
      let end: (outcome: { value?: unknown; error?: unknown }) => void = () => {}
      memberDashboard.mockReturnValue(new Promise((resolve, reject) => {
        end = ({ value, error }) => (error ? reject(error) : resolve(value))
      }))
      await act(async () => {
        void rendered.queryClient.invalidateQueries({ queryKey: ['member-dashboard', 'atlas'] })
        await drain()
      })
      await waitFor(() => expect(memberDashboard.mock.calls.length).toBe(reads + 1))
      return async (outcome: { value?: unknown; error?: unknown }) => {
        await act(async () => {
          end(outcome)
          await drain()
        })
        await readEnded(outcome.error ? 'error' : 'success')
      }
    }
    const ask = async () => {
      await act(async () => {
        askForAWholeRead(frame)
        await drain()
      })
    }
    return { ...rendered, posted, startRead, ask }
  }

  it('clears once a read that started after the failed ask lands in the page', async () => {
    const { posted, startRead, ask, getByTestId, queryByTestId } = await pageUp()
    memberDashboardRefetch.mockRejectedValue(new Error('no_live_page'))
    await ask()
    await waitFor(() => getByTestId('crew-dashboard-refetch-error-band'))

    const endRead = await startRead()
    expect(queryByTestId('crew-dashboard-refetch-error-band')).not.toBeNull()
    await endRead({ value: withValues(2, 'gen-b') })

    await waitFor(() =>
      expect(posted.some((m) => m.type === DATA_MESSAGE_TYPE && m.read?.fields?.boards === 2)).toBe(true),
    )
    await waitFor(() => expect(queryByTestId('crew-dashboard-refetch-error-band')).toBeNull())

    // With it gone, a read that then fails is reported by the read-error band again.
    const endFailing = await startRead()
    await endFailing({ error: new Error('offline') })
    await waitFor(() => getByTestId('crew-dashboard-read-error-band'))
  })

  it('stays while the later read fails', async () => {
    const { startRead, ask, getByTestId, queryByTestId } = await pageUp()
    memberDashboardRefetch.mockRejectedValue(new Error('no_live_page'))
    await ask()
    await waitFor(() => getByTestId('crew-dashboard-refetch-error-band'))

    const endRead = await startRead()
    await endRead({ error: new Error('offline') })

    expect(queryByTestId('crew-dashboard-refetch-error-band')).not.toBeNull()
  })

  it('clears when a read that replaces the one out at the failure lands', async () => {
    const { posted, startRead, getByTestId, queryByTestId, ask } = await pageUp()
    let failAsk: (reason: unknown) => void = () => {}
    memberDashboardRefetch.mockReturnValue(new Promise((_resolve, reject) => { failAsk = reject }))
    await ask()
    await startRead()
    await act(async () => {
      failAsk(new Error('no_live_page'))
      await drain()
    })
    await waitFor(() => getByTestId('crew-dashboard-refetch-error-band'))

    // An invalidation (a write frame, a navigation) cancels the read still out and
    // starts its replacement, which began after the failure.
    const endReplacement = await startRead()
    await endReplacement({ value: withValues(3, 'gen-c') })

    await waitFor(() =>
      expect(posted.some((m) => m.type === DATA_MESSAGE_TYPE && m.read?.fields?.boards === 3)).toBe(true),
    )
    await waitFor(() => expect(queryByTestId('crew-dashboard-refetch-error-band')).toBeNull())
  })

  it('stays for a read that was out when a second ask failed', async () => {
    const { posted, startRead, ask, getByTestId, queryByTestId } = await pageUp()
    memberDashboardRefetch.mockRejectedValue(new Error('no_live_page'))
    await ask()
    await waitFor(() => getByTestId('crew-dashboard-refetch-error-band'))

    // A read starts after the first failure; a newer gap's ask fails while it is out.
    const endRead = await startRead()
    const asks = memberDashboardRefetch.mock.calls.length
    await ask()
    await waitFor(() => expect(memberDashboardRefetch.mock.calls.length).toBe(asks + 1))
    await waitFor(() => expect(getByTestId('crew-dashboard-refetch-retry')).not.toHaveAttribute('aria-disabled'))
    await endRead({ value: withValues(4, 'gen-d') })

    await waitFor(() =>
      expect(posted.some((m) => m.type === DATA_MESSAGE_TYPE && m.read?.fields?.boards === 4)).toBe(true),
    )
    expect(queryByTestId('crew-dashboard-refetch-error-band')).not.toBeNull()
  })

  it('stays for a read that was already out when the ask failed', async () => {
    const { posted, startRead, getByTestId, queryByTestId, ask } = await pageUp()
    let failAsk: (reason: unknown) => void = () => {}
    memberDashboardRefetch.mockReturnValue(new Promise((_resolve, reject) => { failAsk = reject }))
    await ask()
    const endRead = await startRead()
    await act(async () => {
      failAsk(new Error('no_live_page'))
      await drain()
    })
    await waitFor(() => getByTestId('crew-dashboard-refetch-error-band'))

    await endRead({ value: withValues(2, 'gen-b') })

    // The render that took the read has run: its values were posted into the page.
    await waitFor(() =>
      expect(posted.some((m) => m.type === DATA_MESSAGE_TYPE && m.read?.fields?.boards === 2)).toBe(true),
    )
    expect(queryByTestId('crew-dashboard-refetch-error-band')).not.toBeNull()
  })
})
