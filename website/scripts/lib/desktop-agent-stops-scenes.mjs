/**
 * The scenes of a live run's row while the microphone is on or a reply is
 * read, for `capture-53569-desktop-agent.mjs`: the run's Stop and the voice's
 * own stop in one row.
 *
 * `check-two-stops-*` read the row in each shipped language, at 1x and at 2x,
 * between steps, with a step, with the state in words under reduced motion,
 * and with a request on its way. (A Stop on its way ends the listening and the
 * reading, so it stands alone.) Whatever else is in
 * the row, both stops show their whole word, Stop first in its slot and the
 * voice's at the far end, in colors of their own. The level bars show only
 * whole, and a row that grew past 300 pt has none; the chevron goes last.
 * `panel-run-row-long-language` is the row in the language with the longest
 * two words.
 */
import { LANGS, speakIn } from './desktop-agent-languages.mjs'
import { sessionRuns, wavBase64 } from './desktop-agent-voice-scenes.mjs'

/** The row as it stands. Runs in the page. */
function readRow() {
  const at = id => [...document.querySelectorAll(`[data-testid="${id}"]`)].find(el => !el.closest('[inert]')) ?? null
  const [face, stop, word, voice, name, bars, room, cue] = ['mark-face', 'stop', 'stop-word', 'stop-listening', 'stop-name', 'bars', 'bars-room', 'open-cue'].map(id => at(`desktop-agent-${id}`))
  const said = at('desktop-agent-caption') ?? at('desktop-agent-chip-word')
  if (!face || !stop || !word || !voice || !name || !room || !cue) return { missing: [face, stop, word, voice, name, room, cue].map(Boolean) }
  const box = el => el.getBoundingClientRect()
  const [f, s, v] = [face, stop, voice].map(box)
  const whole = el => {
    const range = document.createRange()
    range.selectNodeContents(el)
    const text = box(range)
    const button = box(el.closest('button'))
    return text.width > 0 && el.scrollWidth <= el.clientWidth + 1 && text.left >= button.left && text.right <= button.right && button.left >= f.left && button.right <= f.right && box(el.closest('button')).height === 24
  }
  const tone = el => getComputedStyle(el).color
  return {
    width: Math.round(f.width), stop: whole(word), voice: whole(name), first: Math.abs(s.left - f.left - 40) < 0.5, end: Math.abs(f.right - v.right - 6) < 1,
    gap: Math.round(v.left - s.right), tones: tone(stop) !== tone(voice), bars: bars ? box(bars).bottom <= box(room).bottom + 0.5 : null,
    cue: box(cue).bottom <= box(cue.parentElement).bottom + 1 && box(cue).right <= v.left, reads: voice.dataset.desktopAgentSlot === 'stop-reading',
    words: said ? { shown: box(said).top < box(said.parentElement).bottom - 1 ? Math.round(box(said).width) : 0, all: said.scrollWidth, text: said.textContent } : null,
  }
}

