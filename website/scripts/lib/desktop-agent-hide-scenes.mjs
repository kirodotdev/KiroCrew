/**
 * The button that hides the desktop agent's panel, for the panel's screenshot
 * harness (`capture-53569-desktop-agent.mjs`): the line under it at rest, while
 * the person types and while the panel listens, the line while no shortcut works,
 * and that line in every language on the narrowest face that shows it; and the
 * video of the pointer that comes onto the resting ghost, onto the button and
 * off again, then of the typing row, where New gives way to Send and comes back
 * (`rest-orb-hover`, light and dark). A page has no pointer of its own in a
 * recording, so the video draws one where the mouse is.
 */
import { LANGS, speakIn } from './desktop-agent-languages.mjs'
import { watchFrames } from './desktop-agent-frame-probe.mjs'

/** The pointer rests on the button that hides the panel. */
async function hoverHide(page) {
  const box = await page.locator('[data-desktop-agent-face] [data-desktop-agent-hide]').boundingBox()
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 4 })
}

/** The panel rests as the icon, and the pointer is on it. */
async function pointAtOrb(page, viewIs) {
  await viewIs(page, 'orb')
  await page.mouse.move(18, 18)
  await page.locator('[data-testid="desktop-agent-rest"][data-revealed="true"]').waitFor({ timeout: 5_000 })
}

export function hideScenes({ assert, agentState, viewIs, openField, listen, sttOpened, speechPosts }) {
  /** The line reads in full inside the face, and the pointer is still on the
   *  button. Returns the face's size. */
  async function hideLineWhole(page) {
    const seen = await page.evaluate(() => {
      const box = el => { const r = el.getBoundingClientRect(); return { left: r.left, top: r.top, right: r.right, bottom: r.bottom } }
      const line = document.querySelector('[data-desktop-agent-face] [data-testid="desktop-agent-hide-tip"]')
      const range = document.createRange()
      range.selectNodeContents(line)
      return { face: box(document.querySelector('[data-desktop-agent-surface]')), words: box(range), button: box(document.querySelector('[data-desktop-agent-face] [data-desktop-agent-hide]')), hovered: document.querySelector('[data-desktop-agent-face] [data-desktop-agent-hide]').matches(':hover') }
    })
    const { face, words, button } = seen
    assert('the line whole inside the face, under the button', words.left >= face.left + 8 && words.right <= face.right - 8 && words.bottom <= face.bottom && words.top >= button.bottom, JSON.stringify(seen))
    assert('the pointer is still on the button', seen.hovered)
    return `${Math.round(face.right - face.left)}x${Math.round(face.bottom - face.top)}`
  }

  return [
    // The button's line, once the pointer rested on it: a row of the face, whole
    // inside the window, with the button still under the pointer.
    ...[
      { name: 'panel-rest-hide-line', view0: 'orb', says: 'Hide. Open it again with {{shortcut}}.', to: page => pointAtOrb(page, viewIs) },
      { name: 'panel-typing-hide-line', says: 'Hide. Open it again with {{shortcut}}.', to: async () => {} },
      { name: 'panel-listening-hide-line', voice: true, says: 'Stop and hide. Open it again with {{shortcut}}.', to: async (page, ctl) => { await listen(page); await sttOpened(page, ctl) } },
      { name: 'panel-rest-hide-line-no-shortcut', view0: 'orb', hotkey: '', says: 'Hide. Open it again from the menu bar.', to: page => pointAtOrb(page, viewIs) },
    ].map(({ name, view0 = 'pill', voice = false, hotkey = 'Alt+Space', says, to }) => ({
      name,
      state: agentState(),
      input: voice ? 'voice' : 'typing',
      streaming: voice,
      view0,
      keepPointer: true,
      bridge: { config: { enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: true, registered: hotkey, menuBarIcon: true } },
      act: async (page, ctl) => {
        await to(page, ctl)
        await page.waitForTimeout(500)
        await hoverHide(page)
        await page.getByTestId('desktop-agent-hide-tip').waitFor({ timeout: 5_000 })
      },
      check: async page => {
        const line = page.getByTestId('desktop-agent-hide-tip')
        // The page spells the shortcut as its platform does.
        const shortcut = await page.evaluate(() => (/Mac/.test(navigator.platform) ? '⌥Space' : 'Alt+Space'))
        assert('the line says it', (await line.innerText()).trim() === says.replace('{{shortcut}}', shortcut), await line.innerText())
        await hideLineWhole(page)
      },
    })),
    {
      // Outside the circle, and outside a bar's round ends, clicks are for the app
      // under the window, and the pointer opens nothing. On the face they are its own.
      name: 'check-clear-corners',
      shot: false,
      once: true,
      state: agentState(),
      input: 'typing',
      unattended: true,
      view0: 'orb',
      act: async page => {
        const passes = () => page.evaluate(() => window.__desktopAgentFixture.passes)
        const frame = async () => page.getByTestId('desktop-agent-frame').boundingBox()
        const corners = ({ x, y, width, height }) => [[x + 1, y + 1], [x + width - 2, y + 1], [x + 1, y + height - 2], [x + width - 2, y + height - 2]]
        for (const [cx, cy] of corners(await frame())) {
          await page.mouse.move(300, 300)
          await page.mouse.move(cx, cy)
          await page.waitForTimeout(300)
          assert(`a click at ${cx}, ${cy} goes past the icon`, (await passes()).at(-1) === true, JSON.stringify(await passes()))
          assert('and the hover opened nothing', (await frame()).width === 36)
        }
        await page.mouse.move(18, 18)
        await page.waitForFunction(() => window.__desktopAgentFixture.passes.at(-1) === false, null, { timeout: 2_000 })
        await page.getByTestId('desktop-agent-orb').click()
        await viewIs(page, 'pill')
        await page.waitForTimeout(500)
        for (const [cx, cy] of corners(await frame())) {
          await page.mouse.move(cx, cy)
          assert(`a click at ${cx}, ${cy} goes past the row`, (await passes()).at(-1) === true)
          await page.mouse.move(120, 18)
          assert('and is the row\'s again', (await passes()).at(-1) === false)
        }
      },
    },
    {
      // The line in each language, on the narrowest faces that show it.
      name: 'check-hide-line-languages',
      routes: speechPosts,
      shot: false,
      once: true,
      state: agentState(),
      input: 'voice',
      streaming: true,
      view0: 'pill',
      bridge: { config: { enabled: true, hotkey: 'Command+Shift+Space', suggested: 'Alt+Space', offered: true, registered: 'Command+Shift+Space', menuBarIcon: true } },
      act: async page => {
        const got = {}
        for (const lang of LANGS) {
          await page.reload({ waitUntil: 'domcontentloaded' })
          await openField(page)
          await listen(page)
          await speakIn(page, lang)
          await page.waitForTimeout(500)
          await hoverHide(page)
          await page.getByTestId('desktop-agent-hide-tip').waitFor({ timeout: 5_000 })
          await page.waitForTimeout(600)
          got[lang] = await hideLineWhole(page)
        }
        console.log('check-hide-line-languages', JSON.stringify(got))
      },
    },
  ]
}

