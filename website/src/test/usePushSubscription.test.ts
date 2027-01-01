import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { usePushSubscription } from '../hooks/usePushSubscription'
import { api } from '../api/client'

/** Real points on the curve: the hook refuses made-up bytes. */
const P256_POINTS = vi.hoisted(() => ({
  G: 'BGsX0fLhLEJH-Lzm5WOkQPJ3A32BLeszoPShOUXYmMKWT-NC4v4af5uO5-tKfA-eFivOM1drMV7Oy7ZAaDe_UfU',
  G2: 'BHzyexiNA09-ilI4AwS1GsPAiWnid_IbNaYLSPxHZpl4B3dVENuO0EApPZrGn3Qw27p9reY86YIpngS3nSJ4c9E',
  G3: 'BF7L5NGmMwpEyPfvlR1L8WXmxrch762phftBZhvG5_1shzRkDEmY_343SwbOGmSi7NgqsDY4T7g9mnmxJ6J9UDI',
}))

vi.mock('../api/client', () => ({
  api: {
    vapidPublicKey: vi.fn(() => Promise.resolve({ publicKey: P256_POINTS.G })),
    subscribePush: vi.fn(() => Promise.resolve({ ok: true, endpoint: 'https://push/x' })),
    unsubscribePush: vi.fn(() => Promise.resolve({ ok: true, removed: true })),
  },
}))

const pointBytes = (point: string) =>
  Array.from(atob(point.replace(/-/g, '+').replace(/_/g, '/')), (char) => char.charCodeAt(0))

/** Watches the real import, so `settle` can wait for it. */
let importKey: ReturnType<typeof vi.spyOn>

function installPushMocks(existing: { endpoint: string } | null) {
  const subscription = {
    endpoint: 'https://push.example.com/x',
    toJSON: () => ({ endpoint: 'https://push.example.com/x', keys: { p256dh: 'p', auth: 'a' } }),
    unsubscribe: vi.fn(() => Promise.resolve(true)),
  }
  const pushManager = {
    getSubscription: vi.fn(() => Promise.resolve(existing ? subscription : null)),
    subscribe: vi.fn(() => Promise.resolve(subscription)),
  }
  ;(navigator as unknown as { serviceWorker: unknown }).serviceWorker = {
    ready: Promise.resolve({ pushManager }),
  }
  ;(globalThis as unknown as { PushManager: unknown }).PushManager = function () {}
  ;(globalThis as unknown as { Notification: unknown }).Notification = {
    requestPermission: vi.fn(() => Promise.resolve('granted')),
  }
  return { subscription, pushManager }
}

beforeEach(() => {
  vi.clearAllMocks()
  importKey = vi.spyOn(crypto.subtle, 'importKey')
})

afterEach(() => {
  importKey.mockRestore()
  vi.useRealTimers()
})

