import { randomUUID } from 'node:crypto'
import { writeFile } from 'node:fs/promises'
import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'

// Retain successful recordings only for this focused memory spec, not the
// whole browser suite or its token-exchanging authentication setup project.
// These captures document settled controls. The shared Tabs/SegmentedControl
// honor reduced motion; CSS-only screenshot disabling does not stop JS springs.
// The rest of the browser suite continues to exercise the default animation.
test.use({ video: 'on' })

test.afterEach(async ({ page }, testInfo) => {
  const video = page.video()
  await page.close()
  if (video) await video.saveAs(testInfo.outputPath('member-memory-walkthrough.webm'))
  await writeFile(testInfo.outputPath('member-memory-evidence.json'), JSON.stringify({
    title: testInfo.title,
    status: testInfo.status,
    expectedStatus: testInfo.expectedStatus,
    retry: testInfo.retry,
    checkoutSha: process.env.GITHUB_SHA || 'unavailable',
    runId: process.env.GITHUB_RUN_ID || 'unavailable',
    runAttempt: process.env.GITHUB_RUN_ATTEMPT || 'unavailable',
    scope: 'Real dashboard and ephemeral gateway, synthetic data; no live provider or restart activation claim.',
    fixtureNotes: testInfo.annotations.filter(note => note.type === 'fixture').map(note => note.description),
    video: video ? 'member-memory-walkthrough.webm' : null,
  }, null, 2), 'utf8')
})

// These writes must never target an operator gateway. The offline E2E harness
// owns the seeded home and deletes it, including retained member archives.
test.beforeEach(async ({ page }) => {
  expect(process.env.KIROCREW_E2E_EPHEMERAL, 'Use the isolated gateway E2E harness').toBe('1')
  await page.emulateMedia({ reducedMotion: 'reduce' })
  expect(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches)).toBe(true)
})

async function member(request: APIRequestContext, role: string) {
  const name = `memory-e2e-${role}-${randomUUID().slice(0, 8)}`
  const response = await request.post('/api/agents', { data: { name, kiro_agent: 'kirocrew' } })
  expect(response.ok(), await response.text()).toBeTruthy()
  const created = await response.json()
  expect(created.memory_store).toMatch(/^member-/)
  return { name, store: created.memory_store as string }
}

async function rows(request: APIRequestContext, store: string, q = '') {
  const response = await request.get('/api/memory/semantic', { params: { store, limit: 100, q } })
  expect(response.ok(), await response.text()).toBeTruthy()
  return (await response.json()).entries as { key: string; value_json: string; derived_from?: string }[]
}

