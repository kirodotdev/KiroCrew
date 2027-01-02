import { test, expect } from '@playwright/test'
import type { Page, Request } from '@playwright/test'

/**
 * Annotating a staged image, through the real Excalidraw and the real upload.
 *
 * A person attaches a screenshot, clicks the tile's Annotate pencil, draws a
 * rectangle on the picture and attaches the result. The annotated PNG goes
 * through the composer's own upload, and once it has landed the original tile
 * is gone: the staged list holds the annotated copy in its place. Sent, the
 * turn carries the annotated picture, not the original. Enter attaches the
 * same way as the button, also from a just-drawn shape the canvas still has
 * selected (where its own Enter would start a text label in it).
 *
 * The unit tests mock Excalidraw; this is the run that shows the image really
 * is on the canvas, really exports, and really replaces the original.
 */

const UPLOAD_PATH = '/api/upload/file'

async function openSeededSession(page: Page): Promise<string> {
  const created = await (await page.request.post('/api/chat/slots', { data: { agent: 'default' } })).json() as { key: string }
  await page.goto(`/chat?sid=${encodeURIComponent(created.key)}`, { waitUntil: 'domcontentloaded' })
  await expect(page).toHaveURL(url => url.searchParams.get('sid') === created.key)
  await expect(page.locator('textarea[data-composer-input]')).toBeVisible({ timeout: 10000 })
  return created.key
}

/** A real PNG drawn in the page: a blue field with a white block, 480×320. */
async function screenshotPng(page: Page): Promise<Buffer> {
  const base64 = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 480
    canvas.height = 320
    const g = canvas.getContext('2d')
    if (!g) throw new Error('no 2d context')
    g.fillStyle = '#2563eb'
    g.fillRect(0, 0, 480, 320)
    g.fillStyle = '#ffffff'
    g.fillRect(120, 80, 240, 160)
    return canvas.toDataURL('image/png').split(',')[1]
  })
  return Buffer.from(base64, 'base64')
}

function isUpload(request: Request): boolean {
  return request.method() === 'POST' && new URL(request.url()).pathname === UPLOAD_PATH
}

/** Stage `shot.png`, open the annotator on it, draw one rectangle and attach,
 *  with the button or with Enter. */
async function annotateStagedShot(page: Page, { keepOriginal = false, viaEnter = false } = {}): Promise<void> {
  await page.locator('input[type="file"][multiple]').first().setInputFiles({
    name: 'shot.png', mimeType: 'image/png', buffer: await screenshotPng(page),
  })
  const original = page.getByRole('group', { name: 'shot.png' })
  await expect(original).toBeVisible({ timeout: 15000 })

  await original.getByRole('button', { name: 'Annotate' }).click()
  const dialog = page.getByTestId('sketch-dialog')
  await expect(dialog.getByRole('heading', { name: 'Annotate image' })).toBeVisible()
  // Excalidraw's own pointer layer, mounted once the image has been read.
  const canvas = dialog.locator('canvas.excalidraw__canvas.interactive')
  await expect(canvas).toBeVisible({ timeout: 20000 })
  const attach = dialog.getByRole('button', { name: 'Attach to message' })
  // The image alone is not an annotation.
  await expect(attach).toBeDisabled()

  // Excalidraw's testid sits on a hidden radio input (opacity 0, no pointer
  // events); a person clicks the visible tool button around it, titled
  // "Rectangle — R or 2".
  await dialog.getByTitle(/^Rectangle\b/).click()
  await expect(dialog.getByTestId('toolbar-rectangle')).toBeChecked()
  const box = await canvas.boundingBox()
  if (!box) throw new Error('the canvas has no box')
  const cx = box.x + box.width / 2
  const cy = box.y + box.height / 2
  await page.mouse.move(cx - 60, cy - 40)
  await page.mouse.down()
  await page.mouse.move(cx + 60, cy + 40, { steps: 8 })
  await page.mouse.up()
  await expect(attach).toBeEnabled()
  if (keepOriginal) await dialog.getByRole('checkbox', { name: 'Attach original too' }).check()

  // Chromium does not hand a multipart body that carries a Blob to
  // `postDataBuffer()`, so read what the server stored: one path per file.
  const upload = page.waitForResponse(res => isUpload(res.request()))
  if (viaEnter) await page.keyboard.press('Enter')
  else await attach.click()
  const { paths } = (await (await upload).json()) as { paths: string[] }
  // One PNG, and no .excalidraw sidecar beside it.
  expect(paths).toHaveLength(1)
  expect(paths[0]).toMatch(/annotated-[^/]+\.png$/)
  await expect(dialog).toBeHidden()
}

test.describe('Composer: annotate a staged image', () => {
  test('the annotated PNG replaces the original once it has landed', async ({ page }) => {
    await openSeededSession(page)
    await annotateStagedShot(page)

    await expect(page.getByRole('group', { name: /^annotated-.+\.png$/ })).toBeVisible({ timeout: 15000 })
    await expect(page.getByRole('group', { name: 'shot.png' })).toHaveCount(0)
  })

  test('Enter attaches the annotation as the button does, from the rectangle just drawn', async ({ page }) => {
    await openSeededSession(page)
    await annotateStagedShot(page, { viaEnter: true })

    await expect(page.getByRole('group', { name: /^annotated-.+\.png$/ })).toBeVisible({ timeout: 15000 })
    await expect(page.getByRole('group', { name: 'shot.png' })).toHaveCount(0)
  })

  test('"Attach original too" keeps both, the original first', async ({ page }) => {
    await openSeededSession(page)
    await annotateStagedShot(page, { keepOriginal: true })

    const tiles = page.locator('[data-attach-tile]')
    await expect(tiles).toHaveCount(2, { timeout: 15000 })
    await expect(tiles.nth(0)).toHaveAttribute('aria-label', 'shot.png')
    await expect(tiles.nth(1)).toHaveAttribute('aria-label', /^annotated-.+\.png$/)
  })
})

// Sending drives a live agent turn, which the default gate run does not have.
test.describe('Composer: annotate a staged image, then send', { tag: '@needs-agent' }, () => {
  test('the sent turn carries the annotated picture, not the original', async ({ page }) => {
    await openSeededSession(page)
    await annotateStagedShot(page)
    await expect(page.getByRole('group', { name: /^annotated-.+\.png$/ })).toBeVisible({ timeout: 15000 })

    const composer = page.locator('textarea[data-composer-input]')
    await composer.fill('What is inside the rectangle?')
    await composer.press('Enter')

    // The user's turn shows the attachment it was sent with, as an inline
    // `![image](<stored path>)`: its name is "image", so match on the source.
    const sent = page.getByRole('img', { name: 'image' })
    await expect(sent).toHaveCount(1, { timeout: 20000 })
    await expect(sent).toHaveAttribute('src', /annotated-[^/?&]+\.png/)
    await expect(page.locator('img[src*="shot.png"]')).toHaveCount(0)
  })
})
