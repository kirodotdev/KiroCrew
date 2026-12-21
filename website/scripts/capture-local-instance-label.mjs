/**
 * Screenshot harness: `dashboard.instance_label` names this computer in the crew
 * switcher and the sidebar.
 *
 * Frames (each in dark and light), with one remote crew, Studio, connected:
 *  1. labeled     The label is "Mac": the switcher's Local chip reads "Mac" (house
 *                 icon kept) beside the Studio chip, the open menu's row for this
 *                 computer reads "Mac" over "Local dashboard", and the sidebar's
 *                 machine group for this gateway's chats reads "Mac".
 *  2. unlabeled   No label: every one of those reads "Local", as before.
 *  3. live        The page opens with no label; the label is then set and the
 *                 gateway's `instance_label` refresh frame arrives. The chip, the sidebar
 *                 group and the tab title follow without a reload.
 *  4. add-menu    No remote crew yet: the `+` menu's current row reads "Mac". At
 *                 800px with 40 full-width letters drawn at 24px, the menu stays
 *                 inside the viewport and the row wraps to show the label whole.
 *  5. long        A label near the 50-character cap: the chip ellipsises it and
 *                 its hover hint (long-hint) reads it whole, the Studio chip keeps
 *                 its place, and the sidebar group wraps it whole, as it does an
 *                 unbroken run of 40 full-width letters.
 *  6. narrow      A 320px-wide view and a label of 40 full-width letters: the
 *                 open switcher stays inside the viewport, so Studio's pin is not
 *                 clipped off the edge, and the Local row wraps to show it whole.
 *                 A crew's row ellipsises, with the label or without one.
 *  7. pane-menu   Studio in front, framed by a stand-in hub page: the pane's own
 *                 switcher names the hub's entry "Mac", relayed by the hub, and
 *                 not the pane's own label ("studio-box"). While the hub cannot read
 *                 its label again, the pane shows the notice (pane-refresh-failed).
 *  8. refresh-failed  The label is read again and the gateway answers 502: one
 *                 notice says "Mac" could not be refreshed, "Mac" stays, a dismissal
 *                 holds through the next failure (also at 320px, inside the view).
 *                 With no label (refresh-failed-unlabeled) no notice shows.
 *
 * Runs the REAL built SPA (website/dist, or DIST=<dir>) with every /api/** call
 * stubbed, so no gateway or crew is needed. The checks below fail the run when a
 * frame does not show what it claims.
 *
 * Usage: npm run build && node scripts/capture-local-instance-label.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist } from './lib/serve-dist.mjs'
import { KIROCREW_CONFIG_FIXTURE, json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/local-instance-label'
mkdirSync(OUT, { recursive: true })

// The sidebar groups chats by machine only with "Chat on a crew" on, which the
// gateway keeps in `dashboard.feature_previews`; the browser copy is a cache.
const CONFIG = {
  ...KIROCREW_CONFIG_FIXTURE,
  dashboard: { ...KIROCREW_CONFIG_FIXTURE.dashboard, feature_previews: { remote_crew_chat: true } },
}
const STUDIO = {
  id: 'studio', name: 'Studio', ssh_host: 'studio', remote_port: 5480, local_port: 7778,
  ttl: '20h', remote_bin: '', connection_method: 'ssh', ssm_target: '', ssm_run_as: '',
  aws_profile: '', aws_region: '', was_connected: true,
  status: { instance_id: 'studio', state: 'connected', local_port: 7778, remote_port: 5480 },
}
const SSO = { state: 'ok', seconds_remaining: 72000, expires_at: null, reason: 'valid' }
const ago = (ms) => new Date(Date.now() - ms).toISOString()
const PEER_ROW = {
  key: 'chat-9', row_identity: 'studio:chat-9', title: 'Upgrade the build toolchain',
  last_turn_ts: ago(60_000), running: false, pending_approval: false, agent: 'default',
}
const LOCAL_SLOTS = [{
  key: 'chat-local', title: 'Release notes draft', messages: 2, running: false,
  agent: 'kirocrew', created: '2026-09-13T20:00:00Z', last_ts: ago(120_000), folder_id: '',
}]

let failures = 0
const fail = (msg) => { console.error(`FAIL: ${msg}`); failures++ }

const { srv, base } = await serveDist(process.env.DIST || undefined)
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })

/** Opens the chat page with the label the branding answer carries; `state.label`
 *  is read on every branding request, so a test may change it mid-page.
 *  `state.instances` is the crew registry (Studio by default), `state.path` the
 *  page to open, `state.ready` the test id to wait for (null: none), and
 *  `state.viewport` the window size (1280×760 by default). */
