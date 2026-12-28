/**
 * The desktop agent panel's hands-over scenes for `capture-53569-desktop-agent.mjs`:
 * the listening face's forms, and what only a browser shows, where the keys,
 * the pointer and the scroll go as a face changes.
 *
 * - `panel-listening-words`: a long request still being spoken, in the field,
 *   with the keys Command+D left there; Enter then sends those words.
 * - `panel-heard-idle`: kept words with no run live, in a row of their own
 *   under the listening one: Not sent, Send with the words on two lines, the
 *   line that runs out. The row goes with them, and the height it took.
 * - `panel-island-heard`: the opened run with kept words under its head row.
 * - `panel-approval-listening`, `panel-question-listening`: a card while the
 *   microphone is on, with Stop listening in the card's last row; and
 *   `panel-approval-heard`, with words kept there.
 * - `panel-ended-heard`: how a run ended, with words kept under it.
 * - `panel-second-sending`: a second request on its way in a chat whose run
 *   before left steps: the words sent, no step of that run.
 * - `panel-question-descriptions`: choices that say more, each in full under
 *   its label.
 * - `check-*` take no shot. A word typed while it listens lands whole. Enter
 *   that answers a question nothing waits on presses nothing after it. A
 *   double-click on a choice answers one question. No focus and no
 *   `scrollIntoView` slides the surface. An ending that comes under a pointer
 *   already on the face stays while the pointer does, and is read. The Ask
 *   app's click after a failed voice shows the field. The Down Arrow opens a
 *   run in a session, whose face has no button that does. A kept sentence of
 *   60 characters reads in full on every face in every shipped language
 *   (`check-kept-*`), and its count goes on through a change of face
 *   (`check-kept-through-faces`). The shortcut under a card sends the words heard and
 *   leaves a draft the person cannot see. An answer that did not go through
 *   leaves the keys on the control that sent it.
 */
import { KEPT_IN, LANGS, speakIn } from './desktop-agent-languages.mjs'

/** What a person says that the session keeps back: 60 characters. */
export const KEPT_WORDS = 'did you see the game last night with Sam and the other three'
/** The same length in full-width characters, which are twice as wide. */
const KEPT_WIDE = '你昨天晚上跟山姆还有另外三个人一起看那场比赛了吗'.repeat(3).slice(0, 60)

/** How the kept words' row shows: its button's name whole on its lines, the
 *  row across the face and inside the window with what becomes of the words on
 *  one line, and Stop listening's name. */
export const keptRow = page => page.evaluate(() => {
  const live = id => [...document.querySelectorAll(`[data-testid="${id}"]`)].find(el => !el.closest('[inert]'))
  const [row, words, take, held, frame] = ['desktop-agent-kept-row', 'desktop-agent-take-heard-words', 'desktop-agent-take-heard', 'desktop-agent-take-heard-held', 'desktop-agent-frame'].map(live)
  const range = document.createRange()
  range.selectNodeContents(words)
  const rects = [...range.getClientRects()].filter(r => r.width > 0)
  const [box, face, at, chip] = [words, frame, row, held].map(el => el.getBoundingClientRect())
  const stop = live('desktop-agent-stop-name')?.getBoundingClientRect()
  const goes = live('desktop-agent-take-heard-left').getBoundingClientRect()
  return {
    whole: words.textContent.trim() === take.getAttribute('aria-label') && rects.every(r => r.top >= box.top - 1 && r.bottom <= box.bottom + 1 && r.right <= box.right + 1) && words.scrollHeight <= words.clientHeight + 1 && take.scrollWidth <= take.clientWidth + 1,
    lines: new Set(rects.map(r => Math.round(r.top))).size,
    across: Math.abs(at.width - face.width) <= 2 && at.bottom <= face.bottom + 0.5 && chip.left >= face.left && chip.right <= face.right && held.scrollWidth <= held.clientWidth + 1 && goes.left >= chip.right && goes.right <= face.right && goes.height <= 17,
    face: `${Math.round(face.width)}x${Math.round(face.height)}`,
    stop: stop ? Math.round(stop.width) : 0,
    stopAbove: stop ? stop.bottom <= at.top + 1 : false,
  }
})

/** The request's send is over. Its own row comes with it, and a step pushed
 *  before that row would be the run's before. */
const sendOver = page => page.locator('[data-testid="desktop-agent-ring"]:not([data-ring="sending"])').waitFor({ timeout: 10_000 })