async function writeFact(request: APIRequestContext, store: string, key: string, value: string) {
  const response = await request.put('/api/memory/semantic', {
    headers: { 'X-Session-Key': 'dashboard:ui' },
    params: { store }, data: { key, value, source: 'user_explicit' },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
}

const GLOBAL_LABEL = 'Global memory'

/** The memory page's tab list, named for the store it shows. */
const memoryTabs = (page: Page, label: string) => page.getByRole('tablist', { name: `Memory for ${label}`, exact: true })

const storePicker = (page: Page) => page.getByRole('combobox', { name: 'Memory store', exact: true })

/**
 * Opens Settings > Memory in this context and waits for the page's first store
 * list read. A fresh context reaches the tabs only after `load` plus two lazy
 * chunks (`SettingsPage`, then `MemoryTab`), about 140 requests in all, and the
 * store picker fills only when that read answers. On this route only
 * `MemoryTab`'s cards send `GET /api/memory/stores`, so its answer means both
 * chunks have mounted and the picker has its data. The wait is armed right
 * before `goto`, a full navigation, so a read the previous page (such as the bot
 * editor) sent cannot answer it, and a fast reply is not missed. Its bound covers the whole cold load: about 1 s on an idle
 * Linux host, past 10 s with every core busy.
 */
const COLD_MEMORY_ROUTE_TIMEOUT = 20000

async function gotoMemory(page: Page, path: string) {
  const storeListRead = page.waitForResponse(r =>
    r.request().method() === 'GET' && new URL(r.url()).pathname === '/api/memory/stores',
  { timeout: COLD_MEMORY_ROUTE_TIMEOUT })
  await page.goto(path)
  await (await storeListRead).finished()
}

async function openMemory(page: Page, owner: { name: string; store: string }) {
  await gotoMemory(page, `/settings/memory?store=${encodeURIComponent(owner.store)}`)
  await expect(memoryTabs(page, owner.name)).toBeVisible()
}

async function openGlobalMemory(page: Page) {
  await gotoMemory(page, '/settings/memory')
  await expect(memoryTabs(page, GLOBAL_LABEL)).toBeVisible()
}

/** The Memories tab's list of one store, with its toolbar. */
async function memoryList(page: Page) {
  const list = page.getByTestId('memory-list')
  await expect(list).toBeVisible()
  return list
}

/** The header's ⋯ menu item, opened; Escape closes the menu again. */
async function moreAction(page: Page, name: string) {
  await page.getByRole('button', { name: 'More actions', exact: true }).click()
  const item = page.getByRole('menuitem', { name, exact: true })
  await expect(item).toBeVisible()
  return item
}

/** One row's ⋯ menu item. */
async function rowAction(row: Locator, name: string) {
  await row.getByRole('button', { name: 'Memory actions', exact: true }).click()
  return row.page().getByRole('menuitem', { name, exact: true })
}

const rowWith = (list: Locator, text: string) => list.getByRole('listitem').filter({ has: list.page().getByText(text, { exact: true }) })

/** The bot editor's Memory section, which keeps the task recall and the source analysis. */
async function editorMemory(page: Page, name: string) {
  await page.goto(`/capabilities?tab=crews&crew=${encodeURIComponent(name)}`)
  const editor = page.getByRole('dialog', { name: `Edit bot ${name}`, exact: true })
  await expect(editor).toBeVisible({ timeout: 10000 })
  await editor.getByTestId('next-rail-memory').click()
  return editor
}

test('switching memory stores keeps a draft until the owner explicitly discards it', async ({ page, request }) => {
  const owner = await member(request, 'draft-guard')
  const key = `user.e2e_draft_${randomUUID().replaceAll('-', '')}`
  const value = `Keep this selection ${randomUUID()}`
  await writeFact(request, 'default', key, value)
  const globalBefore = await rows(request, 'default', key)
  await openGlobalMemory(page)

  const picker = storePicker(page)
  await expect(picker).toHaveAttribute('title', GLOBAL_LABEL)
  // The page's draft is a picked selection: the list's Select mode holds it
  // until it is applied or cancelled, and a store switch must not drop it unasked.
  const list = await memoryList(page)
  await list.getByRole('textbox', { name: 'Search memory', exact: true }).fill(key)
  await expect(list.getByRole('radio', { name: 'All 1', exact: true })).toBeVisible()
  await list.getByRole('button', { name: 'Select', exact: true }).click()
  const pick = list.getByRole('checkbox', { name: `Select memory: ${value}`, exact: true })
  await pick.check()
  const selected = list.getByRole('toolbar', { name: 'Selected memories', exact: true }).getByText('Selected: 1', { exact: true })
  await expect(selected).toBeVisible()

  const chooseMember = async () => {
    await picker.click()
    await page.getByRole('option', { name: owner.name, exact: true }).click()
  }
  await chooseMember()
  const guard = page.getByRole('dialog', { name: 'Discard changes', exact: true })
  await expect(guard).toBeVisible()
  await guard.getByRole('button', { name: 'Keep editing', exact: true }).click()
  await expect(guard).toBeHidden()
  await expect(pick).toBeChecked()
  await expect(selected).toBeVisible()
  await expect(picker).toHaveAttribute('title', GLOBAL_LABEL)
  await expect(memoryTabs(page, GLOBAL_LABEL)).toBeVisible()

  await chooseMember()
  await guard.getByRole('button', { name: 'Discard changes', exact: true }).click()
  await expect(memoryTabs(page, owner.name)).toBeVisible()
  await expect(picker).toHaveAttribute('title', owner.name)
  expect(await rows(request, 'default', key)).toEqual(globalBefore)
  expect(await rows(request, owner.store)).toEqual([])
})

test('member memory copy, correction and forgetting persist without changing V1 or another member', async ({ page, request }, testInfo) => {
  test.setTimeout(90000)
  const target = await member(request, 'reviewer')
  const other = await member(request, 'writer')
  expect(target.store).not.toBe(other.store)
  expect(await rows(request, target.store)).toEqual([])
  expect(await rows(request, other.store)).toEqual([])

  const key = `user.e2e_${randomUUID().replaceAll('-', '')}`
  const original = `Lighthouse ${key.slice(-8)} uses the blue review checklist.`
  const corrected = `Lighthouse ${key.slice(-8)} uses the green review checklist.`
  await writeFact(request, 'default', key, original)
  const globalBefore = (await rows(request, 'default', key)).find(row => row.key === key)
  expect(globalBefore).toBeDefined()

  await openMemory(page, target)
  await page.screenshot({ path: testInfo.outputPath('member-memory-owner-empty.png'), fullPage: false, animations: 'disabled' })
  await (await moreAction(page, 'Copy from another memory…')).click()
  const copy = page.getByRole('dialog', { name: `Copy memories to “${target.name}”`, exact: true })
  await copy.getByRole('textbox', { name: 'Search memory', exact: true }).fill(key)
  await copy.getByRole('checkbox', { name: original, exact: true }).check()
  await page.screenshot({ path: testInfo.outputPath('member-memory-copy-dialog.png'), fullPage: false, animations: 'disabled' })
  await copy.getByRole('button', { name: 'Copy selected (1)' }).click()
  await expect(copy.getByRole('status')).toContainText('Copied 1.')
  const copyNotice = 'Copies are added here. The source and existing memories do not change.'
  await expect(copy.getByText(copyNotice, { exact: true })).toBeVisible()
  await copy.getByRole('button', { name: 'Close', exact: true }).click()
  await expect(page.getByText(copyNotice, { exact: true })).toHaveCount(0)
  const list = await memoryList(page)
  await expect(list.getByText(original, { exact: true })).toBeVisible()
  const seeded = (await rows(request, target.store)).find(row => row.key === key)
  expect(JSON.parse(seeded!.derived_from!)).toMatchObject({ store: 'default' })

  // Task recall lives in the bot editor's Memory section; the memory page lists and edits.
  const recallEditor = await editorMemory(page, target.name)
  await recallEditor.getByTestId('next-memory-tab-memories').click()
  const recallRecords = recallEditor.getByTestId('memory-records-editor')
  await expect(recallRecords).toBeVisible()
  await recallRecords.getByRole('textbox', { name: 'Search memory', exact: true }).fill('blue review checklist')
  const recallExplanation = recallEditor.getByText('Context the bot would receive for this task. Search results below are for browsing and editing.', { exact: true })
  await expect(recallExplanation).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('member-memory-recall-before.png'), fullPage: false, animations: 'disabled' })
  await recallRecords.getByRole('button', { name: 'Recall for this task', exact: true }).click()
  await expect(recallEditor.getByText('Memory selected for this task', { exact: true })).toBeVisible()
  await expect(recallExplanation).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('member-memory-recall-evidence.png'), fullPage: false, animations: 'disabled' })
  await recallRecords.getByRole('button', { name: 'Clear search', exact: true }).click()
  await expect(recallEditor.getByText('Memory selected for this task', { exact: true })).toHaveCount(0)
  await openMemory(page, target)

  await (await rowAction(rowWith(list, original), 'Edit')).click()
  const correction = page.getByRole('dialog', { name: 'Edit memory' })
  await correction.getByRole('textbox', { name: 'Memory text', exact: true }).fill(corrected)
  await correction.getByRole('button', { name: 'Preview changes', exact: true }).click()
  await expect(correction.getByText('Will change: 1', { exact: true })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('member-memory-correction-preview.png'), fullPage: false, animations: 'disabled' })
  await correction.getByRole('button', { name: 'Apply changes (1)', exact: true }).click()
  await expect(correction).toBeHidden()
  await page.reload()
  await expect(list.getByText(corrected, { exact: true })).toBeVisible()
  await expect(memoryTabs(page, target.name)).toBeVisible()
  await expect(await moreAction(page, 'Copy from another memory…')).toBeEnabled()
  await page.keyboard.press('Escape')
  expect((await rows(request, target.store)).find(row => row.key === key)?.derived_from).toBe(seeded?.derived_from)
  expect((await rows(request, 'default', key)).find(row => row.key === key)).toEqual(globalBefore)
  expect(await rows(request, other.store)).toEqual([])

  await page.getByRole('tab', { name: 'Profile', exact: true }).click()
  await expect(page.getByRole('textbox', { name: 'Preferences', exact: true })).toBeEnabled()
  await expect(page.getByRole('textbox', { name: 'Projects', exact: true })).toBeEnabled()
  await page.screenshot({ path: testInfo.outputPath('member-memory-profile.png'), fullPage: false, animations: 'disabled' })
  await page.getByRole('tab', { name: 'Memories', exact: true }).click()
  await page.screenshot({ path: testInfo.outputPath('member-memory-desktop.png'), fullPage: true, animations: 'disabled' })
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(list.getByText(corrected, { exact: true })).toBeVisible()
  // The kind pills carry the kinds' explanation, and each has its own (?) tip.
  const kinds = list.getByRole('radiogroup', { name: 'Memory type', exact: true })
  await expect(kinds).toHaveAttribute('title', 'Facts save details. Lessons guide the work. Experiences are events that can be recalled.')
  for (const [label, count] of [['All', 1], ['Facts', 1], ['Lessons', 0], ['Experiences', 0]] as const) {
    const pill = kinds.getByRole('radio', { name: `${label} ${count}`, exact: true })
    await pill.scrollIntoViewIfNeeded()
    await expect(pill).toBeInViewport({ ratio: 1 })
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await page.screenshot({ path: testInfo.outputPath('member-memory-mobile.png'), fullPage: true, animations: 'disabled' })
  await page.setViewportSize({ width: 1280, height: 720 })

  await openMemory(page, other)
  await expect(page.getByText(corrected, { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: `Open chat with ${other.name}`, exact: true })).toBeVisible()
  expect(await rows(request, other.store)).toEqual([])
  await page.screenshot({ path: testInfo.outputPath('member-memory-separate-empty-member.png'), fullPage: false, animations: 'disabled' })
  await openMemory(page, target)

  await rowWith(list, corrected).getByRole('button', { name: 'View details', exact: true }).click()
  const detail = page.getByTestId('memory-record-detail')
  await expect(detail.getByText('Revision history', { exact: true })).toBeVisible()
  await expect(detail.getByRole('status')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('member-memory-details-desktop.png'), fullPage: false, animations: 'disabled' })
  await detail.getByRole('button', { name: 'Forget', exact: true }).click()
  await page.getByRole('dialog', { name: 'Forget' }).getByRole('button', { name: 'Preview changes', exact: true }).click()
  await page.getByRole('dialog', { name: 'Forget' }).getByRole('button', { name: 'Forget selected memories: 1', exact: true }).click()
  await expect.poll(async () => (await rows(request, target.store)).length).toBe(0)
  await page.reload()
  await expect(page.getByText(corrected, { exact: true })).toHaveCount(0)
  expect((await rows(request, 'default', key)).find(row => row.key === key)).toEqual(globalBefore)
})

