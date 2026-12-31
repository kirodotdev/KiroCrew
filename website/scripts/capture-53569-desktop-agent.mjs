/**
 * Screenshot harness for #53569: the macOS desktop agent's panel and its setup.
 *
 * The panel (`/desktop-agent`) on its transparent window, in light and dark, shot
 * at the size the window takes (the frame the page reports through
 * `setPanelSize`) over a desktop backdrop, once the surface has reached that
 * size: the typing face in typing and in voice mode, the typing face with the
 * Permissions card under the field while a grant is missing, listening, a run's
 * one-row face (the orb with its ring, Stop in the slot beside it, the newest
 * step's words), that face paused, the opened run with its steps, an approval and
 * a question that open it, that question locked from the person's
 * Stop while the stop is on its way, a security-rule override card, a streamed
 * reply, a run whose sub-agents work on after the chat's own turn and one ended because
 * nobody could tell whether they did, the opened run's head row once the run is over (with New), the face a
 * run ends with (done with its reply, stopped, not done with a refused step), the
 * voice setup link, each error line the panel shows, and the Permissions card's
 * failed read with Retry. A reply read aloud shows Stop reading in the slot and
 * the words Reading aloud (`panel-speaking`), and the opened run over a session
 * keeps words heard as one Send control under its head row (`panel-island-heard`).
 * After them, the orb's frames (`lib/desktop-agent-orb-scenes.mjs`): the orb the
 * panel rests as, the icon in each state with nobody there, a run's face under a hover, its Tab
 * order with keys alone, Sending, Voice failed, an approval in its first 0.5 s,
 * and the compact question card's variants. Then the voice faces and what the
 * keys, the pointer and the scroll do as a face changes
 * (`lib/desktop-agent-voice-scenes.mjs`), and every card at its longest
 * (`lib/desktop-agent-reach-scenes.mjs`) and under a second click
 * (`lib/desktop-agent-arm-scenes.mjs`). `DA_SCENES=<name>,<name>` shoots only
 * those panel frames. Then, in light and dark, Settings > Shortcuts with the Ask
 * Kiro Crew row and the setup card under Settings > Computer Use: Turn on, the
 * shortcut step Off and on with Turn on shortcut, the Allow and Click Allow again
 * microphone states, the Permissions card (Allow on each grant, then Allowed; the
 * info tip on a grant's name; its failed read with Retry; Screen Recording
 * keeping Allowed beside Restart Kiro Crew, with its restart line, and that
 * restart refused, with its error line; a row after a refused ask, offering Open
 * System Settings with its answer line), a refused shortcut, the screenshots
 * switch with its tip, and its notices.
 * Then the permission guide (`/desktop-agent/guide?grant=<word>`) on its own, in
 * light and dark, at its window's size over the backdrop, as the guide window
 * shows it: for each grant, the heading naming the grant, the tile with its icon
 * and the caption saying to turn on its switch in the list above, or to drag it
 * in when the list does not show it, and the close button
 * (`permission-guide-<grant>-<theme>.png`); and a failed tile read, with its
 * error line, Ask the agent in the neutral link colour and Retry
 * (`permission-guide-error-<theme>.png`).
 * Last, the videos: one run on the one surface (`island-transitions.webm`, and
 * `.mp4` when ffmpeg is on PATH or at `FFMPEG`): the typing face, a send that
 * closes it to the run's face, that face opened to the run and closed again, an
 * approval that opens under the pointer, the face the finished run leaves, and
 * the icon it rests as once the pointer left; a
 * hands-free session (`hands-free-panel`): the shortcut opens listening, the
 * words heard fill the field, the utterance that names the agent goes as a
 * request, the run answers, the session listens on, and two Escapes close it;
 * and the rest orb's (`rest-orb`, `lib/desktop-agent-rest-video.mjs`).
 * and the pointer on the button that hides it (`rest-orb-hover`,
 * `lib/desktop-agent-hide-scenes.mjs`). `DA_ONLY=hands-free`, `DA_ONLY=rest-orb` or
 * `DA_ONLY=rest-orb-hover` records only that one.
 *
 * Runs the REAL built SPA (website/dist) on loopback with every /api/** call and
 * the desktop app's bridge (`window.desktopAgentAPI`) answered from fixtures: no
 * gateway. Each frame asserts what its name says, so a wrong frame fails the run.
 *
 * Usage: npm run build && node scripts/capture-53569-desktop-agent.mjs [outDir]
 */
import { chromium } from 'playwright'
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { serveDist } from './lib/serve-dist.mjs'
import { json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'
import { orbScenes, pausedWordsFit } from './lib/desktop-agent-orb-scenes.mjs'
import { hideScenes, hideVideos } from './lib/desktop-agent-hide-scenes.mjs'
import { armScenes } from './lib/desktop-agent-arm-scenes.mjs'
import { holdPresses, pressScenes } from './lib/desktop-agent-press-scenes.mjs'
import { reachScenes } from './lib/desktop-agent-reach-scenes.mjs'
import { stopsScenes } from './lib/desktop-agent-stops-scenes.mjs'
import { voiceScenes, wavBase64 } from './lib/desktop-agent-voice-scenes.mjs'
import { restOrbVideos } from './lib/desktop-agent-rest-video.mjs'
import { assertFrame, assertFramesFollow, freeze, freezeAt, textLines, thaw, watchFrames } from './lib/desktop-agent-frame-probe.mjs'

const OUT = process.argv[2] || '/tmp/da-r5-shots'
mkdirSync(OUT, { recursive: true })

const SLOT = 'desktop-1'
/** The shell's size clamp (`panel-window.js` `clampPanelSize`): the 36x36 orb
 *  is the least the window takes, 340x360 the most. */
const WINDOW_MIN = { width: 36, height: 36 }
const WINDOW_MAX = { width: 340, height: 360 }
/** One row of any face: as tall as the orb. */
const ROW_HEIGHT = WINDOW_MIN.height
/** Room around the panel's largest size, for the backdrop. */
const PANEL = { width: 560, height: 400 }
const SETTINGS = { width: 1280, height: 900 }
/** The desktop the transparent window floats over in each theme. */
const BACKDROP = {
  light: 'linear-gradient(135deg, #c8d5e4 0%, #e8e1d6 100%)',
  dark: 'linear-gradient(135deg, #1c2633 0%, #2b2431 100%)',
}
/** Backdrop shown beside and under the window in each shot. */
const PAD = 24
/** The permission guide window's own size, read from main's placement rules. */
const { GUIDE_SIZE } = createRequire(import.meta.url)('../electron/runtime/permission-guide/placement.js')
/** The icon the app ships: the tile's icon when main reads no thumbnail. */
const SHIPPED_ICON = `data:image/png;base64,${readFileSync(new URL('../electron/icon.png', import.meta.url)).toString('base64')}`
const stamp = new Date().toISOString()
const epoch = Math.floor(Date.now() / 1000)

const chatRow = {
  key: SLOT, title: 'Desktop agent', running: false, messages: 0, agent: 'kirocrew',
  modified: epoch, last_ts: stamp, folder_id: '', last_message: '', source_links: [], source_links_total: 0,
}

/** `GET /api/computer-use/desktop-agent`, as `readDesktopAgentState` reads it. */
const agentState = (run = {}, more = {}) => ({
  available: true, reason: '', screenshots: false, speak_replies: false, preview: true,
  slot: SLOT, session_key: 'session-1',
  run: { state: 'idle', reason: '', target_app: '', ...run },
  ...more,
})
const RUNNING = agentState({ state: 'running', target_app: 'Notes' })

const asked = text => ({ role: 'user', content: text, cls: 'msg msg-u', ts: stamp })
const call = (id, tool, input, done) => ({
  role: 'tool', content: `Tool: ${tool}`, cls: 'msg msg-t', ts: stamp,
  meta: { tool_name: tool, tool_call_id: id, input, ...(done ? { done: true, status: 'completed' } : {}) },
})
const said = text => ({ role: 'assistant', content: text, cls: 'msg msg-a', ts: stamp })

const REQUEST = asked('Add milk to my groceries note')
const LAUNCHED = call('c1', 'computer_launch_app', { app: 'Notes' }, true)
const READ = call('c2', 'computer_get_state', { app: 'Notes' }, true)
const CLICKING = call('c3', 'computer_click', { app: 'Notes', element: 12 }, false)
const CLICKED = { ...CLICKING, meta: { ...CLICKING.meta, done: true, status: 'completed' } }
const TYPED = call('c4', 'computer_type_text', { app: 'Notes', text: 'milk' }, true)
const ENTER = call('c5', 'computer_press_key', { app: 'Notes', key: 'Return' }, true)
const HELPERS_REPLY = said('I gave the two notes to two helpers. They are at it now.')
const DONE_REPLY = said('I added **milk** to your Groceries note, under the eggs.')
/** Six clicks in a row in Notes, each returned: one row with a count. */
const SIX_CLICKS = [6, 7, 8, 9, 10, 11].map(n => call(`c${n}`, 'computer_click', { app: 'Notes', element: n }, true))
const TYPING = call('c12', 'computer_type_text', { app: 'Notes', text: 'milk' }, false)

const permission = (id, content, meta = {}) => ({
  role: 'permission', content, cls: 'msg msg-p', ts: stamp, meta: { approval_id: id, mid: `mid-${id}`, ...meta },
})
/** A click the person denied, then a typed step whose call failed. */
const REFUSED_ROWS = [
  REQUEST, LAUNCHED,
  permission('ap-3', 'Tool: Click in Notes', { tool_name: 'computer_click', tool_call_id: 'c3', resolved: 'rejected' }),
  CLICKED,
  { ...TYPED, meta: { ...TYPED.meta, output: 'Error: Notes is not responding.' } },
]
const TYPE_CARD = permission('ap-1', 'Tool: Type text in Notes', { tool_name: 'computer_type_text', input: { app: 'Notes', text: 'milk' } })
/** A helper that waits for the person's yes, as the gateway words it. */
const SPAWN_CARD = permission('spawn:a1', '[subagent] spawn_run(Use the computer_get_state tool to read Notes, then put the open tasks into … [+212 characters not shown])', { registry: 'coordinator', source: 'subagent', approval_target: { origin: 'coordinator', id: 'spawn:a1' } })
/** A run whose next step a security rule refused, and its override card. */
const OVERRIDE_ROWS = [asked('Let everyone write to the shared folder'), call('c1', 'computer_launch_app', { app: 'Terminal' }, true),
  permission('ap-2', 'Tool: chmod -R 777 ~/Shared', {
    deny_override_rule: 'local-destructive-chmod-777', deny_override_family: 'permissions',
    deny_override_detail: 'Makes every file in the folder writable by anyone.', deny_override_command: 'chmod -R 777 ~/Shared',
  })]

const QUESTION = {
  slot: SLOT, ask_id: 'ask-1',
  questions: [{
    question: 'Which note should I add it to?', header: 'Note',
    options: [{ label: 'Groceries' }, { label: 'Weekend list' }],
  }],
}

/** `GET /api/config/stt`: voice on or off, and streaming, which a hands-free
 *  session needs. */
const voiceConfig = (on, streaming = false) => ({ enabled: on, available: true, provider: 'local', dictation_panel: false, streaming })

/** The desktop app's bridge, as the panel window's preload exposes it. */
function installBridge(page, bridge) {
  return page.addInitScript(cfg => {
    const presses = []
    const sizes = []
    const summons = []
    window.__desktopAgentFixture = { presses, summons, sizes, hidden: 0, reports: [], passes: [] }
    window.desktopAgentAPI = {
      // This shell keeps the panel's top-left corner, as preload.js says.
      pinsPanelOrigin: true,
      getConfig: async () => cfg.config,
      setConfig: async () => cfg.setConfigAnswer,
      onShortcut: cb => { presses.push(cb); return () => {} },
      onSummon: cb => { summons.push(cb); return () => {} },
      // The shell answers true once it took the panel's state, as `invoke` does; each report is kept.
      reportState: async report => { window.__desktopAgentFixture.reports.push(report); return true },
      hidePanel: () => { window.__desktopAgentFixture.hidden += 1 },
      // Clicks go to what lies under the window, or to it: each change is kept.
      passClicks: on => { window.__desktopAgentFixture.passes.push(on) },
      // The shell answers once the window has the size, as `invoke` does.
      setPanelSize: async size => {
        sizes.push(size)
        // A window that has not made room yet (`check-press-through-the-copy`).
        return window.__desktopAgentFixture.holdsSize ? new Promise(() => {}) : true
      },
      getMicStatus: async () => cfg.mic,
      askMic: async () => cfg.askMic,
      onShellStop: () => () => {}, onStopOtherVoice: () => () => {}, claimMic: () => {},
    }
    // The permissions card's readings and asks, as the shell's grant bridge answers them.
    window.computerUseGrantAPI = {
      ask: async () => cfg.askAnswer || 'asked',
      // A refused read rejects, as `invoke` does with no handler.
      state: async () => {
        if (cfg.grantsFail) throw new Error('No handler registered for computer-use:grant-state')
        return cfg.grants
      },
      onChanged: () => () => {},
    }
    // The app's quit and reopen, as the shell's update bridge answers it, for a
    // frame that presses Restart.
    if (cfg.relaunchAnswer) window.updateAPI = { relaunch: async () => cfg.relaunchAnswer }
  }, bridge)
}

/** Both grants allowed: the panel scenes show the states they exist for, not the card. */
const GRANTED = { accessibility: 'granted', screen_recording: 'granted' }
/** Neither grant allowed: the Settings card's first run. */
const MISSING = { accessibility: 'missing', screen_recording: 'missing' }

const BRIDGE = {
  config: { enabled: false, hotkey: '', suggested: 'Alt+Space', offered: true },
  setConfigAnswer: { ok: true, error: '' },
  mic: 'granted',
  askMic: { granted: true, error: '' },
  grants: GRANTED,
}

function assert(label, ok, detail = '') {
  if (!ok) throw new Error(`${label}${detail ? `: ${detail}` : ''}`)
}

const results = []

/** The window's own rectangle (the frame the page reports) with the backdrop
 *  beside and under it; the window's top edge is the shot's top edge. */
async function snapPanel(page, name, theme) {
  const box = await page.getByTestId('desktop-agent-frame').boundingBox()
  const x = Math.max(0, Math.floor(box.x) - PAD)
  const width = Math.min(PANEL.width - x, Math.ceil(box.width) + PAD * 2)
  const height = Math.min(PANEL.height, Math.ceil(box.height) + PAD)
  const file = `${OUT}/${name}-${theme}.png`
  await page.screenshot({ path: file, clip: { x, y: 0, width, height } })
  results.push(file)
}

/** The size the page last reported is the frame's, rounded up. */
async function assertReportedSize(page) {
  const box = await page.getByTestId('desktop-agent-frame').boundingBox()
  const sizes = await page.evaluate(() => window.__desktopAgentFixture.sizes)
  const last = sizes.at(-1)
  const want = { width: Math.ceil(box.width), height: Math.ceil(box.height) }
  assert('the window takes the frame\'s size', last && last.width === want.width && last.height === want.height, JSON.stringify({ last, want }))
  // The shell clamps a smaller face up to WINDOW_MIN and keeps the window's
  // top-left corner; nothing may need more than the window's largest size.
  assert('fits the window\'s largest size', want.width <= WINDOW_MAX.width && want.height <= WINDOW_MAX.height, JSON.stringify(want))
}

/** The surface has reached the size its face asks for and the face it left
 *  has faded out. */
async function surfaceSettled(page) {
  await page.locator('[data-desktop-agent-surface][data-morphing="false"]').waitFor({ timeout: 10_000 })
  await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-leaving"]')?.childElementCount === 0, null, { timeout: 10_000 })
}

/** The desktop a transparent window floats over, painted under its page. */
function paintBackdrop(page, theme) {
  return page.addInitScript(bg => {
    addEventListener('DOMContentLoaded', () => {
      const style = document.createElement('style')
      style.textContent = `html, html body { background: ${bg} !important; min-height: 100vh; }`
      document.head.appendChild(style)
    })
  }, BACKDROP[theme])
}

/** A pointer that rests on the panel, so it shows its faces: these frames are of
 *  the faces, and with nobody there the panel is the icon alone. One that goes
 *  off the panel for the shot leaves the face up; `leave` ends it. */
function attend(page) {
  return page.addInitScript(() => {
    const frame = () => document.querySelector('[data-testid="desktop-agent-frame"]')
    window.__attends = true
    addEventListener('pointerout', e => { if (window.__attends && frame()?.contains(e.target) && !frame().contains(e.relatedTarget)) e.stopImmediatePropagation() }, true)
    let at = { clientX: 0, clientY: 0 }
    addEventListener('mousemove', e => { at = { clientX: e.clientX, clientY: e.clientY } }, true)
    setInterval(() => { if (window.__attends) frame()?.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerType: 'mouse', ...at })) }, 50)
  })
}
/** That pointer goes, and the keys with it: the panel is the icon. */
async function leave(page) {
  await page.evaluate(() => { window.__attends = false })
  await page.mouse.move(PANEL.width - 1, PANEL.height - 1)
  await page.evaluate(() => {
    document.activeElement?.blur()
    dispatchEvent(new Event('blur'))
    document.querySelector('[data-testid="desktop-agent-frame"]').dispatchEvent(new PointerEvent('pointerout', { bubbles: true, relatedTarget: document.body }))
  })
  await viewIs(page, 'orb')
}
const comeBack = page => page.evaluate(() => { window.__attends = true })
/** A press on the icon asks for the field, which a warning shows by itself. */
async function openField(page) {
  await page.locator('[data-testid="desktop-agent-panel"][data-ready="true"], [data-testid="desktop-agent-state-error"]').first().waitFor({ timeout: 20_000 })
  await page.waitForTimeout(300)
  await page.evaluate(() => document.querySelector('[data-view="orb"] [data-testid="desktop-agent-orb"]')?.click())
  await viewIs(page, 'pill')
}
/** The newest step's words, as the page says them on every face. */
const stepSaid = (page, text = '') => page.waitForFunction(want => { const said = document.querySelector('[data-testid="desktop-agent-step-said"]')?.textContent; return said && said.includes(want) }, text, { timeout: 10_000 })

