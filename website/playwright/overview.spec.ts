import { test, expect, type Page } from '@playwright/test'

// Settings has no Overview tab any more. Its health hero and status tiles
// render at the top of Settings > About, and its Usage summary card on
// Settings > Usage, whose "View details" action drills into the Usage report
// (URL-backed ?view=). The WakaTime report is a second ?view= drill-in with no
// card. The old /overview route lands on About. Memory is its own Settings
// section.
const HERO = /All systems running|Connecting…|Reconnecting…/

// The desktop Settings section list. General is a Settings-only entry, so it
// tells this list apart from the app's main navigation.
function settingsSections(page: Page) {
  return page.getByRole('navigation').filter({ has: page.getByRole('button', { name: 'General', exact: true }) })
}

test.describe('Overview Page E2E Tests', () => {
  test('the old /overview lands on About with the status (hero, tiles), no summary cards', async ({ page }) => {
    await page.goto('/overview', { waitUntil: 'domcontentloaded' })
    await expect(page).toHaveURL(url => url.pathname === '/settings/about')
    await expect(page.getByTestId('side-panel-pane').getByText(HERO)).toBeVisible({ timeout: 10000 })
    await expect(page.getByText('Uptime')).toBeVisible()
    // Old sub-tab bar is gone.
    await expect(page.getByRole('button', { name: 'KiroCrew Config', exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Import/Export', exact: true })).toHaveCount(0)
    // The summary cards moved to the Usage tab, and the Memory card left with
    // the memory page, which has its own Settings entry.
    await expect(page.getByRole('button', { name: 'View details' })).toHaveCount(0)
    await expect(page.getByRole('heading', { name: /^Memory/, level: 3 })).toHaveCount(0)
    await expect(settingsSections(page).getByRole('button', { name: 'Overview', exact: true })).toHaveCount(0)
  })

  test('opens the Memory page from Settings and back to About', async ({ page }) => {
    await page.goto('/settings/about', { waitUntil: 'domcontentloaded' })
    const sections = settingsSections(page)
    await sections.getByRole('button', { name: 'Memory', exact: true }).click()
    await expect(page).toHaveURL(url => url.pathname === '/settings/memory')
    await expect(page.getByRole('tablist', { name: 'Memory for Global memory', exact: true })).toBeVisible({ timeout: 5000 })
    await expect(page.getByRole('combobox', { name: 'Memory store', exact: true })).toContainText('Global memory')
    await sections.getByRole('button', { name: 'About', exact: true }).click()
    await expect(page.getByTestId('side-panel-pane').getByText(HERO)).toBeVisible({ timeout: 5000 })
  })

  test('an old Overview memory link lands on the Memory page', async ({ page }) => {
    await page.goto('/settings/overview?view=memory', { waitUntil: 'domcontentloaded' })
    await expect(page).toHaveURL(url => url.pathname === '/settings/memory' && !url.searchParams.has('view'))
    await expect(page.getByRole('tablist', { name: 'Memory for Global memory', exact: true })).toBeVisible({ timeout: 5000 })
  })

  test('an old Overview usage link lands on the Usage report', async ({ page }) => {
    await page.goto('/settings/overview?view=usage', { waitUntil: 'domcontentloaded' })
    await expect(page).toHaveURL(url => url.pathname === '/settings/usage' && url.searchParams.get('view') === 'usage')
    await expect(page.getByTestId('side-panel-pane').getByRole('button', { name: 'Usage', exact: true })).toBeVisible({ timeout: 5000 })
  })

  test('Memory page exposes the manual summarize action', async ({ page }) => {
    await page.goto('/settings/memory', { waitUntil: 'domcontentloaded' })
    await page.getByRole('tab', { name: 'Settings', exact: true }).click()
    await expect(page.getByText(/^Memory Settings/i)).toBeVisible({ timeout: 5000 })
    const summarize = page.getByRole('button', { name: /summarize now/i })
    await expect(summarize).toBeVisible({ timeout: 5000 })
    await expect(summarize).toBeEnabled()
  })

  test.describe('Usage tab', () => {
    test.beforeEach(async ({ page }) => {
      await page.goto('/settings/usage', { waitUntil: 'domcontentloaded' })
      // One summary card (Usage) exposes the drill-in verb; the WakaTime
      // report has no card.
      await expect(page.getByRole('button', { name: 'View details' })).toHaveCount(1, { timeout: 10000 })
    })

    // The drill-in's back button is named after the tab it returns to. The
    // section list has a Usage entry too, so the button is looked up inside
    // the pane only.
    function backToUsage(page: Page) {
      return page.getByTestId('side-panel-pane').getByRole('button', { name: 'Usage', exact: true })
    }

    test('opens the WakaTime report by its link and goes back', async ({ page }) => {
      // No card opens it: Settings > Secrets links here.
      await page.goto('/settings/usage?view=wakatime', { waitUntil: 'domcontentloaded' })
      await expect(backToUsage(page)).toBeVisible({ timeout: 5000 })
      await backToUsage(page).click()
      await expect(page.getByRole('button', { name: 'View details' })).toHaveCount(1, { timeout: 5000 })
    })

    test('drills into Usage and back', async ({ page }) => {
      await page.getByRole('button', { name: 'View details' }).click()
      // The drill-in chrome (back affordance) is the reliable marker — the
      // Usage report body varies with provider billing capabilities.
      await expect(page).toHaveURL(url => url.searchParams.get('view') === 'usage')
      await expect(backToUsage(page)).toBeVisible({ timeout: 5000 })
      await backToUsage(page).click()
      await expect(page.getByRole('button', { name: 'View details' })).toHaveCount(1, { timeout: 5000 })
    })
  })
})
