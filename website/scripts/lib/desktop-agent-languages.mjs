/** Every language the dashboard ships, by its catalog's name, and the way a
 *  scene of `capture-53569-desktop-agent.mjs` changes to one. The pseudo-locale
 *  is a development build's alone. */
import { readdirSync } from 'node:fs'

export const LANGS = readdirSync(new URL('../../src/i18n/locales/', import.meta.url)).filter(f => f.endsWith('.json') && f.split('.').length === 2).map(f => f.slice(0, -5)).filter(lang => lang !== 'en-XA')

/** Changes *page* to *lang*, as a choice made in another tab does: the page's
 *  own storage is cleared at each load, so a reload would come back English.
 *  Returns once the page speaks it. */
export async function speakIn(page, lang) {
  await page.evaluate(to => {
    localStorage.setItem('mc-lang', to)
    window.dispatchEvent(new StorageEvent('storage', { key: 'mc-lang', newValue: to, storageArea: localStorage }))
  }, lang)
  for (let waited = 0; waited < 10_000; waited += 50) {
    if (await page.evaluate(to => document.documentElement.lang === to, lang)) {
      await page.waitForTimeout(150)
      return
    }
    await page.waitForTimeout(50)
  }
  throw new Error(`the page never spoke ${lang}`)
}