/**
 * The panel page for *scene*. `routes` answers paths beyond the boot set
 * first. `ctl.setState` answers the State with *next* from now on and pushes
 * it on the socket, as the gateway does; `ctl.push` sends any socket frame,
 * and `ctl.history` is the chat's rows (and any other field) a later read of it answers.
 * `unattended` leaves the panel to a scene that shows it with nobody there.
 * `ctl.stt` holds the speech streams the panel opened (`/api/ws/stt`), each
 * told `ready` as it opens; `ctl.hear` sends a frame on the newest.
 */
async function openPanel(context, base, theme, scene) {
  const page = await context.newPage()
  holdPresses(page)
  logPageProblems(page)
  const sockets = []
  const stt = []
  let current = scene.state
  const detail = { reads: 0, running: !!scene.running, has_more: false, total: (scene.rows || []).length, queue: [], messages: scene.rows || [] }
  await installBridge(page, { ...BRIDGE, ...scene.bridge })
  await stubDashboardApi(page, {
    slots: [chatRow], theme,
    onWebSocket: ws => {
      if (!new URL(ws.url()).pathname.startsWith('/api/ws/stt')) {
        sockets.push(ws)
        return
      }
      stt.push(ws)
      ws.send(JSON.stringify({ type: 'ready' }))
    },
    localStorageEntries: { 'mc-privacy-notice-v1': '1', 'mc-preview-ask-kiro-crew': '1', 'mc-desktop-agent-input': scene.input || 'voice', ...(scene.lang ? { 'mc-lang': scene.lang } : {}) },
    extra: async (path, route) => {
      const method = route.request().method()
      if (scene.routes && (await scene.routes(path, route, method))) return true
      if (path === '/api/computer-use/desktop-agent') return json(route, current), true
      if (path.startsWith('/api/computer-use/desktop-agent/')) return json(route, path.endsWith('/panel-input') ? { ok: true } : current), true
      if (path === `/api/chat/slots/${SLOT}`) return detail.reads += 1, json(route, detail), true
      if (path === '/api/ask-question/pending') return json(route, scene.questions || []), true
      if (path === '/api/config/stt') return json(route, { ...voiceConfig(scene.voice !== false, scene.streaming === true), ...scene.stt }), true
      return false
    },
  })
  await Promise.all([paintBackdrop(page, theme), scene.reducedMotion && page.emulateMedia({ reducedMotion: 'reduce' })])
  const ctl = {
    sockets,
    stt,
    hear: (type, data = {}) => stt.at(-1)?.send(JSON.stringify({ type, ...data })),
    setState: next => {
      current = next
      for (const ws of sockets) ws.send(JSON.stringify({ type: 'desktop_agent_state', data: next }))
    },
    push: (type, data) => {
      for (const ws of sockets) ws.send(JSON.stringify({ type, data }))
    },
    reads: () => detail.reads,
    history: (rows, more = {}) => {
      detail.messages = rows
      detail.total = rows.length
      Object.assign(detail, more)
    },
  }
  if (!scene.unattended) await attend(page)
  await page.goto(`${base}/desktop-agent`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('desktop-agent-panel').waitFor({ timeout: 20_000 })
  if (scene.view0 === 'pill') await openField(page)
  if (scene.view0) await viewIs(page, scene.view0)
  return { page, ctl }
}

/**
 * One panel frame: `act` drives the page into the state, `check` asserts it
 * once the surface has settled, before the shot. A `moment` frame is a state
 * that lasts a moment: its page runs on a clock of its own, held still
 * (`freeze`, or `freezeAt` with `at` and `face`) so `moment` reads it, the frame
 * is checked and the shot shows it at the same instant; `check` gets what it
 * read. `keepPointer` leaves the pointer where `act` put it. `after` drives
 * the page on once the shot is taken; a scene with `shot: false` is its `act`
 * alone, with its asserts, and with `once` it runs in light alone.
 */
async function panelFrame(context, base, theme, scene) {
  if (scene.once && theme !== 'light') return
  const own = scene.moment || scene.clock ? await context.browser().newContext({ viewport: PANEL, deviceScaleFactor: 2, permissions: ['microphone'] }) : null
  await own?.clock.install()
  const { page, ctl } = await openPanel(own ?? context, base, theme, scene)
  if (scene.act) await scene.act(page, ctl)
  if (scene.shot === false) {
    await (own ?? page).close()
    console.log('checked', scene.name, theme)
    return
  }
  if (scene.moment) {
    await (scene.at ? freezeAt(page, scene.at, scene.face) : freeze(page))
    const seen = await scene.moment(page)
    await assertFrame(page, assert, scene.name)
    await snapPanel(page, scene.name, theme)
    await thaw(page)
    await scene.check(page, seen)
    await assertReportedSize(page)
    await own.close()
    return
  }
  await surfaceSettled(page)
  await page.waitForTimeout(200)
  await scene.check(page)
  await assertFrame(page, assert, scene.name)
  await assertReportedSize(page)
  // The pointer goes off the panel, so no tooltip covers it.
  if (!scene.keepPointer) await page.mouse.move(0, PANEL.height - 1)
  await snapPanel(page, scene.name, theme)
  if (scene.after) await scene.after(page)
  await page.close()
}

const panelOf = page => page.getByTestId('desktop-agent-panel')
/** The shortcut opens listening. A press before the voice setting is read only
 *  reads it; the next press records, as in the app. */
async function listen(page) {
  const listening = page.getByTestId('desktop-agent-status').getByText('Listening')
  for (let press = 0; press < 3 && !(await listening.isVisible()); press += 1) {
    await page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
    await listening.waitFor({ timeout: 3_000 }).catch(() => {})
  }
  await listening.waitFor({ timeout: 1_000 })
}
/** The speech stream opens once the microphone is the capture's. */
async function sttOpened(page, ctl) {
  for (let waited = 0; ctl.stt.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
  assert('a speech stream', ctl.stt.length > 0)
  // No recognizer has words the moment its stream opens: the page takes it up first.
  await page.waitForTimeout(300)
}
async function viewIs(page, view) {
  await page.locator(`[data-testid="desktop-agent-panel"][data-view="${view}"]`).waitFor({ timeout: 10_000 })
}
async function openIsland(page) {
  // In a session the ghost is no button: the face's own key opens the run.
  const orb = page.getByTestId('desktop-agent-mark')
  if (await orb.count()) await orb.click()
  else await page.keyboard.press('ArrowDown')
  await viewIs(page, 'island')
  await page.getByTestId('desktop-agent-step').first().waitFor({ timeout: 10_000 })
}
/** The gateway sends the question card, and the panel shows it. */
async function showQuestion(page, ctl) {
  ctl.push('question_card', QUESTION)
  await page.getByTestId('desktop-agent-question').getByText('Which note should I add it to?').waitFor({ timeout: 5_000 })
}
/** Ends the live run with *next* and waits for the face, or the icon's mark, it leaves. The State
 *  goes again each second until that face shows: a push made before the
 *  page's socket opened reaches no one. The chat's rows are in first: a run
 *  that ends before the page has any step of it leaves no face. */
async function endRun(page, ctl, next, ending) {
  for (let waited = 0; ctl.reads() === 0 && waited < 20_000; waited += 100) await page.waitForTimeout(100)
  await page.waitForTimeout(400)
  const face = page.locator(`[data-testid="desktop-agent-mark-face"][data-ending="${ending}"], [data-testid="desktop-agent-icon-mark"][data-mark="${ending.replace('-', '')}"]`)
  for (let tries = 0; tries < 10; tries += 1) {
    ctl.setState(next)
    if (await face.waitFor({ timeout: 1_000 }).then(() => true, () => false)) return
  }
  await face.waitFor({ timeout: 1_000 })
}
const marks = page => page.getByTestId('desktop-agent-step').evaluateAll(rows => rows.map(r => r.getAttribute('data-mark')))
const chipText = page => page.getByTestId('desktop-agent-chip').innerText()
/** The run's status line, which a screen reader hears. */
const statusOf = page => page.getByTestId('desktop-agent-status').innerText()
const captionText = page => page.getByTestId('desktop-agent-caption').innerText()
const ghostMoodOf = page => page.getByTestId('desktop-agent-ghost').getAttribute('data-mood')
/** Each step's words start at the same edge, whichever glyph stands before them. */
async function assertLabelsAligned(page) {
  const lefts = await page.getByTestId('desktop-agent-step').evaluateAll(rows => rows.map(r => Math.round(r.querySelector('[data-testid="desktop-agent-step-glyph"]').nextElementSibling.getBoundingClientRect().left)))
  assert('step words line up', new Set(lefts).size === 1, lefts.join())
}
/** Allow ends at the face's right edge, less the card's 8 pt padding, however wide the face. */
async function assertAnswersAtRightEnd(page) {
  const [allow, face] = await Promise.all(['desktop-agent-allow', 'desktop-agent-island'].map(id => page.getByTestId(id).boundingBox()))
  const gap = face.x + face.width - (allow.x + allow.width)
  assert('Allow at the face\'s right end', gap >= 0 && gap <= 9, JSON.stringify({ gap, face, allow }))
}
/** Stop is the danger-edged button, never a tinted glyph. */
async function assertDangerStop(page) {
  const stop = page.getByTestId('desktop-agent-stop').first()
  const tone = (await stop.getAttribute('class')) || ''
  assert('Stop is the danger-edged button', tone.split(' ').includes('border') && tone.split(' ').includes('text-danger') && !tone.split(' ').includes('bg-danger-subtle') && (await stop.evaluate(el => getComputedStyle(el).borderTopWidth)) !== '0px', tone)
  assert('Stop in the slot', (await stop.getAttribute('data-desktop-agent-slot')) === 'stop')
}

/** The input switch names and shows the input a press switches to, and is never shown pressed. */
async function switchOffers(page, name, icon) {
  const mode = page.getByTestId('desktop-agent-mode')
  const label = await mode.getAttribute('aria-label')
  assert(`the switch is named ${name}`, label === name, label)
  assert(`the switch shows the ${icon}`, (await mode.locator(`.lucide-${icon}`).count()) === 1)
  assert('the switch is not a pressed toggle', (await mode.getAttribute('aria-pressed')) === null)
}

/** New carries its word beside the icon. */
async function newShowsItsWord(page) {
  const label = (await page.getByTestId('desktop-agent-new').innerText()).trim()
  assert('New shows its word', label === 'New', label)
}

/** A request that the chat refuses with *why*, then what *after* makes of the panel. */
const refusedScene = (name, why, line, after) => ({
  name,
  state: agentState(),
  input: 'typing',
  view0: 'pill',
  routes: (path, route, method) => {
    if (method !== 'POST') return false
    if (path === '/api/computer-use/desktop-agent/ask') return json(route, { slot: SLOT, session_key: `dashboard:${SLOT}`, stops: 0 }).then(() => true)
    return path === '/api/chat' ? json(route, { error: 'refused', code: 'desktop_agent_not_taken', why }, 409).then(() => true) : false
  },
  act: async (page, ctl) => {
    await page.getByTestId('desktop-agent-field').fill('Add milk to my groceries')
    await page.getByTestId('desktop-agent-send').click()
    await page.getByTestId('desktop-agent-error').waitFor({ timeout: 5_000 })
    await after(page, ctl)
  },
  check: async page => {
    assert('the words are back in the field', (await page.getByTestId('desktop-agent-field').inputValue()) === 'Add milk to my groceries')
    assert('the step to take', (await page.getByTestId('desktop-agent-error').innerText()).trim() === line, await page.getByTestId('desktop-agent-error').innerText())
  },
})

const PANEL_SCENES = [
  {
    name: 'panel-idle-pill',
    state: agentState(),
    input: 'typing',
    view0: 'pill',
    check: async page => {
      assert('the idle ghost', (await ghostMoodOf(page)) === 'idle')
      assert('the field shows', await page.getByTestId('desktop-agent-field').isVisible())
      assert('one row', (await page.getByTestId('desktop-agent-island').boundingBox()).height <= ROW_HEIGHT)
      await switchOffers(page, 'Switch to voice', 'mic')
    },
  },
  {
    // A grant the agent still needs: the card sits in the island under the field.
    name: 'panel-permissions',
    state: agentState(),
    input: 'typing',
    view0: 'pill',
    bridge: { grants: { accessibility: 'missing', screen_recording: 'granted' } },
    act: async page => { await page.getByTestId('desktop-agent-island').getByTestId('permissions-card').waitFor({ timeout: 10_000 }) },
    check: async page => {
      const island = page.getByTestId('desktop-agent-island')
      const card = island.getByTestId('permissions-card')
      assert('the card is in the island', (await card.count()) === 1)
      assert('Accessibility asks Allow', (await island.getByTestId('permissions-allow-accessibility').innerText()) === 'Allow')
      assert('Screen Recording reads allowed', (await island.getByTestId('permissions-row-screen_recording').getAttribute('data-view')) === 'on')
      const field = await page.getByTestId('desktop-agent-field').boundingBox()
      const box = await island.boundingBox()
      const cardBox = await card.boundingBox()
      assert('the whole card shows', cardBox.y >= field.y + field.height && cardBox.y + cardBox.height <= box.y + box.height, JSON.stringify({ box, cardBox }))
      assert('the island grows by the card only', box.height > ROW_HEIGHT && box.height <= ROW_HEIGHT + cardBox.height + 8, JSON.stringify({ box, cardBox }))
    },
  },
  {
    // The grant read failed: the card says so in place of its rows, with Retry.
    name: 'panel-permissions-read-error',
    state: agentState(),
    input: 'typing',
    view0: 'pill',
    bridge: { grantsFail: true },
    act: async page => { await page.getByTestId('desktop-agent-island').getByTestId('permissions-read-error').waitFor({ timeout: 10_000 }) },
    check: async page => {
      const card = page.getByTestId('desktop-agent-island').getByTestId('permissions-card')
      assert('the card shows its failed read', (await card.getAttribute('data-state')) === 'error')
      assert('it says the check failed', (await card.getByTestId('permissions-read-error').innerText()).trim() === 'Could not check permissions')
      assert('Retry beside it', await card.getByTestId('permissions-retry').isVisible())
      assert('no rows', (await card.getByTestId('permissions-row-accessibility').count()) === 0)
      assert('no hand-off: the field holds the request', !(await card.innerText()).includes('Ask the agent'))
      const box = await page.getByTestId('desktop-agent-island').boundingBox()
      const cardBox = await card.boundingBox()
      assert('the whole card shows', cardBox.y + cardBox.height <= box.y + box.height, JSON.stringify({ box, cardBox }))
    },
  },
  {
    name: 'panel-idle-pill-voice',
    state: agentState(),
    input: 'voice',
    view0: 'pill',
    check: async page => {
      assert('the idle ghost', (await ghostMoodOf(page)) === 'idle')
      await switchOffers(page, 'Type instead', 'keyboard')
    },
  },
  {
    name: 'panel-listening',
    state: agentState(),
    view0: 'pill',
    act: listen,
    check: async page => {
      // While it listens, Stop listening is a recorder's stop and its name: no slashed microphone, never the run's square.
      const stop = page.getByTestId('desktop-agent-stop-listening')
      assert('Stop listening shows, a recorder\'s stop with its name', (await stop.getAttribute('aria-label')) === 'Stop listening' && (await stop.innerText()).trim() === 'Stop listening' && (await stop.getAttribute('data-desktop-agent-slot')) === 'stop-listening' && (await stop.locator('[data-desktop-agent-glyph="circle-stop"]').count()) === 1 && (await page.locator('button .lucide-mic-off').count()) === 0 && (await stop.locator('.rounded-\\[2px\\]').count()) === 0)
      assert('no input switch', (await page.getByTestId('desktop-agent-mode').count()) === 0)
      assert('the level bars where the words will come', await page.getByTestId('desktop-agent-bars').isVisible())
      // The fake microphone beeps, and one plain capture's ring follows it too.
      assert('the listening ring, or the one that follows a sound', ['listening', 'hearing'].includes(await page.getByTestId('desktop-agent-ring').getAttribute('data-ring')))
      assert('the listening ghost', (await ghostMoodOf(page)) === 'listening')
      assert('still the pill', (await panelOf(page).getAttribute('data-view')) === 'pill')
    },
  },
  {
    name: 'panel-working-mark',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, READ, CLICKING],
    view0: 'mark',
    act: page => stepSaid(page, 'Click in Notes'),
    check: async page => {
      assert('the status line reads Working in Notes', (await statusOf(page)) === 'Working in Notes', await statusOf(page))
      assert('the working ghost', (await ghostMoodOf(page)) === 'working')
      assert('the newest step on the row', (await page.getByTestId('desktop-agent-chip-word').innerText()).includes('Click in Notes'))
      await assertDangerStop(page)
      assert('a mark, not a panel', (await page.getByTestId('desktop-agent-frame').boundingBox()).width <= 320)
    },
  },
  {
    name: 'panel-paused-mark',
    state: agentState({ state: 'paused', reason: 'takeover', target_app: 'Notes' }),
    running: true,
    rows: [REQUEST, LAUNCHED, READ, CLICKING],
    view0: 'mark',
    // Paused comes before the newest step's words, and a step that does not fit is left out.
    act: async page => {
      await page.getByTestId('desktop-agent-chip-word').getByText('Paused').waitFor({ timeout: 5_000 })
      // The chat's rows are in by then.
      await page.waitForTimeout(1_000)
    },
    check: async page => {
      assert('no caption over Paused', (await page.getByTestId('desktop-agent-caption').count()) === 0)
      assert('chip reads Paused beside the named Stop, the step that does not fit left out, the words as wide as Paused', (await page.getByTestId('desktop-agent-chip-word').innerText()).trim() === 'Paused' && (await page.getByTestId('desktop-agent-paused-step').count()) === 0 && await pausedWordsFit(page), await chipText(page))
      assert('the paused ghost', (await ghostMoodOf(page)) === 'paused')
      const chip = page.getByTestId('desktop-agent-chip')
      assert('Resume, and Stop with its word, on the chip', await chip.getByTestId('desktop-agent-resume').isVisible() && (await chip.getByTestId('desktop-agent-stop').getByTestId('desktop-agent-stop-word').innerText()).trim() === 'Stop')
    },
  },
  {
    name: 'panel-island-steps',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, READ, CLICKING],
    view0: 'mark',
    act: openIsland,
    check: async page => {
      const got = await marks(page)
      assert('returned steps checked, the last one current', got.join() === 'done,done,current', got.join())
      await assertLabelsAligned(page)
      assert('the status heads it', (await page.getByTestId('desktop-agent-now').innerText()).trim() === 'Working in Notes')
      assert('the current step is the last row', (await page.getByTestId('desktop-agent-step').last().innerText()).includes('Click in Notes'))
      assert('Pause and Stop with its word on the head row, none on a step', await page.getByTestId('desktop-agent-run-row').getByTestId('desktop-agent-pause').isVisible() && (await page.getByTestId('desktop-agent-feed').getByRole('button').count()) === 0 && (await page.getByTestId('desktop-agent-run-row').getByTestId('desktop-agent-stop-word').innerText()).trim() === 'Stop')
      await assertDangerStop(page)
      assert('the field to guide the run', await page.getByTestId('desktop-agent-field').isVisible())
    },
  },
  {
    name: 'panel-island-paused',
    state: agentState({ state: 'paused', reason: 'takeover', target_app: 'Notes' }),
    running: true,
    rows: [REQUEST, LAUNCHED, READ, CLICKING],
    view0: 'mark',
    act: openIsland,
    check: async page => {
      const got = await marks(page)
      assert('pause glyph on the last step', got.join() === 'done,done,paused', got.join())
      await assertLabelsAligned(page)
      assert('Resume on the head row, none on a step', await page.getByTestId('desktop-agent-run-row').getByTestId('desktop-agent-resume').isVisible() && (await page.getByTestId('desktop-agent-feed').getByRole('button').count()) === 0)
      assert('screen reader hears Paused', (await page.getByTestId('desktop-agent-step').last().innerText()).includes('Paused'))
    },
  },
  {
    name: 'panel-approval',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, TYPE_CARD],
    view0: 'island',
    check: async page => {
      const card = page.getByTestId('desktop-agent-approval')
      assert('ordinary card', (await card.getAttribute('data-deny-override')) === 'false')
      assert('Deny and Allow', await page.getByTestId('desktop-agent-deny').isVisible() && await page.getByTestId('desktop-agent-allow').isVisible())
      await assertAnswersAtRightEnd(page)
    },
  },
  {
    name: 'panel-helper-card',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, SPAWN_CARD],
    view0: 'island',
    check: async page => {
      const said = await page.getByTestId('desktop-agent-approval-request').innerText()
      assert('one plain sentence', said.startsWith('Start a helper: Use the computer_get_state tool') && said.endsWith('…?'), said)
      assert('the rest of what came is behind Details', !(await page.getByTestId('desktop-agent-approval').innerText()).includes('[+212 characters not shown]'))
      await assertAnswersAtRightEnd(page)
    },
  },
  {
    name: 'panel-approval-error',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, TYPE_CARD],
    view0: 'island',
    routes: (path, route, method) => (path === `/api/chat/slots/${SLOT}/approve` && method === 'POST'
      ? json(route, { error: 'boom' }, 500).then(() => true) : false),
    act: async page => {
      // Allow takes a press once the card has held still for ARM_MS.
      await page.locator('[data-testid="desktop-agent-approval"][data-armed="true"]').waitFor({ timeout: 5_000 })
      await page.getByTestId('desktop-agent-allow').click()
      await page.getByTestId('desktop-agent-approval-error').waitFor({ timeout: 5_000 })
    },
    check: async page => {
      assert('card stays pending', await page.getByTestId('desktop-agent-approval').isVisible())
      assert('no hand-off', (await page.getByTestId('desktop-agent-approval-error').innerText()).includes('Ask the agent') === false)
      await assertAnswersAtRightEnd(page)
    },
  },
  {
    name: 'panel-deny-override',
    state: agentState({ state: 'running', target_app: 'Terminal' }),
    running: true,
    rows: OVERRIDE_ROWS,
    view0: 'island',
    check: async page => {
      const card = page.getByTestId('desktop-agent-approval')
      assert('override card', (await card.getAttribute('data-deny-override')) === 'true')
      assert('no plain Allow', (await page.getByTestId('desktop-agent-allow').count()) === 0)
      assert('the command shows once, in its box: the title says what the rule protects', (await card.getByTestId('deny-override-command').innerText()).includes('chmod -R 777') && !(await card.getByTestId('desktop-agent-approval-request').innerText()).includes('chmod') && (await card.innerText()).split('chmod -R 777').length === 2)
      assert('the warning is the alert', (await card.getByTestId('deny-override-warning').getAttribute('role')) === 'alert')
      assert('the 340 pt card', Math.round((await card.boundingBox()).width) === WINDOW_MAX.width, JSON.stringify(await card.boundingBox()))
      const trigger = card.getByTestId('deny-override-trigger')
      const [deny, menu] = await Promise.all([card.getByTestId('desktop-agent-deny').boundingBox(), trigger.boundingBox()])
      assert('Deny and Choose how to allow in one row', Math.abs(deny.y - menu.y) < 1 && deny.x < menu.x, JSON.stringify({ deny, menu }))
      assert('the trigger only shows the scopes; the rule\'s Details collapsed', (await trigger.getAttribute('aria-expanded')) === 'false' && (await card.getByTestId('desktop-agent-approval-body').getByRole('button').count()) === 2 && (await card.getByTestId('deny-override-details').getAttribute('open')) === null)
    },
  },
  {
    name: 'panel-question-card',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, READ],
    questions: [QUESTION],
    view0: 'island',
    act: showQuestion,
    check: async page => {
      assert('the card opened the island', (await panelOf(page).getAttribute('data-view')) === 'island')
      assert('options show, and what Dismiss does under them in two lines at most', await page.getByTestId('desktop-agent-question').getByText('Groceries').isVisible() && await page.getByTestId('compact-question-dismiss-hint').evaluate(el => { const words = document.createRange(); words.selectNodeContents(el); return el.checkVisibility() && words.getClientRects().length <= 2 }))
      // The answer buttons show without scrolling the card, inside its face.
      const submit = await page.getByTestId('desktop-agent-question').getByRole('button', { name: 'Submit' }).boundingBox()
      const face = await page.getByTestId('desktop-agent-island').boundingBox()
      assert('Submit shows in full', submit && face && submit.y + submit.height <= face.y + face.height, JSON.stringify({ submit, face }))
    },
  },
  {
    // The person picked an answer and pressed Stop; the State still says
    // running, so the stop is on its way and the card stays, locked.
    name: 'panel-question-stopping',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, READ],
    questions: [QUESTION],
    view0: 'island',
    act: async (page, ctl) => {
      await showQuestion(page, ctl)
      await page.getByTestId('desktop-agent-question').getByText('Groceries').click()
      await page.getByTestId('desktop-agent-stop').click()
      // The status line says Stopping, and so does the card's head row after its Stop.
      await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-status"]')?.textContent?.includes('Stopping'), null, { timeout: 5_000 })
    },
    check: async page => {
      const card = page.getByTestId('desktop-agent-question')
      assert('Submit locked', await card.getByRole('button', { name: 'Submit' }).isDisabled())
      assert('Dismiss locked', await card.getByRole('button', { name: 'Dismiss question without answering' }).isDisabled())
      assert('the choices locked', await card.getByRole('button', { name: 'Weekend list' }).isDisabled())
      assert('no note that the agent goes on', (await card.getByTestId('compact-question-dismiss-hint').count()) === 0)
      assert('the pick stays', (await card.getByRole('button', { name: 'Groceries' }).getAttribute('aria-pressed')) === 'true')
      assert('the head row says Stopping after its busy Stop, as the run\'s face does', (await page.getByTestId('compact-question-head').getByTestId('desktop-agent-card-state').innerText()).trim() === 'Stopping' && (await page.getByTestId('compact-question-head').getByTestId('desktop-agent-stop').getAttribute('data-stop-busy')) === 'true')
    },
  },
  {
    name: 'panel-island-streamed-reply',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, READ, CLICKED, TYPED, ENTER],
    view0: 'mark',
    act: async (page, ctl) => {
      await openIsland(page)
      const words = ['I added **milk** to', ' your Groceries note,', ' under the eggs.']
      let seq = 0
      for (const content of words) {
        seq += 1
        for (const ws of ctl.sockets) ws.send(JSON.stringify({ type: 'chat_chunk', data: { slot: SLOT, seq, content } }))
        await page.waitForTimeout(80)
      }
      await page.getByTestId('desktop-agent-reply').getByText('under the eggs', { exact: false }).waitFor({ timeout: 5_000 })
    },
    check: async page => {
      const got = await marks(page)
      assert('every step returned', got.every(m => m === 'done'), got.join())
    },
  },
  {
    name: 'panel-done-header',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, READ, CLICKED, TYPED, ENTER],
    view0: 'mark',
    act: async (page, ctl) => {
      await openIsland(page)
      await page.getByTestId('desktop-agent-stop').waitFor({ timeout: 5_000 })
      // The reply lands and the chat's turn ends before any State says the run is done.
      ctl.push('chat_chunk', { slot: SLOT, seq: 1, content: DONE_REPLY.content })
      ctl.history([REQUEST, LAUNCHED, READ, CLICKED, TYPED, ENTER, DONE_REPLY], { running: false })
      ctl.push('chat_done', { slot: SLOT, ts: stamp })
      await page.locator('[data-testid="desktop-agent-panel"][data-live="false"]').waitFor({ timeout: 10_000 })
    },
    check: async page => {
      const left = { stop: await page.getByTestId('desktop-agent-stop').count(), pause: await page.getByTestId('desktop-agent-pause').count() }
      assert('no Stop or Pause once the turn ended', left.stop === 0 && left.pause === 0, JSON.stringify(left))
      const head = (await page.getByTestId('desktop-agent-now').innerText()).trim()
      assert('the header reads Done', head === 'Done', head)
      assert('still the island', (await panelOf(page).getAttribute('data-view')) === 'island')
      assert('the reply shows', (await page.getByTestId('desktop-agent-reply').innerText()).includes('Groceries note'))
      await newShowsItsWord(page)
    },
  },
  {
    name: 'panel-collapsed-rows',
    state: RUNNING,
    running: true,
    rows: [REQUEST, LAUNCHED, READ, ...SIX_CLICKS, TYPING],
    view0: 'mark',
    act: openIsland,
    check: async page => {
      const counts = await page.getByTestId('desktop-agent-step-count').allInnerTexts()
      assert('six clicks are one row with its count', counts.join() === '×6', counts.join())
      const got = await marks(page)
      assert('launch, read, the six clicks, the step now', got.join() === 'done,done,done,current', got.join())
      await assertLabelsAligned(page)
    },
  },
  {
    name: 'panel-done-reply',
    state: RUNNING,
    rows: [REQUEST, LAUNCHED, READ, CLICKED, TYPED, ENTER, DONE_REPLY],
    view0: 'mark',
    act: (page, ctl) => endRun(page, ctl, agentState({ state: 'idle', reason: 'done' }), 'done'),
    check: async page => {
      assert('the status line reads Done', (await statusOf(page)) === 'Done', await statusOf(page))
      assert('the check in the slot', (await page.getByTestId('desktop-agent-slot').getAttribute('data-desktop-agent-slot')) === 'done')
      assert('the done ghost', (await ghostMoodOf(page)) === 'done')
      assert('the reply in the caption', (await captionText(page)).includes('Groceries note'), await captionText(page))
      assert('no Stop once it ended', (await page.getByTestId('desktop-agent-stop').count()) === 0)
    },
  },
  {
    // The chat's own turn answered, and sub-agents of the run work on.
    name: 'panel-helpers-working',
    state: agentState({ state: 'running', target_app: 'Notes', helpers: true }),
    rows: [REQUEST, LAUNCHED, READ, CLICKED, HELPERS_REPLY],
    view0: 'mark',
    act: openIsland,
    check: async page => {
      assert('still working', (await page.getByTestId('desktop-agent-now').innerText()).trim() === 'Working in Notes')
      assert('what the chat said', (await page.getByTestId('desktop-agent-reply').innerText()).includes('two helpers'))
      assert('Pause and Stop stay', await page.getByTestId('desktop-agent-pause').isVisible() && await page.getByTestId('desktop-agent-stop').isVisible())
      assert('the field for what joins it', await page.getByTestId('desktop-agent-field').isVisible())
    },
  },
  {
    name: 'panel-helpers-unread',
    state: agentState({ state: 'running', target_app: 'Notes', helpers: true }),
    rows: [REQUEST, LAUNCHED, READ, CLICKED, HELPERS_REPLY],
    view0: 'mark',
    act: (page, ctl) => endRun(page, ctl, agentState({ state: 'idle', reason: 'activity_unreadable' }), 'not-done'),
    check: async page => {
      assert('chip reads Not done', (await chipText(page)).includes('Not done') || (await statusOf(page)) === 'Not done', await chipText(page))
      const line = page.getByTestId('desktop-agent-ending-error')
      assert('it says what to do', (await line.innerText()).includes('Open this to ask again.'))
      assert('the whole line shows', await line.evaluate(el => [el, ...el.querySelectorAll('*')].every(at => at.scrollHeight <= at.clientHeight + 1 || getComputedStyle(at).display === 'inline')))
    },
  },
  {
    name: 'panel-stopped-mark',
    state: RUNNING,
    rows: [REQUEST, LAUNCHED, READ, CLICKED],
    view0: 'mark',
    act: (page, ctl) => endRun(page, ctl, agentState({ state: 'stopped', reason: 'person', target_app: 'Notes' }), 'stopped'),
    check: async page => {
      assert('chip reads Stopped', (await chipText(page)).includes('Stopped'), await chipText(page))
      assert('the stopped ghost', (await ghostMoodOf(page)) === 'stopped')
    },
  },
  {
    name: 'panel-refused-mark',
    state: RUNNING,
    rows: REFUSED_ROWS,
    view0: 'mark',
    act: (page, ctl) => endRun(page, ctl, agentState({ state: 'idle' }), 'not-done'),
    check: async page => {
      assert('chip reads Not done', (await chipText(page)).includes('Not done'), await chipText(page))
      assert('the stopped ghost', (await ghostMoodOf(page)) === 'stopped')
      assert('the failed step stays in the caption', (await captionText(page)).includes('Type'), await captionText(page))
    },
  },
  {
    name: 'panel-refused-steps',
    state: RUNNING,
    rows: REFUSED_ROWS,
    view0: 'mark',
    act: async (page, ctl) => {
      await endRun(page, ctl, agentState({ state: 'idle' }), 'not-done')
      await openIsland(page)
    },
    check: async page => {
      const got = await marks(page)
      assert('denied and failed steps crossed, not checked', got.join() === 'done,failed,failed', got.join())
      await assertLabelsAligned(page)
      const rows = page.getByTestId('desktop-agent-step')
      for (const i of [1, 2]) {
        const text = await rows.nth(i).innerText()
        assert(`step ${i} reads Not done`, text.includes('Not done') && !text.includes('Done'), text)
      }
      assert('New once the run is over', await page.getByTestId('desktop-agent-new').isVisible())
      await newShowsItsWord(page)
    },
  },
  {
    name: 'panel-voice-off-link',
    state: agentState(),
    voice: false,
    view0: 'pill',
    act: async page => {
      await page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
      await page.getByTestId('desktop-agent-voice-settings').waitFor({ timeout: 10_000 })
    },
    check: async page => {
      const link = page.getByTestId('desktop-agent-voice-settings')
      assert('a button the person can press', (await link.evaluate(el => el.tagName)) === 'BUTTON')
      assert('the link on one line, as the panel has room for it', (await textLines(link)) === 1)
    },
  },
  {
    name: 'panel-voice-refused',
    state: agentState(),
    view0: 'pill',
    stt: { available: false, code: 'stt_provider_unavailable', provider: 'acme', providers: [{ name: 'acme', label: 'Acme Cloud', builtin: false, available: false, reason: 'Not signed in to Acme.', action: { kind: 'login', label: 'Acme account' }, error: false }] },
    act: async page => {
      await page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
      await page.getByTestId('desktop-agent-voice-refused').waitFor({ timeout: 10_000 })
    },
    check: async page => {
      assert('the reason and what to sign in to', (await page.getByTestId('desktop-agent-voice-refused').innerText()) === 'Not signed in to Acme. Sign in with your Acme account to use it.')
      assert('the button says what it does', (await page.getByTestId('desktop-agent-voice-settings').innerText()) === 'Open settings')
    },
  },
  {
    name: 'panel-send-error',
    state: agentState(),
    input: 'typing',
    view0: 'pill',
    routes: (path, route) => (path === '/api/computer-use/desktop-agent/ask'
      ? json(route, { error: 'desktop_agent_busy' }, 409).then(() => true) : false),
    act: async page => {
      await page.getByTestId('desktop-agent-field').fill('Add milk to my groceries')
      await page.getByTestId('desktop-agent-send').click()
      await page.getByTestId('desktop-agent-error').waitFor({ timeout: 5_000 })
      await page.getByTestId('desktop-agent-field').blur()
    },
    check: async page => {
      const field = page.getByTestId('desktop-agent-field')
      assert('the words stay in the field', (await field.inputValue()) === 'Add milk to my groceries')
      assert('the words show whole', await field.evaluate(el => el.scrollWidth <= el.clientWidth), JSON.stringify(await field.evaluate(el => [el.scrollWidth, el.clientWidth])))
      assert('no hand-off', (await page.getByTestId('desktop-agent-error').innerText()).includes('Ask the agent') === false)
      assert('the error on one line, as the panel has room for it', (await textLines(page.getByTestId('desktop-agent-error'))) === 1)
      assert('under the pill', (await panelOf(page).getAttribute('data-view')) === 'pill')
    },
  },
  // Words the chat did not take: they are back in the field, with the step to take.
  refusedScene('panel-not-taken-paused', 'paused', 'Resume the crew in Kiro Crew, then send again.', async () => {}),
  refusedScene('panel-not-taken-stopping', 'stopping', 'Wait a moment, then send again.',
    async (page, ctl) => {
      for (let tries = 0; tries < 10 && !(await page.getByTestId('desktop-agent-stop').count()); tries += 1) {
        ctl.setState(agentState({ state: 'stopped', reason: 'person', target_app: 'Notes', helpers: true }))
        await page.waitForTimeout(500)
      }
    }),
  {
    // The line of `panel-helpers-unread` does what it says.
    name: 'panel-helpers-unread-opened',
    state: agentState({ state: 'running', target_app: 'Notes', helpers: true }),
    rows: [REQUEST, LAUNCHED, READ, CLICKED, HELPERS_REPLY],
    view0: 'mark',
    act: async (page, ctl) => {
      await endRun(page, ctl, agentState({ state: 'idle', reason: 'activity_unreadable' }), 'not-done')
      await page.getByTestId('desktop-agent-ending-error').click()
      await viewIs(page, 'island')
    },
    check: async page => {
      assert('the field is there', await page.getByTestId('desktop-agent-field').isVisible())
      assert('it no longer asks to be opened', (await page.getByTestId('desktop-agent-error').innerText()).startsWith('Ask again to continue.'))
      assert('no reply that says the helpers are at it', (await page.getByTestId('desktop-agent-reply').count()) === 0)
    },
  },
  {
    name: 'panel-state-error',
    state: agentState(),
    routes: (path, route) => (path === '/api/computer-use/desktop-agent' ? json(route, { error: 'down' }, 500).then(() => true) : false),
    act: async page => { await page.getByTestId('desktop-agent-state-error').waitFor({ timeout: 20_000 }) },
    check: async page => {
      assert('no hand-off', (await page.getByTestId('desktop-agent-state-error').innerText()).includes('Ask the agent') === false)
    },
  },
  {
    name: 'panel-speaking',
    state: agentState({}, { speak_replies: true }),
    streaming: true,
    view0: 'pill',
    routes: speechPosts,
    act: async (page, ctl) => {
      await listen(page)
      await sttOpened(page, ctl)
      // A request that names the agent runs; its answer streams, the panel asks
      // for its speech, and the speech plays on once the run is over.
      ctl.hear('final', { text: 'Kiro, open Calculator and work out 12 times 7' })
      ctl.hear('endpoint', { complete: true })
      ctl.setState({ ...CALCULATOR, speak_replies: true })
      await viewIs(page, 'mark')
      for (const row of [ASK_CALCULATOR, OPENED, PRESSED]) ctl.push('chat_message', onSlot(row))
      synthesized.length = 0
      ctl.push('chat_chunk', { slot: SLOT, seq: 1, content: ANSWER.content })
      for (let waited = 0; synthesized.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
      assert('the panel asks for the reply\'s speech', synthesized.length > 0)
      ctl.push('voice_chunk', { slot: SLOT, request_id: synthesized[0].request_id, audio: wavBase64(30), audioMime: 'audio/wav' })
      ctl.history([ASK_CALCULATOR, OPENED, PRESSED, ANSWER])
      ctl.push('chat_done', { slot: SLOT, ts: stamp })
      // The ending is read, and the reading aloud goes on.
      await endRun(page, ctl, agentState({ state: 'idle', reason: 'done' }, { speak_replies: true }), 'done')
      await leave(page)
      await comeBack(page)
      await viewIs(page, 'pill')
      await page.locator('[data-testid="desktop-agent-stop-listening"][data-desktop-agent-slot="stop-reading"]').waitFor({ timeout: 10_000 })
      await page.getByTestId('desktop-agent-speaking-words').waitFor({ timeout: 5_000 })
    },
    check: async page => {
      const stop = page.getByTestId('desktop-agent-stop-listening')
      assert('Stop reading: a recorder\'s stop with its name beside it', (await stop.getAttribute('aria-label')) === 'Stop reading' && (await stop.innerText()).trim() === 'Stop reading' && (await stop.locator('[data-desktop-agent-glyph="circle-stop"]').count()) === 1 && (await page.locator('button .lucide-volume-off, button .lucide-mic-off').count()) === 0, await stop.innerText())
      assert('the chevron says the orb opens the run', await page.getByTestId('desktop-agent-voice-row').getByTestId('desktop-agent-open-cue').isVisible())
      assert('the words Reading aloud, not the reply', (await page.getByTestId('desktop-agent-speaking-words').innerText()).trim() === 'Reading aloud')
      assert('the reading-aloud ghost', (await ghostMoodOf(page)) === 'speaking')
      assert('the speaking ring', (await page.getByTestId('desktop-agent-ring').getAttribute('data-ring')) === 'speaking')
      assert('still the pill', (await panelOf(page).getAttribute('data-view')) === 'pill')
    },
  },
]