describe('usePushSubscription', () => {
  it('reports supported when serviceWorker + PushManager exist', async () => {
    installPushMocks(null)
    const { result } = renderHook(() => usePushSubscription())
    expect(result.current.supported).toBe(true)
    await waitFor(() => expect(result.current.subscribed).toBe(false))
  })

  it('subscribe() requests permission, subscribes, and posts to the API', async () => {
    const { pushManager } = installPushMocks(null)
    const { result } = renderHook(() => usePushSubscription())
    await act(async () => {
      await result.current.subscribe()
    })
    expect(Notification.requestPermission).toHaveBeenCalled()
    expect(pushManager.subscribe).toHaveBeenCalled()
    expect(api.subscribePush).toHaveBeenCalledOnce()
    expect(result.current.subscribed).toBe(true)
  })

  it('subscribe() surfaces an error and does not subscribe when permission is denied', async () => {
    installPushMocks(null)
    ;(Notification.requestPermission as ReturnType<typeof vi.fn>).mockResolvedValueOnce('denied')
    const { result } = renderHook(() => usePushSubscription())
    await act(async () => {
      await result.current.subscribe()
    })
    expect(api.subscribePush).not.toHaveBeenCalled()
    expect(result.current.subscribed).toBe(false)
    expect(result.current.error).toMatch(/blocked/i)
  })

  it('subscribe() refuses early without prompting when permission is already denied', async () => {
    const { pushManager } = installPushMocks(null)
    ;(Notification as unknown as { permission: string }).permission = 'denied'
    const { result } = renderHook(() => usePushSubscription())
    await act(async () => {
      await result.current.subscribe()
    })
    expect(Notification.requestPermission).not.toHaveBeenCalled()
    expect(pushManager.subscribe).not.toHaveBeenCalled()
    expect(api.vapidPublicKey).not.toHaveBeenCalled()
    expect(api.subscribePush).not.toHaveBeenCalled()
    expect(result.current.busy).toBe(false)
    expect(result.current.error).toMatch(/blocked/i)
  })

  it('subscribe() re-subscribes when the existing key no longer matches the server VAPID key', async () => {
    const { subscription, pushManager } = installPushMocks({ endpoint: 'https://push.example.com/x' })
    // Give the existing subscription an applicationServerKey that differs from
    // the gateway's mocked key, so the rotation-mismatch branch fires.
    ;(subscription as unknown as { options: unknown }).options = {
      applicationServerKey: new Uint8Array([1, 2, 3]).buffer,
    }
    const { result } = renderHook(() => usePushSubscription())
    await act(async () => {
      await result.current.subscribe()
    })
    // Stale sub dropped, fresh one created, server told about the new one.
    expect(subscription.unsubscribe).toHaveBeenCalled()
    expect(pushManager.subscribe).toHaveBeenCalled()
    expect(api.subscribePush).toHaveBeenCalledOnce()
    expect(result.current.subscribed).toBe(true)
  })

  it('subscribe() rolls back the browser subscription when the server call fails', async () => {
    const { subscription, pushManager } = installPushMocks(null)
    // Stateful browser side: subscribe() creates the subscription, its
    // unsubscribe() removes it, and getSubscription() reads what is left.
    let live = false
    pushManager.subscribe.mockImplementation(() => {
      live = true
      return Promise.resolve(subscription)
    })
    subscription.unsubscribe.mockImplementation(() => {
      live = false
      return Promise.resolve(true)
    })
    pushManager.getSubscription.mockImplementation(() => Promise.resolve(live ? subscription : null))
    ;(api.subscribePush as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('store write failed'))

    const first = renderHook(() => usePushSubscription())
    await act(async () => {
      await first.result.current.subscribe()
    })
    expect(subscription.unsubscribe).toHaveBeenCalled()
    expect(first.result.current.subscribed).toBe(false)
    expect(first.result.current.error).toMatch(/turn on notifications/i)
    first.unmount()

    // Reopening Settings must not show the toggle on for a device the
    // gateway never registered.
    const readsBefore = pushManager.getSubscription.mock.calls.length
    const second = renderHook(() => usePushSubscription())
    await waitFor(() =>
      expect(pushManager.getSubscription.mock.calls.length).toBeGreaterThan(readsBefore),
    )
    await act(async () => {
      await Promise.resolve()
    })
    expect(second.result.current.subscribed).toBe(false)
  })

  it('unsubscribe() unsubscribes locally and calls the API', async () => {
    const { subscription } = installPushMocks({ endpoint: 'https://push.example.com/x' })
    const { result } = renderHook(() => usePushSubscription())
    await waitFor(() => expect(result.current.subscribed).toBe(true))
    await act(async () => {
      await result.current.unsubscribe()
    })
    expect(api.unsubscribePush).toHaveBeenCalledWith('https://push.example.com/x')
    expect(subscription.unsubscribe).toHaveBeenCalled()
    expect(result.current.subscribed).toBe(false)
  })

  it('unsubscribe() keeps the gateway registration when the browser unsubscribe fails', async () => {
    const { subscription } = installPushMocks({ endpoint: 'https://push.example.com/x' })
    subscription.unsubscribe.mockRejectedValueOnce(new Error('push service unreachable'))
    const { result } = renderHook(() => usePushSubscription())
    await waitFor(() => expect(result.current.subscribed).toBe(true))
    await act(async () => {
      await result.current.unsubscribe()
    })
    // The browser still holds the subscription, so the gateway must too:
    // otherwise the toggle reads on after a reload while nothing is delivered.
    expect(api.unsubscribePush).not.toHaveBeenCalled()
    expect(result.current.subscribed).toBe(true)
    expect(result.current.error).not.toBeNull()
  })

  it('unsubscribe() drops the browser subscription before the gateway one', async () => {
    const { subscription } = installPushMocks({ endpoint: 'https://push.example.com/x' })
    const order: string[] = []
    subscription.unsubscribe.mockImplementation(() => {
      order.push('browser')
      return Promise.resolve(true)
    })
    ;(api.unsubscribePush as ReturnType<typeof vi.fn>).mockImplementationOnce(() => {
      order.push('gateway')
      return Promise.reject(new Error('gateway down'))
    })
    const { result } = renderHook(() => usePushSubscription())
    await waitFor(() => expect(result.current.subscribed).toBe(true))
    await act(async () => {
      await result.current.unsubscribe()
    })
    // A gateway failure after the browser side is gone still reads as off.
    expect(order).toEqual(['browser', 'gateway'])
    expect(result.current.subscribed).toBe(false)
    expect(result.current.error).toBeNull()
  })

  it('surfaces an error when the mount-time subscription read fails', async () => {
    installPushMocks(null)
    // Make the mount-effect getSubscription read reject.
    ;(navigator as unknown as { serviceWorker: { ready: Promise<unknown> } }).serviceWorker = {
      ready: Promise.resolve({
        pushManager: { getSubscription: vi.fn(() => Promise.reject(new Error('sw read boom'))) },
      }),
    }
    const { result } = renderHook(() => usePushSubscription())
    await waitFor(() => expect(result.current.error).toMatch(/turn on notifications/i))
    expect(result.current.subscribed).toBe(false)
  })

  it('subscribe() gives up with an error when the service worker never becomes ready', async () => {
    installPushMocks(null)
    ;(navigator as unknown as { serviceWorker: { ready: Promise<unknown> } }).serviceWorker = {
      ready: new Promise(() => {}),
    }
    const { result } = renderHook(() => usePushSubscription())
    vi.useFakeTimers()
    let pending: Promise<void> = Promise.resolve()
    act(() => {
      pending = result.current.subscribe()
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_500)
      await pending
    })
    expect(api.subscribePush).not.toHaveBeenCalled()
    expect(result.current.busy).toBe(false)
    expect(result.current.error).toMatch(/turn on notifications/i)
  })

  it('reports unsupported when the Push API is absent', () => {
    delete (navigator as unknown as { serviceWorker?: unknown }).serviceWorker
    delete (globalThis as unknown as { PushManager?: unknown }).PushManager
    const { result } = renderHook(() => usePushSubscription())
    expect(result.current.supported).toBe(false)
  })
})