test('private backup staging can be cancelled and a replaced experience can be restored in place', async ({ page, request }, testInfo) => {
  test.setTimeout(90000)
  const owner = await member(request, 'recovery')
  const key = 'user.e2e_restore'
  await writeFact(request, owner.store, key, 'The backup contains the earlier decision.')
  await openMemory(page, owner)
  await page.getByRole('tab', { name: 'Recovery', exact: true }).click()
  await page.getByRole('button', { name: 'Back up now', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Restore backup', exact: true })).toHaveCount(1)
  await writeFact(request, owner.store, key, 'The active member keeps the newer decision.')
  const active = await rows(request, owner.store)
  const restoreBackup = page.getByRole('button', { name: 'Restore backup', exact: true })
  await restoreBackup.click()
  await expect(restoreBackup).toBeVisible()
  await expect(restoreBackup).toBeDisabled()
  await expect(restoreBackup).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByText(/Stage this backup for the next Kiro Crew gateway restart/)).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('member-memory-restore-confirm.png'), fullPage: false, animations: 'disabled' })
  await page.getByRole('button', { name: 'Confirm restore', exact: true }).click()
  await expect(page.getByText('Restart the Kiro Crew gateway to restore this backup. Current memory stays active until then.', { exact: true })).toBeVisible()
  await page.reload()
  await page.getByRole('tab', { name: 'Recovery', exact: true }).click()
  await expect(page.getByText('Restart the Kiro Crew gateway to restore this backup. Current memory stays active until then.', { exact: true })).toBeVisible()
  expect(await rows(request, owner.store)).toEqual(active)
  // With reduced motion the indicator must stay inside the selected tab,
  // including after the restore refresh that previously obscured Profile.
  const recoveryTab = page.getByRole('tab', { name: 'Recovery', exact: true })
  await expect(recoveryTab).toHaveAttribute('aria-selected', 'true')
  expect(await recoveryTab.evaluate(tab => {
    const indicator = tab.querySelector('span[aria-hidden="true"]')!
    const bounds = tab.getBoundingClientRect()
    const pill = indicator.getBoundingClientRect()
    return pill.left >= bounds.left - 1 && pill.right <= bounds.right + 1
      && pill.top >= bounds.top - 1 && pill.bottom <= bounds.bottom + 1
      && getComputedStyle(indicator).transform === 'none'
  })).toBe(true)
  await page.screenshot({ path: testInfo.outputPath('member-memory-restore-pending.png'), fullPage: false, animations: 'disabled' })
  await page.getByRole('button', { name: 'Cancel staged restore', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Restore backup', exact: true })).toBeEnabled()
  expect(await rows(request, owner.store)).toEqual(active)
  await page.screenshot({ path: testInfo.outputPath('member-memory-restore-cancelled.png'), fullPage: false, animations: 'disabled' })
  // The source analysis is the bot editor's, on its Memory > Recovery tab.
  const analysisEditor = await editorMemory(page, owner.name)
  await analysisEditor.getByTestId('next-memory-tab-recovery').click()
  await expect(analysisEditor.getByText('Explore memory', { exact: true })).toBeVisible()
  // The backups and retired cards sit above the analysis card and load on their
  // own. A scroll taken while either still says "Loading…" is undone when its
  // list arrives and pushes the analysis card down, so wait for both first.
  const recoveryPanel = analysisEditor.getByTestId('next-memory-recovery')
  await expect(recoveryPanel.getByRole('button', { name: 'Restore backup', exact: true })).toHaveCount(1)
  await expect(recoveryPanel.getByRole('status').filter({ hasText: 'Loading…' })).toHaveCount(0)
  const countBy = analysisEditor.getByRole('combobox', { name: 'Count by', exact: true })
  await expect(countBy).toBeVisible()
  await countBy.scrollIntoViewIfNeeded()
  await expect(countBy).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath('member-memory-advanced-analysis.png'), fullPage: false, animations: 'disabled' })
  await openMemory(page, owner)

  // Import a real episode, then replace its explicitly linked fact through the
  // owner API. V2 records a conflict retirement, not automatic time-based decay.
  const peer = await member(request, 'recovery-peer')
  const episodeKey = 'user.e2e_recovery_checklist'
  const episodeText = `${episodeKey}: blue checklist. The owner recorded this choice for release reviews.`
  const episodes = async (store: string) => {
    const response = await request.get('/api/memory/episodic', { params: { store, limit: 100 } })
    expect(response.ok(), await response.text()).toBeTruthy()
    return (await response.json()).entries as { id: string; text: string; source: string; created_at: string }[]
  }
  const retired = async () => {
    const response = await request.get('/api/memory/retired', { params: { store: owner.store } })
    expect(response.ok(), await response.text()).toBeTruthy()
    return (await response.json()).retired as { id: string; text: string; superseded_by: string }[]
  }
  await writeFact(request, owner.store, episodeKey, 'blue checklist')
  const imported = await request.post('/api/memory/import', {
    headers: { 'X-Session-Key': 'dashboard:ui' }, params: { store: owner.store },
    data: { episodic: [{ text: episodeText, source: 'import', tags: ['recovery-example'] }] },
  })
  expect(imported.ok(), await imported.text()).toBeTruthy()
  expect(await imported.json()).toEqual({ semantic: 0, episodic: 1, skipped: 0 })
  const originalEpisode = (await episodes(owner.store)).find(row => row.text === episodeText)!
  expect(originalEpisode).toBeDefined()
  await writeFact(request, owner.store, episodeKey, 'green checklist')
  expect(await retired()).toEqual([expect.objectContaining({ id: originalEpisode.id, text: episodeText, superseded_by: episodeKey })])
  expect(await episodes(owner.store)).toEqual([])
  const factsBeforeRestore = await rows(request, owner.store)
  const globalBeforeRestore = { facts: await rows(request, 'default'), episodes: await episodes('default') }
  const peerBeforeRestore = { facts: await rows(request, peer.store), episodes: await episodes(peer.store) }
  await page.reload()
  await page.getByRole('tab', { name: 'Recovery', exact: true }).click()
  // The Recovery card spans the tab bar, wider than 900px here, so it reads as a
  // table; a bot's store records the superseding key, so Replaced by is shown.
  await expect(page.getByRole('columnheader', { name: 'Replaced by', exact: true })).toBeVisible()
  const replacedRow = page.getByRole('row').filter({ hasText: episodeText })
  await expect(replacedRow).toBeVisible()
  await expect(replacedRow.getByRole('cell', { name: episodeKey, exact: true })).toBeVisible()
  const restoreExperience = replacedRow.getByRole('button', { name: 'Restore experience', exact: true })
  // Centred, not edge-aligned: the settings scroll area can leave an edge-aligned
  // button a fraction of a pixel past the viewport.
  await restoreExperience.evaluate(button => button.scrollIntoView({ block: 'center', inline: 'nearest' }))
  await expect(restoreExperience).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath('member-memory-replaced-experience.png'), fullPage: false, animations: 'disabled' })
  const restored = page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === '/api/memory/retired/restore')
  await restoreExperience.click()
  const restoredResponse = await restored
  expect(restoredResponse.ok(), await restoredResponse.text()).toBeTruthy()
  expect(await restoredResponse.json()).toEqual({ ok: true })
  await expect(replacedRow).toHaveCount(0)
  expect(await retired()).toEqual([])
  expect(await episodes(owner.store)).toEqual([expect.objectContaining({
    id: originalEpisode.id, text: episodeText, source: originalEpisode.source, created_at: originalEpisode.created_at,
  })])
  expect(await rows(request, owner.store)).toEqual(factsBeforeRestore)
  expect({ facts: await rows(request, 'default'), episodes: await episodes('default') }).toEqual(globalBeforeRestore)
  expect({ facts: await rows(request, peer.store), episodes: await episodes(peer.store) }).toEqual(peerBeforeRestore)
  await page.getByRole('tab', { name: 'Memories', exact: true }).click()
  const records = await memoryList(page)
  await records.getByRole('textbox', { name: 'Search memory', exact: true }).fill(episodeKey)
  await expect(records.getByText(episodeText, { exact: true })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('member-memory-restored-experience.png'), fullPage: false, animations: 'disabled' })
})

