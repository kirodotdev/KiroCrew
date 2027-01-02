/**
 * The desktop agent panel's frames for `capture-53569-desktop-agent.mjs`: the icon
 * alone, the one line of a live run, and what the pill beside it holds once the
 * pointer, a press or the shortcut asks for it.
 *
 * `assertPanel` holds for every one of them: the icon is 112 pt, or as large as the scene
 * has it, at the window's top left whatever stands beside it, the window is told the icon
 * and the pill and never more than 584 by 360, and a click lands on the panel exactly where something is
 * drawn: the round icon and the round pill. Everywhere else in the
 * window it goes to what is behind. `check-nothing-moves` reads each frame a pill comes,
 * changes and goes in, with full and with reduced motion. `check-early-enter` presses Enter
 * before the window has room for the field.
 */
import { json } from './stub-dashboard-api.mjs'
import { LANGS, speakIn } from './desktop-agent-languages.mjs'

const ICON = 112
const WAY = 8
const ROW = 44
const MAX = { width: 584, height: 360 }

/** The icon, the pill, the size the window was told last, and the places where a click
 *  lands on the wrong side: on the panel where nothing is drawn, or behind it where
 *  something is. Two points from an edge are left out. */
const readPanel = (page, size) => page.evaluate(([icon, row]) => {
  const rect = el => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height } }
  const frame = document.querySelector('[data-testid="desktop-agent-frame"]')
  const at = rect(frame)
  const pill = rect(document.querySelector('[data-desktop-agent-surface]'))
  const view = document.querySelector('[data-testid="desktop-agent-panel"]').dataset.view
  const size = window.__desktopAgentFixture.sizes.at(-1)
  /** How far *x*, *y* is inside a round box: below 0 outside. */
  const inside = (x, y, b, radius) => {
    const dx = Math.max(b.x + radius - x, x - (b.x + b.width - radius), 0)
    const dy = Math.max(b.y + radius - y, y - (b.y + b.height - radius), 0)
    return dx && dy ? radius - Math.hypot(dx, dy) : Math.min(x - b.x, b.x + b.width - x, y - b.y, b.y + b.height - y)
  }
  const boxes = [[{ x: at.x, y: at.y + Math.max(0, (row - icon) / 2), width: icon, height: icon }, icon / 2]]
  if (view !== 'orb') boxes.push([pill, row / 2])
  const grip = document.querySelector('[data-desktop-agent-grip]')
  if (grip && getComputedStyle(grip).opacity === '1') boxes.push([rect(grip), grip.getBoundingClientRect().width / 2])
  const wrong = []
  let clear = 0
  for (let y = at.y + 1; y < at.y + size.height; y += 3) {
    for (let x = at.x + 1; x < at.x + size.width; x += 3) {
      const depth = Math.max(...boxes.map(([box, radius]) => inside(x, y, box, radius)))
      if (Math.abs(depth) < 2) continue
      const takes = frame.contains(document.elementFromPoint(x, y))
      if (depth < 0) clear += 1
      if (takes !== depth > 0) wrong.push([Math.round(x - at.x), Math.round(y - at.y), takes])
    }
  }
  const top = Number.parseFloat(document.querySelector('[data-desktop-agent-beside]').style.paddingTop)
  return { top: Number.isNaN(top) ? null : top, icon: rect(document.querySelector('[data-desktop-agent-icon]')), at, pill, view, size, wrong: wrong.slice(0, 6), count: wrong.length, clear }
}, [size, ROW])

/** What holds of every frame, with an icon of *large* points: one lower than the pill's row stands
 *  in the middle of that row. */
