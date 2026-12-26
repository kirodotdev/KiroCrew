/**
 * Screenshots of the Knowledge detail view for a markdown chunk whose tags are a
 * JSON array string ('["content_type:markdown"]').
 *
 * Drives the ISOLATED capture entry (website/capture/knowledge-detail-markdown-tags.html),
 * which mounts the REAL DetailView with the item seeded into its query key.
 *
 * The run ASSERTS how the content rendered before writing a frame: `--expect after`
 * needs a rendered heading and list and no raw <pre>; `--expect before` needs the
 * raw <pre> with the literal "## " and no heading.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6811 --strictPort   # in another shell
 *   node scripts/capture-knowledge-detail-markdown-tags.mjs http://127.0.0.1:6811 \
 *        ../temp-screenshots/knowledge-detail [--expect after|before]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6811'
const OUT = process.argv[3] || '../temp-screenshots/knowledge-detail'
const expectArg = process.argv.indexOf('--expect')
const EXPECT = expectArg > -1 ? process.argv[expectArg + 1] : 'after'
if (!['after', 'before'].includes(EXPECT)) {
  throw new Error(`--expect must be after|before, got ${EXPECT}`)
}
mkdirSync(OUT, { recursive: true })

const run = async () => {
  const browser = await chromium.launch(
    process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE
      ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE }
      : undefined,
  )
  let failed = 0
  for (const theme of ['dark', 'light']) {
    const ctx = await browser.newContext({
      viewport: { width: 1100, height: 800 },
      deviceScaleFactor: 2,
      colorScheme: theme,
    })
    const page = await ctx.newPage()
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    await page.goto(`${BASE}/capture/knowledge-detail-markdown-tags.html?theme=${theme}`, {
      waitUntil: 'networkidle',
    })
    try {
      await page.waitForSelector('[data-capture-root]', { timeout: 15000 })
      await page.getByText('Cut the release branch').first().waitFor({ timeout: 10000 })
    } catch {
      console.error(
        `  FAIL ${theme}: the view never rendered` + (errors.length ? ` (${errors[0]})` : ''),
      )
      failed += 1
      await ctx.close()
      continue
    }

    const shape = await page.$eval('[data-capture-root]', root => ({
      heading: [...root.querySelectorAll('h2')].some(h => h.textContent?.includes('Release checklist')),
      listItems: root.querySelectorAll('li').length,
      rawPre: [...root.querySelectorAll('pre')].some(p => p.textContent?.includes('## Release checklist')),
    }))
    const ok = EXPECT === 'after'
      ? shape.heading && shape.listItems >= 3 && !shape.rawPre
      : shape.rawPre && !shape.heading
    if (!ok) {
      console.error(`  FAIL ${theme}: --expect ${EXPECT} but saw ${JSON.stringify(shape)}`)
      failed += 1
      await ctx.close()
      continue
    }

    const target = await page.$('[data-capture-root]')
    await target.screenshot({ path: `${OUT}/${EXPECT}-${theme}.png` })
    console.log(`  ${theme}/${EXPECT} -> ${JSON.stringify(shape)}`)
    await ctx.close()
  }
  await browser.close()
  if (failed) {
    console.error(`${failed} frame(s) failed`)
    process.exit(1)
  }
}

run()