test('an empty private memory opens its exact member conversation and reuses the persisted thread after reload', async ({ page, request }, testInfo) => {
  test.setTimeout(90000)
  const owner = await member(request, 'conversation')
  const readOwner = async () => {
    const response = await request.get('/api/members')
    expect(response.ok(), await response.text()).toBeTruthy()
    const roster = (await response.json()).members as {
      name: string; slug: string; slot_key: string; memory_store: string; memory_version: number; memory_owner: string
    }[]
    const row = roster.find(candidate => candidate.name === owner.name)
    expect(row, 'The exact created member must be present in the real roster').toBeDefined()
    return row!
  }
  const initial = await readOwner()
  expect(initial).toMatchObject({
    slot_key: '', memory_store: owner.store, memory_version: 2, memory_owner: owner.name,
  })
  expect(await rows(request, owner.store)).toEqual([])

  const threadPath = `/api/members/${encodeURIComponent(initial.slug)}/thread`
  const waitForThread = () => page.waitForResponse(response =>
    response.request().method() === 'POST' && new URL(response.url()).pathname === threadPath,
  )
  await openMemory(page, owner)
  const opened = waitForThread()
  await page.getByRole('button', { name: `Open chat with ${owner.name}`, exact: true }).click()
  const response = await opened
  expect(response.ok(), await response.text()).toBeTruthy()
  const binding = await response.json() as { member: string; slug: string; slot_key: string }
  expect(binding).toMatchObject({ member: owner.name, slug: initial.slug })
  expect(binding.slot_key).not.toBe('')
  await expect(page).toHaveURL(url => url.pathname === '/members' && url.searchParams.get('member') === owner.name)
  const memberHeader = page.getByTestId('member-thread-header')
  // The pill folds to its face at rest; the crewmate still names it.
  await expect(memberHeader.getByTestId('member-identity-pill')).toBeVisible()
  await expect(memberHeader.getByTestId('member-identity-pill')).toContainText(owner.name)
  // The identity pill opens the crewmate's Profile card: a button NAMED by the
  // crewmate (its content) whose tooltip says what it opens.
  const identityPill = memberHeader.getByTestId('member-identity-pill')
  await expect(identityPill).toHaveRole('button')
  await expect(identityPill).toContainText(owner.name)
  await expect(identityPill).toHaveAttribute('title', 'Profile')
  await expect(page.getByPlaceholder(/message/i)).toBeVisible()

  // Notes is a pushed page inside Profile. The memory binding is a setting that
  // lives on the crew editor only (asserted below in the editor case), so the
  // card restates it only as a short readout, never as "member memory" prose.
  await identityPill.click()
  const profileCard = page.getByTestId('crew-profile-panel')
  await expect(profileCard).toBeVisible()
  // The card opens on Sessions; the Notes door is on the Profile tab.
  await profileCard.getByRole('tab', { name: 'Profile', exact: true }).click()
  await profileCard.getByTestId('crew-profile-notes').click()
  const notes = page.getByTestId('member-notes')
  await expect(notes).toBeVisible()
  await expect(notes.getByText(`${owner.name} hasn't written any notes yet.`, { exact: true })).toBeVisible()
  await expect(profileCard.getByText(/member memory/i)).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('member-memory-members-status.png'), fullPage: false, animations: 'disabled' })

  // The roster reads dm.json from disk, so this checks the saved binding rather
  // than inferring persistence from the currently mounted chat pane.
  await expect.poll(readOwner).toMatchObject({
    slot_key: binding.slot_key, memory_store: owner.store, memory_owner: owner.name,
  })
  const reopened = waitForThread()
  await page.reload()
  const reloadedResponse = await reopened
  expect(reloadedResponse.ok(), await reloadedResponse.text()).toBeTruthy()
  expect(await reloadedResponse.json()).toEqual(binding)
  await expect(memberHeader.getByTestId('member-identity-pill')).toBeVisible()
  await expect(memberHeader.getByTestId('member-identity-pill')).toContainText(owner.name)
  await expect(page.getByPlaceholder(/message/i)).toBeVisible()
  expect(await rows(request, owner.store)).toEqual([])
})


