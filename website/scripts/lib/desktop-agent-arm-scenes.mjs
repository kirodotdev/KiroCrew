/**
 * The desktop agent panel's cards under a second click, for
 * `capture-53569-desktop-agent.mjs`: nothing that commits an answer is pressed
 * by a click meant for what stood there before. In a real layout with real
 * scrolling, a table of each thing that moves, brings or changes a committing
 * control, on a card below its height cap and on one at it, for each such
 * control: Allow, the two scopes of a security rule, Next, Submit and the
 * permissions card's Allow. In each cell a click before the 500 ms are over,
 * and the second click of a double-click at any time, send nothing. At the
 * end of each card one click after the wait sends its one answer, so a cell
 * never passes because the control is dead.
 *
 * The page's clock is held, so "before" and "after" do not depend on the
 * machine; the clicks, the wheel and the layout are the browser's own.
 * `check-arm-double-click` is one real double-click, on Choose how to allow of
 * a card at its cap. `check-first-click` is the click that brings the panel its keys,
 * on an approval and a question the pointer went to and on one that came under it. No shot is taken.
 */
import { speakIn } from './desktop-agent-languages.mjs'
import { HELD_MS, holdClock, sessionRuns } from './desktop-agent-page-tools.mjs'
import { keepTo } from './desktop-agent-reach-scenes.mjs'

/** Just short of the arm's 500 ms, and just past it. */
const EARLY = 460
const LATE = 60