/** Settings > Computer Use: the keystone config and the setup document. */
const cuConfig = (over = {}) => ({
  enabled: false, supported: true, platform: 'macos', reason: '',
  max_tree_nodes: 1200, max_tree_depth: 64, text_limit: 500, attach_screenshot: false,
  screenshot_max_px: 1280, screenshot_jpeg_quality: 55, cursor_motion: false, cursor_motion_supported: true,
  live: { enabled: false, max_fps: 4, max_fps_choices: [1, 2, 4] }, keep_screen_awake: false,
  allowed_apps: [], extra_denied_apps: [],
  permissions: { accessibility: 'missing', screen_recording: 'missing', responsible: { kind: 'app', name: 'Kiro Crew' } },
  limits: { max_tree_nodes: [1, 5000], screenshot_max_px: [320, 4096] },
  desktop_agent_screenshots: false,
  ...over,
})
const cuSetup = enabled => ({
  state: enabled ? 'ready' : 'disabled', platform: 'macos',
  driver: { kind: 'native', version: '1', installed: true, healthy: true },
  session: { kind: 'aqua', detail: '', cause: '' },
  capabilities: { observe_tree: true, screenshot: true, background_input: true, foreground_input: true, window_capture: true },
  limitations: [], steps: [], user_action: '', progress: { last_step: '' }, problem: null,
})