test('a legacy configured default member keeps V1 while new members receive independent V2 memory', async ({ page, request }, testInfo) => {
  test.setTimeout(90000)
  const legacyMembers = JSON.parse(process.env.KIROCREW_E2E_LEGACY_MEMBERS || '[]') as string[]
  const name = legacyMembers[testInfo.retry]
  expect(name, 'The isolated harness must seed a fresh legacy member for this attempt').toMatch(/^memory-e2e-legacy-\d+$/)
  const currentDefault = await request.get('/api/config/default-agent')
  expect(currentDefault.ok(), await currentDefault.text()).toBeTruthy()
  const priorDefault = (await currentDefault.json()).default_agent as string
  const readOwner = async (memberName = name) => {
    const response = await request.get('/api/members')
    expect(response.ok(), await response.text()).toBeTruthy()
    const roster = (await response.json()).members as {
      name: string; slug: string; memory_store: string; memory_version: number; memory_owner: string
    }[]
    const owner = roster.find(candidate => candidate.name === memberName)
    expect(owner, 'The legacy alias must exist in the real configured roster').toBeDefined()
    return owner!
  }
  expect(await readOwner()).toMatchObject({ memory_store: 'default', memory_version: 1, memory_owner: '' })
  const key = `user.legacy_${randomUUID().replaceAll('-', '')}`
  await writeFact(request, 'default', key, 'Existing Global knowledge requires an explicit copy.')
  const globalBefore = await rows(request, 'default', key)
  expect(globalBefore).toHaveLength(1)
  const other = await member(request, 'creation-peer')
  let newOwner: { name: string; store: string } | undefined
  let slotKey = ''
  try {
    const promoted = await request.put('/api/config/default-agent', { data: { agent: name } })
    expect(promoted.ok(), await promoted.text()).toBeTruthy()
    expect(await promoted.json()).toMatchObject({ default_agent: name })
    // The roster's default crewmate is not what a plain session runs: a create
    // with no agent is a template session on the default custom agent, not
    // this member. Pin that, then open the legacy member by name.
    const plain = await request.post('/api/chat/slots', { data: { title: `Plain session beside ${name}` } })
    expect(plain.ok(), await plain.text()).toBeTruthy()
    const plainSlot = await plain.json() as { key: string; agent: string; agent_kind?: string }
    expect(plainSlot.agent).not.toBe(name)
    expect(plainSlot.agent_kind).toBe('template')
    const created = await request.post('/api/chat/slots', { data: { title: `Legacy memory setup ${name}`, agent: name } })
    expect(created.ok(), await created.text()).toBeTruthy()
    const slot = await created.json() as { key: string; agent: string }
    expect(slot.agent).toBe(name)
    slotKey = slot.key
    expect(slotKey).not.toBe('')
    await page.goto(`/chat?sid=${encodeURIComponent(slotKey)}`)
    const input = page.getByPlaceholder(/message/i)
    await expect(input).toBeVisible()
    const prompt = 'Explain the next step for this project.'
    await input.fill(prompt)
    await page.getByRole('button', { name: 'Send', exact: true }).click()
    await expect(input).toHaveValue('')
    const messages = page.getByLabel('Chat messages', { exact: true })
    await expect(messages.getByText(prompt, { exact: true })).toBeVisible()
    await expect(messages.getByText('pong from the fake ACP backend', { exact: true })).toBeVisible({ timeout: 15000 })
    await expect(page.getByTestId('error-card')).toHaveCount(0)
    await page.screenshot({ path: testInfo.outputPath('legacy-member-memory-v1-working.png'), fullPage: false, animations: 'disabled' })
    expect(await rows(request, 'default', key)).toEqual(globalBefore)

    await page.goto(`/capabilities?tab=crews&crew=${encodeURIComponent(name)}`)
    let editor = page.getByRole('dialog', { name: `Edit bot ${name}`, exact: true })
    await expect(editor).toBeVisible({ timeout: 10000 })
    await editor.getByTestId('next-rail-memory').click()
    const guidance = editor.getByTestId('next-memory-status')
    await expect(guidance).toHaveText('Uses Global memory')
    await expect(editor.getByRole('button', { name: 'Create private memory', exact: true })).toHaveCount(0)
    await expect(editor.getByText(/This member cannot return to its previous memory/)).toHaveCount(0)
    await page.screenshot({ path: testInfo.outputPath('legacy-member-memory-v1-preserved.png'), fullPage: false, animations: 'disabled' })
    expect(await readOwner()).toMatchObject({ memory_store: 'default', memory_version: 1, memory_owner: '' })

    // V2 belongs to a newly created member; editing the legacy member never
    // migrates its data, store or existing conversation.
    newOwner = await member(request, 'new-independent')
    const { store } = newOwner
    expect(store).not.toBe(other.store)
    expect(await rows(request, store)).toEqual([])
    expect(await rows(request, 'default', key)).toEqual(globalBefore)
    await page.goto(`/capabilities?tab=crews&crew=${encodeURIComponent(newOwner.name)}`)
    editor = page.getByRole('dialog', { name: `Edit bot ${newOwner.name}`, exact: true })
    await expect(editor).toBeVisible({ timeout: 10000 })
    // A new member is created on a workspace of its own, named after it
    // (General section, the one the editor opens on).
    const own = `member-${newOwner.name}`
    await expect(editor.getByRole('combobox', { name: 'Workspace', exact: true })).toContainText(own)
    await editor.getByTestId('next-rail-memory').click()
    await expect(editor.getByTestId('next-memory-status')).toHaveText('This bot has its own memory.')
    await expect(editor.getByRole('button', { name: 'Create private memory', exact: true })).toHaveCount(0)
    // The editor's Memory section edits the member's own store in place; the
    // standalone memory page shows the same store.
    // An old Overview link still opens the same store on Settings > Memory.
    await page.goto(`/settings/overview?view=memory&store=${encodeURIComponent(store)}`)
    await expect(page).toHaveURL(url => url.pathname === '/settings/memory' && url.searchParams.get('store') === store)
    await expect(memoryTabs(page, newOwner.name)).toBeVisible()
    await expect(page.getByRole('button', { name: 'Copy from another memory…', exact: true })).toBeEnabled()
    await expect(await moreAction(page, 'Copy from another memory…')).toBeEnabled()
    await page.keyboard.press('Escape')
    await page.screenshot({ path: testInfo.outputPath('new-member-memory-v2-empty.png'), fullPage: false, animations: 'disabled' })
    const freshThread = page.waitForResponse(response =>
      response.request().method() === 'POST' && /\/api\/members\/[^/]+\/thread$/.test(new URL(response.url()).pathname),
    )
    await page.getByRole('button', { name: `Open chat with ${newOwner.name}`, exact: true }).click()
    const freshResponse = await freshThread
    expect(freshResponse.ok(), await freshResponse.text()).toBeTruthy()
    const fresh = await freshResponse.json() as { slot_key: string }
    expect(fresh.slot_key).not.toBe(slotKey)
    await expect(page).toHaveURL(url => url.pathname === '/members' && url.searchParams.get('member') === newOwner!.name)
    await expect(page.getByTestId('member-identity-pill')).toBeVisible()
    await expect(page.getByTestId('member-identity-pill')).toContainText(newOwner.name)
    await expect(page.getByPlaceholder(/message/i)).toBeVisible()
    await expect.poll(() => readOwner(newOwner!.name)).toMatchObject({
      slot_key: fresh.slot_key, memory_store: store, memory_version: 2, memory_owner: newOwner.name,
    })
    await page.goto(`/settings/memory?store=${encodeURIComponent(store)}`)
    await page.reload()
    await expect(memoryTabs(page, newOwner.name)).toBeVisible()
    expect(await rows(request, store)).toEqual([])
    expect(await rows(request, other.store)).toEqual([])
    expect(await rows(request, 'default', key)).toEqual(globalBefore)
    expect(await readOwner(newOwner.name)).toMatchObject({ memory_store: store, memory_version: 2, memory_owner: newOwner.name })
    expect(await readOwner()).toMatchObject({ memory_store: 'default', memory_version: 1, memory_owner: '' })
    const legacySlot = await request.get(`/api/chat/slots/${encodeURIComponent(slotKey)}`)
    expect(legacySlot.ok(), await legacySlot.text()).toBeTruthy()
    expect(await legacySlot.json()).toMatchObject({
      messages: expect.arrayContaining([
        expect.objectContaining({ role: 'user', content: prompt }),
        expect.objectContaining({ role: 'assistant', content: 'pong from the fake ACP backend' }),
      ]),
    })
  } finally {
    // The gateway's serial browser suite shares the default setting. Restore
    // it before deleting only this attempt's synthetic alias and chat slot.
    const restored = await request.put('/api/config/default-agent', { data: { agent: priorDefault } })
    expect(restored.ok(), await restored.text()).toBeTruthy()
    if (slotKey) {
      const removedSlot = await request.delete(`/api/chat/slots/${encodeURIComponent(slotKey)}`)
      expect(removedSlot.ok(), await removedSlot.text()).toBeTruthy()
    }
    for (const memberName of [name, other.name, ...(newOwner ? [newOwner.name] : [])]) {
      const removedMember = await request.delete(`/api/agents/${encodeURIComponent(memberName)}`)
      expect(removedMember.ok(), await removedMember.text()).toBeTruthy()
    }
  }
})

