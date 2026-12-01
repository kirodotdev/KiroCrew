import { readFileSync } from 'node:fs'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createThemesEndpoints } from '../api/client/themes'
import type { ClientTransport } from '../api/client/transport'

// The head script in index.html that asks for the workspace's display settings
// before the app loads, and seeds the keys the app's first render reads.
const html = readFileSync(path.resolve(__dirname, '..', '..', 'index.html'), 'utf8')
const shell = new DOMParser().parseFromString(html, 'text/html')
// Vite writes the build's mount path over %BASE_URL% when it builds the shell.
const raw = Array.from(shell.scripts).find(s => s.textContent?.includes('__mcThemeBoot'))?.textContent ?? ''
const script = raw.replaceAll('%BASE_URL%', '/proxy/kc/')

const KEYS = ['mc-theme', 'mc-color-theme', 'mc-lang', 'mc-onboarded', 'mc-import-onboarded', 'mc-liquid-glass', 'mc-liquid-glass-seeded']
const ASKED = 'mc-theme-boot-early'
const BOOT = {
  mode: 'dark', color: 'amber', language: 'zh-CN', translucent_panels: 'on',
  onboarded: true, import_onboarded: true, schedule_light: '', schedule_dark: '',
}

type W = Window & { __mcThemeBoot?: Promise<Response>; __mcAppRendering?: boolean }

let fetchMock: ReturnType<typeof vi.fn>
const run = () => new Function(script)()
const settle = () => new Promise(r => setTimeout(r, 0))

beforeEach(() => {
  for (const k of [...KEYS, ASKED]) localStorage.removeItem(k)
  delete (window as W).__mcThemeBoot
  delete (window as W).__mcAppRendering
  delete document.documentElement.dataset.reduceTransparency
  fetchMock = vi.fn(() => Promise.resolve(new Response(JSON.stringify(BOOT), { status: 200 })))
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  vi.unstubAllGlobals()
  for (const k of [...KEYS, ASKED]) localStorage.removeItem(k)
  delete (window as W).__mcThemeBoot
  delete (window as W).__mcAppRendering
})

describe('index.html early theme boot', () => {
  it('seeds a fresh browser with the workspace look before the app reads it', async () => {
    run()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    // Under the build's mount path: the app's own fetch rebasing is not installed yet.
    expect(fetchMock).toHaveBeenCalledWith('/proxy/kc/api/theme/boot')
    await settle()
    expect(localStorage.getItem('mc-theme')).toBe('dark')
    expect(localStorage.getItem('mc-color-theme')).toBe('amber')
    expect(localStorage.getItem('mc-lang')).toBe('zh-CN')
    expect(localStorage.getItem('mc-onboarded')).toBe('1')
    expect(localStorage.getItem('mc-import-onboarded')).toBe('1')
    expect(localStorage.getItem('mc-liquid-glass')).toBe('on')
    expect(localStorage.getItem('mc-liquid-glass-seeded')).toBe('1')
    expect(document.documentElement.dataset.reduceTransparency).toBe('off')
  })

  it('never overwrites a choice this browser already holds', async () => {
    localStorage.setItem('mc-theme', 'light')
    localStorage.setItem('mc-lang', 'de')
    run()
    await settle()
    expect(localStorage.getItem('mc-theme')).toBe('light')
    expect(localStorage.getItem('mc-lang')).toBe('de')
    expect(localStorage.getItem('mc-color-theme')).toBe('amber')
  })

  it('writes one onboarding flag only as a pair, never alone', async () => {
    localStorage.setItem('mc-onboarded', '1')
    run()
    await settle()
    expect(localStorage.getItem('mc-import-onboarded')).toBeNull()
  })

  it('leaves an answer that lands once the first render started to the app', async () => {
    run()
    // main.tsx sets this right before the first render reads the keys.
    ;(window as W).__mcAppRendering = true
    await settle()
    for (const k of KEYS) expect(localStorage.getItem(k)).toBeNull()
    expect(document.documentElement.dataset.reduceTransparency).toBeUndefined()
    expect(localStorage.getItem(ASKED)).toBe('1')
  })

  it('asks early only once per browser', async () => {
    run()
    await settle()
    expect(localStorage.getItem(ASKED)).toBe('1')
    delete (window as W).__mcThemeBoot
    // A workspace that never saved a mode leaves mc-theme absent for good.
    localStorage.removeItem('mc-theme')
    run()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect((window as W).__mcThemeBoot).toBeUndefined()
  })

  it('asks again on the next load when the early answer was not ok', async () => {
    fetchMock.mockImplementationOnce(() => Promise.resolve(new Response('busy', { status: 503 })))
    run()
    await settle()
    expect(localStorage.getItem(ASKED)).toBeNull()
  })
})

describe('api.themeBoot', () => {
  const endpoints = (send: ReturnType<typeof vi.fn>) => createThemesEndpoints({
    j: (r: Response) => r.json(), jfetch: send,
  } as unknown as ClientTransport).themeEditing

  it('takes the head script answer once, then asks the gateway', async () => {
    const send = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ mode: 'light' }))))
    ;(window as W).__mcThemeBoot = Promise.resolve(new Response(JSON.stringify(BOOT)))
    const api = endpoints(send)
    await expect(api.themeBoot()).resolves.toMatchObject({ mode: 'dark' })
    expect(send).not.toHaveBeenCalled()
    await expect(api.themeBoot()).resolves.toMatchObject({ mode: 'light' })
    expect(send).toHaveBeenCalledWith('/api/theme/boot')
  })

  it('asks again when the head script answer was not ok', async () => {
    const send = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ mode: 'light' }))))
    ;(window as W).__mcThemeBoot = Promise.resolve(new Response('Not Found', { status: 404 }))
    await expect(endpoints(send).themeBoot()).resolves.toMatchObject({ mode: 'light' })
    expect(send).toHaveBeenCalledWith('/api/theme/boot')
  })

  it('asks again when the head script request failed', async () => {
    const send = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ mode: 'light' }))))
    ;(window as W).__mcThemeBoot = Promise.reject(new TypeError('Failed to fetch'))
    await expect(endpoints(send).themeBoot()).resolves.toMatchObject({ mode: 'light' })
    expect(send).toHaveBeenCalledTimes(1)
  })
})