/** A browser that keeps one subscription: `subscribe()` makes it on the key it is
 *  given, and `unsubscribe()` removes it. */
function installDevice(heldKey: number[] | 'hidden' | null) {
  const pushManager = installPushMocks(null).pushManager as unknown as Record<
    'getSubscription' | 'subscribe',
    ReturnType<typeof vi.fn>
  >
  let live: { endpoint: string } | null = null
  const drop = vi.fn(async () => {
    live = null
    return true
  })
  const make = (endpoint: string, applicationServerKey?: ArrayBuffer) => {
    const sub = { endpoint, options: { applicationServerKey }, toJSON: () => ({ endpoint }), unsubscribe: drop }
    live = sub
    return sub
  }
  if (heldKey) make('https://push/old', heldKey === 'hidden' ? undefined : new Uint8Array(heldKey).buffer)
  pushManager.getSubscription.mockImplementation(async () => live)
  pushManager.subscribe.mockImplementation(async (o: { applicationServerKey: ArrayBuffer }) =>
    make('https://push/new', o.applicationServerKey),
  )
  return { pushManager, drop, held: () => live?.endpoint }
}

/** Let everything already under way finish, including Web Crypto work. */
const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
    await Promise.allSettled(importKey.mock.results.map(({ value }) => value))
    await new Promise((resolve) => setTimeout(resolve, 0))
  })

