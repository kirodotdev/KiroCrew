/**
 * Screenshot harness for the export size line on Settings > Imports.
 *
 * Runs a REAL built SPA behind the shared static server and answers every
 * /api/** call from fixtures, so no gateway and no auth is needed. The export
 * answers a 2.5 MB archive (2.2 MB for a memory-only export) and states a 2 MB
 * import limit, so a build that reads
 * the limit shows the line saying the backup is larger than Import accepts.
 * Pass another build's dist to shoot it with the same fixtures, and `chats` to tick
 * Include chat history before the download, or `memory` to export memory only.
 *
 * Usage: node scripts/capture-59387-export-over-import-limit.mjs [outDir] [dist] [file] [chats|memory]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { DEFAULT_DIST, serveDist } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../.github/screenshots/export-over-import-limit'
const DIST = process.argv[3] || DEFAULT_DIST
const FILE = process.argv[4] || 'after.png'
const MODE = process.argv[5] || ''
mkdirSync(OUT, { recursive: true })

const ARCHIVE_BYTES = MODE === 'memory' ? 2_200_000 : 2_500_000
const IMPORT_LIMIT_BYTES = 2_000_000

async function extra(path, route) {
  if (path !== '/api/portability/export') return false
  await route.fulfill({
    status: 200,
    contentType: 'application/zip',
    headers: {
      'Content-Disposition': 'attachment; filename="kirocrew-export.zip"',
      'X-Kirocrew-Import-Max-Bytes': String(IMPORT_LIMIT_BYTES),
    },
    body: Buffer.alloc(ARCHIVE_BYTES),
  })
  return true
}

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1200, height: 900 }, deviceScaleFactor: 2, acceptDownloads: true })
const page = await context.newPage()
logPageProblems(page)
await stubDashboardApi(page, { extra })

try {
  await page.goto(`${base}/settings?tab=imports`, { waitUntil: 'domcontentloaded' })
  const main$ = page.locator('#main-content')
  if (MODE === 'memory') {
    await main$.getByRole('checkbox', { name: /export memory only/i }).check()
    await main$.getByRole('button', { name: /download memory export/i }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Export memory' }).click()
  } else {
    if (MODE === 'chats') await main$.getByRole('checkbox', { name: 'Include chat history' }).check()
    await main$.getByRole('button', { name: /download export/i }).click()
  }
  // The size line renders in the same update as this status line.
  await main$.getByText('Download started.').waitFor({ state: 'visible', timeout: 15000 })
  const line = main$.getByTestId('portability-export-too-large')
  console.log(`size line: ${(await line.count()) ? await line.textContent() : 'none'}`)
  await page.screenshot({ path: `${OUT}/${FILE}` })
  console.log(`wrote ${OUT}/${FILE}`)
} finally {
  await browser.close()
  srv.close()
}