export function armScenes(kit) {
  const { assert, agentState, RUNNING, REQUEST, LAUNCHED, READ, TYPE_CARD, OVERRIDE_ROWS, SLOT, onSlot, speechPosts } = kit
  const sessionRun = sessionRuns(kit)
  const RULE = OVERRIDE_ROWS.at(-1)
  const words = 'Milk, eggs, bread, butter, apples, rice, coffee, tea, flour and sugar for the week. '
  /** What the page sent that answers a card, newest last. */
  const sent = []
  let refuse = false
  /** The questions the gateway still waits on: the page asks now and then. */
  let asking = []
  const routes = async (path, route, method) => {
    if (path === '/api/ask-question/pending') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(asking) })
      return true
    }
    if (method === 'POST' && (path.endsWith('/approve') || path.startsWith('/api/ask-question/'))) {
      sent.push(`${path.split('/').at(-1)} ${route.request().postData()}`)
      await route.fulfill({ status: refuse ? 500 : 200, contentType: 'application/json', body: refuse ? '{"error":"refused"}' : '{"ok":true}' })
      return true
    }
    return speechPosts(path, route, method)
  }

  /** What is on screen of *testId*: its place, the part in view, its words and its face's size, or null. */
  const placeOf = (page, testId) => page.evaluate(id => {
    const el = [...document.querySelectorAll(`[data-testid="${id}"]`)].find(e => !e.closest('[inert]'))
    if (!el) return null
    const whole = el.getBoundingClientRect()
    let { left, right, top, bottom } = whole
    for (let box = el.parentElement; box; box = box.parentElement) {
      if (getComputedStyle(box).overflowY === 'visible') continue
      const r = box.getBoundingClientRect()
      left = Math.max(left, r.left); right = Math.min(right, r.right); top = Math.max(top, r.top); bottom = Math.min(bottom, r.bottom)
    }
    const seen = right - left > 4 && bottom - top > 4
    const face = el.closest('[data-desktop-agent-face]').getBoundingClientRect()
    return { seen, x: (left + right) / 2, y: (top + bottom) / 2, key: [whole.left, whole.top, left, top, right, bottom, window.screenX, el.textContent, face.width, face.height].join() }
  }, testId)

  /** *ms* of the page's clock, and the real time its own work takes. */
  async function pass(page, ms) {
    await page.clock.runFor(ms)
    await page.waitForTimeout(40)
  }
  /** Frames until *ready*, at most 6 s of them. */
  let at = ''
  async function until(page, ready, what) {
    for (let frames = 0; frames < 380; frames += 1) {
      if (await ready()) return
      await pass(page, 16)
    }
    throw new Error(`${at}: never ${what}: ${(await page.getByTestId('desktop-agent-panel').innerText()).replaceAll('\n', ' / ').slice(0, 300)}`)
  }
  const has = (page, testId) => async () => (await placeOf(page, testId)) !== null
  const lacks = (page, testId) => async () => (await placeOf(page, testId)) === null

  /** One click at *at* as the *count*th of a run, held as a person holds it. */
  async function click(page, at, count) {
    const cdp = await page.context().newCDPSession(page)
    const press = type => cdp.send('Input.dispatchMouseEvent', { type, x: at.x, y: at.y, button: 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: count })
    await cdp.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: at.x, y: at.y })
    await press('mousePressed')
    await page.waitForTimeout(HELD_MS)
    await press('mouseReleased')
    await cdp.detach()
    // The button is back at its full size, so its place is read as it stands.
    await page.waitForTimeout(200)
  }

  const questionPage = page => page.evaluate(() => document.querySelector('[data-testid="compact-question-head"] .tabular-nums')?.textContent ?? '')

  const tally = { cells: 0, moved: 0, clicks: 0 }
  /** After *event*, no click before the wait is over commits on *controls*,
   *  nor does the second of a double-click, before it or after it. */
  async function cell(page, label, controls, event) {
    at = label
    await pass(page, EARLY + LATE)
    const before = Object.fromEntries(await Promise.all(controls.map(async id => [id, await placeOf(page, id)])))
    const answers = sent.length
    await event()
    await page.waitForTimeout(120)
    // Next sends nothing: it commits by turning the page.
    const pageAt = await questionPage(page)
    const still = async () => sent.length === answers && (await questionPage(page)) === pageAt
    const did = () => sent.slice(answers).join() || 'the page turned'
    for (const id of controls) {
      const now = await placeOf(page, id)
      tally.cells += 1
      if (!now?.seen) continue
      const moved = before[id]?.key !== now.key
      if (moved) tally.moved += 1
      // A control that nothing touched, a pinned Submit under a scroll of the
      // question, may take the person's one click at once.
      if (moved) { await click(page, now, 1); tally.clicks += 1 }
      await click(page, now, 2)
      tally.clicks += 1
      assert(`${label}: no click right after it commits on ${id}`, await still(), did())
    }
    await pass(page, EARLY)
    for (const id of controls) {
      const now = await placeOf(page, id)
      if (!now?.seen) continue
      if (before[id]?.key !== now.key) { await click(page, now, 1); tally.clicks += 1 }
      assert(`${label}: none does ${EARLY} ms after it on ${id}`, await still(), did())
    }
    await pass(page, LATE + 200)
    for (const id of controls) {
      const now = await placeOf(page, id)
      if (!now?.seen) continue
      // The first of the run was elsewhere, as when the second lands on what the first brought.
      await click(page, { x: 20, y: 380 }, 1)
      await click(page, now, 2)
      tally.clicks += 1
      assert(`${label}: the second half of a double-click never does on ${id}`, await still(), did())
    }
  }

  /** The ways a card's body scrolls: each takes it from its end to its top and back. */
  const scrolls = (page, body) => {
    const move = to => page.evaluate(([id, end]) => { const el = document.querySelector(`[data-testid="${id}"]`); el.scrollTop = end ? el.scrollHeight : 0 }, [body, to])
    return [
      ['a scroll by the wheel', async () => {
        const at = await page.getByTestId(body).boundingBox()
        await page.mouse.move(at.x + at.width / 2, at.y + at.height - 6)
        await page.mouse.wheel(0, 90)
        await page.waitForTimeout(150)
      }, () => move(false)],
      ['a scroll by a key', async () => {
        await page.evaluate(id => { const el = document.querySelector(`[data-testid="${id}"]`); el.tabIndex = -1; el.focus({ preventScroll: true }) }, body)
        await page.keyboard.press('End')
        await page.waitForTimeout(250)
      }, () => move(false)],
      ['a scroll by a script', () => move(true), () => move(false)],
    ]
  }

  const windowMove = page => ['a move of the window', () => page.evaluate(() => {
    // Onto another place of a display that has the same room right of it.
    const at = window.screenX + 140
    const right = screen.availWidth + 140
    Object.defineProperty(window, 'screenX', { configurable: true, get: () => at })
    Object.defineProperty(screen, 'availWidth', { configurable: true, get: () => right })
  })]
  const newWords = page => ['its words in another language', () => speakIn(page, 'de'), () => speakIn(page, 'en')]
  /** The voice's row under the card, here as a reply is read aloud, and gone. */
  let chunks = 0
  const voiceRow = page => [
    ['the voice row there', async () => {
      chunks += 1
      // As a Read aloud starts one, whose audio has not come yet.
      await page.evaluate(([slot, n]) => window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot, request_id: `read-${n}`, text: 'It is on the display now.' } })), [SLOT, chunks])
      await until(page, has(page, 'desktop-agent-voice-bar'), 'got the voice row')
    }],
    ['the voice row gone', async () => {
      await page.getByTestId('desktop-agent-voice-bar').getByTestId('desktop-agent-stop-listening').click()
      await until(page, lacks(page, 'desktop-agent-voice-bar'), 'lost the voice row')
    }],
  ]

  let serial = 0
  const asCard = (row, meta = {}, content = row.content) => {
    serial += 1
    return { ...row, content, meta: { ...row.meta, approval_id: `ap-arm-${serial}`, mid: `mid-ap-arm-${serial}`, ...meta } }
  }
  const resolved = card => ({ type: 'approval_resolved', data: { id: card.meta.approval_id, slot: SLOT, decision: 'approved' } })

  /** The page on a live run whose replies are read aloud, its clock held. */
  async function start(page) {
    await page.locator('[data-testid="desktop-agent-panel"][data-live="true"]').waitFor({ timeout: 10_000 })
    sent.length = 0
    refuse = false
    chunks = 0
    await page.waitForTimeout(500)
    await holdClock(page)
  }
  async function showCard(page, ctl, card, testId = 'desktop-agent-approval') {
    ctl.push('chat_message', onSlot(card))
    await until(page, async () => (await page.locator(`[data-testid="${testId}"]:not([data-away] *)`).count()) > 0, 'saw the card')
    await pass(page, 900)
  }
  const done = name => console.log(name, `${tally.cells} cells, ${tally.moved} with the control moved, brought or changed, ${tally.clicks} clicks`)

  /** Runs *events* on *controls*; an event's third part puts things back. */
  async function run(page, label, controls, events) {
    for (const [name, go, back] of events) {
      await cell(page, `${label}, ${name}`, controls, go)
      if (back) { await cell(page, `${label}, ${name}, undone`, controls, back) }
    }
  }
  /** One click on *id* after the wait sends one answer: the control lives. */
  async function answers(page, label, id) {
    await pass(page, 700)
    await page.getByTestId(id).scrollIntoViewIfNeeded()
    for (let rest = 0; rest < 2; rest += 1) {
      await page.waitForTimeout(150)
      await pass(page, 700)
    }
    const had = sent.length
    const at = await placeOf(page, id)
    await click(page, at, 1)
    await click(page, at, 2)
    for (let waited = 0; sent.length === had && waited < 2_000; waited += 50) await page.waitForTimeout(50)
    await pass(page, 100)
    assert(`${label}: one double-click after the wait answers once on ${id}`, sent.length === had + 1, sent.slice(had).join())
  }

  const base = { shot: false, once: true, clock: true, state: { ...RUNNING, speak_replies: true }, running: true, rows: [REQUEST, LAUNCHED, READ], view0: 'island', routes }
  const session = { state: agentState(), running: false, rows: [], streaming: true, view0: 'pill' }
  const sizes = [['below the cap', 360], ['at the cap', 170]]

  return [
    {
      ...base,
      name: 'check-arm-approval',
      act: async (page, ctl) => {
        await start(page)
        for (const [size, room] of sizes) {
          await keepTo(page, room)
          const text = size === 'at the cap' ? `Tool: Type text in Notes: ${words.repeat(5)}` : TYPE_CARD.content
          let card = asCard(TYPE_CARD, {}, text)
          await showCard(page, ctl, card)
          const controls = ['desktop-agent-allow']
          await run(page, `approval ${size}`, controls, [
            windowMove(page), newWords(page), ...voiceRow(page),
            ...(size === 'at the cap' ? scrolls(page, 'desktop-agent-approval-body') : []),
            ['another card in its place', async () => {
              const next = asCard(TYPE_CARD, {}, text)
              const { type, data } = resolved(card)
              ctl.push(type, data)
              ctl.push('chat_message', onSlot(next))
              card = next
              await page.waitForTimeout(150)
            }],
          ])
          // A refused answer brings an error line; its dismissal takes it away.
          refuse = true
          await answers(page, `approval ${size}`, 'desktop-agent-allow')
          await until(page, has(page, 'desktop-agent-approval-error'), 'saw the error line')
          refuse = false
          const was = sent.length
          await click(page, await placeOf(page, 'desktop-agent-allow'), 2)
          assert(`approval ${size}: the click after a refused answer sends no other`, sent.length === was)
          await run(page, `approval ${size}`, controls, [
            ['the error line gone', async () => { await page.getByTestId('desktop-agent-approval-error').getByRole('button').click(); await page.waitForTimeout(60) }],
          ])
          await answers(page, `approval ${size}`, 'desktop-agent-allow')
          ctl.push(resolved(card).type, resolved(card).data)
          await until(page, lacks(page, 'desktop-agent-approval'), 'lost the card')
        }
        done('check-arm-approval')
      },
    },
    {
      ...base,
      name: 'check-arm-security-rule',
      act: async (page, ctl) => {
        await start(page)
        const controls = ['deny-override-once', 'deny-override-session']
        for (const [size, room] of sizes) {
          await keepTo(page, room)
          const detail = size === 'at the cap' ? words.repeat(3) : RULE.meta.deny_override_detail
          for (const last of controls) {
            const card = asCard(RULE, { deny_override_detail: detail })
            await showCard(page, ctl, card)
            const trigger = page.getByTestId('deny-override-trigger')
            const details = page.getByTestId('deny-override-details').locator('summary')
            const toggle = [['the scopes opened', async () => { await trigger.click() }], ['the scopes closed', async () => { await trigger.click() }]]
            await run(page, `security rule ${size}`, controls, [
              ...toggle, toggle[0],
              ['Details opened', async () => { await details.click() }],
              ['Details closed', async () => { await details.click() }],
              windowMove(page), newWords(page), ...voiceRow(page),
              ...(size === 'at the cap' ? scrolls(page, 'desktop-agent-approval-body') : []),
            ])
            await answers(page, `security rule ${size}`, last)
            assert(`the answer is ${last}`, sent.at(-1).includes(last === 'deny-override-once' ? 'once' : 'session'), sent.at(-1))
            ctl.push(resolved(card).type, resolved(card).data)
            await until(page, lacks(page, 'desktop-agent-approval'), 'lost the card')
          }
        }
        done('check-arm-security-rule')
      },
    },
    {
      ...base,
      name: 'check-arm-question',
      act: async (page, ctl) => {
        await start(page)
        for (const [size, room] of sizes) {
          await keepTo(page, room)
          serial += 1
          const options = ['Groceries', 'Weekend list', 'Pantry'].map(label => ({ label, ...(size === 'at the cap' ? { description: words } : {}) }))
          const ask = { slot: SLOT, ask_id: `ask-arm-${serial}`, questions: ['Which note?', 'Which list?'].map(question => ({ question, options, multiSelect: true })) }
          asking = [ask]
          ctl.push('question_card', ask)
          await until(page, async () => (await page.locator('[data-testid="compact-question-card"]:not([data-away] *)').count()) > 0, 'saw the question')
          await pass(page, 900)
          const body = 'compact-question-body'
          const pick = async () => { await page.getByTestId('compact-question-choice').first().click(); await pass(page, 700) }
          await pick()
          const common = [windowMove(page), newWords(page), ...voiceRow(page), ...(size === 'at the cap' ? scrolls(page, body) : [])]
          await run(page, `question ${size}`, ['compact-question-next'], common)
          const both = ['compact-question-next', 'compact-question-submit']
          const next = page.getByRole('button', { name: 'Next question' })
          const previous = page.getByRole('button', { name: 'Previous question' })
          await run(page, `question ${size}`, both, [['a page turned', () => next.click(), () => previous.click()]])
          await next.click()
          await pass(page, 700)
          await pick()
          await run(page, `question ${size}`, ['compact-question-submit'], common)
          refuse = true
          await answers(page, `question ${size}`, 'compact-question-submit')
          await until(page, async () => (await page.getByTestId('desktop-agent-question').getByRole('alert').count()) > 0, 'saw the error line')
          refuse = false
          asking = []
          await answers(page, `question ${size}`, 'compact-question-submit')
          await until(page, lacks(page, 'compact-question-card'), 'lost the question')
        }
        done('check-arm-question')
      },
    },
    {
      ...base,
      ...session,
      name: 'check-arm-permissions',
      input: 'typing',
      bridge: { grants: { accessibility: 'missing', screen_recording: 'missing' }, askAnswer: 'not_owner' },
      act: async page => {
        await page.getByTestId('permissions-allow-accessibility').waitFor({ timeout: 10_000 })
        await page.evaluate(() => {
          const { ask } = window.computerUseGrantAPI
          window.__asks = []
          window.computerUseGrantAPI.ask = (...args) => { window.__asks.push(args); return ask(...args) }
        })
        sent.length = 0
        const asks = () => page.evaluate(() => window.__asks.length)
        await holdClock(page)
        for (const [size, room] of [['below the cap', 360], ['at the cap', 90]]) {
          await keepTo(page, room)
          await page.waitForTimeout(120)
          await pass(page, 900)
          const controls = ['permissions-allow-accessibility', 'permissions-allow-screen_recording']
          const had = await asks()
          const failed = on => page.evaluate(v => {
            const api = window.computerUseGrantAPI
            window.__state ??= api.state
            api.state = v ? async () => { throw new Error('No handler') } : window.__state
            window.dispatchEvent(new Event('focus'))
          }, on)
          await run(page, `permissions ${size}`, controls, [
            windowMove(page), newWords(page),
            ['the rows gone for an error', async () => { await failed(true); await until(page, has(page, 'permissions-retry'), 'saw Retry') }],
            ['the rows back in Retry\'s place', async () => { await failed(false); await until(page, has(page, 'permissions-allow-accessibility'), 'saw the rows') }],
            ...(size === 'at the cap' ? [['a scroll by a script', () => page.evaluate(() => { document.querySelector('[data-desktop-agent-face]').scrollTop = 40 }), () => page.evaluate(() => { document.querySelector('[data-desktop-agent-face]').scrollTop = 0 })]] : []),
          ])
          assert(`permissions ${size}: nothing was asked`, (await asks()) === had, String(await asks()))
        }
        await keepTo(page, 360)
        await page.waitForTimeout(120)
        await pass(page, 900)
        const at = await placeOf(page, 'permissions-allow-accessibility')
        const had = await asks()
        await click(page, at, 1)
        await click(page, at, 2)
        for (let waited = 0; (await asks()) === had && waited < 3_000; waited += 50) await pass(page, 16)
        await pass(page, 200)
        assert('one double-click after the wait asks once', (await asks()) === had + 1, String(await asks()))
        done('check-arm-permissions')
      },
    },
    {
      // The person double-clicks Choose how to allow on a card already at its
      // full height: the scopes open inside it and scroll under the pointer.
      ...base,
      ...session,
      name: 'check-arm-double-click',
      clock: false,
      act: async (page, ctl) => {
        await sessionRun(page, ctl, [REQUEST, LAUNCHED, READ])
        sent.length = 0
        refuse = false
        ctl.push('chat_message', onSlot(asCard(RULE, { deny_override_detail: words.repeat(6) })))
        await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 10_000 })
        await page.getByTestId('deny-override-details').locator('summary').click()
        await page.getByTestId('deny-override-trigger').scrollIntoViewIfNeeded()
        await page.waitForTimeout(1_200)
        const face = await page.getByTestId('desktop-agent-island').boundingBox()
        assert('the card is at its cap', face.height > 355, String(face.height))
        const at = await placeOf(page, 'deny-override-trigger')
        await page.mouse.move(at.x, at.y)
        await page.mouse.dblclick(at.x, at.y, { delay: 40 })
        await page.waitForTimeout(400)
        const under = await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.closest('button')?.dataset.testid ?? 'none', [at.x, at.y])
        const after = await page.getByTestId('desktop-agent-island').boundingBox().catch(() => null)
        console.log('check-arm-double-click', JSON.stringify({ capped: face.height, after: after?.height ?? null, under, requests: sent }))
        assert('the double-click sent nothing', sent.length === 0, sent.join())
        assert('a scope is under the pointer', under.startsWith('deny-override-'), under)
      },
    },
    {
      // A card opens as the pointer comes onto the icon, which goes on to the card once that is open.
      ...base,
      name: 'check-first-click',
      clock: false,
      unattended: true,
      state: RUNNING,
      view0: 'mark',
      act: async (page, ctl) => {
        const go = async at => {
          await page.evaluate(to => { window.__desktopAgentFixture.pointer = to }, { x: at.x, y: at.y })
          await page.mouse.move(at.x, at.y)
        }
        const icon = async () => {
          const box = await page.getByTestId('desktop-agent-icon').boundingBox()
          await go({ x: box.x + box.width / 2, y: box.y + box.height / 2 })
        }
        /** Whether the app's word of a first click on *id* has the page ask for that click. */
        const counts = async id => page.evaluate(async at => {
          const shell = window.__desktopAgentFixture
          const had = shell.again
          for (const down of [true, false]) shell.firstClicks.forEach(cb => cb({ down, ...at, when: Date.now() }))
          await new Promise(done => { setTimeout(done, 100) })
          return shell.again > had
        }, await placeOf(page, id).then(({ x, y }) => ({ x, y })))
        const shows = id => page.locator(`[data-testid="${id}"]:not([data-away] *)`).first().waitFor({ timeout: 10_000 })
        const card = asCard(TYPE_CARD)
        const next = asCard(TYPE_CARD)
        const ask = { slot: SLOT, ask_id: 'ask-first', questions: [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Weekend list' }] }] }
        await page.waitForTimeout(800)
        for (const [what, id, bring, replace] of [
          ['an approval', 'desktop-agent-allow', () => ctl.push('chat_message', onSlot(card)), () => {
            ctl.push(resolved(card).type, resolved(card).data)
            ctl.push('chat_message', onSlot(next))
          }],
          ['a question', 'compact-question-choice', () => {
            ctl.push(resolved(next).type, resolved(next).data)
            asking = [ask]
            ctl.push('question_card', ask)
          }, () => {
            asking = [{ ...ask, ask_id: 'ask-second' }]
            ctl.push('question_card', asking[0])
          }],
        ]) {
          bring()
          await icon()
          await shows(id)
          await page.waitForFunction(() => !document.querySelector('[data-morphing="true"]'))
          await go(await placeOf(page, id))
          await page.waitForTimeout(1_600)
          assert(`${what} the pointer went to takes the first click`, await counts(id))
          replace()
          await page.waitForTimeout(400)
          await shows(id)
          await page.waitForTimeout(1_600)
          assert(`${what} that came under the pointer takes none`, !(await counts(id)))
          await icon()
          await go(await placeOf(page, id))
          assert(`${what} the pointer came back to takes one`, await counts(id))
        }
        asking = []
      },
    },
  ]
}
