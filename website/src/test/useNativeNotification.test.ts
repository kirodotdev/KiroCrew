import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { useNativeNotification } from '../hooks/useNativeNotification'
import { PREVIEW_ASK_KIRO_CREW, setPreviewFlag } from '../utils/previewFlags'

// The hook reads two values off the store via useAppSelector. Mock the module
// so each test drives notifCount / latestNotif directly and exercises the
// notification-delivery branches (SW registration, constructor fallback,
// permission request) without standing up the full Redux tree.
let notifCount = 0
let latestNotif: Record<string, unknown> | null = null
let slots: unknown[] = []
// One store object for every render, as react-redux hands out.
const STORE = { getState: () => ({ dashboard: { slots } }) }

vi.mock('../store', () => ({
  useAppStore: () => STORE,
  useAppSelector: (sel: (s: unknown) => unknown) => {
    const state = {
      notifications: {
        items: Array.from({ length: notifCount }, (_, i) => ({
          acked: false,
          ...(latestNotif && i === notifCount - 1 ? latestNotif : {}),
        })),
      },
    }
    return sel(state)
  },
}))

type NavLike = { serviceWorker?: unknown }

function setNotification(permission: NotificationPermission, requestPermission = vi.fn()) {
  ;(globalThis as unknown as { Notification: unknown }).Notification = Object.assign(
    vi.fn(),
    { permission, requestPermission },
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  notifCount = 0
  latestNotif = null
  slots = []
  delete (navigator as unknown as NavLike).serviceWorker
  // isWindowAway() gates delivery on `document.hidden || !document.hasFocus()`.
  // jsdom reports the window visible AND focused, so force the "away" axis on:
  // these tests exercise the delivery branch, not the visibility gate.
  vi.spyOn(document, 'hasFocus').mockReturnValue(false)
})

afterEach(() => {
  delete (globalThis as unknown as { Notification?: unknown }).Notification
})

