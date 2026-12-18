import { randomUUID } from 'node:crypto'
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { test, expect, type Locator } from '@playwright/test'

/**
 * Scroll keys in a file opened from a Bot's Workspace tab.
 *
 * The Bot page mounts its side panel inside `<main tabindex="-1">`. The scroll
 * keys move the focused element or one of its ancestors, and the file's scroll
 * box is below `<main>`. A click in the text must therefore focus that box,
 * or Page Down does nothing. happy-dom scrolls nothing by key, so only a real
 * browser can press them; `MarkdownPanel.scrollKeys.test.tsx` pins the focus
 * target.
 */

const FILE = 'scroll-keys.md'
const DOC = '# Scroll keys\n\n' + Array.from({ length: 30 }, (_, n) =>
  `## Section ${n + 1}\n\nParagraph of section ${n + 1}. The quick brown fox jumps over the lazy dog, again and again, so the line wraps.\n`).join('\n')

// This test writes a file into the gateway's data home, which must be a disposable one.
test.beforeEach(() => {
  expect(process.env.KIROCREW_E2E_EPHEMERAL, 'Use the isolated gateway E2E harness').toBe('1')
})

/** The box that scrolls `text`, with its offset and whether it holds focus. */
function scrollState(text: Locator) {
  return text.evaluate(el => {
    let box = el.parentElement
    while (box && !(/auto|scroll/.test(getComputedStyle(box).overflowY) && box.scrollHeight > box.clientHeight)) box = box.parentElement
    return { top: box ? Math.round(box.scrollTop) : -1, focused: !!box && document.activeElement === box }
  })
}

/** The offset once a key's animated scroll has stopped. */
async function settledTop(text: Locator) {
  let last = -1
  await expect.poll(async () => {
    const { top } = await scrollState(text)
    const still = top === last
    last = top
    return still
  }).toBe(true)
  return last
}

test("Page Down scrolls a rendered markdown file opened from a Bot's workspace after a click in the text", async ({ page, request }) => {
  const name = `Scroll${randomUUID().slice(0, 6)}`
  const created = await request.post('/api/agents', { data: { name, kiro_agent: 'kirocrew' } })
  expect(created.ok(), await created.text()).toBeTruthy()
  const { member_id: slug } = await created.json() as { member_id: string }
  // Opening the Bot's chat is what resolves its workspace to a folder on disk.
  // Done here, before the page loads, so the page's first list of chats names it.
  const opened = await request.post(`/api/members/${slug}/thread`)
  expect(opened.ok(), await opened.text()).toBeTruthy()
  const { slot_key: slotKey } = await opened.json() as { slot_key: string }
  const slots = await (await request.get('/api/chat/slots')).json() as { key: string; project: string }[]
  const workspace = slots.find(slot => slot.key === slotKey)?.project
  expect(workspace, 'the Bot chat has no workspace folder').toBeTruthy()
  writeFileSync(join(workspace!, FILE), DOC)

  await page.goto(`/members?member=${encodeURIComponent(name)}`)
  // The roster read and the page's lazy chunk come first.
  await expect(page.getByTestId('member-identity-pill')).toBeVisible({ timeout: 20_000 })
  await page.getByRole('tab', { name: 'Workspace' }).click()
  await page.getByTestId('files-view-browse').click()
  await page.locator(`[data-item-path="${FILE}"]`).click()

  const paragraph = page.getByText('Paragraph of section 1.', { exact: false })
  await expect(paragraph).toBeVisible()
  await paragraph.click()
  // Soft: without the focus the keys below fail too, and they are the report.
  expect.soft(await scrollState(paragraph)).toEqual({ top: 0, focused: true })

  await page.keyboard.press('PageDown')
  await expect.poll(async () => (await scrollState(paragraph)).top).toBeGreaterThan(0)
  await settledTop(paragraph)
  await page.keyboard.press('PageUp')
  await expect.poll(async () => (await scrollState(paragraph)).top).toBe(0)
})
