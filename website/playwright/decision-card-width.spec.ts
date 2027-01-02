import { test, expect } from '@playwright/test'
import { pageCss } from '../src/decisionCards/cardPaint'

/** A drawing made for a wider card: all of it stands in the narrowest one, in its own shape. jsdom lays nothing out. */
const CSS = pageCss({ surface: '#fff', ink: '#111', muted: '#444', accent: '#00a' })
const picture = `data:image/svg+xml,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200" width="400" height="200"/>')}`
const mark = '<rect id="mark" x="380" width="20" height="20"/>'

for (const [name, html, size] of [
  ['a picture with its size written on it', `<img src="${picture}" width="400" height="200">`, [310, 155]],
  ['a picture with a height alone keeps it', `<img src="${picture}" height="50">`, [100, 50]],
  ['a small picture stays as it is', `<img src="${picture}" width="100" height="50">`, [100, 50]],
  ['an svg with a viewBox, in a box with a width', `<div style="width:400px"><svg viewBox="0 0 400 200" width="400" height="200">${mark}</svg></div>`, [310, 200]],
] as const) {
  test(name, async ({ page }) => {
    await page.setViewportSize({ width: 310, height: 500 })
    await page.setContent(`<!doctype html><style>${CSS}</style><body>${html}`)
    const box = await page.locator('img, svg').boundingBox()
    expect([box!.width, box!.height]).toEqual(size)
    if (html.includes('mark')) {
      const end = await page.locator('#mark').boundingBox()
      expect(end!.x + end!.width).toBeLessThanOrEqual(310.5)
    }
  })
}
