/** Opening the folder-workers capture page leaves the dashboard's saved preferences alone. */
import { afterEach, expect, it, vi } from 'vitest'

vi.mock('../../capture/localSidebarFixture', async (original) => ({
  ...await original<typeof import('../../capture/localSidebarFixture')>(),
  mountLocalSidebar: vi.fn(),
}))

const saved = window.localStorage
const realFetch = window.fetch
afterEach(() => {
  Object.defineProperty(window, 'localStorage', { configurable: true, value: saved })
  window.fetch = realFetch
  saved.clear()
})

it('seeds its own storage, not the saved one', async () => {
  const mine = { 'mc-chat-config': '{"sendOnEnter":"ctrl-enter"}', 'mc-theme': 'light', 'mc-sidebar-width': '400' }
  for (const [key, value] of Object.entries(mine)) saved.setItem(key, value)

  await import('../../capture/folder-workers-mark')

  expect(window.localStorage).not.toBe(saved)
  expect(JSON.parse(window.localStorage.getItem('mc-chat-config')!)).toEqual({ tagColumnsEnabled: false })
  expect(window.localStorage.getItem('mc-sidebar-width')).toBe('420')
  expect(Object.fromEntries(Object.keys(mine).map((key) => [key, saved.getItem(key)]))).toEqual(mine)
})
