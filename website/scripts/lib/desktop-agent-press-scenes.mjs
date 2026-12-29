/**
 * How a person uses the desktop agent panel over time, for
 * `capture-53569-desktop-agent.mjs`: presses that last, and runs that follow
 * one another. A press the browser makes at once, and a page that shows one
 * run, see neither.
 *
 * - `holdPresses`: every press of the harness is held `HELD_MS`, as a finger
 *   on a button is. The app's buttons shrink while they are held, so a click
 *   with no time in it hits a button that never had that size.
 * - `check-arm-held-press`: each control the arm guards (Allow, both scopes,
 *   Next, Submit), after its wait, pressed for 0 to 1,000 ms with the mouse, by
 *   touch and with Space and Enter: each press answers once.
 *   `check-arm-held-press-permissions` is the same for a grant's Allow and
 *   Restart.
 * - `check-stop-held-press`: Stop, pressed as the pointer comes onto the run's
 *   face and on through the time its step shows, and on the opened run as a new
 *   step comes: the face changes its size under the press, which stops the run
 *   all the same, once.
 * - `check-runs-in-a-row`: four requests in one chat, typed and sent, each run
 *   with its own steps and end (done, not done, stopped, done), then four with
 *   New between. Each ending shows as its own, with its reply or failed step,
 *   and the menu bar item's face says so while it is unread.
 *
 * No shot is taken.
 */

/** How long a press of the harness is held, in ms: a quick one of a person. */
export const HELD_MS = 120

/** Every `click()` of *page*'s locators and mouse is held `HELD_MS`. */
export function holdPresses(page) {
  const locator = Object.getPrototypeOf(page.locator('body'))
  if (!locator.held) {
    const { click } = locator
    locator.held = true
    locator.click = function (options) { return click.call(this, { delay: HELD_MS, ...options }) }
  }
  const { click } = page.mouse
  page.mouse.click = (x, y, options) => click.call(page.mouse, x, y, { delay: HELD_MS, ...options })
}

const HOLDS = [0, 50, 80, 120, 300, 1_000]
const WAYS = [...HOLDS.map(ms => ['mouse', ms]), ...HOLDS.map(ms => ['touch', ms]), ['Space', 120], ['Enter', 120]]

/** One press on *button* that lasts *ms*, by *way*. */
async function pressed(page, button, way, ms) {
  if (way === 'Space' || way === 'Enter') {
    await button.focus()
    await page.keyboard.press(way, { delay: ms })
    return
  }
  const box = await button.boundingBox()
  const at = { x: box.x + box.width / 2, y: box.y + box.height / 2 }
  if (way === 'mouse') {
    await page.mouse.move(at.x, at.y)
    await page.mouse.down()
    await page.waitForTimeout(ms)
    await page.mouse.up()
    return
  }
  const cdp = await page.context().newCDPSession(page)
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [at] })
  await page.waitForTimeout(ms)
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
  await cdp.detach()
}

