/**
 * Kiro Crew Server, in the browser: a person connects their dashboard to a
 * server, runs a chat on one of its runners, shares it with a colleague, and
 * finds a suspended chat again.
 *
 * Not part of the shared-gateway run: it needs a server, a runner and a sandbox
 * service beside a gateway with Session Environments on. `test/e2e/test_kirocrew_server_ui.py`
 * starts them, names the server in KIROCREW_SERVER_URL and opts this file in with
 * PLAYWRIGHT_RUN_KIROCREW_SERVER=1. Nothing is mocked but the model and the sandboxes.
 *
 * With KIROCREW_SERVER_SHOTS set to a folder, each step also leaves a picture there, dark
 * and light, at twice the size.
 */
import path from 'node:path'
import { test, expect, type Browser, type Page } from '@playwright/test'

const SERVER = process.env.KIROCREW_SERVER_URL || ''
const SHOTS = process.env.KIROCREW_SERVER_SHOTS || ''
const REPLY = 'pong from the fake ACP backend'
/** A first reply also waits for its runner, which in a sandbox has to start. */
const FIRST_REPLY_MS = 90_000

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return
  for (const colorScheme of ['dark', 'light'] as const) {
    await page.emulateMedia({ colorScheme })
    // The dashboard follows in its next render; the sign-in page is plain CSS and has no mode.
    await expect(page.locator(`html[data-mode="${colorScheme}"], html:not([data-mode])`)).toHaveCount(1)
    await page.screenshot({ path: path.join(SHOTS, `${name}-${colorScheme}.png`), animations: 'disabled' })
  }
}

/** The server's own pages, signed in as somebody else than this dashboard's owner. */
async function portal(browser: Browser, email: string, name: string): Promise<Page> {
  const context = await browser.newContext({ baseURL: SERVER, storageState: undefined, deviceScaleFactor: SHOTS ? 2 : 1 })
  const page = await context.newPage()
  await page.goto('/')
  await page.getByTestId('sign-in-dev-open').click()
  const form = page.getByTestId('sign-in-dev')
  await form.getByLabel('Email').fill(email)
  await form.getByLabel('Name', { exact: true }).fill(name)
  await form.getByRole('button').click()
  await expect(page.getByTestId('home-running')).toBeVisible()
  return page
}

/** Connect this dashboard to the server as Ada, in the tab its sign-in opens. */
async function connect(page: Page): Promise<void> {
  await page.goto('/settings/session-environments')
  await page.getByRole('radio', { name: 'Kiro Crew Server' }).check()
  await page.getByTestId('connected-server-url').fill(SERVER)
  await page.getByTestId('connected-server-continue').click()
  await expect(page.getByTestId('connected-server-identity')).toBeVisible()
  await shot(page, 'connect-1-server')
  const opened = page.waitForEvent('popup')
  await page.getByTestId('connected-server-sign-in').click()
  const tab = await opened
  const signIn = tab.locator('form[action="/auth/dev-login"]')
  await signIn.getByLabel('Email').fill('ada@example.com')
  await signIn.getByLabel('Name').fill('Ada')
  await signIn.getByRole('button').click()
  await expect(tab.getByRole('button', { name: 'Allow' })).toBeVisible()
  await shot(tab, 'connect-2-allow')
  await tab.getByRole('button', { name: 'Allow' }).click()
  await expect(page.getByTestId('connected-server-disconnect')).toBeVisible({ timeout: 15_000 })
  await shot(page, 'connect-3-connected')
}

/** A new chat set to run on the server; its slot. */
async function chatOnServer(page: Page): Promise<string> {
  const created = await page.request.post('/api/chat/slots', { data: { agent: 'default' } })
  expect(created.ok(), await created.text()).toBeTruthy()
  const slot = ((await created.json()) as { key: string }).key
  await page.goto(`/chat?sid=${encodeURIComponent(slot)}`)
  await expect(page.locator(`[data-slot-key="${slot}"] .session-row.session-active`)).toBeVisible()
  await page.getByTestId('composer-environment-chip').click()
  const place = page.getByRole('menuitemradio').filter({ hasText: 'free' })
  await expect(place).toBeVisible()
  await shot(page, 'chat-1-pick-a-runner')
  await place.click()
  await expect(page.getByRole('menuitemradio')).toHaveCount(0)
  return slot
}

/** Send `text` and wait for the `nth` reply of the chat. */
async function say(page: Page, text: string, nth: number): Promise<void> {
  await page.getByPlaceholder(/message/i).fill(text)
  await page.keyboard.press('Enter')
  const transcript = page.getByLabel('Chat messages', { exact: true })
  await expect(transcript.getByText(REPLY)).toHaveCount(nth, { timeout: FIRST_REPLY_MS })
}

/** Let go of the person's one runner, as a chat left alone does after a while. */
async function letGo(server: Page): Promise<void> {
  const headers = { Origin: SERVER, 'X-PCS-CSRF': (await (await server.request.get('/api/v1/me')).json()).csrf }
  const { leases } = await (await server.request.get('/api/v1/leases')).json()
  const released = await server.request.post(`/api/v1/leases/${leases[0].id}/release`, { data: {}, headers })
  expect(released.ok(), await released.text()).toBeTruthy()
}

test.describe('Kiro Crew Server @kirocrew-server', () => {
  if (SHOTS) test.use({ deviceScaleFactor: 2 })
  test.describe.configure({ timeout: 180_000 })

  test('a chat runs on a runner of the server its person connected to, and is shared from there', async ({ page, browser }) => {
    const bo = await portal(browser, 'bo@example.com', 'Bo')
    await expect(bo.getByTestId('session-row')).toHaveCount(0)
    await connect(page)
    const slot = await chatOnServer(page)
    await say(page, 'Plan the spring release', 1)
    await shot(page, 'chat-2-answered')

    await page.locator(`[data-slot-key="${slot}"] .session-row`).click({ button: 'right' })
    await page.getByRole('menuitem', { name: 'Share…' }).click()
    await page.getByTestId('share-people').fill('bo@example.com')
    await page.keyboard.press('Enter')
    await shot(page, 'share-1-people')
    await page.getByTestId('share-save').click()
    await expect(page.getByTestId('share-dialog')).toHaveCount(0)

    await expect(async () => {
      await bo.reload()
      await expect(bo.getByTestId('session-row')).toHaveCount(1)
    }).toPass()
    await shot(bo, 'share-2-seen-by-bo')
    await bo.context().close()
  })

  test('a suspended chat comes back with the next message', async ({ page, browser }) => {
    await connect(page)
    await chatOnServer(page)
    await say(page, 'Draft the notes', 1)

    const ada = await portal(browser, 'ada@example.com', 'Ada')
    const row = ada.getByTestId('lease-row').first()
    await expect(row).toHaveAttribute('data-state', 'active')
    await letGo(ada)
    await expect(row).toHaveAttribute('data-state', 'parked', { timeout: 60_000 })
    await shot(ada, 'suspend-1-suspended')

    await say(page, 'And the summary', 2)
    await expect(async () => {
      await ada.reload()
      await expect(row).toHaveAttribute('data-state', 'active')
    }).toPass()
    await shot(page, 'suspend-2-back')
    await ada.context().close()
  })
})
