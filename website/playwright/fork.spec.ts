import { test, expect } from '@playwright/test'

/**
 * E2E test for the "Fork session" feature.
 *
 * Exercises the full round-trip: send message → wait for assistant reply →
 * click fork button → verify new tab.
 *
 * Tagged @needs-agent, so it runs only when an agent turn is available. The e2e
 * harness supplies one through a fake KAS engine root that runs the stub ACP
 * backend, which answers deterministically and offline. A missing reply is a failure, not
 * an environment gap.
 */

test.describe('Fork Session E2E', { tag: '@needs-agent' }, () => {
  // The session each test starts in, so a fork can be told apart from it.
  let parentKey = ''

  test.beforeEach(async ({ page }) => {
    // Auth is handled by the 'setup' project (playwright.config.ts), which
    // exchanges PLAYWRIGHT_TOKEN for a cookie and persists it via storageState.
    // Tests just navigate straight to /chat with the cookie already attached.
    // 'domcontentloaded', like every other spec: /chat holds a live connection
    // to the gateway, so 'networkidle' (500 ms with no traffic) is never
    // guaranteed to arrive inside goto's 10 s budget. Readiness is the
    // composer becoming visible, asserted below.
    await page.goto('/chat', { waitUntil: 'domcontentloaded' })
    // Dismiss first-run theme picker modal if present.
    const letsGo = page.getByRole('button', { name: /let's go/i })
    if (await letsGo.isVisible({ timeout: 2000 }).catch(() => false)) {
      await letsGo.click()
    }
    // The old session's composer remains visible while creation is pending.
    // Wait for this new slot to activate before typing or observing its reply.
    const newChatButton = page.getByRole('button', { name: 'New chat session', exact: true })
    await expect(newChatButton).toBeVisible()
    const createdResponse = page.waitForResponse(response =>
      response.request().method() === 'POST' && new URL(response.url()).pathname === '/api/chat/slots',
    )
    await newChatButton.click()
    const created = await createdResponse
    expect(created.ok(), await created.text()).toBeTruthy()
    const { key } = await created.json() as { key: string }
    expect(key).toBeTruthy()
    parentKey = key
    await expect(page).toHaveURL(url => url.searchParams.get('sid') === key)
    await expect(page.getByPlaceholder(/message/i)).toBeVisible({ timeout: 10000 })
    // Let paint settle so the recording isn't black for the first frames.
    if (process.env.PLAYWRIGHT_VIDEO === '1') await page.waitForTimeout(500)
  })

  test('fork button appears on assistant message and creates new tab', async ({ page }) => {
    test.setTimeout(120000)
    // Send a message that should elicit a short assistant reply.
    const messageInput = page.getByPlaceholder(/message/i)
    await messageInput.fill('reply with a single word: ready')
    await page.keyboard.press('Enter')

    // The assistant reply carries a stable server id, so Fork is immediately
    // available from one overflow trigger outside the crowded inline action row.
    const target = page.locator('[data-role="assistant"]').last()
    await expect(target).toBeVisible({ timeout: 60000 })
    await target.hover({ force: true })
    const more = target.getByTestId('assistant-more-actions')
    await expect(more).toBeVisible()
    await more.click({ force: true })
    const forkButton = page.getByTestId('fork-from-here')
    await expect(forkButton).toBeVisible()
    await expect(forkButton).toBeEnabled()
    await expect(page.getByTestId('fork-unavailable-reason')).toHaveCount(0)
    // The overflow trigger is Share's permanent home, so it renders even when
    // fork is a ROW button; fork itself must not have moved inside it.
    await expect(page.getByTestId('assistant-more-actions')).toHaveCount(1)

    // GIF-only pauses: skip in normal CI to keep tests fast.
    if (process.env.PLAYWRIGHT_VIDEO === '1') await page.waitForTimeout(1500)
    const forkResponse = page.waitForResponse(response =>
      response.request().method() === 'POST' && new URL(response.url()).pathname.endsWith('/fork'),
    )
    await forkButton.click()
    const forked = await forkResponse
    expect(forked.ok(), await forked.text()).toBeTruthy()
    const { key: forkKey, title: bornTitle } = await forked.json() as { key: string; title: string }
    expect(forkKey).toBeTruthy()
    // A fork is a new session, never the parent reopened under its own key.
    expect(forkKey).not.toBe(parentKey)
    // The fork is born named for its parent, behind the "↳ " fork marker.
    expect(bornTitle).toMatch(/^↳ Fork of /)

    // The fork opens as the active session, and its sidebar row carries the
    // "↳ " fork marker. The birth title "↳ Fork of <parent>" is transient: the
    // fork's background title pass renames the child after the question it
    // branched at, and the stub backend answers that pass at once, so the
    // rename can land before the row first paints. The marker survives the
    // rename, so the row's title is asserted on the marker alone.
    await expect(page).toHaveURL(url => url.searchParams.get('sid') === forkKey, { timeout: 10000 })
    const forkTitle = page.locator(`[data-slot-key="${forkKey}"] [data-session-title]`).first()
    await expect(forkTitle).toHaveText(/^↳ /, { timeout: 10000 })
    if (process.env.PLAYWRIGHT_VIDEO === '1') await page.waitForTimeout(2000)
  })
})


const HARNESS_GATEWAY = process.env.KIROCREW_E2E_EPHEMERAL === '1'

test.describe('Forking from long timestamped sessions', () => {
  test('forks immediately without loading earlier messages in the client', async ({ page, request }) => {
    test.skip(!HARNESS_GATEWAY, 'the 1,000-message fixture requires the ephemeral E2E gateway')
    test.setTimeout(120_000)

    const messages = Array.from({ length: 1_000 }, (_, index) => ({
      role: index % 2 === 0 ? 'user' : 'assistant',
      content: `Long-chat fork reproduction ${String(index).padStart(4, '0')}`,
      ts: new Date(Date.UTC(2026, 0, 1, 0, 0, 0, index)).toISOString(),
    }))
    const imported = await request.post('/api/chat/slots/import', {
      data: {
        bundle_version: 1,
        title: 'Long timestamped fork reproduction',
        origin: 'playwright e2e',
        agent: '',
        messages,
      },
    })
    expect(imported.status(), `session import failed: ${await imported.text()}`).toBeLessThan(300)
    const { key } = await imported.json() as { key: string }
    let forkKey = ''

    try {
      const olderPageRequests: number[] = []
      await page.route('**/api/chat/slots/**', async route => {
        const url = new URL(route.request().url())
        if (route.request().method() === 'GET' && url.searchParams.has('before')) {
          olderPageRequests.push(Number(url.searchParams.get('before')))
          await new Promise(resolve => setTimeout(resolve, 250))
        }
        await route.continue()
      })

      await page.goto(`/chat/long-timestamped-fork-reproduction?sid=${encodeURIComponent(key)}`, {
        waitUntil: 'domcontentloaded',
      })
      const dismissUpdate = page.getByRole('button', { name: 'Dismiss' })
      if (await dismissUpdate.isVisible({ timeout: 5_000 }).catch(() => false)) {
        await dismissUpdate.click()
        await expect(dismissUpdate).toBeHidden()
      }
      await expect(page.getByPlaceholder(/message/i)).toBeVisible({ timeout: 10_000 })

      const target = page.locator('[data-role="assistant"]').last()
      await expect(target).toBeVisible({ timeout: 10_000 })
      await target.hover({ force: true })

      // A server-issued message identity makes the target actionable immediately:
      // one overflow trigger, no disabled countdown walk, and no client history fetch.
      const more = target.getByTestId('assistant-more-actions')
      await expect(more).toBeVisible()
      await more.click({ force: true })
      const fork = page.getByTestId('fork-from-here')
      await expect(fork).toBeVisible()
      await expect(fork).toBeEnabled()
      await expect(page.getByTestId('fork-unavailable-reason')).toHaveCount(0)
      expect(olderPageRequests).toEqual([])

      const forkResponse = page.waitForResponse(response =>
        response.request().method() === 'POST' && response.url().endsWith('/fork'),
      )
      await fork.click({ force: true })
      const forkBody = await (await forkResponse).json() as { key?: string }
      forkKey = forkBody.key || ''
      await expect(page.getByText(/Fork of /).first()).toBeVisible({ timeout: 10_000 })
      expect(olderPageRequests).toEqual([])
    } finally {
      if (forkKey) await request.delete(`/api/chat/slots/${encodeURIComponent(forkKey)}`)
      await request.delete(`/api/chat/slots/${encodeURIComponent(key)}`)
    }
  })
})