export async function assertPanel(page, assert, name, large = ICON) {
  const { top, icon, at, pill, view, size, wrong, count, clear } = await readPanel(page, large)
  const near = (a, b) => Math.abs(a - b) < 0.6
  assert(`${name}: the icon is ${large} pt at the window's top left`, near(icon.x, at.x) && near(icon.y, at.y + Math.max(0, (ROW - large) / 2)) && near(icon.width, large) && near(icon.height, large), JSON.stringify({ icon, at }))
  const beside = view !== 'orb'
  if (beside) {
    assert(`${name}: the pill is beside the icon, centered on it or as high as the window`, near(pill.x, at.x + large + WAY) && near(pill.y, at.y + (top ?? Math.max(0, (large - pill.height) / 2))), JSON.stringify(pill))
  }
  const want = { width: beside ? large + WAY + Math.ceil(pill.width) : large, height: Math.max(large, Math.ceil((top ?? 0) + pill.height)) }
  assert(`${name}: the window is told the icon and the pill`, size.width === want.width && size.height === want.height, JSON.stringify({ size, want }))
  assert(`${name}: inside the window's largest size`, size.width <= MAX.width && size.height <= MAX.height, JSON.stringify(size))
  assert(`${name}: a click lands on what is drawn and nowhere else`, count === 0 && clear > 0, JSON.stringify({ count, clear, wrong }))
  // No step of a run shows anywhere, nor a way to open them.
  assert(`${name}: no step list`, (await page.locator('[data-testid="desktop-agent-frame"] :is(ol, .lucide-chevron-up)').count()) === 0)
}

