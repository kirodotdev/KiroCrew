/**
 * Screenshot harness for #53569: the macOS desktop agent's panel and its setup.
 *
 * The panel (`/desktop-agent`) on its transparent window, in light and dark, shot at
 * the size the window takes over a desktop backdrop
 * (`lib/desktop-agent-panel-scenes.mjs`): the icon alone, a run's one line, the field,
 * the run with its Stop, each way a run ends, the cards, the voice's faces and the
 * error lines, and the icon at its smallest, usual and largest size
 * (`lib/desktop-agent-size-scenes.mjs`). Then every card at its longest (`lib/desktop-agent-reach-scenes.mjs`)
 * and under a second click (`lib/desktop-agent-arm-scenes.mjs`), which take no shot.
 * `DA_SCENES=<name>,<name>` runs only those. Then, in light and dark, Settings >
 * Shortcuts with the Ask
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
 *
 * Runs the REAL built SPA (website/dist) on loopback with every /api/** call and
 * the desktop app's bridge (`window.desktopAgentAPI`) answered from fixtures: no
 * gateway. Each frame asserts what its name says, so a wrong frame fails the run.
 *
 * Usage: npm run build && node scripts/capture-53569-desktop-agent.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync, readFileSync, readdirSync } from 'node:fs'
import { createRequire } from 'node:module'
import { serveDist } from './lib/serve-dist.mjs'
import { json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'
import { armScenes } from './lib/desktop-agent-arm-scenes.mjs'
import { holdPresses } from './lib/desktop-agent-page-tools.mjs'
import { assertPanel, panelScenes } from './lib/desktop-agent-panel-scenes.mjs'
import { reachScenes } from './lib/desktop-agent-reach-scenes.mjs'
import { sizeScenes } from './lib/desktop-agent-size-scenes.mjs'

const OUT = process.argv[2] || '/tmp/da-r5-shots'
mkdirSync(OUT, { recursive: true })

const SLOT = 'desktop-1'
/** Room around the panel's largest size, for the backdrop. */
const PANEL = { width: 640, height: 400 }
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
  available: true, reason: '', screenshots: true, speak_replies: false, preview: true,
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
    const firstClicks = new Set()
    window.__desktopAgentFixture = { presses, summons, sizes, firstClicks, hidden: 0, reports: [], passes: [], again: 0, pointer: null, kept: [] }
    window.desktopAgentAPI = {
      // This shell keeps the panel's top-left corner, as preload.js says.
      pinsPanelOrigin: true,
      // The size of the icon the person chose, which the shell keeps.
      iconSize: () => ({ size: 112, least: 36, most: 224, usual: 112, ...cfg.iconSize }),
      keepIconSize: size => { window.__desktopAgentFixture.kept.push(size) },
      getConfig: async () => cfg.config,
      setConfig: async () => cfg.setConfigAnswer,
      onShortcut: cb => { presses.push(cb); return () => {} },
      onSummon: cb => { summons.push(cb); return () => {} },
      // The shell answers true once it took the panel's state, as `invoke` does; each report is kept.
      reportState: async report => { window.__desktopAgentFixture.reports.push(report); return true },
      hidePanel: () => { window.__desktopAgentFixture.hidden += 1 },
      // Clicks go to what lies under the window, or to it: each change is kept.
      passClicks: on => { window.__desktopAgentFixture.passes.push(on) },
      // The click that brings the window its keys, sent by a scene, and how often it was made whole;
      // where the pointer is, as the scene that moved it says (`check-first-click`).
      onFirstClick: cb => { firstClicks.add(cb); return () => firstClicks.delete(cb) },
      pressAgain: async () => { window.__desktopAgentFixture.again += 1; return true },
      pointerAt: async () => window.__desktopAgentFixture.pointer,
      // The shell answers once the window has the size, as `invoke` does.
      setPanelSize: async size => {
        sizes.push(size)
        // A scene whose viewport is the window, no more.
        await window.__fitWindow?.(size)
        // A window that makes room only once the scene lets it (`check-early-enter`).
        const shell = window.__desktopAgentFixture
        return shell.holdsSize ? new Promise(done => { shell.makeRoom = () => { shell.holdsSize = false; done(true) } }) : true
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

/** The surface has reached the size its face asks for and the face it left
 *  has faded out. */
async function surfaceSettled(page) {
  await page.locator('[data-desktop-agent-surface][data-morphing="false"]').waitFor({ state: 'attached', timeout: 10_000 })
  await page.waitForFunction(() => document.querySelector('[data-testid="desktop-agent-leaving"]')?.childElementCount === 0, null, { timeout: 10_000 })
}

/** The desktop a transparent window floats over, painted under its page. With more room
 *  than the window has (*wide*), the page's frame stays at the left, as in the window. */
function paintBackdrop(page, theme, wide = false) {
  return page.addInitScript(([bg, frame]) => {
    addEventListener('DOMContentLoaded', () => {
      const style = document.createElement('style')
      style.textContent = `html, html body { background: ${bg} !important; min-height: 100vh; } ${frame}`
      document.head.appendChild(style)
    })
  }, [BACKDROP[theme], wide ? '[data-testid="desktop-agent-frame"] { margin-left: 0 !important; }' : ''])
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
/** A press on the icon asks for the field, which a warning shows by itself. */
async function openField(page) {
  await page.locator('[data-testid="desktop-agent-panel"][data-ready="true"], [data-testid="desktop-agent-state-error"]').first().waitFor({ timeout: 20_000 })
  await page.waitForTimeout(300)
  await page.evaluate(() => document.querySelector('[data-view="orb"] [data-testid="desktop-agent-orb"]')?.click())
  await viewIs(page, 'pill')
}

/**
 * The panel page for *scene*. `routes` answers paths beyond the boot set
 * first. `ctl.setState` answers the State with *next* from now on and pushes
 * it on the socket, as the gateway does; `ctl.push` sends any socket frame,
 * and `ctl.history` is the chat's rows (and any other field) a later read of it answers.
 * `unattended` leaves the panel to a scene that shows it with nobody there.
 * `ctl.stt` holds the speech streams the panel opened (`/api/ws/stt`), each
 * told `ready` as it opens; `ctl.hear` sends a frame on the newest.
 */
async function openPanel(context, base, theme, scene, made) {
  const page = await context.newPage()
  made(page)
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
  if (scene.fitsWindow) await scene.fitsWindow(page)
  await Promise.all([paintBackdrop(page, theme, !scene.fitsWindow), scene.reducedMotion && page.emulateMedia({ reducedMotion: 'reduce' })])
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
 * once the surface has settled, and what holds of every frame (`assertPanel`) before the
 * shot. `keepPointer` leaves the pointer where `act` put it. A scene with `shot: false`
 * is its `act` alone, with its asserts, and with `once` it runs in light alone; `clock`
 * gives it a page clock of its own. `fitsWindow` makes the page's viewport the window.
 */
async function panelFrame(context, base, theme, scene) {
  if (scene.once && theme !== 'light') return
  const own = scene.clock ? await context.browser().newContext({ viewport: PANEL, deviceScaleFactor: 2, permissions: ['microphone'] }) : null
  await own?.clock.install()
  let page
  try {
    const { ctl } = await openPanel(own ?? context, base, theme, scene, made => { page = made })
    if (scene.act) await scene.act(page, ctl)
    if (scene.shot === false) {
      console.log('checked', scene.name, theme)
      return
    }
    await surfaceSettled(page)
    await page.waitForTimeout(200)
    await scene.check(page)
    await surfaceSettled(page)
    // The pointer goes off the panel, so no tooltip covers it.
    if (!scene.keepPointer) await page.mouse.move(PANEL.width - 1, PANEL.height - 1)
    await assertPanel(page, assert, scene.name, scene.bridge?.iconSize?.size)
    await snapPanel(page, scene.name, theme)
  } catch (err) {
    failures.push(`${scene.name} ${theme}: ${String(err?.message ?? err).slice(0, 700)}`)
  } finally {
    await (own ?? page)?.close()
  }
}
/** The panel scenes that did not hold: each is told, and the run fails at its end. */
const failures = []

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
/** The gateway sends the question card, and the panel shows it. */
async function showQuestion(page, ctl) {
  await page.waitForTimeout(500)
  ctl.push('question_card', QUESTION)
  await page.getByTestId('desktop-agent-question').getByText('Which note should I add it to?').waitFor({ timeout: 5_000 })
}
/** Ends the live run with *next* and waits for the glyph, or the icon's mark, it leaves. The State
 *  goes again each second until that face shows: a push made before the
 *  page's socket opened reaches no one. The chat's rows are in first: a run
 *  that ends before the page has any step of it leaves no face. */
async function endRun(page, ctl, next, ending) {
  for (let waited = 0; ctl.reads() === 0 && waited < 20_000; waited += 100) await page.waitForTimeout(100)
  await page.waitForTimeout(400)
  const face = page.locator(`[data-testid="desktop-agent-slot"][data-desktop-agent-slot="${ending.replace('-', '')}"], [data-testid="desktop-agent-icon-mark"][data-mark="${ending.replace('-', '')}"]`)
  for (let tries = 0; tries < 10; tries += 1) {
    ctl.setState(next)
    if (await face.waitFor({ timeout: 1_000 }).then(() => true, () => false)) return
  }
  await face.waitFor({ timeout: 1_000 })
}
/** Settings > Computer Use: the keystone config and the setup document. */
const cuConfig = (over = {}) => ({
  enabled: false, supported: true, platform: 'macos', reason: '',
  max_tree_nodes: 1200, max_tree_depth: 64, text_limit: 500, attach_screenshot: false,
  screenshot_max_px: 1280, screenshot_jpeg_quality: 55, cursor_motion: false, cursor_motion_supported: true,
  live: { enabled: false, max_fps: 4, max_fps_choices: [1, 2, 4] }, keep_screen_awake: false,
  allowed_apps: [], extra_denied_apps: [],
  permissions: { accessibility: 'missing', screen_recording: 'missing', responsible: { kind: 'app', name: 'Kiro Crew' } },
  limits: { max_tree_nodes: [1, 5000], screenshot_max_px: [320, 4096] },
  desktop_agent_screenshots: true,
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
  await page.goto(`${base}/settings/${frame.tab}${frame.query ?? ''}`, { waitUntil: 'domcontentloaded' })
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
  // A frame can begin at a card above it (`from`).
  const start = frame.from ? await page.getByTestId(frame.from).boundingBox() : box
  const top = Math.max(0, start.y - pad)
  await page.screenshot({ path: file, clip: { x: 0, y: top, width: SETTINGS.width, height: Math.min(SETTINGS.height - top, box.y + box.height + pad - top) } })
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
      assert('Computer Use: a state, no button', (await page.getByTestId('desktop-agent-needs-computer-use').innerText()) === 'Needs Computer Use')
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
      assert('renamed switch', (await page.getByTestId('desktop-agent-card').innerText()).includes('Screenshots and live view in Ask Kiro Crew'))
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
      assert('mic done', await isDone(page, 'desktop-agent-step-mic'))
      for (const grant of ['accessibility', 'screen_recording']) {
        assert(`${grant} allowed`, (await page.getByTestId(`permissions-row-${grant}`).getAttribute('data-view')) === 'on')
      }
      assert('shortcut checked, not Off', (await page.getByTestId('desktop-agent-shortcut-off').count()) === 0)
      assert('shortcut on', (await page.getByTestId('desktop-agent-shortcut-row').getAttribute('data-enabled')) === 'true')
    },
  },
  // Where the chat's live card sends the person while the gateway may not record the screen:
  // the grant is off, or on and not the running app's yet. The button is on the row below.
  ...[
    ['allow', 'missing', 'Needs permission'],
    ['restart', 'granted', 'Needs restart'],
  ].map(([view, reading, badge]) => ({
    name: `setup-status-recording-${view}`, tab: 'computer-use', query: '?highlight=key%3Acomputer-use-status', from: 'cu-main-card',
    bridge: { config: { enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: true }, grants: { ...GRANTED, screen_recording: reading } },
    config: { enabled: true, permissions: { ...GRANTED, screen_recording: reading, may_record: false, responsible: { kind: 'this_app', name: 'Kiro Crew' } } },
    act: async page => { await page.locator(`[data-testid="permissions-row-screen_recording"][data-view="${view}"]`).waitFor({ timeout: 10_000 }) },
    check: async page => {
      const status = page.locator('[data-setting-key="computer-use-status"]')
      const says = (await status.innerText()).split('\n').map(line => line.trim()).filter(Boolean)
      assert('the status is the badge alone', String(says) === String(['Setup', badge]), String(says))
      assert('the link outlines it', (await status.evaluate(el => el.style.outlineOffset)) === '4px')
    },
  })),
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

/** A row as the chat socket pushes it for the desktop chat. */
const onSlot = row => ({ slot: SLOT, ...row })

/** The chat's POSTs a run makes, each taken. */
const takePosts = (path, route, method) => {
  if (method !== 'POST') return false
  if (path === '/api/chat' || path === `/api/chat/slots/${SLOT}/approve`) return json(route, { ok: true }).then(() => true)
  return false
}

/** `takePosts`, and each speech request answered with no audio. */
function speechPosts(path, route, method) {
  if (method === 'POST' && path === '/api/voice/synthesize') {
    return json(route, { ok: true }).then(() => true)
  }
  return takePosts(path, route, method)
}

const KIT = {
  assert, agentState, stamp, RUNNING, REQUEST, LAUNCHED, READ, CLICKED, TYPED, ENTER, TYPE_CARD, SPAWN_CARD, REFUSED_ROWS, OVERRIDE_ROWS, QUESTION, DONE_REPLY, HELPERS_REPLY, SLOT, said,
  onSlot, viewIs, listen, sttOpened, speechPosts, endRun, openField, showQuestion,
}
const ALL_PANEL_SCENES = [...panelScenes(KIT), ...sizeScenes(KIT), ...reachScenes(KIT), ...armScenes(KIT)]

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
    } else {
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
    }
  } finally {
    await browser.close()
    srv.close()
  }
  for (const f of results) console.log('wrote', f)
  if (failures.length) throw new Error(`${failures.length} panel scenes did not hold:\n${failures.join('\n')}`)
}

main().catch(err => { console.error(err); process.exit(1) })