/** Click the toggle without waiting on the click itself, which may never end. */
async function click(toggle: () => Promise<void>) {
  act(() => void toggle())
  await settle()
}

async function openSettings() {
  const { result } = renderHook(() => usePushSubscription())
  await settle()
  return result
}

describe('usePushSubscription after a push key change', () => {
  const SERVER_KEY = pointBytes(P256_POINTS.G2)
  const OLD_KEY = pointBytes(P256_POINTS.G3)
  const ON = { subscribed: true, busy: false, error: null }
  const OFF = { subscribed: false, busy: false, error: null }
  const answer = { publicKey: P256_POINTS.G2 }
  const damagedAnswer = {
    publicKey: btoa(String.fromCharCode(...SERVER_KEY.map((byte, i) => (i === 40 ? byte ^ 1 : byte)))),
  }
  const serverKey = api.vapidPublicKey as ReturnType<typeof vi.fn>
  const register = api.subscribePush as ReturnType<typeof vi.fn>
  const remove = api.unsubscribePush as ReturnType<typeof vi.fn>

  beforeEach(() => {
    serverKey.mockResolvedValue(answer)
  })

  afterEach(() => {
    vi.resetAllMocks() // clearAllMocks keeps a mocked answer
  })

  /** Hold the next key request open. Call the result to answer it. */
  function holdKey() {
    let load = () => {}
    serverKey.mockReturnValueOnce(new Promise((resolve) => (load = () => resolve(answer))))
    return load
  }

  it.each([
    ['off for a subscription on the old key', OLD_KEY, OFF, () => {}],
    ['on for a subscription on the current key', SERVER_KEY, ON, () => {}],
    ['on when the browser hides the key', 'hidden' as const, ON, () => {}],
    ['on when the gateway cannot be reached', OLD_KEY, ON, () => serverKey.mockRejectedValue(new Error('503'))],
    ['on when the gateway has no key', OLD_KEY, ON, () => serverKey.mockResolvedValue({ publicKey: '' })],
    [
      'on when the gateway key is truncated',
      OLD_KEY,
      ON,
      () => serverKey.mockResolvedValue({ publicKey: answer.publicKey.slice(0, 40) }),
    ],
    [
      'on when the gateway key has a damaged byte',
      OLD_KEY,
      ON,
      () => serverKey.mockResolvedValue(damagedAnswer),
    ],
    ['off when this device has no subscription', null, OFF, () => {}],
  ])('opens as %s, and changes nothing', async (_name, key, shown, arrange) => {
    const { pushManager, drop } = installDevice(key)
    arrange()
    const result = await openSettings()
    expect(result.current).toMatchObject(shown)
    for (const change of [drop, pushManager.subscribe, register, remove, Notification.requestPermission]) {
      expect(change).not.toHaveBeenCalled()
    }
  })

  /** Hold the next read of the subscription open. Call the result to answer it
   *  with what the browser held when it was asked. */
  function holdRead({ pushManager }: ReturnType<typeof installDevice>) {
    let end = () => {}
    const asked = pushManager.getSubscription()
    pushManager.getSubscription.mockReturnValueOnce(new Promise((resolve) => (end = () => resolve(asked))))
    return end
  }

  it('keeps push on when a click turned it on before the first read ended', async () => {
    const read = holdRead(installDevice(null))
    const result = await openSettings()
    await click(result.current.subscribe)
    read()
    await settle()
    expect(result.current).toMatchObject(ON)
  })

  it('shows a working subscription as on when a click failed before the first read ended', async () => {
    const read = holdRead(installDevice(SERVER_KEY))
    const result = await openSettings()
    serverKey.mockRejectedValueOnce(new Error('503'))
    await click(result.current.subscribe)
    expect(result.current.error).toMatch(/turn on notifications/i)
    read()
    await settle()
    expect(result.current).toMatchObject({ subscribed: true, busy: false })
  })

  it.each([
    ['on when another tab repairs the device', SERVER_KEY, ON],
    ['off when another tab turns push off', null, OFF],
  ])('ends as %s during the key check', async (_name, key, shown) => {
    const { pushManager, drop } = installDevice(OLD_KEY)
    const load = holdKey()
    const result = await openSettings()
    await drop()
    if (key) await pushManager.subscribe({ applicationServerKey: new Uint8Array(key).buffer })
    load()
    await settle()
    expect(result.current).toMatchObject(shown)
  })

  it('keeps push on when clicks repaired it before the key check ended', async () => {
    installDevice(OLD_KEY)
    const load = holdKey()
    const result = await openSettings()
    await click(result.current.unsubscribe)
    await click(result.current.subscribe)
    load()
    await settle()
    expect(result.current).toMatchObject(ON)
  })

  it('still reads as turning off when the key check ends during that click', async () => {
    const { drop } = installDevice(OLD_KEY)
    const load = holdKey()
    const result = await openSettings()
    drop.mockReturnValueOnce(new Promise(() => {}))
    await click(result.current.unsubscribe)
    load()
    await settle()
    expect(result.current).toMatchObject({ subscribed: true, busy: true })
  })

  it.each([
    ['is removed', () => Promise.resolve({ ok: true })],
    ['cannot be removed', () => Promise.reject(new Error('503'))],
    ['removal never answers', () => new Promise(() => {})],
  ])('one click moves the device to the current key when the old endpoint %s', async (_name, removal) => {
    const { pushManager, held } = installDevice(OLD_KEY)
    remove.mockImplementationOnce(removal)
    const result = await openSettings()
    await click(result.current.subscribe)
    expect([...new Uint8Array(pushManager.subscribe.mock.calls[0][0].applicationServerKey)]).toEqual(SERVER_KEY)
    expect(held()).toBe('https://push/new')
    expect(register).toHaveBeenCalledExactlyOnceWith({ endpoint: 'https://push/new' })
    expect(remove).toHaveBeenCalledExactlyOnceWith('https://push/old')
    expect(remove.mock.invocationCallOrder[0]).toBeGreaterThan(register.mock.invocationCallOrder[0])
    expect(result.current).toMatchObject(ON)
  })

  it.each([
    ['after', () => () => {}],
    ['before', holdRead],
  ])('ends off when another tab turns push off during a click made %s the first read', async (_name, hold) => {
    const device = installDevice(OLD_KEY)
    const { pushManager, drop } = device
    const read = hold(device)
    const result = await openSettings()
    const load = holdKey()
    await click(result.current.subscribe)
    read()
    await settle()
    await drop()
    load()
    await settle()
    expect(pushManager.subscribe).not.toHaveBeenCalled()
    expect(register).not.toHaveBeenCalled()
    expect(result.current).toMatchObject(OFF)
  })

  it('keeps the endpoint registered when the browser reuses it', async () => {
    installDevice(OLD_KEY).pushManager.subscribe.mockResolvedValue({ endpoint: 'https://push/old', toJSON: () => ({}) })
    const result = await openSettings()
    await click(result.current.subscribe)
    expect(register).toHaveBeenCalledOnce()
    expect(remove).not.toHaveBeenCalled()
  })

  it.each([
    ['has no key', { publicKey: '' }],
    ['has a truncated key', { publicKey: answer.publicKey.slice(0, 40) }],
    [
      'has a key with the wrong point prefix', // the import alone accepts this 7
      { publicKey: btoa(String.fromCharCode(7, ...SERVER_KEY.slice(1))) },
    ],
    ['has a key with a damaged byte', damagedAnswer],
  ])('leaves the subscription alone when turned on while the gateway %s', async (_name, badAnswer) => {
    const { drop, held } = installDevice(OLD_KEY)
    const result = await openSettings()
    serverKey.mockResolvedValue(badAnswer)
    await click(result.current.subscribe)
    expect(drop).not.toHaveBeenCalled()
    expect(held()).toBe('https://push/old')
    expect(result.current).toMatchObject({ subscribed: false, busy: false })
    expect(result.current.error).toMatch(/turn on notifications/i)
  })
})