export function pressScenes(kit) {
  const { assert, agentState, RUNNING, REQUEST, LAUNCHED, READ, TYPE_CARD, OVERRIDE_ROWS, SLOT, onSlot, speechPosts, viewIs, endRun } = kit
  const RULE = OVERRIDE_ROWS.at(-1)
  /** What the page posted that answers a card. */
  let sent = 0
  /** The question the gateway waits on: the page asks now and then. */
  let asking = []
  const routes = async (path, route, method) => {
    if (path === '/api/ask-question/pending') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(asking) })
      return true
    }
    if (method === 'POST' && (path.endsWith('/approve') || path.startsWith('/api/ask-question/'))) {
      sent += 1
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' })
      return true
    }
    return speechPosts(path, route, method)
  }
  let serial = 0
  /** The stop requests the page sent. */
  let stops = 0
  /** What the copy scene's presses sent. */
  let copied = []

  /** Presses a fresh *button* each way (*show* brings it, *took* counts what it
   *  did, *leave* takes its card away), and reads how often each press counted. */
  async function table(page, name, { show, took, leave }, bad) {
    for (const [way, ms] of WAYS) {
      const button = await show()
      // Past the arm's 500 ms, with the card at its size.
      await page.waitForTimeout(1_100)
      const had = await took()
      await pressed(page, button, way, ms)
      await page.waitForTimeout(250)
      const got = (await took()) - had
      if (got !== 1) bad.push(`${name}, ${way} ${ms} ms: ${got}`)
      await leave()
    }
  }

  const card = (page, ctl, row, open) => {
    let id = ''
    return {
      show: async () => {
        serial += 1
        id = `ap-held-${serial}`
        ctl.push('chat_message', onSlot({ ...row, meta: { ...row.meta, approval_id: id, mid: `mid-${id}` } }))
        await page.getByTestId('desktop-agent-approval').waitFor({ timeout: 10_000 })
        return open()
      },
      took: () => sent,
      leave: async () => {
        ctl.push('approval_resolved', { id, slot: SLOT, decision: 'approved' })
        await page.getByTestId('desktop-agent-approval').waitFor({ state: 'detached', timeout: 10_000 })
      },
    }
  }
  const scope = (page, testId) => async () => {
    await page.getByTestId('deny-override-trigger').click()
    return page.getByTestId(testId)
  }
  const pageNow = page => page.evaluate(() => Number(document.querySelector('[data-testid="compact-question-head"] .tabular-nums')?.textContent?.match(/\d/)?.[0] ?? 0))
  const question = (page, ctl, next) => ({
    show: async () => {
      serial += 1
      const questions = (next ? ['Which note?', 'Which list?'] : ['Which note?']).map(text => ({ question: text, options: [{ label: 'Groceries' }, { label: 'Weekend list' }], multiSelect: true }))
      const ask = { slot: SLOT, ask_id: `ask-held-${serial}`, questions }
      asking = [ask]
      ctl.push('question_card', ask)
      await page.getByTestId('compact-question-card').waitFor({ timeout: 10_000 })
      await page.getByTestId('compact-question-choice').first().click()
      return page.getByTestId(next ? 'compact-question-next' : 'compact-question-submit')
    },
    took: () => (next ? pageNow(page) : sent),
    leave: async () => {
      asking = []
      const dismiss = page.getByTestId('compact-question-dismiss')
      if (await dismiss.isVisible().catch(() => false)) await dismiss.click()
      await page.getByTestId('compact-question-card').waitFor({ state: 'detached', timeout: 10_000 })
    },
  })

  const KINDS = {
    done: { state: { state: 'idle', reason: 'done' }, ending: 'done', tray: 'done' },
    'not done': { state: { state: 'idle' }, ending: 'not-done', tray: 'notdone' },
    stopped: { state: { state: 'stopped', reason: 'person', target_app: 'Notes' }, ending: 'stopped', tray: 'rest' },
  }

  return [
    {
      name: 'check-arm-held-press',
      shot: false,
      once: true,
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'mark',
      routes,
      act: async (page, ctl) => {
        await page.locator('[data-testid="desktop-agent-panel"][data-live="true"]').waitFor({ timeout: 10_000 })
        for (let waited = 0; ctl.sockets.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        const bad = []
        await table(page, 'Allow', card(page, ctl, TYPE_CARD, async () => page.getByTestId('desktop-agent-allow')), bad)
        await table(page, 'Allow once', card(page, ctl, RULE, scope(page, 'deny-override-once')), bad)
        await table(page, 'Allow for this session', card(page, ctl, RULE, scope(page, 'deny-override-session')), bad)
        await table(page, 'Next', question(page, ctl, true), bad)
        await table(page, 'Submit', question(page, ctl, false), bad)
        console.log('check-arm-held-press', `${5 * WAYS.length} presses`, JSON.stringify(bad))
        assert('each press, however long, answers once', bad.length === 0, bad.join('; '))
      },
    },
    {
      name: 'check-arm-held-press-permissions',
      shot: false,
      once: true,
      state: agentState(),
      input: 'typing',
      view0: 'pill',
      bridge: { grants: { accessibility: 'missing', screen_recording: 'granted' } },
      act: async page => {
        const bad = []
        const grant = (reading, testId) => ({
          show: async () => {
            await page.reload({ waitUntil: 'domcontentloaded' })
            await page.locator('[data-testid="desktop-agent-panel"][data-ready="true"]').waitFor({ timeout: 10_000 })
            await page.evaluate(state => {
              window.__held = 0
              window.computerUseGrantAPI.ask = async () => { window.__held += 1; return 'asked' }
              window.computerUseGrantAPI.state = async () => state
              window.updateAPI = { relaunch: async () => { window.__held += 1; return { ok: true } } }
              window.dispatchEvent(new Event('focus'))
            }, reading)
            const button = page.getByTestId(testId)
            await button.waitFor({ timeout: 10_000 })
            return button
          },
          took: () => page.evaluate(() => window.__held),
          leave: async () => {},
        })
        await table(page, 'a grant\'s Allow', grant({ accessibility: 'missing', screen_recording: 'granted' }, 'permissions-allow-accessibility'), bad)
        await table(page, 'Restart', grant({ accessibility: 'granted', screen_recording: 'restart' }, 'permissions-restart-screen_recording'), bad)
        console.log('check-arm-held-press-permissions', `${2 * WAYS.length} presses`, JSON.stringify(bad))
        assert('each press, however long, counts once', bad.length === 0, bad.join('; '))
      },
    },
    {
      name: 'check-stop-held-press',
      shot: false,
      once: true,
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'mark',
      routes: async (path, route, method) => {
        if (method !== 'POST' || path !== '/api/computer-use/desktop-agent/stop') return false
        stops += 1
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(RUNNING) })
        return true
      },
      act: async (page, ctl) => {
        const bad = []
        let presses = 0
        const fresh = async () => {
          await page.mouse.move(0, 390)
          await page.reload({ waitUntil: 'domcontentloaded' })
          await page.locator('[data-testid="desktop-agent-panel"][data-live="true"]').waitFor({ timeout: 10_000 })
          await page.waitForTimeout(600)
          stops = 0
        }
        const stop = page.getByTestId('desktop-agent-stop')
        const count = async (name, change = async () => {}, wait = 0, held = 0) => {
          const box = await stop.boundingBox()
          await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
          await page.waitForTimeout(wait)
          await page.mouse.down()
          await change()
          await page.waitForTimeout(held)
          await page.mouse.up()
          await page.waitForTimeout(400)
          presses += 1
          if (stops !== 1) bad.push(`${name}, ${wait} ms after the pointer came, held ${held} ms: ${stops}`)
        }
        for (const wait of [0, 60, 110, 130, 200]) for (const held of [0, 60, 120, 300]) {
          await fresh()
          await count('the run\'s face', undefined, wait, held)
        }
        for (const held of [0, 60, 120, 300]) {
          await fresh()
          await page.keyboard.press('ArrowDown')
          await viewIs(page, 'island')
          await page.waitForTimeout(600)
          serial += 1
          const step = onSlot({ ...READ, meta: { ...READ.meta, tool_call_id: `held-${serial}` } })
          await count('the opened run as a step comes', async () => { ctl.push('chat_message', step) }, 100, held)
        }
        console.log('check-stop-held-press', `${presses} presses`, JSON.stringify(bad))
        assert('each press on Stop stops once', bad.length === 0, bad.join('; '))
      },
    },
    {
      // The window has not answered yet, so the run's face stands as a copy over
      // the opened run: its controls take a whole click, by their live ones.
      name: 'check-press-through-the-copy',
      shot: false,
      once: true,
      state: agentState({ state: 'paused', reason: 'takeover', target_app: 'Notes' }),
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'mark',
      routes: async (path, route, method) => {
        const act = method === 'POST' && ['stop', 'resume'].find(name => path === `/api/computer-use/desktop-agent/${name}`)
        if (!act) return false
        copied.push(act)
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(agentState({ state: 'paused', reason: 'takeover', target_app: 'Notes' })) })
        return true
      },
      act: async page => {
        const bad = []
        for (const id of ['stop', 'resume']) for (const away of [false, true]) {
          await page.mouse.move(0, 390)
          await page.reload({ waitUntil: 'domcontentloaded' })
          await page.locator('[data-testid="desktop-agent-panel"][data-live="true"]').waitFor({ timeout: 10_000 })
          await page.waitForTimeout(900)
          copied = []
          const box = await page.getByTestId(`desktop-agent-${id}`).boundingBox()
          await page.evaluate(() => { window.__desktopAgentFixture.holdsSize = true })
          await page.keyboard.press('ArrowDown')
          await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-leaving"]').style.pointerEvents === 'auto', null, { timeout: 1_500 })
          await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
          await page.mouse.down()
          await page.waitForTimeout(80)
          if (copied.length > 0) bad.push(`${id}: ${copied} on the way down`)
          if (away) await page.mouse.move(box.x + box.width / 2, box.y + box.height + 60)
          await page.mouse.up()
          await page.waitForTimeout(300)
          if (copied.join() !== (away ? '' : id)) bad.push(`${id}${away ? ' dragged away' : ''}: ${copied.join() || 'nothing'}`)
        }
        console.log('check-press-through-the-copy', JSON.stringify(bad))
        assert('each control of the copy acts once, on a whole click', bad.length === 0, bad.join('; '))
      },
    },
    {
      // The window has not made room for the approval, so the run's face still
      // stands over it: Tab goes nowhere and Enter answers nothing. Once the
      // card shows, the same keys reach Deny.
      name: 'check-no-key-on-a-face-that-waits',
      shot: false,
      once: true,
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'mark',
      routes: async (path, route, method) => {
        if (method !== 'POST' || !path.endsWith('/approve')) return false
        copied.push(route.request().postDataJSON()?.decision ?? 'answered')
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true }) })
        return true
      },
      act: async (page, ctl) => {
        copied = []
        await page.waitForTimeout(900)
        await page.getByTestId('desktop-agent-mark').focus()
        await page.evaluate(() => { window.__desktopAgentFixture.holdsSize = true })
        ctl.push('chat_message', onSlot(TYPE_CARD))
        await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-approval"]')?.closest('[data-away]'), null, { timeout: 10_000 })
        const stops = []
        for (let n = 0; n < 5; n += 1) {
          await page.keyboard.press('Tab')
          stops.push(await page.evaluate(() => document.activeElement?.getAttribute('data-testid') ?? 'none'))
          // Stop is on the copy too, and ends the run.
          if (stops.at(-1) === 'desktop-agent-stop') continue
          await page.keyboard.press('Enter')
          await page.keyboard.press('Space')
        }
        const waits = await page.evaluate(() => Boolean(document.querySelector('[data-testid="desktop-agent-approval"]')?.closest('[data-away]')))
        assert('no key reached the card while it waited', waits && copied.length === 0 && !stops.includes('desktop-agent-deny') && !stops.includes('desktop-agent-allow'), JSON.stringify({ waits, stops, copied }))
        await page.waitForFunction(() => !document.querySelector('[data-testid="desktop-agent-approval"]')?.closest('[data-away]'), null, { timeout: 5_000 })
        // The window answers again, so no later size of the card puts it out of view.
        await page.evaluate(() => { window.__desktopAgentFixture.holdsSize = false })
        await page.waitForTimeout(400)
        for (let n = 0; n < 6 && !(await page.evaluate(() => document.activeElement?.getAttribute('data-testid') === 'desktop-agent-deny')); n += 1) await page.keyboard.press('Tab')
        await page.keyboard.press('Enter')
        await page.waitForTimeout(400)
        assert('once it shows they do', copied.length === 1, JSON.stringify(copied))
      },
    },
    {
      name: 'check-runs-in-a-row',
      shot: false,
      unattended: true,
      once: true,
      state: agentState(),
      input: 'typing',
      view0: 'pill',
      act: async (page, ctl) => {
        for (let waited = 0; ctl.sockets.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        const seen = []
        const field = page.getByTestId('desktop-agent-field')
        const row = (role, content, cls, meta) => onSlot({ role, content, cls, ts: new Date().toISOString(), ...(meta ? { meta } : {}) })
        // What a read of the chat answers, which the page makes as a turn ends.
        let rows = []
        const keep = made => { rows = [...rows, made]; ctl.history(rows) }
        let n = 0
        for (const fresh of [false, true]) {
          for (const kind of ['done', 'not done', 'stopped', 'done']) {
            n += 1
            const { state, ending, tray } = KINDS[kind]
            // The shortcut: the field, on the ended run while its ending is unread.
            await page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
            await field.waitFor({ timeout: 10_000 })
            const leave = page.getByTestId('desktop-agent-new')
            if (fresh && (await leave.count()) > 0) {
              await leave.first().click()
              rows = []
            }
            const request = `Request ${n}: add item ${n} to my groceries note`
            await field.fill(request)
            keep(row('user', request, 'msg msg-u'))
            await page.getByTestId('desktop-agent-send').click()
            // Off the face, which a pointer over it would have read.
            await page.mouse.move(0, 390)
            await viewIs(page, 'orb')
            await page.locator('[data-testid="desktop-agent-ring"]:not([data-ring="sending"])').waitFor({ timeout: 10_000 })
            ctl.setState(RUNNING)
            const failed = kind === 'not done'
            keep(row('tool', 'Tool: computer_click', 'msg msg-t', { tool_name: 'computer_click', tool_call_id: `row-${n}`, input: { app: 'Notes' }, done: true, status: failed ? 'failed' : 'completed', ...(failed ? { output: 'Error: Notes is not responding.' } : {}) }))
            ctl.push('chat_message', rows.at(-1))
            await page.waitForTimeout(200)
            const reply = `Item ${n} is in your note.`
            if (kind === 'done') {
              keep(row('assistant', reply, 'msg msg-a'))
              ctl.push('chat_message', rows.at(-1))
            }
            ctl.push('chat_done', { slot: SLOT, ts: new Date().toISOString() })
            await endRun(page, ctl, agentState(state), ending).catch(() => {})
            await page.waitForTimeout(300)
            const got = await page.evaluate(() => ({
              view: document.querySelector('[data-testid="desktop-agent-panel"]').dataset.view,
              ending: document.querySelector('[data-testid="desktop-agent-icon-mark"]')?.dataset.mark ?? null,
              says: document.querySelector('[data-testid="desktop-agent-step-said"]').textContent,
              tray: window.__desktopAgentFixture.reports.at(-1).tray,
            }))
            const right = got.view === 'orb' && got.ending === ending.replace('-', '') && got.tray === tray && (kind !== 'done' || got.says.includes(reply)) && (!failed || got.says.includes('Click in Notes'))
            seen.push(`${n} ${kind}${fresh ? ', after New' : ''}: ${right ? 'shows' : JSON.stringify(got)}`)
          }
        }
        console.log('check-runs-in-a-row', JSON.stringify(seen))
        assert('each of the runs in a row shows its own ending', seen.every(line => line.endsWith(': shows')), seen.join('; '))
      },
    },
  ]
}
