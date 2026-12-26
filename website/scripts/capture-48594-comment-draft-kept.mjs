/** Real-browser evidence for #48594: a comment, reply or edit box keeps its
 *  text while the write is on the wire and after the write is refused.
 *
 * Drives website/capture/artifact-comment-draft-kept.html (the REAL file-viewer
 * comments sidebar and the REAL thread popover over a fetch stub). Asserted per theme:
 *  1-pending:      ?mode=hold. A sent sidebar reply and a sent popover reply stay
 *                  in their boxes, read-only, with Reply disabled and spinning.
 *  2-refused:      ?mode=refuse. A refused sidebar reply, a refused add and a
 *                  refused popover reply keep their text beside the failure notice.
 *  3-edit-refused: ?mode=refuse. A refused edit keeps its text beside the notice.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6825 --strictPort    # in another shell (website/)
 *   node scripts/capture-48594-comment-draft-kept.mjs http://127.0.0.1:6825 ../temp-screenshots/48594
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6825'
const OUT = process.argv[3] || '../temp-screenshots/48594'
mkdirSync(OUT, { recursive: true })

const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
const check = (label, ok) => {
  console.log(`${label} => ${ok ? 'OK' : 'FAIL'}`)
  if (!ok) failures++
}

async function open(theme, mode) {
  const page = await browser.newPage({ viewport: { width: 860, height: 560 } })
  page.on('pageerror', e => { console.error(`[${theme}] pageerror:`, e.message); failures++ })
  await page.goto(`${BASE}/capture/artifact-comment-draft-kept.html?theme=${theme}&mode=${mode}`, { waitUntil: 'networkidle' })
  const sidebar = page.getByTestId('sidebar')
  await sidebar.getByText('Name the two teams piloting this.').first().waitFor({ state: 'visible', timeout: 15000 })
  return { page, sidebar, popover: page.getByRole('dialog') }
}

async function sendSidebarReply(sidebar, text) {
  await sidebar.getByRole('button', { name: 'Reply', exact: true }).first().click()
  const box = sidebar.getByPlaceholder('Reply…')
  await box.fill(text)
  await sidebar.getByRole('button', { name: 'Reply', exact: true }).last().click()
  return box
}

async function sendPopoverReply(popover, text) {
  const box = popover.getByPlaceholder('Reply…')
  await box.fill(text)
  await popover.getByRole('button', { name: 'Reply', exact: true }).last().click()
  return box
}

const isReadOnly = box => box.evaluate(el => el.readOnly)
/** Waits until the stub has answered `n` writes and no box still shows one in flight. */
const settled = (page, n) => page.waitForFunction(count =>
  window.__answeredWrites >= count && document.querySelectorAll('textarea[aria-busy="true"]').length === 0, n)

for (const theme of ['dark', 'light']) {
  {
    const { page, sidebar, popover } = await open(theme, 'hold')
    const sBox = await sendSidebarReply(sidebar, 'Platform and Billing, starting in July.')
    const pBox = await sendPopoverReply(popover, 'Agreed, two weeks is short.')
    await page.waitForFunction(() => document.querySelectorAll('textarea[aria-busy="true"]').length === 2)
    check(`[${theme}] sidebar reply read-only while sending`, await isReadOnly(sBox))
    check(`[${theme}] sidebar reply keeps text while sending`, (await sBox.inputValue()) === 'Platform and Billing, starting in July.')
    check(`[${theme}] sidebar Reply disabled while sending`, await sidebar.getByRole('button', { name: 'Reply', exact: true }).last().isDisabled())
    check(`[${theme}] popover reply read-only while sending`, await isReadOnly(pBox))
    check(`[${theme}] popover Reply disabled while sending`, await popover.getByRole('button', { name: 'Reply', exact: true }).last().isDisabled())
    for (const [name, host] of [['sidebar', sidebar], ['popover', popover]]) {
      const send = host.getByRole('button', { name: 'Reply', exact: true }).last()
      check(`[${theme}] ${name} Reply shows it is sending`,
        (await send.getAttribute('aria-busy')) === 'true' && (await send.locator('svg.animate-spin').count()) === 1)
    }
    await page.mouse.move(5, 5)
    await page.screenshot({ path: `${OUT}/${theme}-1-pending.png` })
    await page.close()
  }
  {
    const { page, sidebar, popover } = await open(theme, 'refuse')
    const sBox = await sendSidebarReply(sidebar, 'Platform and Billing, starting in July.')
    await settled(page, 1)
    await sidebar.getByRole('alert').first().waitFor({ state: 'visible', timeout: 15000 })
    check(`[${theme}] refused sidebar reply keeps text`, (await sBox.inputValue()) === 'Platform and Billing, starting in July.')
    check(`[${theme}] refused sidebar reply box editable again`, !(await isReadOnly(sBox)))
    await sidebar.getByRole('button', { name: /Add comment/ }).click()
    const aBox = sidebar.getByPlaceholder('Add a comment on the whole artifact…')
    await aBox.fill('Add a rollback plan before the pilot.')
    await aBox.press('Enter')
    await settled(page, 2)
    check(`[${theme}] refused add keeps text`, (await aBox.inputValue()) === 'Add a rollback plan before the pilot.')
    const pBox = await sendPopoverReply(popover, 'Agreed, two weeks is short.')
    await settled(page, 3)
    check(`[${theme}] refused popover reply keeps text`, (await pBox.inputValue()) === 'Agreed, two weeks is short.')
    await page.mouse.move(5, 5)
    await page.screenshot({ path: `${OUT}/${theme}-2-refused.png` })
    await page.close()
  }
  {
    const { page, sidebar } = await open(theme, 'refuse')
    await sidebar.getByRole('button', { name: 'Edit', exact: true }).first().click()
    const eBox = sidebar.getByPlaceholder('Edit comment…')
    await eBox.fill('Name the two teams piloting this, and their leads.')
    await sidebar.getByRole('button', { name: 'Save', exact: true }).click()
    await settled(page, 1)
    await sidebar.getByRole('alert').first().waitFor({ state: 'visible', timeout: 15000 })
    check(`[${theme}] refused edit keeps text`, (await eBox.inputValue()) === 'Name the two teams piloting this, and their leads.')
    await page.mouse.move(5, 5)
    await page.screenshot({ path: `${OUT}/${theme}-3-edit-refused.png` })
    await page.close()
  }
}

await browser.close()
if (failures) {
  console.error(`${failures} assertion(s) failed`)
  process.exit(1)
}
console.log(`done - evidence in ${OUT}`)
