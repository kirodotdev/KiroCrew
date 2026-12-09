import { writeFileSync } from 'node:fs'
import { test, expect, type Response } from '@playwright/test'
import { MIGRATED_READS, recordMigratedReads } from './helpers/crewApiDataReads'

// "Load data through the Crew API" (`crew_api_data`). The suite runs once with the
// switch off and once with PLAYWRIGHT_CREW_API_DATA=1 (auth.setup.ts turns it on).
// Off, the sidebar's chat list and an opened chat read `/api/chat/slots*`, as main
// does; on, they read `/v1/crew/owner/chats*` and never the old side.
const ON = process.env.PLAYWRIGHT_CREW_API_DATA === '1'
const SIDE = ON ? 'twin' : 'old'
const [LIST, TRANSCRIPT] = MIGRATED_READS

const isRead = (pattern: RegExp, slot?: string) => (r: Response) => {
  if (r.request().method() !== 'GET') return false
  const path = new URL(r.url()).pathname
  return pattern.test(path) && (slot === undefined || path.endsWith('/' + encodeURIComponent(slot)))
}

test.describe('Load data through the Crew API', () => {
  let ownSlot = ''
  test.afterEach(async ({ page }) => {
    if (ownSlot) await page.request.delete(`/api/chat/slots/${encodeURIComponent(ownSlot)}`)
    ownSlot = ''
  })

  test(`the chat list and an opened chat read the ${ON ? 'Crew API' : 'dashboard'} side`, async ({ page }) => {
    const created = await page.request.post('/api/chat/slots', { data: { agent: 'default' } })
    expect(created.ok(), await created.text()).toBeTruthy()
    const slot = ((await created.json()) as { key: string }).key
    ownSlot = slot

    const record = recordMigratedReads(page)
    const listRead = page.waitForResponse(isRead(LIST[SIDE]))
    const transcriptRead = page.waitForResponse(isRead(TRANSCRIPT[SIDE], slot))
    await page.goto(`/chat?sid=${encodeURIComponent(slot)}`, { waitUntil: 'domcontentloaded' })
    await expect(page.locator(`[data-slot-key="${slot}"] .session-row.session-active`)).toBeVisible({ timeout: 10000 })
    expect((await listRead).status()).toBe(200)
    expect((await transcriptRead).status()).toBe(200)
    record.stop()
    // Kept beside the run's other output, for a reader comparing the two runs.
    writeFileSync(test.info().outputPath('migrated-reads.json'), JSON.stringify(record.reads))

    // Every read went to the side the switch names, the boot reads included.
    expect(record.reads.filter(read => read.side !== SIDE)).toEqual([])
  })
})