test('intentional bad memory configuration shows unavailable, mismatch and a real identity retry', async ({ page, request }, testInfo) => {
  test.setTimeout(90000)
  const fixtures = JSON.parse(process.env.KIROCREW_E2E_INVALID_MEMORY_BINDINGS || '[]') as {
    unavailable_member: string; unavailable_store: string; mismatched_member: string; mismatched_store: string; declared_owner: string
  }[]
  const fixture = fixtures[testInfo.retry]
  expect(fixture, 'The isolated harness must seed this attempt’s invalid bindings').toBeDefined()
  testInfo.annotations.push({ type: 'fixture', description: 'Intentional invalid config in the disposable gateway home; no healthy peer store or automatic repair claim. All responses come from the real gateway.' })
  const readConfig = async () => {
    const response = await request.get('/api/config/kirocrew')
    expect(response.ok(), await response.text()).toBeTruthy()
    return await response.json()
  }
  const before = await readConfig()
  expect(before.agents[fixture.unavailable_member].memory_store).toBe(fixture.unavailable_store)
  expect(before.memory_stores[fixture.unavailable_store]).toBeUndefined()
  expect(before.agents[fixture.mismatched_member].memory_store).toBe(fixture.mismatched_store)
  expect(before.memory_stores[fixture.mismatched_store]).toMatchObject({ memory_version: 2, owner_member: fixture.declared_owner })
  const healthy = await member(request, 'bad-config-peer')
  expect(await rows(request, healthy.store)).toEqual([])

  for (const [name, message, screenshot] of [
    [fixture.unavailable_member, 'This bot’s configured memory store is unavailable.', 'member-memory-unavailable-binding.png'],
    [fixture.mismatched_member, 'This bot’s configured memory store belongs to another bot. It cannot be used here.', 'member-memory-mismatched-binding.png'],
  ]) {
    await page.goto(`/capabilities?tab=crews&crew=${encodeURIComponent(name)}`)
    const editor = page.getByRole('dialog', { name: `Edit bot ${name}`, exact: true })
    await expect(editor).toBeVisible({ timeout: 10000 })
    await editor.getByTestId('next-rail-memory').click()
    const diagnostic = editor.getByTestId('next-memory-status')
    await expect(diagnostic).toHaveText(`${message} To see why, run kirocrew doctor on the gateway host. The gateway owner can open a terminal there from the Terminal panel when it is on.`)
    await diagnostic.scrollIntoViewIfNeeded()
    await expect(diagnostic).toBeInViewport({ ratio: 1 })
    await expect(editor.getByRole('button', { name: 'Create private memory', exact: true })).toHaveCount(0)
    // A broken binding shows only the diagnostic: none of the store's editors.
    await expect(editor.getByTestId('next-memory-tab-memories')).toHaveCount(0)
    await page.screenshot({ path: testInfo.outputPath(screenshot), fullPage: false, animations: 'disabled' })
  }

  await page.goto(`/settings/memory?store=${encodeURIComponent(fixture.unavailable_store)}`)
  const unavailable = page.getByText('Can’t identify this memory.', { exact: true })
  await expect(unavailable).toBeVisible()
  const retry = page.getByRole('button', { name: 'Try again', exact: true })
  await expect(retry).toBeEnabled()
  const refreshed = page.waitForResponse(response => response.request().method() === 'GET' && new URL(response.url()).pathname === '/api/memory/stores')
  await retry.click()
  const response = await refreshed
  expect(response.ok(), await response.text()).toBeTruthy()
  const catalog = await response.json() as { stores: { name: string }[] }
  expect(catalog.stores.some(row => row.name === fixture.unavailable_store)).toBe(false)
  await expect(unavailable).toBeVisible()
  await expect(retry).toBeEnabled()
  await expect(page.getByTestId('memory-list')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('member-memory-identity-retry-unavailable.png'), fullPage: false, animations: 'disabled' })
  const after = await readConfig()
  for (const name of [fixture.unavailable_member, fixture.mismatched_member]) expect(after.agents[name]).toEqual(before.agents[name])
  expect(after.memory_stores[fixture.mismatched_store]).toEqual(before.memory_stores[fixture.mismatched_store])
  expect(after.memory_stores[fixture.unavailable_store]).toBeUndefined()
  expect(await rows(request, healthy.store)).toEqual([])
})

