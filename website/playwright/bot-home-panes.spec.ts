import { randomUUID } from 'node:crypto'
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { test, expect, type Page } from '@playwright/test'

/**
 * A Bot's page with its home channel (Feature Preview `bot_messaging`, on by
 * default): the header switch says what each view shows, the messages view
 * links from the Bot's working status to its live steps in the working transcript,
 * and a reply typed in the transcript view goes to the home channel. Driven
 * through the real UI against the harness gateway; the Bot's turn is the fake
 * backend's `[[SLOW_HOLD:<token>]]` stream, held open until the spec has seen
 * the working state, so the turn really runs and its end is no race.
 */

// These writes must never target an operator gateway.
test.beforeEach(() => {
  expect(process.env.KIROCREW_E2E_EPHEMERAL, 'Use the isolated gateway E2E harness').toBe('1')
})

const shot = (page: Page, name: string) =>
  page.screenshot({ path: test.info().outputPath(`${name}.png`) })

test('@needs-agent a Bot page names its two views, links its live steps, and takes a reply from the transcript', async ({ page, request }) => {
  test.setTimeout(90_000)
  const holds = process.env.KIROCREW_E2E_FAKE_ACP_HOLD_DIR
  expect(holds, 'the harness names the fake backend hold directory').toBeTruthy()
  const token = `panes-${randomUUID().slice(0, 8)}`
  // The held turn ends however the spec ends.
  const release = () => writeFileSync(join(holds!, token), '')
  try {
    const name = `Panes${randomUUID().slice(0, 6)}`
    const created = await request.post('/api/agents', { data: { name, kiro_agent: 'kirocrew' } })
    expect(created.ok(), await created.text()).toBeTruthy()

    await page.goto(`/members?member=${encodeURIComponent(name)}`)
    const stream = page.getByTestId('bot-home-stream')
    await expect(stream).toBeVisible({ timeout: 20_000 })

    // a. The switch says what the view it leads to shows.
    const toggle = page.getByTestId('bot-home-transcript-toggle')
    await expect(toggle).toHaveAttribute('title', `Working transcript: ${name}'s own chat, with every step it takes`)

    // A post starts a turn of the Bot's own chat.
    const box = stream.getByTestId('bot-messaging-input')
    await box.fill(`[[SLOW_HOLD:${token}]]\nsummarise the open issues`)
    await box.press('Enter')
    await expect(stream.getByTestId('bot-home-rows')).toContainText('summarise the open issues')

    // The transcript shows the turn's live steps.
    await toggle.click()
    await expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await expect(toggle).toHaveAttribute('title', 'Back to messages: the conversation everyone here posts in')
    await expect(page.getByTestId('chat-pane-read-only-footer')).toBeVisible()
    await expect(page.getByText('fake slow chunk', { exact: false }).first()).toBeVisible({ timeout: 20_000 })

    // b. Back on the messages, the status line over the composer links to the live steps.
    await toggle.click()
    const working = stream.getByTestId('bot-home-working-open')
    await expect(working).toHaveText('See the live steps', { timeout: 10_000 })
    await shot(page, '1-messages-working')

    // Its link opens the transcript, where the steps are.
    await working.click()
    const footer = page.getByTestId('chat-pane-read-only-footer')
    await expect(footer).toBeVisible()
    await expect(toggle).toHaveAttribute('aria-pressed', 'true')

    // c. The transcript's footer is the home channel's composer.
    await expect(footer.getByTestId('bot-home-transcript-reply-to')).toHaveText(`Replies go to ${name}'s messages.`)
    const reply = footer.getByTestId('bot-messaging-input')
    await reply.fill('follow-up from the transcript')
    await shot(page, '2-transcript-reply')
    await reply.press('Enter')
    await expect(reply).toHaveValue('')
    // Still on the transcript: replying does not switch views.
    await expect(toggle).toHaveAttribute('aria-pressed', 'true')
    release()

    // The reply is in the home channel.
    await toggle.click()
    await expect(stream.getByTestId('bot-home-rows')).toContainText('follow-up from the transcript')
    await shot(page, '3-messages-after-reply')
  } finally {
    release()
  }
})