describe('useNativeNotification', () => {
  it('delivers through the service worker registration when permission is granted', async () => {
    const showNotification = vi.fn(() => Promise.resolve())
    ;(navigator as unknown as NavLike).serviceWorker = {
      ready: Promise.resolve({ showNotification }),
    }
    setNotification('granted')
    notifCount = 1
    latestNotif = { title: 'Deploy done', body: 'prod is live', job_id: 'j-1' }

    renderHook(() => useNativeNotification('Kiro', '/avatar.png'))

    await waitFor(() =>
      expect(showNotification).toHaveBeenCalledWith('Deploy done', {
        body: 'prod is live',
        icon: '/avatar.png',
        silent: true,
        tag: 'j-1',
        data: { url: '/' },
      }),
    )
    // The constructor must NOT be used when the SW path resolves.
    expect(
      (globalThis as unknown as { Notification: ReturnType<typeof vi.fn> }).Notification,
    ).not.toHaveBeenCalled()
  })

  it('leaves an approval in the desktop agent\'s chat to its panel, whose words quote no call', () => {
    setNotification('granted')
    slots = [{ key: 'desktop-1', origin: 'desktop_agent' }]
    notifCount = 1
    latestNotif = { title: 'Approve', body: 'computer_type_text(...)', approval_id: 'a-1', slot: 'desktop-1', ts: '1' }
    window.desktopAgentAPI = {} as DesktopAgentAPI
    setPreviewFlag(PREVIEW_ASK_KIRO_CREW, true)
    try {
      const { rerender } = renderHook(() => useNativeNotification('Kiro', '/avatar.png'))
      expect(Notification).not.toHaveBeenCalled()
      latestNotif = { ...latestNotif, slot: 'chat-2', approval_id: 'a-2', ts: '2' }
      rerender()
      expect(Notification).toHaveBeenCalledTimes(1)
    } finally {
      delete window.desktopAgentAPI
      setPreviewFlag(PREVIEW_ASK_KIRO_CREW, false)
    }
  })

  it('falls back to the Notification constructor when the SW registration rejects', async () => {
    ;(navigator as unknown as NavLike).serviceWorker = {
      ready: Promise.reject(new Error('no active registration')),
    }
    setNotification('granted')
    notifCount = 2 // delta > 1 -> plural default body
    latestNotif = null

    renderHook(() => useNativeNotification('Kiro', '/avatar.png'))

    const Ctor = (globalThis as unknown as { Notification: ReturnType<typeof vi.fn> }).Notification
    await waitFor(() =>
      expect(Ctor).toHaveBeenCalledWith('Kiro', {
        body: '2 new notifications',
        icon: '/avatar.png',
        silent: true,
        tag: 'kirocrew-notif',
        data: { url: '/' },
      }),
    )
  })

  it('uses the constructor directly when serviceWorker is unavailable', () => {
    // no navigator.serviceWorker
    setNotification('granted')
    notifCount = 1
    latestNotif = { title: 'Hi', body: 'there' }

    renderHook(() => useNativeNotification('Kiro', '/avatar.png'))

    const Ctor = (globalThis as unknown as { Notification: ReturnType<typeof vi.fn> }).Notification
    expect(Ctor).toHaveBeenCalledWith('Hi', {
      body: 'there',
      icon: '/avatar.png',
      silent: true,
      tag: 'kirocrew-notif',
      data: { url: '/' },
    })
  })

  it("titles a Crew API app's note with the app's name, its own title leading the body", () => {
    setNotification('granted')
    notifCount = 1
    latestNotif = {
      title: 'Kiro Crew: sign in again',
      body: 'Open **this** link.',
      channel: 'system.crew_api',
      source: 'crew-api:grt_1',
      crew_api_app: 'Notely',
    }

    renderHook(() => useNativeNotification('Kiro', '/avatar.png'))

    const Ctor = (globalThis as unknown as { Notification: ReturnType<typeof vi.fn> }).Notification
    expect(Ctor).toHaveBeenCalledWith('From Notely', expect.objectContaining({
      body: 'Kiro Crew: sign in again\nOpen this link.',
    }))
  })

  it('keeps the title of a note that only claims an app name in its meta', () => {
    setNotification('granted')
    notifCount = 1
    latestNotif = { title: 'Hi', body: 'there', channel: 'app.x', source: 'app:x', crew_api_app: 'Notely' }

    renderHook(() => useNativeNotification('Kiro', '/avatar.png'))

    const Ctor = (globalThis as unknown as { Notification: ReturnType<typeof vi.fn> }).Notification
    expect(Ctor).toHaveBeenCalledWith('Hi', expect.objectContaining({ body: 'there' }))
  })

  it('swallows an unsupported-platform throw from the constructor', () => {
    setNotification('granted')
    ;(globalThis as unknown as { Notification: unknown }).Notification = Object.assign(
      vi.fn(() => {
        throw new Error('Illegal constructor')
      }),
      { permission: 'granted' as NotificationPermission, requestPermission: vi.fn() },
    )
    notifCount = 1

    expect(() =>
      renderHook(() => useNativeNotification('Kiro', '/avatar.png')),
    ).not.toThrow()
  })

  it('requests permission when it is still default and does not notify', () => {
    const requestPermission = vi.fn(() => Promise.resolve('granted' as NotificationPermission))
    setNotification('default', requestPermission)
    notifCount = 1

    renderHook(() => useNativeNotification('Kiro', '/avatar.png'))

    expect(requestPermission).toHaveBeenCalledTimes(1)
  })

  it('does nothing when there is no new notification', () => {
    const showNotification = vi.fn()
    ;(navigator as unknown as NavLike).serviceWorker = {
      ready: Promise.resolve({ showNotification }),
    }
    setNotification('granted')
    notifCount = 0

    renderHook(() => useNativeNotification('Kiro', '/avatar.png'))

    expect(showNotification).not.toHaveBeenCalled()
  })
})