async function settingsFrame(context, base, theme, frame) {
  const page = await context.newPage()
  logPageProblems(page)
  // The Settings card asks for both grants unless a frame says otherwise.
  await installBridge(page, { ...BRIDGE, grants: MISSING, ...frame.bridge })
  const config = cuConfig(frame.config)
  await stubDashboardApi(page, {
    theme,
    localStorageEntries: { 'mc-privacy-notice-v1': '1', 'mc-preview-ask-kiro-crew': '1' },
    extra: async (path, route) => {
      const method = route.request().method()
      if (frame.routes && (await frame.routes(path, route, method))) return true
      if (path === '/api/computer-use/config') return json(route, config), true
      if (path === '/api/computer-use/setup') return json(route, cuSetup(config.enabled)), true
      if (path === '/api/computer-use/desktop-agent') return json(route, agentState({}, frame.state)), true
      if (path === '/api/config/stt') return json(route, voiceConfig(true)), true
      return false
    },
  })
  await page.goto(`${base}/settings/${frame.tab}`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('desktop-agent-shortcut-row').first().waitFor({ timeout: 20_000 })
  if (frame.act) await frame.act(page)
  await page.waitForTimeout(400)
  await frame.check(page)
  const target = frame.tab === 'computer-use' ? page.getByTestId('desktop-agent-card') : page.getByTestId('desktop-agent-shortcut-row')
  await target.scrollIntoViewIfNeeded()
  const file = `${OUT}/${frame.name}-${theme}.png`
  // The card's section with room around it; the Shortcuts row with its group.
  const box = await target.boundingBox()
  const pad = frame.tab === 'computer-use' ? 64 : 120
  const top = Math.max(0, box.y - pad)
  await page.screenshot({ path: file, clip: { x: 0, y: top, width: SETTINGS.width, height: Math.min(SETTINGS.height - top, box.height + pad * 2) } })
  results.push(file)
  await page.close()
}

const cardStep = (page, id) => page.getByTestId(id)
const isDone = async (page, id) => (await cardStep(page, id).getAttribute('data-done')) === 'true'

/** Each grant's row name on the Permissions card, and its info tip's one line. */
const GRANT_NAME = { accessibility: 'Accessibility', screen_recording: 'Screen Recording' }
const GRANT_HINT = { accessibility: 'Lets Kiro Crew click and type for you.', screen_recording: 'Lets Kiro Crew see your screen.' }

const SETTINGS_FRAMES = [
  {
    name: 'settings-shortcuts-ask-row', tab: 'shortcuts',
    check: async page => {
      const row = page.getByTestId('desktop-agent-shortcut-row')
      assert('row label', (await row.innerText()).includes('Ask Kiro Crew'))
      assert('Turn on shortcut', (await page.getByTestId('desktop-agent-shortcut-turn-on').innerText()) === 'Turn on shortcut')
      assert('no setup-step state on this row', (await page.getByTestId('desktop-agent-shortcut-off').count()) === 0)
    },
  },
  {
    name: 'settings-shortcuts-refused', tab: 'shortcuts',
    bridge: { setConfigAnswer: { ok: false, error: 'reserved' } },
    act: async page => {
      await page.getByTestId('desktop-agent-shortcut-turn-on').click()
      await page.getByTestId('desktop-agent-shortcut-error').waitFor({ timeout: 5_000 })
    },
    check: async page => {
      assert('hand-off on Shortcuts', (await page.getByTestId('desktop-agent-shortcut-error').innerText()).includes('Ask the agent'))
    },
  },
  {
    name: 'setup-card-first-run', tab: 'computer-use',
    bridge: { mic: 'not-determined' },
    check: async page => {
      assert('Computer Use: Turn on', (await page.getByTestId('desktop-agent-turn-on-computer-use').innerText()) === 'Turn on')
      const step = await page.getByTestId('desktop-agent-step-computer-use').innerText()
      assert('the step says what it hands over', step.includes('Let Kiro Crew click and type in your apps'), step)
      assert('no switch to find', (await page.getByTestId('desktop-agent-show-switch').count()) === 0)
      assert('shortcut Off', (await page.getByTestId('desktop-agent-shortcut-off').innerText()) === 'Off')
      assert('shortcut: Turn on shortcut', (await page.getByTestId('desktop-agent-shortcut-turn-on').innerText()) === 'Turn on shortcut')
      assert('mic Allow', (await page.getByTestId('desktop-agent-ask-mic').innerText()).includes('Allow'))
      for (const grant of ['accessibility', 'screen_recording']) {
        assert(`${grant} asks Allow`, (await page.getByTestId(`permissions-allow-${grant}`).innerText()) === 'Allow')
        const row = (await page.getByTestId(`permissions-row-${grant}`).innerText()).split('\n').map(t => t.trim()).filter(Boolean).join('|')
        assert(`${grant}: its name and Allow, and no paragraph`, row === `${GRANT_NAME[grant]}|Allow`, row)
        const tip = await page.getByTestId(`permissions-hint-${grant}`).getByRole('button', { name: 'More information' }).getAttribute('title')
        assert(`${grant}: an info tip on its name`, tip === GRANT_HINT[grant], tip)
      }
      assert('renamed switch', (await page.getByTestId('desktop-agent-card').innerText()).includes('Screenshots from Ask Kiro Crew requests'))
    },
  },
  {
    name: 'setup-card-screenshots-tip', tab: 'computer-use',
    bridge: { mic: 'not-determined' },
    act: async page => {
      const row = page.getByTestId('desktop-agent-card').locator('[data-settings-hint]').first()
      await row.hover()
      await page.getByRole('tooltip').first().waitFor({ timeout: 5_000 })
    },
    check: async page => {
      const tip = (await page.getByRole('tooltip').first().innerText()).trim()
      assert('the tip says how it differs from Attach screenshots', tip.includes('Attach screenshots') && tip.includes('Ask Kiro Crew'), tip)
    },
  },
  {
    name: 'setup-card-permissions-tip', tab: 'computer-use',
    act: async page => {
      await page.getByTestId('permissions-hint-screen_recording').getByRole('button').hover()
      await page.getByRole('tooltip').first().waitFor({ timeout: 5_000 })
    },
    check: async page => {
      const tip = (await page.getByRole('tooltip').first().innerText()).trim()
      assert('the tip says what Screen Recording lets the app do', tip === GRANT_HINT.screen_recording, tip)
    },
  },
  {
    name: 'setup-card-mic-click-again', tab: 'computer-use',
    bridge: { mic: 'not-determined', askMic: { granted: false, error: 'no_recent_input' } },
    act: async page => {
      await page.getByTestId('desktop-agent-ask-mic').click()
      await page.getByTestId('desktop-agent-mic-error').waitFor({ timeout: 5_000 })
    },
    check: async page => {
      const line = await page.getByTestId('desktop-agent-mic-error').innerText()
      assert('Click Allow again', line.includes('Allow again'), line)
      assert('no hand-off', !line.includes('Ask the agent'))
    },
  },
  {
    name: 'setup-card-permissions-read-error', tab: 'computer-use',
    bridge: { grantsFail: true },
    act: async page => { await page.getByTestId('permissions-read-error').waitFor({ timeout: 10_000 }) },
    check: async page => {
      const card = page.getByTestId('permissions-card')
      assert('the card shows its failed read', (await card.getAttribute('data-state')) === 'error')
      assert('it says the check failed', (await card.getByTestId('permissions-read-error').innerText()).trim() === 'Could not check permissions')
      assert('Retry beside it', await card.getByTestId('permissions-retry').isVisible())
      assert('no rows', (await card.getByTestId('permissions-row-accessibility').count()) === 0)
      assert('no hand-off: the limit fields hold drafts', !(await card.innerText()).includes('Ask the agent'))
    },
  },
  {
    name: 'setup-card-permissions-restart', tab: 'computer-use',
    bridge: { grants: { accessibility: 'granted', screen_recording: 'restart' } },
    act: async page => { await page.getByTestId('permissions-restart-screen_recording').waitFor({ timeout: 10_000 }) },
    check: async page => {
      assert('Accessibility allowed', (await page.getByTestId('permissions-row-accessibility').getAttribute('data-view')) === 'on')
      const restart = page.getByTestId('permissions-restart-screen_recording')
      assert('Screen Recording offers Restart Kiro Crew', (await restart.innerText()).trim() === 'Restart Kiro Crew')
      // The info tip on the name, and the restart: the row's two buttons.
      assert('that button is the row\'s one action, and it is enabled', (await page.getByTestId('permissions-row-screen_recording').locator('button').count()) === 2 && await restart.isEnabled())
      const on = page.getByTestId('permissions-on-screen_recording')
      assert('Allowed stays beside it', (await on.innerText()).trim() === 'Allowed')
      const [onBox, restartBox] = [await on.boundingBox(), await restart.boundingBox()]
      assert('Allowed sits just before the button, on its line', onBox.x + onBox.width <= restartBox.x && restartBox.x - (onBox.x + onBox.width) < 16 && Math.abs((onBox.y + onBox.height / 2) - (restartBox.y + restartBox.height / 2)) < 4, JSON.stringify({ onBox, restartBox }))
      const cost = (await page.getByTestId('permissions-restart-cost-screen_recording').innerText()).trim()
      assert('the restart line says what it costs', cost === 'Your open chats restart. Your messages stay.', cost)
      assert('no error line', (await page.getByTestId('permissions-restart-error-screen_recording').count()) === 0)
    },
  },
  {
    name: 'setup-card-permissions-restart-failed', tab: 'computer-use',
    bridge: { grants: { accessibility: 'granted', screen_recording: 'restart' }, relaunchAnswer: { ok: false, error: 'relaunch is only available from the local dashboard' } },
    act: async page => {
      await page.getByTestId('permissions-restart-screen_recording').click()
      await page.getByTestId('permissions-restart-error-screen_recording').waitFor({ timeout: 5_000 })
      // Off the button, so the shot shows it at rest rather than hovered.
      await page.mouse.move(0, 0)
    },
    check: async page => {
      const line = (await page.getByTestId('permissions-restart-error-screen_recording').innerText()).trim()
      assert('the error line says to quit and open it again', line === 'Could not restart Kiro Crew. Quit it and open it again.', line)
      assert('no hand-off: the limit fields hold drafts', !line.includes('Ask the agent'))
      assert('the button can try again', await page.getByTestId('permissions-restart-screen_recording').isEnabled())
      const cost = (await page.getByTestId('permissions-restart-cost-screen_recording').innerText()).trim()
      assert('the restart line stays', cost === 'Your open chats restart. Your messages stay.', cost)
    },
  },
  {
    name: 'setup-card-permissions-refused-ask', tab: 'computer-use',
    bridge: { askAnswer: 'not_owner', grants: { accessibility: 'missing', screen_recording: 'granted' } },
    act: async page => {
      await page.getByTestId('permissions-allow-accessibility').click()
      await page.getByTestId('permissions-open-accessibility').waitFor({ timeout: 5_000 })
    },
    check: async page => {
      const open = (await page.getByTestId('permissions-open-accessibility').innerText()).trim()
      assert('the row offers Open System Settings', open === 'Open System Settings', open)
      assert('Allow is gone', (await page.getByTestId('permissions-allow-accessibility').count()) === 0)
      const line = page.getByTestId('permissions-answer-accessibility')
      assert('the answer is the refusal', (await line.getAttribute('data-answer')) === 'not_owner')
      const text = (await line.innerText()).trim()
      assert('its line names that button, then the app that holds the grant', text.startsWith('Click Open System Settings, then') && text.includes('the app that started Kiro Crew'), text)
      assert('an error line', (await line.getByRole('alert').count()) === 1)
      assert('no hand-off on the card', !text.includes('Ask the agent'))
    },
  },
  {
    name: 'setup-card-shortcut-refused', tab: 'computer-use',
    bridge: { setConfigAnswer: { ok: false, error: 'reserved' } },
    act: async page => {
      await page.getByTestId('desktop-agent-shortcut-turn-on').click()
      await page.getByTestId('desktop-agent-shortcut-error').waitFor({ timeout: 5_000 })
    },
    check: async page => {
      assert('no hand-off on the card', !(await page.getByTestId('desktop-agent-shortcut-error').innerText()).includes('Ask the agent'))
    },
  },
  {
    name: 'setup-card-all-done', tab: 'computer-use',
    bridge: { config: { enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: true }, grants: GRANTED },
    config: { enabled: true, permissions: { accessibility: 'granted', screen_recording: 'granted', responsible: { kind: 'app', name: 'Kiro Crew' } } },
    check: async page => {
      for (const id of ['desktop-agent-step-computer-use', 'desktop-agent-step-mic']) {
        assert(`${id} done`, await isDone(page, id))
      }
      for (const grant of ['accessibility', 'screen_recording']) {
        assert(`${grant} allowed`, (await page.getByTestId(`permissions-row-${grant}`).getAttribute('data-view')) === 'on')
      }
      assert('shortcut checked, not Off', (await page.getByTestId('desktop-agent-shortcut-off').count()) === 0)
      assert('shortcut on', (await page.getByTestId('desktop-agent-shortcut-row').getAttribute('data-enabled')) === 'true')
    },
  },
  {
    name: 'setup-card-state-error', tab: 'computer-use',
    config: { enabled: true },
    routes: (path, route) => (path === '/api/computer-use/desktop-agent' ? json(route, { error: 'down' }, 500).then(() => true) : false),
    act: async page => { await page.getByTestId('desktop-agent-state-error').waitFor({ timeout: 20_000 }) },
    check: async page => {
      assert('Retry beside it', await page.getByTestId('desktop-agent-state-retry').isVisible())
      assert('no hand-off', !(await page.getByTestId('desktop-agent-state-error').innerText()).includes('Ask the agent'))
    },
  },
  {
    name: 'setup-card-save-failed', tab: 'computer-use',
    config: { enabled: true },
    routes: (path, route, method) => (path === '/api/config/kirocrew' && method === 'PATCH'
      ? json(route, { error: 'down' }, 500).then(() => true) : false),
    act: async page => {
      await page.getByTestId('desktop-agent-card').getByRole('switch', { name: 'Speak replies' }).click()
      await page.getByTestId('desktop-agent-speak-error').waitFor({ timeout: 5_000 })
    },
    check: async page => {
      assert('no hand-off', !(await page.getByTestId('desktop-agent-speak-error').innerText()).includes('Ask the agent'))
    },
  },
]

/** The relative luminance of a CSS colour, resolved by the page's own canvas. */
function luminanceOf(locator) {
  return locator.evaluate(el => {
    const ctx = document.createElement('canvas').getContext('2d')
    ctx.fillStyle = getComputedStyle(el).backgroundColor
    ctx.fillRect(0, 0, 1, 1)
    const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data
    const lin = c => { const v = c / 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4 }
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
  })
}

/** Each grant's heading and its tile's caption, as the guide shows them. */
const GUIDE_TEXT = {
  accessibility: { heading: 'Turn on Accessibility', caption: 'Turn on its switch above. Not listed? Drag this in.' },
  screen_recording: { heading: 'Turn on Screen Recording', caption: 'Turn on its switch above. Not listed? Drag this in.' },
}

/** Every translated catalog (`<lang>.json`), English apart: the English frames
 *  above read it. Not `en.manual.json`, and not the pseudo-locale, a stretch
 *  test rather than a language a person reads. */
const LOCALES_DIR = new URL('../src/i18n/locales/', import.meta.url)
const GUIDE_LOCALES = readdirSync(LOCALES_DIR)
  .filter(f => f.split('.').length === 2 && f.endsWith('.json'))
  .map(f => f.slice(0, -'.json'.length))
  .filter(lang => lang !== 'en' && lang !== 'en-XA')
  .sort()

/** The heading, caption and close button name `lang`'s catalog gives the guide. */
function catalogGuideText(lang, grant) {
  const catalog = JSON.parse(readFileSync(new URL(`${lang}.json`, LOCALES_DIR), 'utf8'))
  const guide = catalog.desktopAgent.guide
  // A catalog that names the app does so by `{{productName}}`, which the page fills in.
  return { heading: guide[`heading_${grant}`], caption: guide[`turn_on_or_drag_${grant}`].replaceAll('{{productName}}', 'Kiro Crew'), close: catalog.app.close }
}

/**
 * The permission guide (`/desktop-agent/guide?grant=<grant>`) on its own, in a
 * viewport the size of its window, over the backdrop the transparent window
 * shows around its corners. Its bridge answers the tile as main does, with the
 * shipped icon, or with null, as main answers when it could not read the tile
 * (`failed`). `name` is the file's name before the theme; a frame without one
 * is checked and not shot. In `lang`, the guide reads that catalog's strings,
 * and its caption keeps to the two lines the window is sized for.
 */
async function guideFrame(browser, base, theme, { grant, failed = false, name, lang = 'en' }) {
  const context = await browser.newContext({ viewport: { ...GUIDE_SIZE }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  logPageProblems(page)
  await page.addInitScript(({ icon, failed }) => {
    window.__guideFixture = { handoffs: [] }
    window.permissionGuideAPI = {
      tile: async () => (failed ? null : { name: 'Kiro Crew', icon }),
      drag: () => {},
      close: () => {},
      handoff: async prompts => { window.__guideFixture.handoffs.push(prompts); return true },
      onHandoff: () => () => {},
    }
  }, { icon: SHIPPED_ICON, failed })
  await stubDashboardApi(page, { theme, localStorageEntries: { 'mc-privacy-notice-v1': '1', 'mc-lang': lang } })
  await paintBackdrop(page, theme)
  await page.goto(`${base}/desktop-agent/guide?grant=${grant}`, { waitUntil: 'domcontentloaded' })
  const text = lang === 'en' ? { ...GUIDE_TEXT[grant], close: 'Close' } : catalogGuideText(lang, grant)
  const guide = page.getByTestId('permission-guide')
  const surface = guide.locator(':scope > div')
  const tile = page.getByTestId('permission-guide-tile')
  if (failed) {
    await page.getByTestId('permission-guide-error').waitFor({ timeout: 20_000 })
  } else {
    await tile.waitFor({ timeout: 20_000 })
    await page.waitForFunction(() => {
      const img = document.querySelector('[data-testid="permission-guide-tile"] img')
      return Boolean(img && img.complete && img.naturalWidth > 0)
    }, null, { timeout: 10_000 })
  }
  await page.waitForTimeout(200)
  assert(`${lang}: the heading names the grant`, (await page.getByTestId('permission-guide-heading').innerText()) === text.heading)
  assert(`${lang}: the close button is named ${text.close}`, (await page.getByRole('button', { name: text.close }).count()) === 1)
  const box = await guide.boundingBox()
  assert('the guide fills its window', box.width === GUIDE_SIZE.width && box.height === GUIDE_SIZE.height, JSON.stringify(box))
  // The surface's content box: a part inside it keeps the surface's padding clear.
  const inner = await surface.evaluate(el => {
    const r = el.getBoundingClientRect()
    const cs = getComputedStyle(el)
    const px = v => parseFloat(v) || 0
    return {
      x: r.x + px(cs.borderLeftWidth) + px(cs.paddingLeft),
      y: r.y + px(cs.borderTopWidth) + px(cs.paddingTop),
      width: r.width - px(cs.borderLeftWidth) - px(cs.paddingLeft) - px(cs.paddingRight) - px(cs.borderRightWidth),
      height: r.height - px(cs.borderTopWidth) - px(cs.paddingTop) - px(cs.paddingBottom) - px(cs.borderBottomWidth),
    }
  })
  const within = b => b.y >= inner.y - 0.5 && b.x >= inner.x - 0.5 && b.y + b.height <= inner.y + inner.height + 0.5 && b.x + b.width <= inner.x + inner.width + 0.5
  if (failed) {
    const notice = page.getByTestId('permission-guide-error')
    assert('the error line says what failed', (await notice.innerText()).includes('Could not load the icon to drag'), await notice.innerText())
    const ask = page.getByRole('button', { name: 'Ask the agent' })
    const retry = page.getByTestId('permission-guide-retry')
    assert('Ask the agent and Retry', (await ask.count()) === 1 && (await retry.innerText()).trim() === 'Retry')
    const [lineInk, askInk] = [await notice.evaluate(el => getComputedStyle(el).color), await ask.evaluate(el => getComputedStyle(el).color)]
    assert('Ask the agent is not in the error line\'s colour', lineInk !== askInk, JSON.stringify({ lineInk, askInk }))
    for (const [label, part] of [['error line', notice], ['Ask the agent', ask], ['Retry', retry]]) {
      const partBox = await part.boundingBox()
      assert(`the whole ${label} shows`, within(partBox), JSON.stringify({ inner, partBox }))
    }
    assert('no tile', (await tile.count()) === 0)
  } else {
    assert(`${lang}: the tile names the app and says to turn on its switch, or to drag it in`, (await tile.innerText()).split('\n').map(t => t.trim()).join('|') === `Kiro Crew|${text.caption}`, await tile.innerText())
    assert('no error line', (await page.getByTestId('permission-guide-error').count()) === 0)
    const lines = await tile.locator('div.text-muted').evaluate(el => Math.round(el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).lineHeight)))
    assert(`${lang}: the caption takes at most two lines`, lines <= 2, `${lines} lines: ${text.caption}`)
    const tileBox = await tile.boundingBox()
    assert(`${lang}: the whole tile shows`, within(tileBox), JSON.stringify({ inner, tileBox }))
    const gripBox = await tile.getByTestId('permission-guide-grip').boundingBox()
    assert('a grip at the tile\'s leading edge', gripBox && gripBox.x - tileBox.x < 12, JSON.stringify({ gripBox, tileBox }))
    const upBox = await page.getByTestId('permission-guide-up').boundingBox()
    const headingBox = await page.getByTestId('permission-guide-heading').boundingBox()
    assert('an arrow up before the heading', upBox && upBox.x + upBox.width <= headingBox.x && within(upBox), JSON.stringify({ upBox, headingBox }))
  }
  const lum = await luminanceOf(surface)
  assert(`the surface follows the ${theme} theme`, theme === 'dark' ? lum < 0.2 : lum > 0.6, String(lum))
  if (!name) {
    await context.close()
    return
  }
  const file = `${OUT}/${name}-${theme}.png`
  await page.screenshot({ path: file })
  results.push(file)
  if (failed) {
    // Shot first: the hand-off goes to the main window and this one stays as it was.
    await page.getByRole('button', { name: 'Ask the agent' }).click()
    await page.waitForFunction(() => window.__guideFixture.handoffs.length === 1, null, { timeout: 5_000 })
    const sent = await page.evaluate(() => window.__guideFixture.handoffs[0])
    assert('the prompt goes to the main window', Array.isArray(sent) && sent.length === 1 && sent[0].includes('Could not load the icon to drag'), JSON.stringify(sent))
    assert('nothing loads here', new URL(page.url()).pathname === '/desktop-agent/guide', page.url())
    assert('the guide stays as it was', (await page.getByTestId('permission-guide-error').count()) === 1)
  }
  await context.close()
}

const GUIDE_FRAMES = [
  { grant: 'accessibility', name: 'permission-guide-accessibility' },
  { grant: 'screen_recording', name: 'permission-guide-screen_recording' },
  { grant: 'accessibility', failed: true, name: 'permission-guide-error' },
]

/** ffmpeg, for the video's trim and its .mp4. */
const FFMPEG = process.env.FFMPEG || 'ffmpeg'
/** A row as the chat socket pushes it for the desktop chat. */
const onSlot = row => ({ slot: SLOT, ...row })

/**
 * The panel page for *scene* in *theme*, recorded, once its surface settled:
 * `lead` is how far past `started` that was (the page's load before it is not
 * the panel); `hold`, `settle` and `press` pace a step so the eye can follow it.
 */
async function recordPanel(browser, base, scene, theme = 'light') {
  const dir = mkdtempSync(join(tmpdir(), 'da-video-'))
  const context = await browser.newContext({
    viewport: PANEL, deviceScaleFactor: 2, permissions: ['microphone'],
    recordVideo: { dir, size: PANEL },
  })
  const started = Date.now()
  const { page, ctl } = await openPanel(context, base, theme, scene)
  await surfaceSettled(page)
  // Every frame from here on is read: the surface no wider than what it shows.
  await watchFrames(page)
  const lead = (Date.now() - started) / 1000
  const hold = ms => page.waitForTimeout(ms)
  const settle = async ms => { await surfaceSettled(page); await hold(ms) }
  /** A click, then the pointer off the panel, so no tooltip covers it. */
  const press = async testId => {
    await page.getByTestId(testId).click()
    await page.mouse.move(PANEL.width - 1, PANEL.height - 1)
  }
  return { dir, context, page, ctl, started, lead, hold, settle, press }
}

/** Ends *rec*'s recording and writes it from its `lead` on as `<name>.webm`,
 *  and `<name>.mp4` when ffmpeg runs. Returns the frames it read. */
async function saveVideo(rec, name) {
  const video = rec.page.video()
  const frames = await assertFramesFollow(rec.page, assert, name)
  console.log(`${name}: ${frames.frames} frames read, the widest slack ${JSON.stringify(frames.worst)}, the faintest ghost ${JSON.stringify(frames.faintest)}`)
  await rec.page.close()
  await rec.context.close()
  const raw = await video.path()
  const webm = `${OUT}/${name}.webm`
  const mp4 = `${OUT}/${name}.mp4`
  try {
    const from = ['-y', '-loglevel', 'error', '-ss', rec.lead.toFixed(2), '-i', raw]
    execFileSync(FFMPEG, [...from, '-c:v', 'libvpx-vp9', '-b:v', '0', '-crf', '32', '-an', webm])
    execFileSync(FFMPEG, [...from, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '20', '-movflags', '+faststart', '-an', mp4])
    results.push(webm, mp4)
  } catch (err) {
    if (err.code !== 'ENOENT') throw err
    copyFileSync(raw, webm)
    results.push(webm)
    console.log('no ffmpeg: the video keeps the page load and has no .mp4')
  }
  rmSync(rec.dir, { recursive: true, force: true })
  return frames
}

/** The chat's POSTs a recorded run makes, each taken. */
const takePosts = (path, route, method) => {
  if (method !== 'POST') return false
  if (path === '/api/chat' || path === `/api/chat/slots/${SLOT}/approve`) return json(route, { ok: true }).then(() => true)
  return false
}

/** The speech the panel asked for (`POST /api/voice/synthesize`), newest last. */
const synthesized = []
/** `takePosts`, and each speech request recorded and answered with no audio:
 *  the frame sends that on the socket itself. */
function speechPosts(path, route, method) {
  if (method === 'POST' && path === '/api/voice/synthesize') {
    synthesized.push(route.request().postDataJSON())
    return json(route, { ok: true }).then(() => true)
  }
  return takePosts(path, route, method)
}

/**
 * One run on the one surface, as a video: the pill, a send that folds it to
 * the mark, the mark opened to the island and closed again, an approval that
 * opens it by itself and closes it once allowed, and the mark the finished
 * run leaves. Each step waits for the surface to settle, then holds so the
 * eye can follow it.
 */
async function transitionsVideo(browser, base) {
  const rec = await recordPanel(browser, base, { state: agentState(), input: 'typing', view0: 'pill', routes: takePosts })
  const { page, ctl, hold, settle, press } = rec
  await hold(800)

  // The pill: the person types and sends, and the surface folds to the mark.
  await page.getByTestId('desktop-agent-field').pressSequentially('Add milk to my groceries note', { delay: 30 })
  await hold(250)
  await press('desktop-agent-send')
  ctl.setState(RUNNING)
  await viewIs(page, 'mark')
  for (const row of [LAUNCHED, READ, CLICKING]) {
    await hold(450)
    ctl.push('chat_message', onSlot(row))
  }
  await stepSaid(page, 'Click in Notes')
  await settle(900)

  // The mark opens to the island, and the ghost closes it back.
  await press('desktop-agent-mark')
  await viewIs(page, 'island')
  await settle(1300)
  await press('desktop-agent-collapse')
  await viewIs(page, 'mark')
  await settle(800)

  // An approval opens the island under the pointer; once allowed, it is the mark again.
  ctl.push('chat_message_update', { slot: SLOT, tool_call_id: 'c3', meta: CLICKED.meta })
  ctl.push('chat_message', onSlot(TYPE_CARD))
  await viewIs(page, 'island')
  await page.getByTestId('desktop-agent-approval').waitFor({ timeout: 5_000 })
  await settle(1200)
  await press('desktop-agent-allow')
  await viewIs(page, 'mark')
  for (const row of [TYPED, ENTER]) {
    await hold(350)
    ctl.push('chat_message', onSlot(row))
  }
  await hold(300)
  // The reply streams, the turn ends, and with it the run; the chat the page
  // reads again then holds the whole request.
  ctl.push('chat_chunk', { slot: SLOT, seq: 1, content: DONE_REPLY.content })
  await hold(150)
  ctl.history([REQUEST, LAUNCHED, READ, CLICKED, TYPED, ENTER, DONE_REPLY])
  ctl.push('chat_done', { slot: SLOT, ts: stamp })
  ctl.setState(agentState({ state: 'idle', reason: 'done' }))
  await page.locator('[data-testid="desktop-agent-mark-face"][data-ending="done"]').waitFor({ timeout: 10_000 })
  await settle(1600)
  await leave(page)
  await settle(1600)
  await saveVideo(rec, 'island-transitions')
}

const CALCULATOR = agentState({ state: 'running', target_app: 'Calculator' })
const ASK_CALCULATOR = asked('open Calculator and work out 12 times 7')
const OPENED = call('h1', 'computer_launch_app', { app: 'Calculator' }, true)
const PRESSED = call('h2', 'computer_click', { app: 'Calculator', element: 4 }, true)
const ANSWER = said('12 times 7 is 84. It is on the Calculator display.')

/**
 * A hands-free session, as a video. The shortcut opens listening; the speech
 * stream's words fill the field; the utterance that names the agent leaves it
 * at its endpoint and goes as a request; the run answers under the mark; the
 * session listens on in the pill; and two Escapes close it. The speech stream
 * is the fixture's: it says `ready` as it opens, then the frames below.
 */
async function handsFreeVideo(browser, base) {
  const rec = await recordPanel(browser, base, { state: agentState(), input: 'voice', view0: 'pill', streaming: true, routes: takePosts })
  const { page, ctl, hold, settle } = rec
  await hold(800)

  // The shortcut opens a session: one duplex capture on a stream that ends
  // each utterance on silence.
  await page.evaluate(() => window.__desktopAgentFixture.presses.forEach(cb => cb()))
  await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-ghost"]')?.getAttribute('data-mood') === 'listening', null, { timeout: 10_000 })
  assert('listening', (await statusOf(page)) === 'Listening')
  // The stream opens once the microphone is the capture's.
  for (let waited = 0; ctl.stt.length === 0 && waited < 10_000; waited += 100) await hold(100)
  assert('one speech stream, ended on silence', ctl.stt.length === 1 && new URL(ctl.stt[0].url()).searchParams.get('endpoint') === 'vad', ctl.stt.map(ws => ws.url()).join())
  await settle(900)

  // The words heard fill the field as they come.
  const heard = 'Kiro, open Calculator and work out 12 times 7'
  const words = heard.split(' ')
  for (let n = 1; n <= words.length; n += 1) {
    ctl.hear('partial', { text: words.slice(0, n).join(' ') })
    await hold(140)
  }
  ctl.hear('final', { text: heard })
  await page.waitForFunction(want => document.querySelector('[data-testid="desktop-agent-field"]')?.value === want, heard, { timeout: 5_000 })
  await hold(700)

  // Its end: it named the agent, so it goes as a request without the name.
  ctl.hear('endpoint', { complete: true })
  await viewIs(page, 'mark')
  ctl.setState(CALCULATOR)
  for (const row of [ASK_CALCULATOR, OPENED, PRESSED]) {
    await hold(500)
    ctl.push('chat_message', onSlot(row))
  }
  await settle(900)
  assert('the run reads Working while the session listens', (await statusOf(page)) === 'Working in Calculator', await statusOf(page))

  // The run answers, and the session listens on in the pill.
  ctl.push('chat_chunk', { slot: SLOT, seq: 1, content: ANSWER.content })
  await hold(200)
  ctl.history([ASK_CALCULATOR, OPENED, PRESSED, ANSWER])
  ctl.push('chat_done', { slot: SLOT, ts: stamp })
  ctl.setState(agentState({ state: 'idle', reason: 'done' }))
  await page.locator('[data-testid="desktop-agent-mark-face"][data-ending="done"]').waitFor({ timeout: 10_000 })
  assert('the reply under the mark', (await captionText(page)).includes('84'))
  await settle(1400)
  await leave(page)
  await settle(1400)
  assert('the icon says that the microphone is on', (await page.getByTestId('desktop-agent-icon-mark').getAttribute('data-mark')) === 'mic')
  await comeBack(page)
  await viewIs(page, 'pill')
  await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-ghost"]')?.getAttribute('data-mood') === 'listening', null, { timeout: 10_000 })
  assert('the panel stays up', (await page.evaluate(() => window.__desktopAgentFixture.hidden)) === 0)
  await settle(1400)

  // Two Escapes close the session; the panel stays, idle.
  await page.keyboard.press('Escape')
  await hold(150)
  await page.keyboard.press('Escape')
  await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-ghost"]')?.getAttribute('data-mood') === 'idle', null, { timeout: 5_000 })
  assert('listening closed', (await statusOf(page)) !== 'Listening')
  assert('still shown', (await page.evaluate(() => window.__desktopAgentFixture.hidden)) === 0)
  await settle(1600)
  await saveVideo(rec, 'hands-free-panel')
}

/** Every panel frame: the faces above, then the orb's. */
const KIT = {
  assert, agentState, RUNNING, REQUEST, LAUNCHED, READ, CLICKED, OVERRIDE_ROWS, QUESTION, SLOT, onSlot, panelOf, viewIs, listen, sttOpened, speechPosts, endRun, CLICKING, openIsland, assertDangerStop, TYPE_CARD, showQuestion, said, synthesized, call, openField, stepSaid, leave, comeBack,
}
const ALL_PANEL_SCENES = [
  ...voiceScenes(KIT),
  ...reachScenes(KIT),
  ...armScenes(KIT),
  ...pressScenes(KIT),
  ...stopsScenes(KIT),
  ...PANEL_SCENES,
  ...hideScenes(KIT),
  ...orbScenes({
    assert, agentState, RUNNING, REQUEST, LAUNCHED, READ, CLICKING, CLICKED, TYPE_CARD, OVERRIDE_ROWS, QUESTION, SLOT, onSlot,
    panelOf, viewIs, ghostMoodOf, listen, sttOpened, speechPosts, endRun, REFUSED_ROWS, said, call, assertDangerStop, stepSaid,
  }),
]

async function main() {
  const { srv, base } = await serveDist()
  // A fake microphone, so the listening frame records the way the panel does.
  // A reply's speech plays with no gesture, as the app's window lets it.
  const browser = await chromium.launch({ args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', '--autoplay-policy=no-user-gesture-required'] })
  try {
    if (process.env.DA_SCENES) {
      const wanted = process.env.DA_SCENES.split(',')
      const panel = await browser.newContext({ viewport: PANEL, deviceScaleFactor: 2, permissions: ['microphone'] })
      for (const theme of ['light', 'dark']) {
        for (const scene of ALL_PANEL_SCENES.filter(s => wanted.includes(s.name))) await panelFrame(panel, base, theme, scene)
      }
    } else if (!process.env.DA_ONLY) {
      const panel = await browser.newContext({ viewport: PANEL, deviceScaleFactor: 2, permissions: ['microphone'] })
      for (const theme of ['light', 'dark']) {
        for (const scene of ALL_PANEL_SCENES) await panelFrame(panel, base, theme, scene)
      }
      const settings = await browser.newContext({ viewport: SETTINGS, deviceScaleFactor: 2 })
      for (const theme of ['light', 'dark']) {
        for (const frame of SETTINGS_FRAMES) await settingsFrame(settings, base, theme, frame)
      }
      for (const theme of ['light', 'dark']) {
        for (const frame of GUIDE_FRAMES) await guideFrame(browser, base, theme, frame)
      }
      for (const lang of GUIDE_LOCALES) {
        for (const grant of ['accessibility', 'screen_recording']) await guideFrame(browser, base, 'light', { grant, lang })
      }
      await transitionsVideo(browser, base)
    }
    if (!process.env.DA_SCENES && (!process.env.DA_ONLY || process.env.DA_ONLY === 'hands-free')) await handsFreeVideo(browser, base)
    if (!process.env.DA_SCENES && (!process.env.DA_ONLY || process.env.DA_ONLY === 'rest-orb-hover')) await hideVideos({ record: (scene, theme) => recordPanel(browser, base, scene, theme), save: saveVideo, assert, viewIs, state: { state: agentState({ state: 'idle', reason: 'done' }), input: 'typing', view0: 'pill', rows: [REQUEST, LAUNCHED, DONE_REPLY], bridge: { config: { enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: true, registered: 'Alt+Space', menuBarIcon: true } } } })
    if (!process.env.DA_SCENES && (!process.env.DA_ONLY || process.env.DA_ONLY === 'rest-orb')) await restOrbVideos({ record: (scene, theme) => recordPanel(browser, base, scene, theme), save: saveVideo, assert, viewIs, agentState })
  } finally {
    await browser.close()
    srv.close()
  }
  for (const f of results) console.log('wrote', f)
}

main().catch(err => { console.error(err); process.exit(1) })