export function panelScenes(kit) {
  const { assert, agentState, RUNNING, REQUEST, LAUNCHED, READ, CLICKED, TYPED, ENTER, TYPE_CARD, SPAWN_CARD, REFUSED_ROWS, OVERRIDE_ROWS, QUESTION, DONE_REPLY, HELPERS_REPLY, SLOT, said, onSlot, viewIs, listen, sttOpened, speechPosts, endRun, showQuestion, stamp } = kit
  const WAYS = { bridge: { config: { enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: true, registered: 'Alt+Space', menuBarIcon: true, stopsOutside: true } } }
  const ROWS = [REQUEST, LAUNCHED, READ, CLICKED, TYPED, ENTER]
  const el = (page, id) => page.getByTestId(`desktop-agent-${id}`)
  const shows = async (page, ...ids) => { for (const id of ids) assert(`${id} shows`, await el(page, id).isVisible()) }
  const lacks = async (page, ...ids) => { for (const id of ids) assert(`no ${id}`, (await el(page, id).count()) === 0) }
  /** The icon's mark and the grip, which the pointer on the icon brings, are never there together. */
  const markOrGrip = async (page, mark) => {
    const grip = await page.locator('[data-desktop-agent-grip]').evaluate(node => getComputedStyle(node).opacity === '1')
    const seen = await el(page, 'icon-mark').isVisible()
    assert(`only the ${mark ? 'mark' : 'grip'} is at the lower right`, seen === mark && grip !== mark, JSON.stringify({ seen, grip }))
  }
  const text = async (page, id, want) => { const got = (await el(page, id).innerText()).trim(); assert(`${id} says "${want}"`, got === want, got) }
  /** Whether a person sees the button that hides the panel. */
  const cross = async (page, seen) => {
    await page.waitForTimeout(200)
    const opacity = await el(page, 'hide').evaluate(b => getComputedStyle(b).opacity)
    assert(`the cross is ${seen ? 'drawn' : 'not drawn'}`, opacity === (seen ? '1' : '0'), opacity)
  }
  const over = async page => { await page.mouse.move(50, 60); await page.waitForTimeout(400) }
  const press = page => page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
  const quiet = { unattended: true, ...WAYS }
  const running = { state: RUNNING, running: true, rows: [REQUEST, LAUNCHED, READ, CLICKED], ...quiet }
  const ended = reason => ({ state: 'idle', reason })
  /** In a session, a phrase and then a noise that the recognizer took for the next one: the reply
   *  that comes after it is read aloud at once, not after the longest wait. */
  const noiseThenReply = () => {
    let asked = 0
    return {
      name: 'check-noise-then-reply', shot: false, once: true, state: agentState({}, { speak_replies: true }), streaming: true, view0: 'pill', ...WAYS,
      routes: (path, route, method) => {
        if (method === 'POST' && path === '/api/computer-use/desktop-agent/ask') return json(route, { slot: SLOT, session_key: `dashboard:${SLOT}`, stops: 0 }).then(() => true)
        if (method === 'POST' && path === '/api/voice/synthesize') asked ||= Date.now()
        return speechPosts(path, route, method)
      },
      act: async (page, ctl) => {
        // A microphone that hears nothing: the fake one beeps, which is a sound to wait for.
        await page.evaluate(() => { navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream })
        await listen(page)
        await sttOpened(page, ctl)
        ctl.hear('final', { text: 'Add milk to my groceries note' })
        ctl.hear('endpoint', { complete: true, next_began: true })
        await page.waitForTimeout(500)
        ctl.push('chat_message', onSlot(REQUEST))
        await page.waitForTimeout(2_500)
        const came = Date.now()
        ctl.push('chat_chunk', { slot: SLOT, content: 'I added milk to your list.', seq: 1 })
        ctl.push('chat_done', { slot: SLOT })
        for (let waited = 0; !asked && waited < 12_000; waited += 100) await page.waitForTimeout(100)
        console.log('check-noise-then-reply', asked ? `speech asked for ${asked - came} ms after the reply` : 'no speech asked for')
        assert('the reply is read aloud without the longest wait', asked && asked - came < 2_000, String(asked && asked - came))
      },
    }
  }
  /** A run that ends while nobody looks, with *waiting* requests behind it, and then the pointer on the icon. */
  const looked = (rows, next, ending, waiting = 0) => ({
    // The reply comes last: a run whose reply is in reads as over.
    state: RUNNING, rows: rows.filter(row => row.role !== 'assistant'), ...quiet, view0: 'mark',
    act: async (page, ctl) => {
      for (let waited = 0; ctl.reads() === 0 && waited < 20_000; waited += 100) await page.waitForTimeout(100)
      await page.waitForTimeout(400)
      ctl.history(rows)
      for (const row of rows.filter(r => r.role === 'assistant')) ctl.push('chat_message', onSlot(row))
      await endRun(page, ctl, agentState(next, { waiting }), ending); await viewIs(page, waiting ? 'mark' : 'orb'); await over(page); await viewIs(page, 'island')
    },
  })
  /** The run is over and its reply was looked at, while one request more waits. */
  const oneWaits = looked([...ROWS, DONE_REPLY], { state: 'idle', reason: 'done' }, 'done', 1)
  const refused = (name, why, line, after = async () => {}) => ({
    name, state: agentState(), input: 'typing', view0: 'pill', ...WAYS,
    routes: (path, route, method) => {
      if (method !== 'POST') return false
      if (path === '/api/computer-use/desktop-agent/ask') return json(route, { slot: SLOT, session_key: `dashboard:${SLOT}`, stops: 0 }).then(() => true)
      return path === '/api/chat' ? json(route, { error: 'refused', code: 'desktop_agent_not_taken', why }, 409).then(() => true) : false
    },
    act: async (page, ctl) => {
      await el(page, 'field').fill('Add milk to my groceries')
      await el(page, 'send').click()
      await el(page, 'error').waitFor({ timeout: 5_000 })
      await after(page, ctl)
    },
    check: async page => {
      assert('the words are back in the field', (await el(page, 'field').inputValue()) === 'Add milk to my groceries')
      await text(page, 'error', line)
    },
  })

  /** The shortcut, two letters and Enter while the window has no room for the field yet: nothing
   *  goes until the field shows, and then the words go once. */
  const earlyEnter = () => {
    const sent = []
    return {
      name: 'check-early-enter', shot: false, once: true, state: agentState(), input: 'typing', ...quiet, view0: 'orb',
      routes: (path, route, method) => {
        if (method === 'POST' && path === '/api/computer-use/desktop-agent/ask') return json(route, { slot: SLOT, session_key: `dashboard:${SLOT}`, stops: 0 }).then(() => true)
        if (method === 'POST' && path === '/api/chat') sent.push(route.request().postDataJSON().message)
        return speechPosts(path, route, method)
      },
      act: async page => {
        sent.length = 0
        await page.evaluate(() => { window.__desktopAgentFixture.holdsSize = true })
        await press(page)
        await page.waitForFunction(() => document.activeElement?.dataset.testid === 'desktop-agent-field', null, { timeout: 10_000 })
        await page.keyboard.type('ok')
        await page.keyboard.press('Enter')
        await page.waitForTimeout(400)
        assert('the field is not in view yet, and nothing went', (await page.locator('[data-away] [data-testid="desktop-agent-field"]').count()) === 1 && !sent.length, JSON.stringify(sent))
        await page.evaluate(() => window.__desktopAgentFixture.makeRoom())
        await page.waitForTimeout(1_000)
        assert('the words went once the field showed, and once', JSON.stringify(sent) === '["ok"]', JSON.stringify(sent))
      },
    }
  }

  return [
    { name: 'panel-rest', state: agentState(), ...quiet, view0: 'orb', check: page => lacks(page, 'field', 'hide', 'run-label', 'stop') },
    {
      name: 'panel-rest-pointer', state: agentState(), input: 'voice', streaming: true, ...quiet, view0: 'orb', keepPointer: true,
      act: async page => { await over(page); await viewIs(page, 'pill') },
      check: async page => {
        await shows(page, 'field', 'mode')
        await cross(page, true)
        const tall = await page.evaluate(() => [...document.querySelectorAll('[data-desktop-agent-surface], [data-testid="desktop-agent-island"]')].map(box => box.getBoundingClientRect().height))
        assert('the pill is its one row, with no room under it', tall.every(height => Math.abs(height - 44) <= 2), JSON.stringify(tall))
      },
    },
    {
      name: 'panel-shortcut-field', state: agentState(), input: 'typing', ...quiet, view0: 'orb',
      act: async page => { await press(page); await viewIs(page, 'pill') },
      check: async page => {
        assert('the field has the keys', (await page.evaluate(() => document.activeElement?.dataset.testid)) === 'desktop-agent-field')
        await cross(page, false)
        // Tab reaches it, and then it is drawn.
        for (let tabs = 0; tabs < 4 && !(await el(page, 'hide').evaluate(b => b === document.activeElement)); tabs += 1) await page.keyboard.press('Tab')
        await cross(page, true)
        await el(page, 'field').focus()
        await cross(page, false)
      },
    },
    { name: 'panel-working', ...running, view0: 'mark', check: async page => { await text(page, 'run-label', 'Working in Notes'); await lacks(page, 'stop', 'pause', 'hide', 'field', 'mode') } },
    {
      name: 'panel-working-pointer', ...running, view0: 'mark', keepPointer: true,
      act: async page => { await over(page); await viewIs(page, 'island') },
      check: async page => {
        await shows(page, 'stop', 'pause', 'field', 'mode')
        await text(page, 'now', 'Working in Notes')
        await text(page, 'hide', 'Hide')
        await cross(page, true)
      },
    },
    { name: 'panel-waiting', ...running, state: { ...RUNNING, waiting: 1 }, view0: 'mark', keepPointer: true, act: over, check: page => text(page, 'waiting', 'Queued requests: 1') },
    {
      name: 'panel-waiting-stopped', ...running, state: { ...RUNNING, waiting: 1 }, view0: 'mark', keepPointer: true,
      routes: (path, route) => (path === '/api/computer-use/desktop-agent/stop' ? json(route, { ...agentState({ state: 'stopped', reason: 'person', helpers: true }), cleared: 1 }).then(() => true) : false),
      act: async page => { await over(page); await el(page, 'stop').click() },
      check: page => text(page, 'waiting', 'Queued requests stopped too: 1. Their words are in the chat.'),
    },
    {
      name: 'panel-waiting-icon', ...oneWaits,
      act: async (page, ctl) => { await oneWaits.act(page, ctl); await page.mouse.move(page.viewportSize().width - 1, page.viewportSize().height - 1); await viewIs(page, 'mark') },
      check: page => text(page, 'run-label', 'Queued requests: 1'),
    },
    { name: 'panel-waiting-next', ...oneWaits, keepPointer: true, check: async page => { await shows(page, 'reply', 'stop'); await text(page, 'waiting', 'Queued requests: 1'); await text(page, 'stop-word', 'Stop queued') } },
    { name: 'panel-paused', ...running, state: agentState({ state: 'paused', reason: 'person', target_app: 'Notes' }), view0: 'mark', keepPointer: true, act: over, check: page => shows(page, 'stop', 'resume') },
    { name: 'panel-paused-icon', ...running, state: agentState({ state: 'paused', reason: 'person', target_app: 'Notes' }), view0: 'mark', check: page => text(page, 'run-label', 'Paused') },
    {
      name: 'panel-waits-for-person', ...running, state: agentState({ state: 'running', target_app: 'TextEdit', waits_in: 'TextEdit' }), view0: 'mark',
      check: page => text(page, 'run-label', 'Waiting while you use TextEdit'),
    },
    {
      name: 'panel-waits-for-person-pointer', ...running, state: agentState({ state: 'running', target_app: 'TextEdit', waits_in: 'TextEdit' }), view0: 'mark', keepPointer: true,
      act: async page => { await over(page); await markOrGrip(page, false); await el(page, 'now').hover(); await page.waitForTimeout(200) },
      check: async page => { await text(page, 'now', 'Waiting while you use TextEdit'); await shows(page, 'stop', 'pause'); await lacks(page, 'resume'); await markOrGrip(page, true) },
    },
    {
      name: 'panel-card-waits', ...running, view0: 'mark',
      act: async (page, ctl) => { await page.waitForTimeout(800); ctl.push('chat_message', onSlot(TYPE_CARD)); await page.locator('[data-testid="desktop-agent-icon-mark"][data-mark="needs"]').waitFor({ timeout: 10_000 }) },
      check: async page => { await text(page, 'run-label', 'Needs your OK'); await lacks(page, 'allow', 'deny') },
    },
    {
      name: 'panel-routine', ...running, view0: 'mark', keepPointer: true,
      rows: [{ role: 'notice', content: 'Routine: Weekday summary', cls: 'msg msg-info', ts: stamp, meta: { routine: 'Weekday summary' } }, LAUNCHED],
      act: over, check: page => text(page, 'routine', 'Routine: Weekday summary'),
    },
    {
      name: 'panel-context', state: agentState(), input: 'typing', ...quiet, view0: 'orb',
      routes: (path, route) => (path === '/api/computer-use/desktop-agent/summon' ? json(route, { front_app: { name: 'Notes', bundle_id: 'com.apple.Notes', context: { id: 'c1', selection: true, document: 'budget.xlsx', read: 1 } } }).then(() => true) : false),
      act: async page => { await press(page); await el(page, 'context').waitFor({ timeout: 10_000 }) },
      check: page => shows(page, 'context-selection', 'context-document'),
    },
    { name: 'panel-done', ...looked([...ROWS, DONE_REPLY], ended('done'), 'done'), keepPointer: true, check: async page => { await shows(page, 'reply', 'new'); await cross(page, true) } },
    {
      name: 'panel-done-long', ...looked([...ROWS, said('I read all nine sessions and wrote what waits for you. '.repeat(16).trim())], ended('done'), 'done'), keepPointer: true,
      check: async page => {
        const box = await el(page, 'reply').evaluate(b => ({ view: b.clientHeight, all: b.scrollHeight, top: b.scrollTop }))
        assert('a long reply starts at its first line and scrolls', box.top === 0 && box.all > box.view && box.view <= 180, JSON.stringify(box))
        await el(page, 'reply').hover()
        for (let turns = 0; turns < 40; turns += 1) { await page.mouse.wheel(0, 60); await page.waitForTimeout(16) }
        assert('the wheel reaches its last line', await el(page, 'reply').evaluate(b => b.scrollTop + b.clientHeight >= b.scrollHeight - 1))
      },
    },
    { name: 'panel-stopped', ...looked(ROWS, { state: 'stopped', reason: 'person' }, 'stopped'), keepPointer: true, check: page => text(page, 'now', 'Stopped') },
    { name: 'panel-not-done', ...looked(REFUSED_ROWS, ended('done'), 'not-done'), keepPointer: true, check: async page => assert('what did not get done', (await el(page, 'now').innerText()).startsWith('Not done · Type')) },
    {
      name: 'panel-helpers-unread', ...looked([...ROWS, HELPERS_REPLY], ended('activity_unreadable'), 'not-done'), state: agentState({ state: 'running', target_app: 'Notes', helpers: true }), keepPointer: true,
      check: async page => { assert('it says what to do', (await el(page, 'error').innerText()).startsWith('Ask again to continue.')); await lacks(page, 'reply'); await shows(page, 'field') },
    },
    {
      name: 'panel-listening', state: agentState(), streaming: true, view0: 'pill', ...WAYS, act: listen,
      check: async page => { await shows(page, 'stop-listening', 'mode'); await lacks(page, 'bars'); assert('the listening ring', ['listening', 'hearing'].includes(await el(page, 'ring').getAttribute('data-ring'))) },
    },
    {
      name: 'panel-voice-failed', state: agentState(), streaming: true, view0: 'pill', ...WAYS, routes: speechPosts,
      act: async (page, ctl) => { await listen(page); await sttOpened(page, ctl); ctl.hear('error', { code: 'stt_session_failed', message: 'session failed' }); await el(page, 'voice-retry').waitFor({ timeout: 10_000 }) },
      check: page => shows(page, 'voice-retry', 'type-instead', 'voice-error'),
    },
    { name: 'panel-approval', state: RUNNING, running: true, rows: [REQUEST, LAUNCHED, READ, TYPE_CARD], ...WAYS, view0: 'island', check: async page => { await shows(page, 'stop', 'deny', 'allow'); await lacks(page, 'hide') } },
    { name: 'panel-helper-card', state: RUNNING, running: true, rows: [REQUEST, LAUNCHED, SPAWN_CARD], ...WAYS, view0: 'island', check: page => shows(page, 'stop', 'deny', 'allow') },
    { name: 'panel-deny-override', state: RUNNING, running: true, rows: OVERRIDE_ROWS, ...WAYS, view0: 'island', check: page => shows(page, 'stop', 'deny') },
    {
      name: 'panel-question', state: RUNNING, running: true, rows: [REQUEST, LAUNCHED, READ], questions: [QUESTION], ...WAYS, view0: 'island', act: showQuestion,
      check: async page => { await shows(page, 'stop'); assert('Submit in view', await page.getByTestId('compact-question-submit').isVisible()) },
    },
    { name: 'panel-permissions', state: agentState(), input: 'typing', view0: 'pill', bridge: { ...WAYS.bridge, grants: { accessibility: 'missing', screen_recording: 'granted' } }, act: page => page.getByTestId('permissions-allow-accessibility').waitFor({ timeout: 10_000 }), check: page => shows(page, 'field') },
    { name: 'panel-permissions-read-error', state: agentState(), input: 'typing', view0: 'pill', bridge: { ...WAYS.bridge, grantsFail: true }, act: page => page.getByTestId('permissions-retry').waitFor({ timeout: 10_000 }), check: page => shows(page, 'field') },
    { name: 'panel-voice-off-link', state: agentState(), voice: false, view0: 'pill', ...WAYS, act: async page => { await press(page); await el(page, 'voice-settings').waitFor({ timeout: 10_000 }) }, check: page => text(page, 'voice-settings', 'Set up voice input in Settings') },
    {
      name: 'panel-voice-refused', state: agentState(), view0: 'pill', ...WAYS,
      stt: { available: false, code: 'stt_provider_unavailable', provider: 'acme', providers: [{ name: 'acme', label: 'Acme Cloud', builtin: false, available: false, reason: 'Not signed in to Acme.', action: { kind: 'login', label: 'Acme account' }, error: false }] },
      act: async page => { await press(page); await el(page, 'voice-refused').waitFor({ timeout: 10_000 }) },
      check: page => text(page, 'voice-refused', 'Not signed in to Acme. Sign in with your Acme account to use it.'),
    },
    {
      name: 'panel-state-error', state: agentState(), ...WAYS,
      routes: (path, route) => (path === '/api/computer-use/desktop-agent' ? json(route, { error: 'down' }, 500).then(() => true) : false),
      act: page => el(page, 'state-error').waitFor({ timeout: 20_000 }),
      check: async page => assert('no hand-off', !(await el(page, 'state-error').innerText()).includes('Ask the agent')),
    },
    refused('panel-not-taken-paused', 'paused', 'Resume the crew in Kiro Crew, then send again.'),
    refused('panel-not-taken-stopping', 'stopping', 'Wait a moment, then send again.', async (page, ctl) => {
      for (let tries = 0; tries < 10 && !(await el(page, 'stop').count()); tries += 1) {
        ctl.setState(agentState({ state: 'stopped', reason: 'person', target_app: 'Notes', helpers: true }))
        await page.waitForTimeout(500)
      }
    }),
    {
      name: 'panel-hide-tip', state: agentState(), input: 'typing', ...quiet, view0: 'orb', keepPointer: true,
      act: async page => {
        await over(page)
        await viewIs(page, 'pill')
        const before = await el(page, 'hide').boundingBox()
        await el(page, 'hide').hover()
        await el(page, 'hide-tip').waitFor({ timeout: 5_000 })
        await page.waitForTimeout(600)
        const after = await el(page, 'hide').boundingBox()
        assert('the cross stays where it was', after.x === before.x && Math.abs(after.y - before.y) < 0.6, JSON.stringify({ before, after }))
      },
      check: page => text(page, 'hide-tip', 'Hide. Open it again with Alt+Space.'),
    },
    {
      name: 'panel-hide-tip-run', ...running, view0: 'mark', keepPointer: true,
      act: async page => { await over(page); await viewIs(page, 'island'); await el(page, 'hide').hover(); await el(page, 'hide-tip').waitFor({ timeout: 5_000 }); await page.waitForTimeout(600) },
      check: page => text(page, 'hide-tip', 'Hide. The run goes on. Open it again from the menu bar.'),
    },
    ...[false, true].map(reducedMotion => ({
      // Each frame as the pill comes, holds more, holds less and goes: the icon and the
      // pill's left edge stay, and what shows is inside the size the window was told.
      name: `check-nothing-moves${reducedMotion ? '-reduced' : ''}`, shot: false, once: true, ...running, running: false, reducedMotion, view0: 'mark',
      act: async (page, ctl) => {
        await page.evaluate(() => {
          window.__frames = []
          const read = () => {
            const box = sel => { const r = document.querySelector(sel).getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(n => Math.round(n * 10) / 10) }
            const size = window.__desktopAgentFixture.sizes
            window.__frames.push({ icon: box('[data-desktop-agent-icon]').join(), pill: box('[data-desktop-agent-surface]'), room: size.slice(-2).reduce((a, b) => ({ width: Math.max(a.width, b.width), height: Math.max(a.height, b.height) })), moving: document.querySelector('[data-desktop-agent-surface]').dataset.morphing })
            requestAnimationFrame(read)
          }
          read()
        })
        for (let round = 0; round < 2; round += 1) {
          await over(page); await viewIs(page, 'island'); await page.waitForTimeout(500)
          await page.mouse.move(120 - WAY / 2, ICON / 2); await page.waitForTimeout(150)
          await page.mouse.move(120 + 60, ICON / 2); await page.waitForTimeout(600)
          await viewIs(page, 'island')
          await page.mouse.move(540, 390); await viewIs(page, 'mark'); await page.waitForTimeout(500)
        }
        ctl.history([...ROWS, DONE_REPLY])
        ctl.push('chat_message', onSlot(DONE_REPLY))
        ctl.push('chat_done', { slot: SLOT, ts: stamp })
        await endRun(page, ctl, agentState(ended('done')), 'done')
        await viewIs(page, 'orb')
        await over(page); await viewIs(page, 'island'); await page.waitForTimeout(600)
        const frames = await page.evaluate(() => window.__frames)
        const icons = new Set(frames.map(f => f.icon))
        assert('the icon never moves', icons.size === 1, [...icons].join(' | '))
        const edges = new Set(frames.map(f => f.pill[0]))
        assert('nor does the pill\'s left edge', edges.size === 1, [...edges].join())
        const cut = frames.find(f => f.pill[0] + f.pill[2] > f.room.width + 1 || f.pill[1] + f.pill[3] > f.room.height + 1)
        assert('nothing is drawn past the window', !cut, JSON.stringify(cut))
        const moved = frames.filter(f => f.moving === 'true').length
        assert(reducedMotion ? 'with reduced motion no size is on its way' : 'the pill moves to its size', reducedMotion ? moved === 0 : moved > 0, String(moved))
        console.log(`check-nothing-moves${reducedMotion ? '-reduced' : ''}`, `${frames.length} frames, ${moved} moving`)
      },
    })),
    {
      // A display with 252 and with 176 pt right of the icon, as a small one at a large zoom:
      // each face keeps to them, its buttons whole, and the icon stays.
      name: 'check-little-room', shot: false, once: true, ...running, view0: 'mark',
      act: async (page, ctl) => {
        for (const room of [252, 176]) {
          await page.evaluate(w => { Object.defineProperty(screen, 'availWidth', { configurable: true, get: () => 120 + w }); dispatchEvent(new Event('resize')) }, room)
          const whole = async name => {
            // Back on the icon: a card that went can have left the pointer beside the pill.
            await over(page)
            await page.waitForTimeout(700)
            // A busy machine takes longer for the move.
            await page.waitForFunction(() => { const pill = document.querySelector('[data-desktop-agent-surface]'); return pill.dataset.morphing === 'false' && pill.dataset.face !== 'mark' && !document.querySelector('[data-testid="desktop-agent-leaving"]').childElementCount }, null, { timeout: 10_000 })
            await page.waitForTimeout(100)
            await assertPanel(page, assert, `${name} in ${room}`)
            const seen = await page.evaluate(() => {
              const pill = document.querySelector('[data-desktop-agent-surface]').getBoundingClientRect()
              const past = [...document.querySelectorAll('[data-desktop-agent-surface] button')].filter(b => !b.closest('[inert]') && b.getBoundingClientRect().right > pill.right + 0.5).map(b => b.dataset.testid)
              return { width: pill.width, past }
            })
            assert(`${name} in ${room}: no wider than its room, nothing past it`, seen.width <= room + 0.5 && !seen.past.length, JSON.stringify(seen))
          }
          const card = { ...TYPE_CARD, meta: { ...TYPE_CARD.meta, approval_id: `ap-${room}`, mid: `mid-${room}` } }
          await over(page); await viewIs(page, 'island'); await whole('the run')
          ctl.push('chat_message', onSlot(card)); await el(page, 'approval').waitFor({ timeout: 10_000 }); await whole('the card')
          ctl.push('approval_resolved', { id: card.meta.approval_id, slot: SLOT, decision: 'approved' })
          await page.waitForFunction(() => !document.querySelector('[data-testid="desktop-agent-approval"]'), null, { timeout: 10_000 })
          const rule = { ...OVERRIDE_ROWS.at(-1), meta: { ...OVERRIDE_ROWS.at(-1).meta, approval_id: `rule-${room}`, mid: `mid-rule-${room}` } }
          ctl.push('chat_message', onSlot(rule)); await el(page, 'approval').waitFor({ timeout: 10_000 }); await whole('the rule')
          // Real clicks: what cannot be hit fails here.
          await page.getByTestId('deny-override-trigger').click({ timeout: 5_000 })
          await page.getByTestId('deny-override-session').click({ trial: true, timeout: 5_000 })
          await whole('the scopes')
          ctl.push('approval_resolved', { id: rule.meta.approval_id, slot: SLOT, decision: 'rejected' })
          await page.waitForFunction(() => !document.querySelector('[data-testid="desktop-agent-approval"]'), null, { timeout: 10_000 })
          ctl.push('question_card', { ...QUESTION, ask_id: `ask-${room}` }); await page.getByTestId('compact-question-card').waitFor({ timeout: 10_000 }); await whole('the question')
          await page.getByTestId('compact-question-choice').last().click({ timeout: 5_000 })
          await page.getByTestId('compact-question-dismiss').click({ timeout: 5_000 })
          await page.waitForFunction(() => !document.querySelector('[data-testid="compact-question-card"]'), null, { timeout: 10_000 })
          await page.mouse.move(540, 390); await viewIs(page, 'mark')
        }
      },
    },
    earlyEnter(),
    {
      // Every language: the run's row and the field's row stand whole inside the widest pill.
      name: 'check-languages', shot: false, once: true, ...running, view0: 'mark',
      act: async page => {
        const got = []
        for (const lang of LANGS) {
          await page.mouse.move(540, 390)
          await speakIn(page, lang)
          await viewIs(page, 'mark')
          await page.waitForTimeout(500)
          await assertPanel(page, assert, `${lang} the line`)
          await over(page)
          await viewIs(page, 'island')
          await page.waitForTimeout(500)
          await assertPanel(page, assert, `${lang} the run`)
          const row = await el(page, 'run-row').evaluate(r => ({ width: r.clientWidth, height: r.clientHeight, past: r.scrollWidth, words: r.querySelector('[data-testid="desktop-agent-now"]').getBoundingClientRect().width, cut: (w => w.scrollWidth > w.clientWidth)(r.querySelector('[data-testid="desktop-agent-now"] span')) }))
          assert(`${lang}: Stop, words, Pause and Hide, whole, in one row or two`, row.past <= row.width && !row.cut, JSON.stringify(row))
          got.push(`${lang} ${row.width}x${row.height}`)
        }
        console.log('check-languages', got.join(', '))
      },
    },
    noiseThenReply(),
  ]
}
