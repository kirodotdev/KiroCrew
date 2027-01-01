import { expect, test } from '@playwright/test'

/**
 * What a chat page asks for while its gateway is still loading itself.
 *
 * Such a gateway answers the requests of the page's first screen and lets every other one
 * wait until it is whole, and a browser has six connections to it. So this list is the
 * page's half of a contract with the gateway's first stage
 * (`docs/system-specs/modules/learn-cron-dashboard.md`, "The first screen of a load"), and
 * the page must be usable with nothing but these answers.
 */
const FILES = ['/', '/chat', '/index.html', '/manifest.json', '/logo.png', '/icon-192.png', '/sw.js']
const READS = ['/api/chat/short-list', '/api/theme/boot', '/api/ui-prefs']
const isFirstScreen = (method: string, path: string): boolean => method === 'GET' && (
  FILES.includes(path) || READS.includes(path) || path.startsWith('/chat/') || path.startsWith('/assets/')
  // One chat's page, and none of the routes below it.
  || (path.startsWith('/api/chat/slots/') && path.split('/').length === 5))

// A worker would make the document's requests out of this page's sight.
test.use({ serviceWorkers: 'block' })

test.afterEach(async ({ page }) => {
  // A list read still inside route.fetch when the test ends throws once the page
  // closes; drop the handler so it cannot fail the test.
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('a page whose gateway is still loading asks for the list and its chat, and opens another', async ({ page, request }) => {
  const seeded: string[] = []
  for (const title of ['first-screen-open', 'first-screen-other']) {
    const slot = await (await request.post('/api/chat/slots', { data: { agent: 'default' } })).json()
    await request.patch(`/api/chat/slots/${slot.key}/title`, { data: { title } })
    seeded.push(slot.key)
  }
  const [open, other] = seeded
  const row = (key: string) => page.locator(`[data-slot-key="${key}"] .session-row`)

  // A visit that leaves this browser knowing its chat and the edition's preview lock.
  await page.goto(`/chat?sid=${open}`, { waitUntil: 'domcontentloaded' })
  await expect(row(open)).toHaveClass(/session-active/, { timeout: 15000 })
  await expect.poll(() => page.evaluate(() => [
    localStorage.getItem('mc-active-slot-chat'), localStorage.getItem('kc-locked-controls') !== null,
  ])).toEqual([open, true])

  // The gateway says it is still loading, and leaves the page's socket waiting.
  await page.route('**/api/chat/short-list', async route => {
    const response = await route.fetch()
    await route.fulfill({ response, headers: { ...response.headers(), 'x-crew-start': '1' } })
  })
  await page.addInitScript(() => {
    class Waiting extends EventTarget {
      static readonly CONNECTING = 0
      static readonly OPEN = 1
      static readonly CLOSING = 2
      static readonly CLOSED = 3
      readyState = 0
      send() {}
      close() {}
    }
    window.WebSocket = Waiting as unknown as typeof WebSocket
  })
  // The visit above is over, with whatever it was still asking for.
  await page.goto('about:blank')
  const asked: string[] = []
  page.on('request', r => { asked.push(`${r.method()} ${new URL(r.url()).pathname}`) })
  await page.goto('/chat', { waitUntil: 'domcontentloaded' })

  await expect(row(open)).toHaveClass(/session-active/, { timeout: 15000 })
  await expect(page.locator('[data-composer-input]').first()).toBeVisible()
  await row(other).click()
  await expect(row(other)).toHaveClass(/session-active/)
  await expect.poll(() => asked).toContain(`GET /api/chat/slots/${other}`)

  expect(asked).toContain(`GET /api/chat/slots/${open}`)
  expect(asked.filter(line => {
    const [method, path] = line.split(' ')
    return !isFirstScreen(method, path)
  })).toEqual([])
})