for (const lineage of ['V1', 'V2'] as const) {
  test(`${lineage} previews and atomically edits 65 email memories across pages, preserving a concurrent correction`, async ({ page, request }, testInfo) => {
    test.setTimeout(120000)
    const owner = await member(request, `bulk-${lineage.toLowerCase()}`)
    const store = lineage === 'V1' ? 'default' : owner.store
    const untouchedStore = lineage === 'V1' ? owner.store : 'default'
    const token = randomUUID().replaceAll('-', '')
    const oldEmail = `old-${token}@example.com`
    const newEmail = `new-${token}@example.com`
    const key = (index: number) => `user.bulk_${token}_${index}`
    // Bounded concurrent fixture writes use only this harness's ephemeral home.
    for (let first = 0; first < 65; first += 5) {
      await Promise.all(Array.from({ length: Math.min(5, 65 - first) }, (_, step) => {
        const index = first + step
        return writeFact(request, store, key(index), `Contact ${index}: ${oldEmail}`)
      }))
    }
    const records = async (scope: string, q: string) => {
      const response = await request.get('/api/memory/records', { params: { store: scope, q, kind: 'all', limit: 100 } })
      expect(response.ok(), await response.text()).toBeTruthy()
      return await response.json() as { total: number; entries: { id: string; text: string; metadata: { email_addresses: string[] } }[] }
    }
    expect((await records(store, oldEmail)).total).toBe(65)
    if (lineage === 'V2') await openMemory(page, owner)
    else {
      await openGlobalMemory(page)
      await expect(storePicker(page)).toBeEnabled()
      await page.screenshot({ path: testInfo.outputPath('memory-v1-global-overview.png'), fullPage: true, animations: 'disabled' })
    }
    const editor = await memoryList(page)
    await editor.getByRole('textbox', { name: 'Search memory', exact: true }).fill(oldEmail)
    await expect(editor.getByRole('button', { name: 'Email', exact: true })).toHaveCount(0)
    await expect(editor.getByRole('radio', { name: 'All 65', exact: true })).toBeVisible()
    // The list reads 50 rows a page and loads the next as its end scrolls near.
    await expect(editor.getByText('1–50 of 65', { exact: true })).toBeVisible()
    await editor.getByRole('button', { name: 'Select', exact: true }).click()
    const selection = editor.getByRole('toolbar', { name: 'Selected memories', exact: true })
    await selection.getByRole('checkbox', { name: 'Select this page', exact: true }).check()
    await expect(selection.getByText('Selected: 50', { exact: true })).toBeVisible()
    await selection.getByRole('button', { name: 'Select all 65 matching memories', exact: true }).click()
    await editor.getByText('1–50 of 65', { exact: true }).scrollIntoViewIfNeeded()
    await expect(editor.getByText('1–65 of 65', { exact: true })).toBeVisible()
    // The list is windowed: only the rows in and near the view are mounted, and each
    // says it is one of the 65 loaded rows. Every mounted one is selected.
    const rowBoxes = editor.getByRole('checkbox', { name: /^Select memory: Contact \d+: / })
    await expect(rowBoxes.first()).toBeVisible()
    await expect(editor.getByRole('list', { name: 'Memories', exact: true }).locator('li[aria-setsize="65"]').first()).toBeAttached()
    // One DOM read per try, so a window that moves while measuring cannot strand a locator.
    await expect.poll(() => rowBoxes.evaluateAll(boxes => boxes.length > 0 && boxes.every(box => (box as HTMLInputElement).checked))).toBe(true)
    const selectedCount = selection.getByText('Selected: 65', { exact: true })
    await expect(selectedCount).toBeVisible()
    await selectedCount.scrollIntoViewIfNeeded()
    await expect(selectedCount).toBeInViewport({ ratio: 1 })
    const bulkEdit = selection.getByRole('button', { name: 'Edit', exact: true })
    await expect(bulkEdit).toBeInViewport({ ratio: 1 })
    await bulkEdit.click()
    await expect(page.getByRole('menuitem', { name: 'Find and replace', exact: true })).toBeInViewport({ ratio: 1 })
    await expect(page.getByRole('menuitem', { name: 'Forget selected memories: 65', exact: true })).toBeInViewport({ ratio: 1 })
    await page.screenshot({ path: testInfo.outputPath(`memory-${lineage.toLowerCase()}-bulk-selection.png`), fullPage: false, animations: 'disabled' })
    await page.getByRole('menuitem', { name: 'Find and replace', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: 'Edit selected memories', exact: true })
    await expect(dialog).toBeVisible()
    await dialog.getByLabel('Find text', { exact: true }).fill(oldEmail)
    await dialog.getByLabel('Replace with', { exact: true }).fill(newEmail)
    await expect(dialog.getByLabel('Find text', { exact: true })).toHaveValue(oldEmail)
    await expect(dialog.getByLabel('Replace with', { exact: true })).toHaveValue(newEmail)
    await expect(dialog.getByRole('button', { name: 'Preview changes', exact: true })).toBeVisible()
    await page.screenshot({ path: testInfo.outputPath(`memory-${lineage.toLowerCase()}-bulk-edit-dialog.png`), fullPage: false, animations: 'disabled' })
    await dialog.getByRole('button', { name: 'Preview changes', exact: true }).click()
    await expect(dialog.getByText('Will change: 65', { exact: true })).toBeVisible()
    await expect(dialog.getByText('1–25 of 65', { exact: true })).toBeVisible()
    await dialog.getByRole('button', { name: 'Next page', exact: true }).click()
    await expect(dialog.getByText('26–50 of 65', { exact: true })).toBeVisible()
    await dialog.getByRole('button', { name: 'Next page', exact: true }).click()
    await expect(dialog.getByText('51–65 of 65', { exact: true })).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Next page', exact: true })).toBeDisabled()
    expect((await records(store, oldEmail)).total).toBe(65)
    expect((await records(store, newEmail)).total).toBe(0)

    // A real concurrent write invalidates the whole batch; no row may be partly changed.
    const concurrent = `Concurrent owner correction: ${oldEmail}`
    await writeFact(request, store, key(0), concurrent)
    const rejected = page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === '/api/memory/bulk/apply')
    await dialog.getByRole('button', { name: 'Apply changes (65)', exact: true }).click()
    expect((await rejected).status()).toBe(409)
    await expect(dialog.getByRole('button', { name: 'Refresh selected records', exact: true })).toBeVisible()
    expect((await records(store, oldEmail)).total).toBe(65)
    expect((await records(store, newEmail)).total).toBe(0)
    await dialog.getByRole('button', { name: 'Refresh selected records', exact: true }).click()
    await expect(dialog.getByLabel('Replace with', { exact: true })).toHaveValue(newEmail)
    await dialog.getByRole('button', { name: 'Preview changes', exact: true }).click()
    await expect(dialog.getByText('Will change: 65', { exact: true })).toBeVisible()
    await page.setViewportSize({ width: 390, height: 844 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
    await page.screenshot({ path: testInfo.outputPath(`memory-${lineage.toLowerCase()}-bulk-preview-mobile.png`), fullPage: false, animations: 'disabled' })
    await dialog.getByRole('button', { name: 'Apply changes (65)', exact: true }).click()
    await expect(dialog).toBeHidden()
    await expect(editor.getByText('Updated records: 65', { exact: true })).toBeVisible()
    const updated = await records(store, newEmail)
    expect(updated.total).toBe(65)
    expect(updated.entries.find(row => row.id === key(0))?.text).toContain('Concurrent owner correction:')
    expect(updated.entries.every(row => row.metadata.email_addresses.includes(newEmail))).toBeTruthy()
    expect((await records(store, oldEmail)).total).toBe(0)
    expect((await records(untouchedStore, newEmail)).total).toBe(0)
    await page.reload()
    await (await memoryList(page)).getByRole('textbox', { name: 'Search memory', exact: true }).fill(newEmail)
    await expect(editor.getByRole('radio', { name: 'All 65', exact: true })).toBeVisible()
    await expect(editor.getByText('1–50 of 65', { exact: true })).toBeVisible()
    // Still at phone width: Select moves into the header's ⋯ sheet.
    await expect(editor.getByRole('button', { name: 'Select', exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: 'More actions', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Select', exact: true }).click()
    await selection.getByRole('checkbox', { name: 'Select this page', exact: true }).check()
    await selection.getByRole('button', { name: 'Edit', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Forget selected memories: 50', exact: true }).click()
    const forget = page.getByRole('dialog', { name: 'Forget selected memories: 50', exact: true })
    await forget.getByRole('button', { name: 'Preview changes', exact: true }).click()
    await expect(forget.getByText('Will change: 50', { exact: true })).toBeVisible()
    await page.screenshot({ path: testInfo.outputPath(`memory-${lineage.toLowerCase()}-forget-preview-mobile.png`), fullPage: false, animations: 'disabled' })
    await forget.getByRole('button', { name: 'Close', exact: true }).click()
    expect((await records(store, newEmail)).total).toBe(65)
  })
}


for (const lineage of ['V1', 'V2'] as const) {
  const scenario = lineage === 'V1'
    ? 'refuses an automated overwrite and persists an explicit owner correction'
    : 'reviews proposals by keeping the current value and accepting a later proposal'
  test(`${lineage} ${scenario}`, async ({ page, request }, testInfo) => {
    test.setTimeout(90000)
    const owner = await member(request, `review-${lineage.toLowerCase()}`)
    const store = lineage === 'V1' ? 'default' : owner.store
    const token = randomUUID().replaceAll('-', '')
    const key = `user.proposal_${token}`
    const currentValue = `Current contact: owner-${token}@example.com`
    const firstProposal = `Unconfirmed contact: wrong-${token}@example.com`
    const acceptedValue = `Confirmed contact: team-${token}@example.com`
    type RecordState = { id: string; value_json: string; source: string; revision: string; metadata: { revision: number; pending_conflicts: number } }
    const readRecord = async () => {
      const response = await request.get('/api/memory/records', { params: { store, q: key, kind: 'fact', limit: 50 } })
      expect(response.ok(), await response.text()).toBeTruthy()
      const result = await response.json() as { total: number; entries: RecordState[] }
      expect(result.total).toBe(1)
      expect(result.entries[0].id).toBe(key)
      return result.entries[0]
    }
    const readHistory = async () => {
      const response = await request.get('/api/memory/records/history', { params: { store, kind: 'fact', id: key, limit: 25 } })
      expect(response.ok(), await response.text()).toBeTruthy()
      return await response.json() as { current_revision: number; entries: { id: number; base_revision: number; operation: string; status: string; after_json: string }[] }
    }
    const propose = async (value: string) => {
      const response = await request.put('/api/memory/semantic', {
        headers: { 'X-Session-Key': 'dashboard:ui' }, params: { store },
        data: { key, value, source: 'consolidation', confidence: 0.9 },
      })
      expect(response.status(), await response.text()).toBe(409)
      const error = (await response.json()).error
      if (lineage === 'V1') {
        expect(error).toBe('Existing entry set by user cannot be overwritten by automated source')
        expect((await readRecord()).metadata.pending_conflicts).toBe(0)
      } else {
        expect(error).toContain('saved for review')
        await expect.poll(async () => (await readRecord()).metadata.pending_conflicts).toBe(1)
      }
    }
    const filterRecord = async () => {
      const editor = await memoryList(page)
      await editor.getByRole('textbox', { name: 'Search memory', exact: true }).fill(key)
      await expect(editor.getByRole('radio', { name: 'All 1', exact: true })).toBeVisible()
      await expect(editor.getByText(key, { exact: true })).toBeVisible()
      return editor
    }

    await writeFact(request, store, key, currentValue)
    const initial = await readRecord()
    await propose(firstProposal)
    expect((await readRecord()).value_json).toBe(initial.value_json)
    if (lineage === 'V2') await openMemory(page, owner)
    else await openGlobalMemory(page)
    let editor = await filterRecord()
    if (lineage === 'V1') {
      expect(await readRecord()).toEqual(initial)
      await expect(editor.getByRole('button', { name: /Review proposals/ })).toHaveCount(0)
      await (await rowAction(rowWith(editor, currentValue), 'Edit')).click()
      const correction = page.getByRole('dialog', { name: 'Edit memory', exact: true })
      await correction.getByRole('textbox', { name: 'Memory text', exact: true }).fill(acceptedValue)
      await correction.getByRole('button', { name: 'Preview changes', exact: true }).click()
      await expect(correction.getByText('Will change: 1', { exact: true })).toBeVisible()
      expect(await readRecord()).toEqual(initial)
      await correction.getByRole('button', { name: 'Apply changes (1)', exact: true }).click()
      await expect(correction).toBeHidden()
      const corrected = await readRecord()
      expect(JSON.parse(corrected.value_json)).toBe(acceptedValue)
      expect(corrected.source).toBe('user_explicit')
      expect(corrected.metadata).toMatchObject({ revision: initial.metadata.revision + 1, pending_conflicts: 0 })
      const history = await readHistory()
      expect(history.current_revision).toBe(corrected.metadata.revision)
      expect(history.entries[0]).toMatchObject({ operation: 'correct', status: 'accepted' })
      await page.reload()
      editor = await filterRecord()
      await expect(editor.getByText(acceptedValue, { exact: true })).toBeVisible()
      await expect(editor.getByRole('button', { name: /Review proposals/ })).toHaveCount(0)
      expect(await readRecord()).toEqual(corrected)
      return
    }
    await editor.getByRole('button', { name: 'Review proposals (1)', exact: true }).click()
    // The proposal opens the record's detail, with the pending proposal unfolded.
    let detail = page.getByTestId('memory-record-detail')
    await expect(detail.getByText(firstProposal, { exact: true })).toBeVisible()
    await page.screenshot({ path: testInfo.outputPath('member-memory-review-proposals.png'), fullPage: false, animations: 'disabled' })
    const resolutionPreview = page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === '/api/memory/bulk/preview')
    await detail.getByRole('button', { name: 'Keep current value', exact: true }).click()
    const previewResponse = await resolutionPreview
    expect(previewResponse.ok(), await previewResponse.text()).toBeTruthy()
    const resolution = await previewResponse.json()
    expect(resolution.changed_count).toBe(1)
    expect(resolution.entries[0].operation).toBe('resolve')
    expect(resolution.entries[0].before).toEqual(resolution.entries[0].after)
    let correction = page.getByRole('dialog', { name: 'Edit memory', exact: true })
    await expect(correction.getByText('Keep the current value. Applying records this decision and closes its pending proposals.', { exact: true })).toBeVisible()
    // Preview alone must leave the proposal pending and the record version intact.
    expect((await readRecord()).metadata).toMatchObject({ revision: initial.metadata.revision, pending_conflicts: 1 })
    await correction.getByRole('button', { name: 'Apply changes (1)', exact: true }).click()
    await expect(correction).toBeHidden()
    await expect.poll(async () => (await readRecord()).metadata.pending_conflicts).toBe(0)
    const kept = await readRecord()
    expect(kept.value_json).toBe(initial.value_json)
    expect(kept.source).toBe(initial.source)
    expect(kept.metadata.revision).toBe(initial.metadata.revision + 1)
    const keptHistory = await readHistory()
    expect(keptHistory.current_revision).toBe(kept.metadata.revision)
    expect(keptHistory.entries[0]).toMatchObject({ operation: 'resolve', status: 'accepted' })
    expect(keptHistory.entries.some(entry => entry.status === 'conflict' && entry.after_json.includes(firstProposal))).toBeTruthy()
    await page.reload()
    editor = await filterRecord()
    await expect(editor.getByText(currentValue, { exact: true })).toBeVisible()
    await expect(editor.getByRole('button', { name: /Review proposals/ })).toHaveCount(0)

    await propose(acceptedValue)
    await page.reload()
    editor = await filterRecord()
    await editor.getByRole('button', { name: 'Review proposals (1)', exact: true }).click()
    detail = page.getByTestId('memory-record-detail')
    await expect(detail.getByText(acceptedValue, { exact: true })).toBeVisible()
    await expect(detail.getByRole('button', { name: 'Use proposed value', exact: true })).toHaveCount(1)
    await detail.getByRole('button', { name: 'Use proposed value', exact: true }).click()
    correction = page.getByRole('dialog', { name: 'Edit memory', exact: true })
    await expect(correction.getByRole('textbox', { name: 'Memory text', exact: true })).toHaveValue(acceptedValue)
    await correction.getByRole('button', { name: 'Preview changes', exact: true }).click()
    await expect(correction.getByText('Will change: 1', { exact: true })).toBeVisible()
    expect((await readRecord()).value_json).toBe(initial.value_json)
    await correction.getByRole('button', { name: 'Apply changes (1)', exact: true }).click()
    await expect(correction).toBeHidden()
    await expect.poll(async () => (await readRecord()).metadata.pending_conflicts).toBe(0)
    const accepted = await readRecord()
    expect(JSON.parse(accepted.value_json)).toBe(acceptedValue)
    expect(accepted.metadata.revision).toBe(kept.metadata.revision + 1)
    const acceptedHistory = await readHistory()
    expect(acceptedHistory.current_revision).toBe(accepted.metadata.revision)
    expect(acceptedHistory.entries[0].status).toBe('accepted')
    expect(acceptedHistory.entries[0].after_json).toContain(acceptedValue)
    await page.reload()
    editor = await filterRecord()
    await expect(editor.getByText(acceptedValue, { exact: true })).toBeVisible()
    await expect(editor.getByRole('button', { name: /Review proposals/ })).toHaveCount(0)
  })
}