export function stopsScenes(kit) {
  const { assert, agentState, RUNNING, REQUEST, LAUNCHED, READ, CLICKED, SLOT, onSlot, viewIs, listen, sttOpened, speechPosts, synthesized, call } = kit
  const sessionRun = sessionRuns(kit)
  const caption = page => page.getByTestId('desktop-agent-mark-face').getByTestId('desktop-agent-caption')
  /** Each language in turn, at 1x and at 2x, with *cell* driving the page into
   *  each state it reads. */
  async function eachLanguage(page, name, cell) {
    const cdp = await page.context().newCDPSession(page)
    const size = page.viewportSize()
    const got = []
    for (const scale of [1, 2]) {
      await cdp.send('Emulation.setDeviceMetricsOverride', { ...size, deviceScaleFactor: scale, mobile: false })
      for (const lang of LANGS) {
        await speakIn(page, lang)
        await cell(async state => {
          await page.waitForTimeout(500)
          const row = await page.evaluate(`(${readRow})()`)
          got.push([lang, `${scale}x`, state, row])
        })
      }
    }
    for (const [lang, scale, state, row] of got) console.log(name, lang, scale, state, JSON.stringify(row))
    for (const [lang, scale, state, row] of got) {
      const what = `${name} ${lang} ${scale} ${state}`
      assert(`${what}: both stops say their whole word, Stop first, the voice's at the end, in colors of their own`, row.stop && row.voice && row.first && row.end && row.gap >= 8 && row.tones && (row.words === null || row.words.shown === 0 || row.words.shown >= 24), JSON.stringify(row))
      assert(`${what}: 300 to 340 pt, with no bars once it grew, and the chevron until it is full`, row.width >= 300 && row.width <= 340 && !(row.bars && row.width > 300) && (row.cue || row.width === 340), JSON.stringify(row))
      assert(`${what}: the stop beside it is ${name === 'reading' ? 'Stop reading' : 'Stop listening'}`, row.reads === (name === 'reading'), JSON.stringify(row))
    }
    console.log(name, got.length, 'cells')
  }
  let step = 0
  /** The run's row between steps, with a step where *steps*, and under
   *  reduced motion, whose state word takes the step's place. */
  const states = (page, ctl, steps, voice = async () => {}) => async read => {
    await voice()
    await caption(page).waitFor({ state: 'detached', timeout: 10_000 })
    await read('between steps')
    if (steps) await stepLands(page, ctl, read)
    await voice()
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await read('reduced motion')
    await page.emulateMedia({ reducedMotion: 'no-preference' })
  }
  async function stepLands(page, ctl, read) {
    step += 1
    ctl.push('chat_message', onSlot(call(`s${step}`, 'computer_click', { app: 'Notes' }, true)))
    await caption(page).waitFor({ timeout: 5_000 })
    await read('a step')
    await caption(page).waitFor({ state: 'detached', timeout: 10_000 })
  }
  const listening = { state: agentState(), streaming: true, view0: 'pill', shot: false, once: true }
  return [
    {
      ...listening,
      name: 'check-two-stops-listening',
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRun(page, ctl, [REQUEST, LAUNCHED, READ])
        await eachLanguage(page, 'listening', states(page, ctl, true))
      },
    },
    {
      ...listening,
      name: 'check-two-stops-reading',
      state: agentState({}, { speak_replies: true }),
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRuns({ ...kit, RUNNING: { ...RUNNING, speak_replies: true } })(page, ctl, [REQUEST, LAUNCHED, READ])
        synthesized.length = 0
        ctl.push('chat_chunk', { slot: SLOT, seq: 1, content: 'I am looking at your Groceries note. It has six lines.' })
        for (let waited = 0; synthesized.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        const readsOn = async () => {
          ctl.push('voice_chunk', { slot: SLOT, request_id: synthesized[0].request_id, audio: wavBase64(4), audioMime: 'audio/wav' })
          await page.locator('[data-testid="desktop-agent-stop-listening"][data-desktop-agent-slot="stop-reading"]').waitFor({ timeout: 10_000 })
        }
        // The first clip only opens the player; the ones after it play whole.
        await readsOn()
        await page.waitForTimeout(500)
        await eachLanguage(page, 'reading', states(page, ctl, false, readsOn))
      },
    },
    {
      // A press begun on Stop reading, by a held Space and by the pointer, let
      // go once the reply ended and Stop listening took the place: the session
      // listens on.
      ...listening,
      name: 'check-stop-reading-let-go-late',
      state: agentState({}, { speak_replies: true }),
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRuns({ ...kit, RUNNING: { ...RUNNING, speak_replies: true } })(page, ctl, [REQUEST, LAUNCHED, READ])
        synthesized.length = 0
        ctl.push('chat_chunk', { slot: SLOT, seq: 1, content: 'I am looking at your Groceries note. It has six lines.' })
        for (let waited = 0; synthesized.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
        const stop = name => page.locator(`[data-testid="desktop-agent-stop-listening"][data-desktop-agent-slot="${name}"]`)
        const reads = async () => {
          ctl.push('voice_chunk', { slot: SLOT, request_id: synthesized[0].request_id, audio: wavBase64(3), audioMime: 'audio/wav' })
          await stop('stop-reading').waitFor({ timeout: 10_000 })
        }
        const listensOn = async how => {
          await page.waitForTimeout(500)
          assert(`${how}: the session listens on`, (await stop('stop-listening').count()) === 1)
        }
        await reads()
        await page.waitForTimeout(500)
        await reads()
        await stop('stop-reading').focus()
        await page.keyboard.down('Space')
        await stop('stop-listening').waitFor({ timeout: 10_000 })
        await page.keyboard.up('Space')
        await listensOn('a held Space')
        await reads()
        const box = await stop('stop-reading').boundingBox()
        await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
        await page.mouse.down()
        await stop('stop-listening').waitFor({ timeout: 10_000 })
        await page.mouse.up()
        await listensOn('the pointer')
        // A press of its own still ends it.
        await stop('stop-listening').click()
        await stop('stop-listening').waitFor({ state: 'detached', timeout: 5_000 })
      },
    },
    {
      ...listening,
      name: 'check-two-stops-sending',
      routes: (path, route, method) => (path === '/api/computer-use/desktop-agent/ask' && method === 'POST' ? new Promise(() => {}) : speechPosts(path, route, method)),
      act: async (page, ctl) => {
        await listen(page)
        await sttOpened(page, ctl)
        ctl.hear('final', { text: 'Kiro, add milk to my groceries note' })
        ctl.hear('endpoint', { complete: true })
        await viewIs(page, 'mark')
        await eachLanguage(page, 'sending', read => read('the words on their way'))
      },
    },
    {
      name: 'panel-run-row-long-language',
      state: agentState(),
      streaming: true,
      view0: 'pill',
      routes: speechPosts,
      act: async (page, ctl) => {
        await sessionRun(page, ctl, [REQUEST, LAUNCHED, READ, CLICKED])
        await speakIn(page, 'ru')
        await caption(page).waitFor({ state: 'detached', timeout: 10_000 })
      },
      check: async page => {
        const row = await page.evaluate(`(${readRow})()`)
        assert('both stops say their whole word', row.stop && row.voice && row.words === null, JSON.stringify(row))
      },
    },
  ]
}