/** *seconds* of a quiet tone as 16 kHz mono WAV, base64: a `voice_chunk`'s audio. */
export function wavBase64(seconds) {
  const rate = 16_000
  const n = Math.round(seconds * rate)
  const wav = Buffer.alloc(44 + n * 2)
  wav.write('RIFF', 0)
  wav.writeUInt32LE(36 + n * 2, 4)
  wav.write('WAVEfmt ', 8)
  wav.writeUInt32LE(16, 16)
  wav.writeUInt16LE(1, 20)
  wav.writeUInt16LE(1, 22)
  wav.writeUInt32LE(rate, 24)
  wav.writeUInt32LE(rate * 2, 28)
  wav.writeUInt16LE(2, 32)
  wav.writeUInt16LE(16, 34)
  wav.write('data', 36)
  wav.writeUInt32LE(n * 2, 40)
  for (let i = 0; i < n; i += 1) wav.writeInt16LE(Math.round(800 * Math.sin((2 * Math.PI * 220 * i) / rate)), 44 + i * 2)
  return wav.toString('base64')
}

/** A session's request starts a run, and *rows* come: with *kit*'s helpers, a
 *  function of the page, its `ctl` and the rows. */
export function sessionRuns({ RUNNING, listen, sttOpened, viewIs, onSlot }) {
  return async (page, ctl, rows) => {
    await listen(page)
    await sttOpened(page, ctl)
    ctl.hear('final', { text: 'Kiro, add milk to my groceries note' })
    ctl.hear('endpoint', { complete: true })
    ctl.setState(RUNNING)
    await viewIs(page, 'mark')
    await sendOver(page)
    // A read of the chat that lands after the pushes answers the same rows,
    // and a push made before the page's socket opened reaches no one.
    ctl.history(rows)
    for (let waited = 0; ctl.sockets.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
    for (const row of rows) ctl.push('chat_message', onSlot(row))
  }
}

/** The same, and the run is done with a reply. */
export function sessionRunsDone(kit) {
  const { REQUEST, LAUNCHED, READ, CLICKED, said, SLOT, agentState, endRun } = kit
  return async (page, ctl) => {
    const rows = [REQUEST, LAUNCHED, READ, CLICKED, said('Added milk to your groceries note.')]
    await sessionRuns(kit)(page, ctl, rows)
    await kit.stepSaid(page)
    ctl.push('chat_done', { slot: SLOT, ts: rows.at(-1).ts })
    await endRun(page, ctl, agentState({ state: 'idle', reason: 'done' }), 'done')
  }
}

export function voiceScenes(kit) {
  const { assert, agentState, RUNNING, REQUEST, LAUNCHED, READ, CLICKED, OVERRIDE_ROWS, QUESTION, SLOT, onSlot, panelOf, viewIs, listen, sttOpened, speechPosts, endRun, CLICKING, openIsland, assertDangerStop, TYPE_CARD, showQuestion, said, stepSaid } = kit
  const sessionRun = sessionRuns(kit)
  const sessionRunDone = sessionRunsDone(kit)
  const field = page => page.getByTestId('desktop-agent-field')
  const focused = page => page.evaluate(() => document.activeElement?.getAttribute('data-testid') ?? document.activeElement?.tagName)
  const listening = { state: agentState(), streaming: true, view0: 'pill' }
  const keepWords = (ctl, text = KEPT_WORDS) => {
    ctl.hear('final', { text })
    ctl.hear('endpoint', { complete: true })
  }
  const taken = page => page.getByTestId('desktop-agent-kept-row').getByTestId('desktop-agent-take-heard')
  const keptInFull = async page => {
    const got = await keptRow(page)
    assert('the kept words read in full, in a row across the face', got.whole && got.lines <= 2 && got.across, JSON.stringify(got))
  }
  /** The chat messages the page posted, newest last. */
  const sent = []
  const posts = (path, route, method) => {
    if (method === 'POST' && path === '/api/chat') sent.push(route.request().postDataJSON()?.message ?? '')
    return speechPosts(path, route, method)
  }
  /** Types *word* with real keys into the field that has them, and reads it whole. */
  async function typesWhole(page, word) {
    await page.keyboard.type(word, { delay: 60 })
    const value = await field(page).inputValue()
    assert(`"${word}" lands whole in the field`, value === word, value)
    assert('the keys stay in the field', (await focused(page)) === 'desktop-agent-field', await focused(page))
  }
  /** The surface, and every box around it up to the page's root, is where it was. */
  const slid = page => page.evaluate(() => {
    const out = []
    for (let el = document.querySelector('[data-desktop-agent-surface]'); el; el = el.parentElement) {
      if (el.scrollTop || el.scrollLeft) out.push(`${el.dataset.testid ?? el.tagName}:${el.scrollTop},${el.scrollLeft}`)
    }
    return out.join()
  })

  return [
    {
      name: 'panel-island-heard',
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        // A request that names the agent starts a run, and the mark opens to the island.
        ctl.hear('final', { text: 'Kiro, add milk to my groceries note' })
        ctl.hear('endpoint', { complete: true })
        ctl.setState(RUNNING)
        await viewIs(page, 'mark')
        await sendOver(page)
        for (const row of [REQUEST, LAUNCHED, READ, CLICKING]) ctl.push('chat_message', onSlot(row))
        await stepSaid(page, 'Click in Notes')
        await openIsland(page)
        // Words with no name, and no question before them: kept for a press.
        keepWords(ctl)
        await taken(page).waitFor({ timeout: 10_000 })
        await page.evaluate(() => document.activeElement?.blur())
      },
      check: async page => {
        const take = taken(page)
        const name = `Send “${KEPT_WORDS}”`
        await keptInFull(page)
        assert('one Send with the kept words under the opened run\'s head', (await take.getAttribute('aria-label')) === name && (await take.textContent()).trim() === name, await take.innerText())
        assert('Not sent is its status, in words', (await page.getByTestId('desktop-agent-take-heard-held').getAttribute('role')) === 'status' && (await page.getByTestId('desktop-agent-take-heard-held').boundingBox()).width > 20)
        assert('the line that runs out under it', (await page.getByTestId('desktop-agent-take-heard-expiry').count()) === 1)
        await assertDangerStop(page)
        const stop = page.getByTestId('desktop-agent-stop-listening')
        assert('Stop listening by the field, a recorder\'s stop with its name', (await stop.getAttribute('aria-label')) === 'Stop listening' && (await stop.innerText()).trim() === 'Stop listening' && (await stop.locator('[data-desktop-agent-glyph="circle-stop"]').count()) === 1, await stop.innerText())
      },
    },
    {
      ...listening,
      name: 'panel-listening-words',
      input: 'typing',
      routes: posts,
      act: async (page, ctl) => {
        await field(page).focus()
        // A press before the voice setting is read only reads it, so then the
        // input goes back to typing and is switched again.
        const stop = page.getByTestId('desktop-agent-stop-listening')
        for (let tries = 0; tries < 3 && !(await stop.isVisible()); tries += 1) {
          if (tries > 0) await page.keyboard.press('Meta+d')
          await page.keyboard.press('Meta+d')
          await stop.waitFor({ timeout: 3_000 }).catch(() => {})
        }
        await stop.waitFor({ timeout: 1_000 })
        await sttOpened(page, ctl)
        const words = 'Kiro, add oat milk, two loaves of rye bread and a bag of oranges to my groceries note'.split(' ')
        for (let n = 3; n <= words.length; n += 3) {
          ctl.hear('partial', { text: words.slice(0, n).join(' ') })
          await page.waitForTimeout(120)
        }
        ctl.hear('partial', { text: words.join(' ') })
        await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-field"]')?.value.endsWith('groceries note'), null, { timeout: 5_000 })
      },
      check: async page => {
        const row = page.getByTestId('desktop-agent-voice-row')
        assert('the words heard are the field\'s, in place of the bars', (await row.getByTestId('desktop-agent-bars').count()) === 0 && await row.getByTestId('desktop-agent-field').isVisible())
        assert('Stop listening keeps its name beside them', (await row.getByTestId('desktop-agent-stop-listening').innerText()).trim() === 'Stop listening')
        const width = (await page.getByTestId('desktop-agent-frame').boundingBox()).width
        assert('the widest face, no wider', width > 300 && width <= 340.5, String(width))
        const newest = await field(page).evaluate(el => ({ at: el.scrollLeft + el.clientWidth, of: el.scrollWidth }))
        assert('the newest words are the ones in view', newest.at >= newest.of - 1, JSON.stringify(newest))
        assert('the keys Command+D left in the field are there still', (await focused(page)) === 'desktop-agent-field', await focused(page))
      },
      after: async page => {
        sent.length = 0
        await page.keyboard.press('Enter')
        for (let waited = 0; sent.length === 0 && waited < 5_000; waited += 100) await page.waitForTimeout(100)
        assert('Enter sends the words heard', sent.length === 1 && sent[0].endsWith('groceries note'), JSON.stringify(sent))
      },
    },
    {
      ...listening,
      name: 'panel-heard-idle',
      routes: posts,
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        keepWords(ctl)
        await taken(page).waitFor({ timeout: 10_000 })
        await page.evaluate(() => document.activeElement?.blur())
      },
      check: async page => {
        const row = page.getByTestId('desktop-agent-kept-row')
        const held = row.getByTestId('desktop-agent-take-heard-held')
        assert('Not sent shows as words, its status', (await held.locator('[aria-hidden]').first().innerText()).trim() === 'Not sent' && (await held.getAttribute('role')) === 'status' && (await held.boundingBox()).width > 20)
        assert('the line that runs out under Send', (await row.getByTestId('desktop-agent-take-heard-expiry').count()) === 1)
        await keptInFull(page)
        assert('Stop listening, named, on the row above', (await page.getByTestId('desktop-agent-voice-row').getByTestId('desktop-agent-stop-listening').innerText()).trim() === 'Stop listening')
        const buttons = await panelOf(page).evaluate(el => [...el.querySelectorAll('button')].filter(b => !b.closest('[inert]')).map(b => b.dataset.testid).join())
        const end = await panelOf(page).evaluate(el => el.querySelector('[data-desktop-agent-surface]').getBoundingClientRect().right - [...el.querySelectorAll('[data-testid="desktop-agent-hide"]')].find(b => !b.closest('[inert]')).getBoundingClientRect().right)
        assert('the button that hides at the face\'s right end', Math.round(end) === 6, String(end))
        assert('Stop listening, the button that hides, Send and the orb', buttons === 'desktop-agent-stop-listening,desktop-agent-hide,desktop-agent-take-heard,desktop-agent-orb', buttons)
      },
      after: async page => {
        await field(page).evaluate(el => el.focus())
        await typesWhole(page, 'add milk')
        await page.waitForTimeout(9_000)
        const face = await page.getByTestId('desktop-agent-frame').boundingBox()
        assert('the panel has its one row again once the words went', Math.round(face.height) === 36, JSON.stringify(face))
      },
    },
    ...[
      {
        name: 'panel-approval-listening',
        card: 'desktop-agent-approval',
        show: async (page, ctl) => { ctl.push('chat_message', onSlot(TYPE_CARD)) },
        voice: 'desktop-agent-stop-listening',
      },
      {
        name: 'panel-question-listening',
        card: 'compact-question-card',
        show: showQuestion,
        voice: 'desktop-agent-stop-listening',
      },
      {
        name: 'panel-approval-heard',
        card: 'desktop-agent-approval',
        show: async (page, ctl) => {
          ctl.push('chat_message', onSlot(TYPE_CARD))
          await page.getByTestId('desktop-agent-approval').waitFor({ timeout: 10_000 })
          keepWords(ctl)
          await taken(page).waitFor({ timeout: 10_000 })
        },
        voice: 'desktop-agent-stop-listening',
        kept: true,
      },
    ].map(({ name, card, show, voice, kept = false }) => ({
      ...listening,
      name,
      routes: posts,
      act: async (page, ctl) => {
        await sessionRun(page, ctl, [REQUEST, LAUNCHED, READ])
        await show(page, ctl)
        await page.locator(`[data-testid="${card}"][data-armed="true"]`).waitFor({ timeout: 10_000 })
      },
      check: async page => {
        const bar = page.getByTestId('desktop-agent-voice-bar')
        const buttons = await bar.evaluate(el => [...el.querySelectorAll('button')].map(b => b.dataset.testid).join())
        assert('the voice\'s stop in a row under the card', buttons === voice, buttons)
        const stop = bar.getByTestId('desktop-agent-stop-listening')
        assert('Stop listening, named', (await stop.getAttribute('aria-label')) === 'Stop listening' && await stop.isEnabled())
        assert('the run\'s own Stop on the card\'s head row', await page.getByTestId(card).getByTestId('desktop-agent-stop').isVisible())
        const [row, face, body] = await Promise.all([bar, page.getByTestId('desktop-agent-frame'), page.getByTestId(card)].map(el => el.boundingBox()))
        assert('the row shows in full, under the card', row.y >= body.y + body.height - 1 && row.y + row.height <= face.y + face.height + 0.5, JSON.stringify({ row, face, body }))
        if (kept) await keptInFull(page)
        assert('the level bars', await bar.getByTestId('desktop-agent-bars').isVisible())
      },
      after: async page => {
        await page.getByTestId('desktop-agent-voice-bar').getByTestId('desktop-agent-stop-listening').click()
        await page.getByTestId('desktop-agent-stop-listening').waitFor({ state: 'detached', timeout: 5_000 })
        assert('the card waits on', await page.getByTestId(card).isVisible())
      },
    })),
    {
      ...listening,
      name: 'panel-ended-heard',
      routes: posts,
      act: async (page, ctl) => {
        await sessionRunDone(page, ctl)
        keepWords(ctl)
        await taken(page).waitFor({ timeout: 10_000 })
      },
      check: async page => {
        const face = page.getByTestId('desktop-agent-mark-face')
        assert('how the run ended stays', (await face.getAttribute('data-ending')) === 'done' && (await face.getByTestId('desktop-agent-caption').innerText()).includes('Added milk'))
        await keptInFull(page)
        assert('Stop listening on the row above them', await face.getByTestId('desktop-agent-voice-bar').getByTestId('desktop-agent-stop-listening').isVisible())
      },
    },
    {
      // The ask has not answered, so the chat's rows are the run's before.
      name: 'panel-second-sending',
      state: agentState(),
      input: 'typing',
      rows: [REQUEST, LAUNCHED, READ, CLICKED],
      view0: 'pill',
      routes: (path, route, method) => (path === '/api/computer-use/desktop-agent/ask' && method === 'POST' ? new Promise(() => {}) : false),
      act: async page => {
        await page.getByTestId('desktop-agent-new').waitFor({ timeout: 10_000 })
        await field(page).fill('Now read the list back to me')
        await page.getByTestId('desktop-agent-send').click()
        await page.locator('[data-testid="desktop-agent-ring"][data-ring="sending"]').waitFor({ timeout: 10_000 })
        await viewIs(page, 'mark')
      },
      check: async page => {
        const words = (await page.getByTestId('desktop-agent-chip-word').innerText()).trim()
        assert('the words on their way', words === 'Now read the list back to me', words)
        assert('no step of the run before', (await page.getByTestId('desktop-agent-step-said').textContent()) === '')
      },
    },
    {
      name: 'panel-question-descriptions',
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      view0: 'island',
      questions: [{ slot: SLOT, ask_id: 'ask-10', questions: [{
        question: 'Which note should I add it to?', header: 'Note',
        options: [
          { label: 'Groceries', description: 'The list you use each week.' },
          { label: 'Weekend list', description: 'Shared with two people. They get a notification for each line that is added, and the note keeps who added it and when, so both of them see this one too.' },
        ],
      }] }],
      act: async page => {
        await page.locator('[data-testid="compact-question-card"][data-armed="true"]').waitFor({ timeout: 10_000 })
      },
      check: async page => {
        const at = await page.getByTestId('compact-question-description').evaluateAll(all => all.map(el => ({ cut: el.scrollHeight > el.clientHeight + 1, under: el.getBoundingClientRect().top >= el.previousElementSibling.getBoundingClientRect().bottom - 1 })))
        assert('each description under its label, none cut', at.length === 2 && at.every(d => d.under && !d.cut), JSON.stringify(at))
      },
    },
    // A kept sentence of 60 characters, and the same sentence in the language
    // the panel speaks, on each face in each shipped language: every word of
    // it reads, on two lines at most, or on four in 60 full-width characters, and Stop listening keeps its name.
    ...[
      ['listening', async () => {}],
      ['run', (page, ctl) => sessionRun(page, ctl, [REQUEST, LAUNCHED, READ])],
      ['ended', async (page, ctl) => {
        // The pointer on the face holds the ending while the table is read.
        await page.mouse.move(18, 18)
        await sessionRunDone(page, ctl)
      }],
      ['opened', async (page, ctl) => {
        await sessionRun(page, ctl, [REQUEST, LAUNCHED, READ])
        await page.keyboard.press('ArrowDown')
        await viewIs(page, 'island')
      }],
      ['approval', async (page, ctl) => {
        await sessionRun(page, ctl, [REQUEST, LAUNCHED, READ])
        ctl.push('chat_message', onSlot(TYPE_CARD))
        await page.getByTestId('desktop-agent-approval').waitFor({ timeout: 10_000 })
      }],
      ['question', async (page, ctl) => {
        await sessionRun(page, ctl, [REQUEST, LAUNCHED, READ])
        await showQuestion(page, ctl)
      }],
    ].map(([on, shows]) => ({
      ...listening,
      name: `check-kept-${on}`,
      shot: false,
      once: true,
      routes: posts,
      act: async (page, ctl) => {
        if (on === 'listening') {
          await listen(page)
          await sttOpened(page, ctl)
        }
        await shows(page, ctl)
        const got = {}
        for (const lang of LANGS) {
          await speakIn(page, lang)
          for (const [which, words, most] of [['said', KEPT_WORDS, 2], ['own', KEPT_IN[lang], 2], ...(lang === 'en' || lang === 'zh-CN' || lang === 'ja' ? [['wide', KEPT_WIDE, 4]] : [])]) {
            assert(`${lang}: a sentence of 60 characters at most`, words.length <= 60, String(words.length))
            keepWords(ctl, words)
            await taken(page).and(page.locator(`[aria-label*="${words}"]`)).waitFor({ timeout: 10_000 })
            await page.waitForTimeout(500)
            const row = await keptRow(page)
            got[`${lang} ${which}`] = `${row.face} ${row.lines}`
            assert(`${on} ${lang} ${which}: the sentence in full, on ${most} lines at most`, row.whole && row.lines <= most && row.across, JSON.stringify(row))
            assert(`${on} ${lang} ${which}: Stop listening says its name`, row.stop > 20 && (on === 'opened' || row.stopAbove), JSON.stringify(row))
          }
        }
        console.log(`check-kept-${on}`, Object.keys(got).length, 'cells', JSON.stringify(got))
      },
    })),
    {
      // Words kept on the listening face, then a run, the run opened and a card
      // over it, all within their 8 s: each face draws the row anew, and its
      // count and its line go on to the moment the session drops the words.
      ...listening,
      name: 'check-kept-through-faces',
      shot: false,
      routes: posts,
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        await page.evaluate(() => {
          window.__kept = { from: 0, gone: 0, faces: {} }
          const look = () => {
            const row = [...document.querySelectorAll('[data-testid="desktop-agent-kept-row"]')].find(el => !el.closest('[inert]'))
            const kept = window.__kept
            if (row && !kept.from) kept.from = Date.now()
            if (!row && kept.from && !kept.gone) kept.gone = Date.now() - kept.from
            if (row) {
              const left = 8_000 - (Date.now() - kept.from)
              const says = Number.parseInt(row.querySelector('[data-testid="desktop-agent-take-heard-left"]').textContent.replace(/\D+/g, ''), 10)
              const line = row.querySelector('[data-testid="desktop-agent-take-heard-expiry"]')
              const drawn = line.getBoundingClientRect().width / line.offsetWidth
              const face = row.closest('[data-card]')?.dataset.card ?? document.querySelector('[data-testid="desktop-agent-panel"]').dataset.view
              const at = kept.faces[face] ??= { first: says, frames: 0, over: 0, line: 0 }
              at.frames += 1
              at.last = says
              // How far the count and the line are past the time that is left.
              at.over = Math.max(at.over, says - Math.max(1, Math.ceil(left / 1000)))
              // The frame a line comes in, its motion has not started.
              if (at.frames > 2) at.line = Math.max(at.line, Math.abs(drawn - left / 8_000))
            }
            requestAnimationFrame(look)
          }
          look()
        })
        keepWords(ctl)
        await taken(page).waitFor({ timeout: 10_000 })
        await page.waitForTimeout(1_300)
        ctl.setState(RUNNING)
        await viewIs(page, 'mark')
        await page.waitForTimeout(1_300)
        await page.keyboard.press('ArrowDown')
        await viewIs(page, 'island')
        await page.waitForTimeout(1_300)
        ctl.push('chat_message', onSlot(TYPE_CARD))
        await page.getByTestId('desktop-agent-approval').waitFor({ timeout: 5_000 })
        await page.waitForFunction(() => window.__kept.gone > 0, null, { timeout: 10_000 })
        const kept = await page.evaluate(() => window.__kept)
        console.log('check-kept-through-faces', JSON.stringify(kept))
        assert('the row showed on each face', ['pill', 'mark', 'island', 'approval'].every(face => kept.faces[face]?.frames > 5), JSON.stringify(kept))
        assert('no count is more than the time left', Object.values(kept.faces).every(at => at.over <= 0), JSON.stringify(kept))
        assert('the line is as long as the time left', Object.values(kept.faces).every(at => at.line < 0.04), JSON.stringify(kept))
        assert('the words go at the end of their 8 s', Math.abs(kept.gone - 8_000) < 400, String(kept.gone))
      },
    },
    {
      // A draft left in the field, then a card over it while the session
      // listens and no run is live: the shortcut sends what was said alone.
      ...listening,
      name: 'check-shortcut-over-a-hidden-draft',
      shot: false,
      once: true,
      routes: posts,
      act: async (page, ctl) => {
        sent.length = 0
        await field(page).fill('open my mail and')
        await listen(page)
        await sttOpened(page, ctl)
        for (let tries = 0; tries < 10 && (await page.getByTestId('compact-question-card').count()) === 0; tries += 1) {
          ctl.push('question_card', { slot: SLOT, questions: QUESTION.questions, native: false })
          await page.waitForTimeout(300)
        }
        await page.getByTestId('compact-question-card').waitFor({ timeout: 5_000 })
        ctl.hear('partial', { text: 'read the first one' })
        await page.waitForTimeout(400)
        const stream = ctl.stt.at(-1)
        let asked = false
        stream.onMessage(m => { if (typeof m === 'string') asked = true })
        await page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
        for (let waited = 0; !asked && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        ctl.hear('final', { text: 'read the first one' })
        await stream.close()
        for (let waited = 0; sent.length === 0 && waited < 8_000; waited += 100) await page.waitForTimeout(100)
        console.log('check-shortcut-over-a-hidden-draft', JSON.stringify(sent))
        assert('the words heard are sent, without the draft', sent.length === 1 && sent[0] === 'read the first one', JSON.stringify(sent))
      },
    },
    {
      // Allow by its key, an answer the gateway refuses: Allow turned off and
      // on again, and the keys are on it still, not on the page.
      name: 'check-allow-keeps-the-keys',
      shot: false,
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, TYPE_CARD],
      view0: 'island',
      routes: (path, route, method) => (path === `/api/chat/slots/${SLOT}/approve` && method === 'POST'
        ? new Promise(done => { setTimeout(done, 700) }).then(() => route.fulfill({ status: 500, contentType: 'application/json', body: '{"error":"boom"}' })).then(() => true) : false),
      act: async page => {
        await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 10_000 })
        for (let tabs = 0; tabs < 8 && (await focused(page)) !== 'desktop-agent-allow'; tabs += 1) await page.keyboard.press('Tab')
        await page.keyboard.press('Enter')
        await page.waitForTimeout(300)
        assert('off while the answer is out', await page.getByTestId('desktop-agent-allow').isDisabled())
        const during = await focused(page)
        await page.getByTestId('desktop-agent-approval-error').waitFor({ timeout: 5_000 })
        await page.waitForTimeout(300)
        const now = await focused(page)
        console.log('check-allow-keeps-the-keys', JSON.stringify({ during, now }))
        assert('the keys are on Allow again', now === 'desktop-agent-allow', now)
      },
    },
    {
      ...listening,
      name: 'check-typing-while-listening',
      shot: false,
      act: async page => {
        await listen(page)
        await field(page).evaluate(el => el.focus())
        await typesWhole(page, 'add milk')
      },
    },
    {
      name: 'check-enter-answers-once',
      shot: false,
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      routes: posts,
      view0: 'mark',
      act: async (page, ctl) => {
        // No `ask_id`: the answer is a message, and the card goes in the
        // keydown that sends it.
        const { questions } = QUESTION
        for (let tries = 0; tries < 10 && (await page.getByTestId('compact-question-card').count()) === 0; tries += 1) {
          ctl.push('question_card', { slot: SLOT, questions, native: true })
          await page.waitForTimeout(300)
        }
        await page.getByTestId('compact-question-answer').fill('The shared one')
        await page.locator('[data-testid="compact-question-card"][data-armed="true"]').waitFor({ timeout: 5_000 })
        await page.getByTestId('compact-question-answer').press('Enter')
        await page.getByTestId('compact-question-card').waitFor({ state: 'detached', timeout: 5_000 })
        await page.waitForTimeout(500)
        assert('the same Enter opened nothing', (await panelOf(page).getAttribute('data-view')) === 'mark', await panelOf(page).getAttribute('data-view'))
      },
    },
    {
      name: 'check-double-click-answers-one',
      shot: false,
      state: RUNNING,
      running: true,
      rows: [REQUEST, LAUNCHED, READ],
      questions: [{ slot: SLOT, ask_id: 'ask-9', questions: ['Which note?', 'Which list?', 'Which day?'].map(question => ({ question, options: [{ label: 'The first' }, { label: 'The second' }] })) }],
      view0: 'island',
      act: async page => {
        await page.locator('[data-testid="compact-question-card"][data-armed="true"]').waitFor({ timeout: 10_000 })
        await page.getByRole('button', { name: 'The first' }).dblclick({ delay: 40 })
        await page.waitForTimeout(300)
        const text = await page.getByTestId('compact-question-text').innerText()
        assert('the second question waits', text.includes('Which list?'), text)
        assert('with no answer', (await page.locator('[data-testid="compact-question-choices"] [aria-pressed="true"]').count()) === 0)
        await page.waitForTimeout(500)
        await page.getByRole('button', { name: 'The second' }).click()
        await page.getByTestId('compact-question-text').getByText('Which day?').waitFor({ timeout: 5_000 })
      },
    },
    {
      name: 'check-nothing-slides',
      shot: false,
      state: agentState({ state: 'running', target_app: 'Terminal' }),
      running: true,
      rows: OVERRIDE_ROWS,
      view0: 'island',
      act: async page => {
        await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 10_000 })
        // Each frame of the time the window takes to make room is read.
        await page.evaluate(() => {
          window.__slid = []
          const look = () => {
            for (let el = document.querySelector('[data-desktop-agent-surface]'); el; el = el.parentElement) {
              if (el.scrollTop || el.scrollLeft) window.__slid.push(`${el.dataset.testid ?? el.tagName}:${el.scrollTop}`)
            }
            requestAnimationFrame(look)
          }
          look()
        })
        await page.getByTestId('deny-override-trigger').click()
        await page.getByTestId('deny-override-scopes').waitFor({ timeout: 5_000 })
        await page.waitForTimeout(700)
        const during = await page.evaluate(() => [...new Set(window.__slid)].join())
        assert('the surface held still as the scopes opened', during === '', during)
        await page.evaluate(() => {
          const surface = document.querySelector('[data-desktop-agent-surface]')
          for (const el of surface.querySelectorAll('*')) { el.scrollIntoView({ block: 'end', inline: 'end' }); if (el instanceof HTMLElement) el.focus() }
          surface.scrollTop = 40
          surface.scrollLeft = 40
        })
        assert('no focus and no scrollIntoView slides it', (await slid(page)) === '', await slid(page))
      },
    },
    {
      ...listening,
      name: 'check-stop-listening-slides-nothing',
      shot: false,
      act: async page => {
        await listen(page)
        // The face at its own width, which the switch stands past.
        await page.waitForTimeout(700)
        await page.evaluate(() => {
          window.__slid = []
          const look = () => {
            const surface = document.querySelector('[data-desktop-agent-surface]')
            if (surface.scrollTop || surface.scrollLeft) window.__slid.push(`${surface.scrollTop},${surface.scrollLeft}`)
            requestAnimationFrame(look)
          }
          look()
        })
        // The keys, then the press, are Stop listening's: they go to the switch,
        // which stands past the surface's edge until the surface grew to it.
        await page.keyboard.press('Tab')
        await page.getByTestId('desktop-agent-stop-listening').evaluate(el => el.focus())
        await page.keyboard.press('Enter')
        await page.getByTestId('desktop-agent-mode').waitFor({ timeout: 5_000 })
        await page.waitForTimeout(600)
        const during = await page.evaluate(() => [...new Set(window.__slid)].join())
        assert('the ghost stayed in its spot', during === '', during)
      },
    },
    {
      name: 'check-ending-under-the-pointer',
      shot: false,
      state: RUNNING,
      rows: [REQUEST, LAUNCHED, READ, CLICKED],
      unattended: true,
      view0: 'orb',
      act: async (page, ctl) => {
        await page.locator('[data-testid="desktop-agent-panel"][data-live="true"]').waitFor({ timeout: 10_000 })
        await page.waitForTimeout(600)
        // On the orb, which stays as the run ends, so no new enter comes with the ending.
        await page.mouse.move(18, 18)
        await viewIs(page, 'mark')
        await endRun(page, ctl, agentState({ state: 'idle', reason: 'done' }), 'done')
        await page.waitForTimeout(5_000)
        assert('the ending stays under the pointer', (await page.evaluate(() => window.__desktopAgentFixture.hidden)) === 0 && (await panelOf(page).getAttribute('data-view')) === 'mark')
        assert('and is read', (await page.evaluate(() => window.__desktopAgentFixture.reports.at(-1).tray)) === 'rest')
        await page.mouse.move(60, 390)
        await viewIs(page, 'orb')
        assert('read and left, the icon rests, on the screen', (await page.getByTestId('desktop-agent-icon-mark').count()) === 0 && (await page.evaluate(() => window.__desktopAgentFixture.hidden)) === 0)
      },
    },
    {
      ...listening,
      name: 'check-summon-after-failed-voice',
      shot: false,
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        ctl.hear('error', { code: 'stt_session_failed', message: 'session failed' })
        await page.getByTestId('desktop-agent-voice-failed').waitFor({ timeout: 10_000 })
        await page.evaluate(() => window.__desktopAgentFixture.summons.forEach(cb => cb()))
        await page.getByTestId('desktop-agent-field-row').waitFor({ timeout: 5_000 })
        assert('the reason stays under the field', await page.getByTestId('desktop-agent-voice-error').isVisible())
        await typesWhole(page, 'add milk')
      },
    },
    {
      ...listening,
      name: 'panel-voice-sign-in',
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        ctl.hear('error', { code: 'stt_provider_unavailable', message: 'Not signed in to Acme.', account: 'Acme account' })
        await page.getByTestId('desktop-agent-voice-failed').waitFor({ timeout: 10_000 })
      },
      check: async page => {
        assert('the reason and what to sign in to', (await page.getByTestId('desktop-agent-voice-error').innerText()).includes('Not signed in to Acme. Sign in with your Acme account to use it.'))
        assert('Open settings, no Retry', await page.getByTestId('desktop-agent-voice-download').isVisible() && (await page.getByTestId('desktop-agent-voice-retry').count()) === 0)
      },
    },
    {
      ...listening,
      name: 'check-down-arrow-opens-the-run',
      shot: false,
      routes: posts,
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        ctl.hear('final', { text: 'Kiro, add milk to my groceries note' })
        ctl.hear('endpoint', { complete: true })
        ctl.setState(RUNNING)
        await viewIs(page, 'mark')
        for (const row of [REQUEST, LAUNCHED, READ]) ctl.push('chat_message', onSlot(row))
        await page.keyboard.press('Tab')
        await page.keyboard.press('ArrowDown')
        await viewIs(page, 'island')
      },
    },
  ]
}