/** How long each step of the video holds. */
const STEP_MS = 1100

/** Records the pointer on the resting panel and the typing row's New. */
export async function hideVideos({ record, save, assert, viewIs, state }) {
  for (const theme of ['light', 'dark']) {
    const name = theme === 'light' ? 'rest-orb-hover' : 'rest-orb-hover-dark'
    const rec = await record({ ...state, unattended: true, view0: 'orb' }, theme)
    const { page, hold, settle } = rec
    await page.evaluate(() => {
      const dot = document.createElement('div')
      dot.style.cssText = 'position:fixed;z-index:99;left:-20px;top:-20px;width:12px;height:12px;margin:-6px;border-radius:50%;background:rgba(255,80,0,.75);box-shadow:0 0 0 2px #fff;pointer-events:none'
      document.body.append(dot)
      addEventListener('mousemove', e => { dot.style.left = `${e.clientX}px`; dot.style.top = `${e.clientY}px` }, true)
    })
    const go = (x, y) => page.mouse.move(x, y, { steps: 25 })
    const field = page.getByTestId('desktop-agent-field')
    await go(200, 160)
    await settle(0)
    await page.evaluate(() => { window.__daFrames.done = true })
    await watchFrames(page)
    rec.lead = (Date.now() - rec.started) / 1000
    await hold(STEP_MS)
    await go(18, 18)
    await settle(STEP_MS)
    await go(52, 18)
    await page.getByTestId('desktop-agent-hide-tip').waitFor({ timeout: 5_000 })
    await settle(STEP_MS * 2)
    await go(200, 160)
    await settle(STEP_MS)
    const at = await page.getByTestId('desktop-agent-frame').boundingBox()
    assert(`${name}: the ghost alone again`, Math.ceil(at.width) === 36 && Math.ceil(at.height) === 36, JSON.stringify(at))
    await go(18, 18)
    await page.mouse.click(18, 18)
    await viewIs(page, 'pill')
    await go(200, 160)
    await page.getByTestId('desktop-agent-new').waitFor({ timeout: 5_000 })
    await settle(STEP_MS)
    await field.pressSequentially('and eggs', { delay: 60 })
    assert(`${name}: Send in New's place`, (await page.getByTestId('desktop-agent-new').count()) === 0 && await page.getByTestId('desktop-agent-send').isVisible())
    await settle(STEP_MS)
    await field.fill('')
    await page.getByTestId('desktop-agent-new').waitFor({ timeout: 5_000 })
    await settle(STEP_MS)
    await save(rec, name)
  }
}
