/**
 * The desktop agent panel's cards at their longest, for
 * `capture-53569-desktop-agent.mjs`: every answer of an approval, a security
 * rule's card with its scopes open and a question can be reached with the
 * pointer (the wheel over the card) and with the keys (Tab), and the run's Stop
 * stays in view the whole way, with an approval's Deny. A table of each card by each shipped language by
 * the height the card may take: the window's own 360 pt, and the shorter rooms
 * a window that did not grow leaves it. And what a card or a failed voice says
 * when something did not go through reads in full in each language, beside its
 * ways out. No shot is taken.
 */
import { LANGS, speakIn } from './desktop-agent-languages.mjs'

const HEIGHTS = [360, 240, 160, 120]

/** The room the card keeps to, as `roomStyle` gives it. */
export const keepTo = (page, height) => page.evaluate(h => {
  document.documentElement.style.setProperty('--da-room-h', `${h}px`)
  let sheet = document.getElementById('reach-room')
  if (!sheet) document.head.append(sheet = Object.assign(document.createElement('style'), { id: 'reach-room' }))
  sheet.textContent = `[data-desktop-agent-face] { max-height: ${h}px; overflow: auto; }`
}, height)

export function reachScenes({ assert, agentState, listen, viewIs, openField, speechPosts, RUNNING, REQUEST, LAUNCHED, READ, TYPE_CARD, OVERRIDE_ROWS, SLOT }) {
  /** The approvals the page sent. */
  let allowed = 0
  const words = 'Milk, eggs, bread, butter, apples, rice, coffee, tea, flour and sugar for the week. '
  const longRequest = {
    ...TYPE_CARD,
    content: `Tool: Type text in Notes: ${words.repeat(20).trim()}`,
    meta: { ...TYPE_CARD.meta, approval_id: 'ap-7', mid: 'mid-ap-7', input: { app: 'Notes', text: words.repeat(20).trim() } },
  }
  const command = 'chmod -R 777 ~/Shared && ls -la ~/Shared && '.repeat(30) + 'true'
  const longRule = OVERRIDE_ROWS.map(row => (row.role === 'permission' ? { ...row, content: `Tool: ${command}`, meta: { ...row.meta, deny_override_command: command } } : row))
  const longQuestion = {
    slot: SLOT, ask_id: 'ask-11',
    questions: [{
      question: words.repeat(6).trim(), header: 'Note',
      options: ['Groceries', 'Weekend list', 'Pantry', 'Something new'].map(label => ({ label, description: words.repeat(3).trim() })),
    }],
  }

  /** How much of *testId* (its *nth*) a press can hit now: the height of it in
   *  view, or 0 when something covers its middle there. */
  const inReach = (page, testId, nth = 0) => page.evaluate(([id, n]) => {
    const el = [...document.querySelectorAll(`[data-testid="${id}"]`)].filter(e => !e.closest('[inert]'))[n]
    if (!el) return 0
    let { left, right, top, bottom } = el.getBoundingClientRect()
    for (let box = el.parentElement; box; box = box.parentElement) {
      if (getComputedStyle(box).overflowY === 'visible') continue
      const r = box.getBoundingClientRect()
      left = Math.max(left, r.left); right = Math.min(right, r.right); top = Math.max(top, r.top); bottom = Math.min(bottom, r.bottom)
    }
    if (bottom - top < 1 || right - left < 1) return 0
    return el.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2)) ? bottom - top : 0
  }, [testId, nth])

  /** Every box of the card back at its top. */
  const toTop = page => page.evaluate(() => {
    document.activeElement?.blur()
    for (const el of document.querySelectorAll('[data-testid="desktop-agent-island"] *')) el.scrollTop = 0
  })

  /** Each of *answers* ([test id, nth]) with the wheel from the top, then with Tab. */
  async function reached(page, answers, label) {
    const approval = (await page.getByTestId('desktop-agent-approval').count()) === 1
    const stop = async when => {
      assert(`${label}: Stop in view ${when}`, (await inReach(page, 'desktop-agent-stop')) >= 20)
      if (approval) assert(`${label}: Deny in view ${when}`, (await inReach(page, 'desktop-agent-deny')) >= 20)
    }
    await toTop(page)
    await stop('at the top')
    const word = await page.getByTestId('desktop-agent-card-state').evaluate(el => ({ cut: el.scrollWidth > el.clientWidth, row: el.closest('[data-testid$="-head"]').getBoundingClientRect().height }))
    assert(`${label}: what the card is beside Stop, whole, in one row`, !word.cut && word.row <= 44.5, JSON.stringify(word))
    // A card that fits its room has Allow in view, and no words for its place.
    if (approval && await page.getByTestId('desktop-agent-allow-at-end').count()) {
      const hint = await page.getByTestId('desktop-agent-allow-at-end').evaluate(el => ({ height: el.getBoundingClientRect().height, foot: el.parentElement.getBoundingClientRect().height, cut: el.scrollWidth > el.clientWidth }))
      assert(`${label}: the words for Allow's place fit beside Deny, with no extra height`, !hint.cut && hint.height <= 28.5 && hint.foot <= 42.5, JSON.stringify(hint))
    }
    const face = await page.getByTestId('desktop-agent-island').boundingBox()
    await page.mouse.move(face.x + face.width - 60, face.y + Math.min(face.height - 8, 50))
    for (const [id, nth] of answers) {
      let seen = await inReach(page, id, nth)
      for (let turns = 0; seen < 12 && turns < 120; turns += 1) {
        await page.mouse.wheel(0, 40)
        // One turn of the wheel keeps to the box it began on; after a rest the
        // next one goes on to the box around it.
        await page.waitForTimeout(turns % 12 === 11 ? 250 : 16)
        seen = await inReach(page, id, nth)
      }
      assert(`${label}: the pointer reaches ${id} ${nth}`, seen >= 12, String(seen))
    }
    await stop('at the end')
    await toTop(page)
    for (const [id, nth] of answers) {
      const has = () => page.evaluate(([test, n]) => [...document.querySelectorAll(`[data-testid="${test}"]`)].filter(e => !e.closest('[inert]'))[n] === document.activeElement, [id, nth])
      for (let tabs = 0; tabs < 30 && !(await has()); tabs += 1) await page.keyboard.press('Tab')
      assert(`${label}: the keys reach ${id} ${nth}`, await has())
      assert(`${label}: ${id} ${nth} is in view with the keys on it`, (await inReach(page, id, nth)) >= 12)
    }
    await stop('after the keys')
  }

  const table = (name, card, scene, prepare, answers) => ({
    name,
    shot: false,
    once: true,
    state: RUNNING,
    running: true,
    view0: 'island',
    ...scene,
    act: async page => {
      let cells = 0
      const said = new Set()
      for (const lang of LANGS) {
        await page.reload({ waitUntil: 'domcontentloaded' })
        await page.locator(`[data-testid="${card}"][data-armed="true"]`).waitFor({ timeout: 20_000 })
        await speakIn(page, lang)
        // Not English again: the word beside Stop is this language's.
        said.add(await page.getByTestId('desktop-agent-card-state').innerText())
        await prepare(page)
        for (const height of HEIGHTS) {
          await keepTo(page, height)
          await page.waitForTimeout(500)
          const tall = (await page.getByTestId('desktop-agent-island').boundingBox()).height
          assert(`${name} ${lang} keeps to ${height}`, tall <= height + 0.5, String(tall))
          await reached(page, answers, `${name} ${lang} ${height}`)
          cells += 1
        }
      }
      assert(`${name}: a word of its own in each language`, said.size === LANGS.length, [...said].join())
      console.log(name, `${cells} cells`)
    },
  })

  /** The text of *testId* laid out: whether any of it is cut, its lines, and
   *  whether it and the buttons of *row* stand inside the face, apart. */
  const inFull = (page, testId, row) => page.evaluate(([id, rowId]) => {
    const at = name => [...document.querySelectorAll(`[data-testid="${name}"]`)].find(e => !e.closest('[inert]'))
    const el = at(id)
    const face = document.querySelector('[data-desktop-agent-surface]').getBoundingClientRect()
    const range = document.createRange()
    range.selectNodeContents(el)
    const rects = [...range.getClientRects()].filter(r => r.width > 1)
    const buttons = rowId ? [...at(rowId).querySelectorAll('button')].map(b => ({ box: b.getBoundingClientRect(), cut: b.scrollWidth > b.clientWidth + 1, says: b.textContent })) : []
    const cut = [el, ...el.querySelectorAll('*')].some(n => n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).overflowX !== 'visible' || n.scrollHeight > n.clientHeight + 1 && getComputedStyle(n).overflowY !== 'visible')
    return {
      text: el.textContent, lines: Math.round(Math.max(...[...el.querySelectorAll('span')].map(n => n.getBoundingClientRect().height)) / Number.parseFloat(getComputedStyle(el).lineHeight)), cut, face: `${Math.round(face.width)}x${Math.round(face.height)}`,
      inside: rects.every(r => r.right <= face.right - 4 && r.bottom <= face.bottom) && buttons.every(b => b.box.right <= face.right - 4 && b.box.bottom <= face.bottom && !b.cut),
      apart: buttons.every((b, i) => i === 0 || b.box.left >= buttons[i - 1].box.right || b.box.top >= buttons[i - 1].box.bottom || b.box.bottom <= buttons[i - 1].box.top),
      buttons: buttons.map(b => b.says),
    }
  }, [testId, row ?? ''])

  return [
    {
      // An answer the gateway refused, in each language: the panel's own
      // sentence under the card, all of it, with Deny and Allow in reach.
      name: 'check-answer-not-sent',
      shot: false,
      once: true,
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, TYPE_CARD],
      view0: 'island',
      routes: (path, route, method) => (path === `/api/chat/slots/${SLOT}/approve` && method === 'POST'
        ? route.fulfill({ status: 500, contentType: 'application/json', body: '{"error":"boom"}' }).then(() => true) : false),
      act: async page => {
        const got = {}
        for (const lang of LANGS) {
          await page.reload({ waitUntil: 'domcontentloaded' })
          await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 20_000 })
          await speakIn(page, lang)
          await page.waitForTimeout(700)
          await page.getByTestId('desktop-agent-allow').click()
          await page.getByTestId('desktop-agent-approval-error').waitFor({ timeout: 5_000 })
          await page.waitForTimeout(500)
          const line = await inFull(page, 'desktop-agent-approval-error', 'desktop-agent-approval')
          got[lang] = `${line.face} ${line.lines}`
          assert(`${lang}: the sentence in full, on three lines at most`, !line.cut && line.inside && line.lines <= 3, JSON.stringify(line))
        }
        assert('a sentence of its own in each language', Object.keys(got).length === LANGS.length)
        console.log('check-answer-not-sent', JSON.stringify(got))
      },
    },
    {
      // A failed voice in each language, with another try as its first way out
      // or, with no speech model downloaded, the settings that download it.
      name: 'check-voice-failed-ways',
      shot: false,
      once: true,
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        const got = {}
        for (const lang of LANGS) {
          for (const [code, way] of [['stt_session_failed', 'retry'], ['stt_model_missing', 'download']]) {
            await page.reload({ waitUntil: 'domcontentloaded' })
            await openField(page)
            const streams = ctl.stt.length
            await listen(page)
            for (let waited = 0; ctl.stt.length === streams && waited < 10_000; waited += 100) await page.waitForTimeout(100)
            await page.waitForTimeout(300)
            await speakIn(page, lang)
            ctl.hear('error', { code, message: 'session failed' })
            await page.getByTestId(`desktop-agent-voice-${way}`).waitFor({ timeout: 10_000 })
            await page.waitForTimeout(500)
            const line = await inFull(page, 'desktop-agent-voice-error', 'desktop-agent-voice-failed')
            got[`${lang} ${way}`] = `${line.face} ${line.buttons.join(' / ')}`
            assert(`${lang} ${way}: both ways out and the button that hides whole, inside the face, apart, over the whole reason`, line.inside && line.apart && !line.cut && line.buttons.filter(says => says !== '').length === 2, JSON.stringify(line))
          }
        }
        console.log('check-voice-failed-ways', JSON.stringify(got))
      },
    },
    {
      // An Allow that names every scope a yes covers, in each language, in the
      // window's room and the smallest one: a click on its edge allows nothing
      // and brings it into view, where the next one allows. One taller than
      // its room counts once it fills it, so nobody is locked out.
      name: 'check-allow-in-full',
      shot: false,
      once: true,
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, { ...TYPE_CARD, content: `Tool: ${words.repeat(3).trim()}`, meta: { ...TYPE_CARD.meta, approval_id: 'ap-8', mid: 'mid-ap-8', session_allow: ['aws ec2', 'aws s3', 'aws rds', 'aws iam', 'aws lambda'].join('\n') } }],
      view0: 'island',
      routes: async (path, route, method) => {
        if (path !== `/api/chat/slots/${SLOT}/approve` || method !== 'POST') return false
        allowed += 1
        // Refused, so the card stays and says so.
        await route.fulfill({ status: 500, contentType: 'application/json', body: '{"error":"boom"}' })
        return true
      },
      act: async page => {
        const cells = []
        for (const lang of LANGS) for (const height of [360, 120]) {
          await page.reload({ waitUntil: 'domcontentloaded' })
          await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 20_000 })
          await speakIn(page, lang)
          await keepTo(page, height)
          await page.waitForTimeout(500)
          allowed = 0
          const allow = page.getByTestId('desktop-agent-allow')
          /** The part of Allow that shows, and its own height. */
          const part = () => allow.evaluate(el => {
            const body = el.closest('[data-testid="desktop-agent-approval-body"]').getBoundingClientRect()
            const r = el.getBoundingClientRect()
            return { x: r.left + r.width / 2, top: Math.max(r.top, body.top), bottom: Math.min(r.bottom, body.bottom), own: r.height, room: body.height }
          })
          // 6 pt of its top.
          const cut = await allow.evaluate(el => {
            const body = el.closest('[data-testid="desktop-agent-approval-body"]')
            body.scrollTop += el.getBoundingClientRect().top + 6 - body.getBoundingClientRect().bottom
            return el.getBoundingClientRect().bottom > body.getBoundingClientRect().bottom + 1
          })
          await page.waitForTimeout(700)
          let at = await part()
          if (cut) {
            await page.mouse.click(at.x, at.bottom - 3)
            assert(`${lang} ${height}: a click on Allow's edge allows nothing`, allowed === 0, JSON.stringify(at))
            await page.waitForTimeout(700)
            at = await part()
          }
          assert(`${lang} ${height}: Allow in view, or filling its room`, at.bottom - at.top >= Math.min(at.own, at.room) - 1, JSON.stringify(at))
          await page.mouse.click(at.x, (at.top + at.bottom) / 2, { delay: 60 })
          await page.waitForTimeout(150)
          assert(`${lang} ${height}: a click on it allows, once`, allowed === 1, `${allowed} ${JSON.stringify(at)}`)
          cells.push(`${lang} ${height} ${cut ? 'cut' : 'whole'} ${Math.round(at.own)}/${Math.round(at.room)}`)
        }
        console.log('check-allow-in-full', cells.join(', '))
      },
    },
    table('check-reach-approval', 'desktop-agent-approval', { rows: [REQUEST, LAUNCHED, longRequest] }, async () => {}, [['desktop-agent-allow', 0], ['desktop-agent-deny', 0]]),
    table('check-reach-security-rule', 'desktop-agent-approval', { rows: longRule }, async page => {
      await page.getByTestId('deny-override-trigger').click()
      await page.getByTestId('deny-override-scopes').waitFor({ timeout: 5_000 })
    }, [['deny-override-trigger', 0], ['deny-override-once', 0], ['deny-override-session', 0], ['desktop-agent-deny', 0]]),
    table('check-reach-question', 'compact-question-card', { rows: [REQUEST, LAUNCHED, READ], questions: [longQuestion] }, async page => {
      // An answer picked, so Submit takes the keys.
      await page.getByTestId('compact-question-choice').first().click()
    }, [...[0, 1, 2, 3].map(n => ['compact-question-choice', n]), ['compact-question-answer', 0], ['compact-question-dismiss', 0], ['compact-question-submit', 0]]),
  ]
}
