import type { Page } from '@playwright/test'

/**
 * Turns the Decision cards Feature Preview on for *page* alone. The dashboard takes each
 * preview from the gateway's config and puts a browser's own value back to it, so the page is
 * given a config that has this one on; the shared gateway keeps it off for the other specs.
 */
export async function turnOnDecisionCards(page: Page): Promise<void> {
  await page.route(url => url.pathname === '/api/config/kirocrew', async route => {
    if (route.request().method() !== 'GET') return route.fallback()
    const response = await route.fetch()
    const config = await response.json()
    config.dashboard = { ...config.dashboard, feature_previews: { ...config.dashboard?.feature_previews, decision_cards: true } }
    return route.fulfill({ response, json: config })
  })
}