const openPage = async (theme, state) => {
  const instances = state.instances ?? [STUDIO]
  const ready = state.ready === undefined ? 'machine-group-local' : state.ready
  // English on every host: the checks below name the English strings.
  const context = await browser.newContext({ locale: 'en-US', viewport: state.viewport ?? { width: 1280, height: 760 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  await page.addInitScript(() => { window.EventSource = class { addEventListener() {} close() {} } })
  let socket = null
  await stubDashboardApi(page, {
    folders: [], slots: LOCAL_SLOTS, theme,
    localStorageEntries: {
      'mc-preview-remote-crew-chat': '1',
      'mc-active-slot-chat': 'chat-local',
      // Studio pinned, so its chip sits beside this computer's.
      'mc-crew-switcher-pinned': JSON.stringify(['__local__', 'studio']),
    },
    onWebSocket: (ws) => { socket = ws },
    extra: async (path, route) => {
      if (path === '/api/config/kirocrew' && route.request().method() === 'GET') { await json(route, CONFIG); return true }
      if (path === '/api/dashboard/branding') {
        if (state.brandingDown) {
          await route.fulfill({ status: 502, contentType: 'application/json', body: '{"error":"bad gateway"}' })
          return true
        }
        await json(route, { bot_name: 'Kiro Crew', instance_label: state.label, avatar: '/logo.png' })
        return true
      }
      if (path === '/api/instances') { await json(route, { active: true, instances, warm_set_cap: 5, sso: SSO }); return true }
      if (path === '/api/instances/studio/chat-slots') { await json(route, [PEER_ROW]); return true }
      if (path === '/api/instances/studio/capabilities') {
        await json(route, { instance_id: 'studio', version: '0.9.0', local_version: '0.9.0', version_match: true, agents: [], workspaces: [] })
        return true
      }
      if (path.startsWith('/api/instances/')) { await json(route, { ok: true }); return true }
      return false
    },
  })
  if (state.host) {
    // A hub page that frames the dashboard as a remote crew's pane and answers
    // its readiness announce with the hub's model, as InstancesViewport does.
    await page.route('**/__hub.html', route => route.fulfill({
      status: 200, contentType: 'text/html',
      body: `<!doctype html><html><body style="margin:0;background:#111">
<iframe id="pane" src="/chat" style="border:0;width:100vw;height:100vh;display:block"></iframe>
<script>
const model = ${JSON.stringify(state.host)};
addEventListener('message', e => {
  if (e.data && e.data.type === 'mc-embedded-ready') {
    e.source.postMessage({ type: 'mc-embedded-ack', v: 1 }, '*');
    e.source.postMessage(model, '*');
  }
});
</script></body></html>`,
    }))
  }
  logPageProblems(page)
  const brandingRead = page.waitForResponse(r => new URL(r.url()).pathname === '/api/dashboard/branding', { timeout: 20000 })
  await page.goto(`${base}${state.host ? '/__hub.html' : (state.path ?? '/chat')}`, { waitUntil: 'domcontentloaded' })
  if (ready) {
    await page.getByTestId(ready).waitFor({ timeout: 20000 }).catch(async (e) => {
      await page.screenshot({ path: `${OUT}/debug-${theme}.png` })
      throw e
    })
  }
  // The checks read the page once the branding answer is drawn, however long
  // the read takes: the tab title names the label, and the sidebar group reads it.
  await brandingRead
  if (!state.host) {
    const want = state.label || ''
    await page.waitForFunction(({ want, group }) => {
      if (want && !document.title.includes(want)) return false
      if (!group) return true
      return document.querySelector('[data-testid="machine-group-local"]')?.textContent?.trim() === (want || 'Local')
    }, { want, group: ready === 'machine-group-local' }, { timeout: 10000 })
      .catch(() => fail(`${theme}: the page never drew the label ${JSON.stringify(want)}`))
  }
  return { page, push: (frame) => socket?.send(JSON.stringify(frame)) }
}

const localChip = (page, name) => page.getByRole('button', { name, exact: true })

const check = async (page, theme, frame, label) => {
  const dashboard = 'Local dashboard'
  const chipName = label ? `${label} — ${dashboard}` : dashboard
  const chip = localChip(page, chipName)
  if ((await chip.count()) !== 1) fail(`${theme}/${frame}: no Local chip named ${JSON.stringify(chipName)}`)
  else if ((await chip.innerText()).trim() !== (label || 'Local')) fail(`${theme}/${frame}: chip reads ${JSON.stringify(await chip.innerText())}`)
  const group = (await page.getByTestId('machine-group-local').innerText()).trim()
  if (group !== (label || 'Local')) fail(`${theme}/${frame}: sidebar group reads ${JSON.stringify(group)}`)
  const title = await page.title()
  if (label ? !title.includes(label) : title.includes('Mac')) fail(`${theme}/${frame}: tab title ${JSON.stringify(title)}`)
  return chip
}

const staticFrame = async (theme, frame, label) => {
  const { page } = await openPage(theme, { label })
  await check(page, theme, frame, label)
  await page.screenshot({ path: `${OUT}/${frame}-${theme}.png` })
  console.log(`wrote ${frame}-${theme}.png  (title: ${await page.title()})`)
  // The open switcher: the row for this computer.
  await page.getByRole('button', { name: /Switch crew/i }).first().click()
  const row = page.getByRole('menuitemradio', { name: new RegExp(`^${label || 'Local'}`) })
  await row.first().waitFor({ timeout: 5000 }).catch(() => fail(`${theme}/${frame}: no menu row reads ${label || 'Local'}`))
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/${frame}-menu-${theme}.png` })
  console.log(`wrote ${frame}-menu-${theme}.png`)
  await page.context().close()
}

const liveFrame = async (theme) => {
  const state = { label: '' }
  const { page, push } = await openPage(theme, state)
  await check(page, theme, 'live-before', '')
  state.label = 'Mac'
  push({ type: 'refresh', data: { kinds: ['instance_label'] } })
  await localChip(page, 'Mac — Local dashboard').waitFor({ timeout: 5000 })
    .catch(() => fail(`${theme}/live: the chip did not follow the refresh frame`))
  await page.waitForFunction(() => document.title.includes('Mac'), null, { timeout: 5000 }).catch(() => fail(`${theme}/live: the tab title did not follow the refresh frame`))
  await check(page, theme, 'live-after', 'Mac')
  await page.screenshot({ path: `${OUT}/live-${theme}.png` })
  console.log(`wrote live-${theme}.png  (title: ${await page.title()})`)
  await page.context().close()
}

/** A re-read that fails: the notice shows, the last label stays, and a dismissal
 *  holds while the read is still failing. */
const refreshFailedFrame = async (theme) => {
  await refreshFailedCase(theme, 'refresh-failed', {})
  await refreshFailedCase(theme, 'refresh-failed-unlabeled', { label: '' })
  await refreshFailedCase(theme, 'refresh-failed-phone', { ready: null, viewport: { width: 320, height: 640 } })
}
const refreshFailedCase = async (theme, shot, opts) => {
  const tag = `${theme}/${shot}`
  const state = { label: 'Mac', ...opts }
  const { page, push } = await openPage(theme, state)
  const notice = page.getByTestId('branding-refresh-notice')
  if (await notice.count()) fail(`${tag}: the notice shows before anything failed`)
  state.brandingDown = true
  const refused = page.waitForResponse(r => new URL(r.url()).pathname === '/api/dashboard/branding' && r.status() === 502, { timeout: 5000 })
    .catch(() => fail(`${tag}: the page never read the label again`))
  push({ type: 'refresh', data: { kinds: ['instance_label'] } })
  if (!state.label) {
    // The refused read has answered and the page has drawn it: no name is in doubt.
    await refused
    await page.waitForTimeout(500)
    if (await notice.count()) fail(`${tag}: a notice with no label set`)
    await check(page, theme, shot, '')
    await page.screenshot({ path: `${OUT}/${shot}-${theme}.png` })
    console.log(`wrote ${shot}-${theme}.png`)
    await page.context().close()
    return
  }
  await notice.waitFor({ timeout: 5000 }).catch(() => fail(`${tag}: no notice`))
  if (!(await notice.count())) { await page.context().close(); return }
  if (!opts.viewport) await check(page, theme, shot, state.label)
  const says = `Couldn't refresh the name "${state.label}".`
  if (!(await notice.innerText()).includes(says)) fail(`${tag}: the notice reads ${JSON.stringify(await notice.innerText())}`)
  const box = await notice.boundingBox()
  const width = page.viewportSize().width
  if (!box || box.x < 0 || box.x + box.width > width + 0.5) fail(`${tag}: the notice leaves the view: ${JSON.stringify(box)}`)
  await page.screenshot({ path: `${OUT}/${shot}-${theme}.png` })
  console.log(`wrote ${shot}-${theme}.png`)
  await notice.getByRole('button', { name: 'Dismiss' }).click({ timeout: 5000 }).catch(() => fail(`${tag}: Dismiss cannot be pressed`))
  const again = page.waitForResponse(r => new URL(r.url()).pathname === '/api/dashboard/branding', { timeout: 5000 })
  push({ type: 'refresh', data: { kinds: ['instance_label'] } })
  await again
  await page.waitForTimeout(300)
  if (await notice.count()) fail(`${tag}: a dismissed notice came back in the same run of failures`)
  await page.context().close()
}

/** No remote crew yet: the bar is the `+` button, and its menu's current row
 *  names this computer. */
const addMenuFrame = async (theme) => {
  const { page } = await openPage(theme, { label: 'Mac', instances: [], ready: 'crew-switcher-add' })
  await page.getByTestId('crew-switcher-add').click()
  const current = page.locator('[role="menuitem"][aria-current="page"]')
  await current.waitFor({ timeout: 5000 }).catch(() => fail(`${theme}/add-menu: no current row`))
  const text = (await current.innerText()).trim()
  if (text !== 'Mac') fail(`${theme}/add-menu: the current row reads ${JSON.stringify(text)}`)
  if ((await current.getAttribute('title')) !== 'Mac') fail(`${theme}/add-menu: the current row has no "Mac" tooltip`)
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/add-menu-${theme}.png` })
  console.log(`wrote add-menu-${theme}.png`)
  await page.context().close()
  await addMenuWideFrame(theme)
}

/** The same menu at the narrowest desktop width, with a label of 40 full-width
 *  letters and every text drawn at 24px (as a browser's minimum font size would):
 *  the menu stays inside the viewport and the row wraps inside it. */
const addMenuWideFrame = async (theme) => {
  const width = 800
  const tag = `${theme}/add-menu wide`
  const { page } = await openPage(theme, { label: WIDE, instances: [], ready: 'crew-switcher-add', viewport: { width, height: 700 } })
  await page.addStyleTag({ content: '*{font-size:24px !important}' })
  await page.getByTestId('crew-switcher-add').click()
  const menu = page.getByRole('menu').first()
  await menu.waitFor({ timeout: 5000 }).catch(() => fail(`${tag}: the menu did not open`))
  await page.waitForTimeout(300)
  const box = await menu.boundingBox()
  if (!box || box.x < 0 || box.x + box.width > width + 0.5) fail(`${tag}: the menu overflows the ${width}px viewport: ${JSON.stringify(box)}`)
  const name = page.locator('[role="menuitem"][aria-current="page"] [data-testid="switcher-row-name"]').first()
  if (!(await name.count())) fail(`${tag}: no current row`)
  else {
    const fit = await wholeLabel(name, WIDE)
    if (!fit.ok) fail(`${tag}: the row does not show the whole label: ${JSON.stringify(fit)}`)
  }
  await page.context().close()
}

/** Whether a menu row's name shows `want` whole: every character, nothing past
 *  the row's sides, and no part of it cut off by the row's own box. */
const wholeLabel = (name, want) => name.evaluate((el, want) => {
  const r = el.getBoundingClientRect()
  const row = el.closest('[role="menuitem"],[role="menuitemradio"]')?.getBoundingClientRect()
  const fit = {
    text: el.textContent === want,
    over: el.scrollWidth > el.clientWidth + 0.5 || el.scrollHeight > el.clientHeight + 1,
    cut: !!row && (r.top < row.top - 0.5 || r.bottom > row.bottom + 0.5 || r.right > row.right + 0.5),
  }
  return { ...fit, ok: fit.text && !fit.over && !fit.cut }
}, want)

/** A label at the loader's 50-character cap: the chip ellipsises it and its
 *  hover hint reads it whole, the sidebar group wraps it whole (a touch screen
 *  has no hover hint), and the Studio chip keeps its place. */
const LONG = 'Workstation by the east window on the third floor'
const longFrame = async (theme) => {
  const { page } = await openPage(theme, { label: LONG })
  const chip = localChip(page, `${LONG} — Local dashboard`)
  if ((await chip.count()) !== 1) fail(`${theme}/long: no chip named for the long label`)
  else if (!(await chip.locator('.tb-drop-crew-name').evaluate(el => el.scrollWidth > el.clientWidth))) fail(`${theme}/long: the chip name is not ellipsised`)
  else {
    // On the desktop header the crew on screen keeps its full name box: only the
    // phone header lets the Local chip give up width.
    const w = await chip.locator('.tb-drop-crew-name').evaluate(el => el.getBoundingClientRect().width)
    if (w < 139.5) fail(`${theme}/long: the desktop chip gave up name width: ${w}px`)
  }
  const group = await wholeGroup(page, LONG)
  if (!group.ok) fail(`${theme}/long: the sidebar group does not show the whole label: ${JSON.stringify(group)}`)
  const studio = page.getByRole('button', { name: /^Studio/ }).first()
  const box = await studio.boundingBox()
  if (!box || box.x + box.width > 640) fail(`${theme}/long: the Studio chip was pushed out of place: ${JSON.stringify(box)}`)
  await page.screenshot({ path: `${OUT}/long-${theme}.png` })
  console.log(`wrote long-${theme}.png`)
  // The two hover hints, each drawn in the page, read the label whole.
  const hint = async (target, want, shot) => {
    await page.mouse.move(0, 400)
    await page.waitForTimeout(150)
    await target.hover()
    const tip = page.getByRole('tooltip').filter({ hasText: want }).first()
    await tip.waitFor({ timeout: 3000 }).catch(() => fail(`${theme}/${shot}: no hint reads ${JSON.stringify(want)}`))
    if ((await tip.count()) && (await tip.innerText()).trim() !== want) fail(`${theme}/${shot}: the hint reads ${JSON.stringify((await tip.innerText()).trim())}`)
    await page.screenshot({ path: `${OUT}/${shot}-${theme}.png` })
    console.log(`wrote ${shot}-${theme}.png`)
  }
  if ((await chip.count()) === 1) await hint(chip, `${LONG} — Local dashboard`, 'long-hint')
  await page.context().close()
  // An unbroken run of full-width letters wraps too, rather than running out of
  // the sidebar.
  const wide = await openPage(theme, { label: WIDE })
  const wideGroup = await wholeGroup(wide.page, WIDE)
  if (!wideGroup.ok) fail(`${theme}/long full-width: the sidebar group does not show the whole label: ${JSON.stringify(wideGroup)}`)
  await wide.page.context().close()
}

/** Whether the sidebar's Local group shows `want` whole: every character, on as
 *  many lines as it takes, with nothing past the header's or the sidebar's side. */
const wholeGroup = (page, want) => page.getByTestId('machine-group-local').evaluate((header, want) => {
  const name = header.querySelector('span')
  const r = name.getBoundingClientRect()
  const h = header.getBoundingClientRect()
  const side = header.closest('aside,nav,[data-testid$="sidebar"]')?.getBoundingClientRect() ?? h
  const fit = {
    text: name.textContent === want,
    over: name.scrollWidth > name.clientWidth + 0.5 || header.scrollWidth > header.clientWidth + 0.5,
    cut: r.right > h.right + 0.5 || h.right > side.right + 0.5,
    lines: Math.round(r.height / parseFloat(getComputedStyle(name).lineHeight || '16')),
  }
  return { ...fit, ok: fit.text && !fit.over && !fit.cut }
}, want)

/** A phone-width view and a label of 40 full-width letters: the open switcher
 *  stays inside the viewport, so Studio's pin is not clipped off its edge, and
 *  the Local row shows the whole label, a touch screen having no hover hint. The
 *  same holds at the loader's 50-character cap with every text drawn at 24px. */
const WIDE = '三階東側の窓際に置いてある開発チーム共用の作業用大型ワークステーション予備機二号'
const WIDE_CAP = '本社ビル三階東側の窓際に置いてある開発チーム共用の作業用大型ワークステーション兼夜間ビルド用の予備機'
const narrowFrame = async (theme) => {
  await narrowCase(theme, WIDE, false, 'narrow')
  await narrowCase(theme, WIDE_CAP, true, 'narrow-big-text')
}
/** Whether the crew's row keeps a long name on one line and ellipsises it. */
const LONG_CREW = { ...STUDIO, name: 'Studio on the shared build host in the second machine room' }
const crewRowCut = (page) => page.getByRole('menuitemradio', { name: /^Studio/ }).first().getByTestId('switcher-row-name').evaluate(el => {
  const s = getComputedStyle(el)
  const fit = { overflow: s.textOverflow, wrap: s.whiteSpace, cut: el.scrollWidth > el.clientWidth }
  return { ...fit, ok: fit.overflow === 'ellipsis' && fit.wrap === 'nowrap' && fit.cut }
})
/** No label: a long crew name is cut in the menu, as before. */
const crewNameFrame = async (theme) => {
  const { page } = await openPage(theme, { label: '', instances: [LONG_CREW] })
  await page.getByRole('button', { name: /Switch crew/i }).first().click()
  const crew = await crewRowCut(page)
  if (!crew.ok) fail(`${theme}/crew-name: the crew's row does not ellipsise on one line: ${JSON.stringify(crew)}`)
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/crew-name-${theme}.png` })
  console.log(`wrote crew-name-${theme}.png`)
  await page.context().close()
}
const narrowCase = async (theme, label, bigText, shot) => {
  const width = 320
  const { page } = await openPage(theme, { label, instances: [LONG_CREW], ready: null, viewport: { width, height: 640 } })
  if (bigText) await page.addStyleTag({ content: '*{font-size:24px !important}' })
  const tag = `${theme}/${shot}`
  const trigger = page.getByRole('button', { name: /Switch crew/i }).first()
  await trigger.waitFor({ timeout: 20000 }).catch(() => fail(`${tag}: no switcher`))
  await trigger.click()
  const menu = page.getByRole('menu').first()
  await menu.waitFor({ timeout: 5000 }).catch(() => fail(`${tag}: the switcher did not open`))
  await page.waitForTimeout(300)
  const inside = (b) => b && b.x >= 0 && b.x + b.width <= width + 0.5
  const menuBox = await menu.boundingBox()
  if (!inside(menuBox)) fail(`${tag}: the menu overflows the ${width}px viewport: ${JSON.stringify(menuBox)}`)
  const pin = page.getByTestId('crew-pin-studio')
  await pin.scrollIntoViewIfNeeded().catch(() => {})
  const pinBox = await pin.boundingBox()
  if (!inside(pinBox)) fail(`${tag}: Studio's pin is clipped: ${JSON.stringify(pinBox)}`)
  const name = page.getByRole('menuitemradio', { name: new RegExp(`^${label.slice(0, 8)}`) }).first().getByTestId('switcher-row-name')
  if (!(await name.count())) fail(`${tag}: no menu row reads the label`)
  else {
    const fit = await wholeLabel(name, label)
    if (!fit.ok) fail(`${tag}: the Local row does not show the whole label: ${JSON.stringify(fit)}`)
  }
  const crew = await crewRowCut(page)
  if (!crew.ok) fail(`${tag}: the crew's row does not ellipsise on one line: ${JSON.stringify(crew)}`)
  await name.scrollIntoViewIfNeeded().catch(() => {})
  await page.screenshot({ path: `${OUT}/${shot}-${theme}.png` })
  console.log(`wrote ${shot}-${theme}.png`)
  await page.context().close()
}

/** A 390px, a 349px and a 320px phone on the chat and Settings pages, with no
 *  label and with a long one on the active Local chip: the Switch crew button
 *  stays inside the header's clip box and a tap at its centre lands on it. 349px
 *  leaves the Settings header's left track at a fractional width just above the
 *  152px rung that hides names. On the chat page, whose one bar also carries the
 *  Sessions toggle and the chat's title, a label takes at most a few pixels more
 *  of that centre track than "Local" does. */
const phoneFrame = async (theme) => {
  for (const width of [390, 349, 320]) await phoneWidth(theme, width)
}
const phoneWidth = async (theme, width) => {
  const centres = {}
  for (const [path, label] of [['/settings', ''], ['/settings', LONG], ['/settings', WIDE], ['/chat', ''], ['/chat', LONG], ['/chat', WIDE]]) {
    const tag = `${theme}/phone ${width} ${path} ${label === WIDE ? 'full-width' : label ? 'latin' : 'no label'}`
    const { page } = await openPage(theme, { label, path, ready: null, viewport: { width, height: 844 } })
    const trigger = page.getByRole('button', { name: /Switch crew/i }).first()
    await trigger.waitFor({ timeout: 20000 }).catch(() => fail(`${tag}: no switcher`))
    const hit = await trigger.evaluate((el) => {
      const r = el.getBoundingClientRect()
      const clip = el.closest('.tb-left')?.getBoundingClientRect()
      const x = r.left + r.width / 2
      const y = r.top + r.height / 2
      const at = document.elementFromPoint(x, y)
      return {
        box: { left: r.left, right: r.right },
        clip: clip ? { left: clip.left, right: clip.right } : null,
        tappable: !!at && (at === el || el.contains(at)),
      }
    })
    const inClip = hit.clip ? hit.box.left >= hit.clip.left - 0.5 && hit.box.right <= hit.clip.right + 0.5 : true
    if (!inClip || hit.box.right > width + 0.5 || !hit.tappable) fail(`${tag}: the Switch crew button is out of reach: ${JSON.stringify(hit)}`)
    if (path === '/chat') {
      const centre = await page.evaluate(() => {
        const lead = document.querySelector('[data-testid="topbar-lead"]')?.getBoundingClientRect()
        const trail = document.querySelector('.topbar-single .tb-trail')?.getBoundingClientRect()
        return lead && trail ? trail.left - lead.right : null
      })
      if (centre === null) fail(`${tag}: no single-bar chat header`)
      else if (!label) centres.none = centre
      else if (centres.none !== undefined && centre < centres.none - 24) {
        fail(`${tag}: the label took the chat title's room: centre track ${Math.round(centre)}px, ${Math.round(centres.none)}px with no label`)
      }
      if (label === LONG && width === 390) {
        await page.screenshot({ path: `${OUT}/phone-chat-${theme}.png` })
        console.log(`wrote phone-chat-${theme}.png`)
      }
    }
    if (path === '/settings' && label === LONG && width === 390) {
      await page.screenshot({ path: `${OUT}/phone-${theme}.png` })
      console.log(`wrote phone-${theme}.png`)
    }
    await page.context().close()
  }
}

/** Studio in front: its pane's own switcher names the hub's entry with the
 *  label the hub relays, not with the label of the gateway the pane runs on. */
const paneFrame = async (theme) => {
  const host = {
    type: 'mc-host-model', v: 1,
    tabs: [{ id: 'studio', name: 'Studio', sshHost: 'studio', state: 'connected', unread: 0, depth: 0, reachable: true, transport: 'ssh' }],
    activeId: 'studio', self: { state: 'connected' },
    macInset: false, winInset: false, linuxInset: false, focusMode: false, electron: false,
    pinnedCrews: ['__local__', 'studio'], stableOrder: false, crewActions: true, chatCompleteNotify: false,
    localLabel: 'Mac',
  }
  // The pane's own branding: the remote gateway's label, which must not name the hub.
  const { page } = await openPage(theme, { label: 'studio-box', instances: [], ready: null, host })
  const pane = page.frameLocator('#pane')
  const hub = pane.getByRole('button', { name: 'Mac — Local dashboard', exact: true })
  await hub.waitFor({ timeout: 20000 }).catch(() => fail(`${theme}/pane: no hub chip named "Mac — Local dashboard"`))
  await pane.getByRole('button', { name: /Switch crew/i }).first().click()
  const row = pane.getByRole('menuitemradio', { name: /^Mac/ })
  await row.first().waitFor({ timeout: 5000 }).catch(() => fail(`${theme}/pane: no menu row reads Mac`))
  if (await pane.getByRole('menuitemradio', { name: /studio-box/ }).count()) fail(`${theme}/pane: the pane's own label named the hub`)
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/pane-menu-${theme}.png` })
  console.log(`wrote pane-menu-${theme}.png`)
  if (await pane.getByTestId('hub-branding-refresh-notice').count()) fail(`${theme}/pane: a notice for a hub that failed nothing`)
  await page.context().close()
  // The hub cannot read its label again: the pane, which covers the hub's own notice, says so.
  const stale = (await openPage(theme, { label: 'studio-box', instances: [], ready: null, host: { ...host, localLabelStaleSince: 1 } })).page
  const said = stale.frameLocator('#pane').getByTestId('hub-branding-refresh-notice').filter({ hasText: '"Mac"' })
  await said.waitFor({ timeout: 20000 }).catch(() => fail(`${theme}/pane: no notice for the hub's stale name`))
  await stale.screenshot({ path: `${OUT}/pane-refresh-failed-${theme}.png` })
  console.log(`wrote pane-refresh-failed-${theme}.png`)
  await stale.context().close()
}

try {
  // Each theme has its own pages, so the two run side by side.
  await Promise.all(['dark', 'light'].map(async (theme) => {
    await staticFrame(theme, 'labeled', 'Mac')
    await staticFrame(theme, 'unlabeled', '')
    await liveFrame(theme)
    await refreshFailedFrame(theme)
    await addMenuFrame(theme)
    await longFrame(theme)
    await narrowFrame(theme)
    await crewNameFrame(theme)
    await phoneFrame(theme)
    await paneFrame(theme)
  }))
} finally {
  await browser.close()
  srv.close()
}
if (failures) {
  console.error(`${failures} check(s) failed`)
  process.exit(1)
}
console.log('all checks passed')
