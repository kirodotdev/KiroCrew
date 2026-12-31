import { readFileSync } from 'node:fs'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// The head script in index.html that asks for the session list before the app loads.
const html = readFileSync(path.resolve(__dirname, '..', '..', 'index.html'), 'utf8')
const shell = new DOMParser().parseFromString(html, 'text/html')
const raw = Array.from(shell.scripts).find(s => s.textContent?.includes('__mcShortList'))?.textContent ?? ''

type W = Window & { __mcShortList?: Promise<Response> }
const fetchMock = vi.fn<(url: string) => Promise<Response>>()
/** The script as a build mounted at *base* serves it. */
const run = (base: string) => new Function(raw.replaceAll('%BASE_URL%', base))()

beforeEach(() => {
  fetchMock.mockReset().mockResolvedValue(new Response('{}'))
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  delete (window as W).__mcShortList
  window.history.replaceState(null, '', '/')
})

describe('index.html early session list', () => {
  it.each(['/', '/chat', '/chat/some-name', '/?token=abc', '/chat?sid=chat-1#msg'])('asks at %s', (address) => {
    window.history.replaceState(null, '', address)
    run('/')
    // The chat the address may name comes after it (earlyChat.test.ts).
    expect(fetchMock.mock.calls[0]).toEqual(['/api/chat/short-list'])
    expect((window as W).__mcShortList).toBeInstanceOf(Promise)
  })

  it('asks under the mount path of a sub-path build, and only there', () => {
    window.history.replaceState(null, '', '/proxy/kc/chat')
    run('/proxy/kc/')
    expect(fetchMock.mock.calls).toEqual([['/proxy/kc/api/chat/short-list']])
    fetchMock.mockClear()
    window.history.replaceState(null, '', '/chat')
    run('/proxy/kc/')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it.each(['/settings', '/chatter', '/popout/chat', '/embed/chat', '/instance-pane/cap/chat', '/desktop-agent'])(
    'does not ask at %s', (address) => {
      window.history.replaceState(null, '', address)
      run('/')
      expect(fetchMock).not.toHaveBeenCalled()
    })

  it('does not ask inside a frame', () => {
    vi.spyOn(window, 'top', 'get').mockReturnValue({} as Window)
    run('/')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('leaves no unhandled rejection when the request fails', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'))
    run('/')
    await expect((window as W).__mcShortList).rejects.toThrow('Failed to fetch')
  })
})
