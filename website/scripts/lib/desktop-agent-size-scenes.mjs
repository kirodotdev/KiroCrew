/**
 * The desktop agent panel's icon at the sizes a person can give it, for
 * `capture-53569-desktop-agent.mjs`: at its smallest, usual and largest with the pointer on
 * it, so its grip shows and leaves the ghost free, and at the two ends with nobody there. `check-icon-drag` drags the
 * grip in a viewport that is the window, placed as the shell places it.
 */
import { assertPanel } from './desktop-agent-panel-scenes.mjs'

const [LEAST, USUAL, MOST] = [36, 112, 224]
const ROW = 44
const GRIP = '[data-testid="desktop-agent-icon-grip"]'

/** The icon's and the grip's middle and size, whether the grip is drawn, and what is pressed there. */
const readGrip = page => page.evaluate(sel => {
  const at = el => { const r = el.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2, size: r.width } }
  const el = document.querySelector(sel)
  const grip = at(el)
  return { grip, icon: at(document.querySelector('[data-desktop-agent-icon]')), drawn: getComputedStyle(el).opacity === '1', hit: el.contains(document.elementFromPoint(grip.x, grip.y)) }
}, GRIP)

export function sizeScenes({ assert, agentState, viewIs }) {
  const quiet = { unattended: true, state: agentState(), input: 'typing', view0: 'orb', bridge: { config: { enabled: true, hotkey: 'Alt+Space', suggested: 'Alt+Space', offered: true, registered: 'Alt+Space', menuBarIcon: true, stopsOutside: true } } }
  const sized = size => ({ ...quiet, bridge: { ...quiet.bridge, iconSize: { size } } })
  const over = async (page, size) => { await page.mouse.move(size / 2, Math.max(size, ROW) / 2); await viewIs(page, 'pill'); await page.waitForTimeout(400) }

  return [
    ...[LEAST, MOST].map(size => ({
      name: `panel-icon-${size}-rest`, ...sized(size),
      check: async page => assert('no grip with nobody there', !(await readGrip(page)).drawn),
    })),
    ...[LEAST, USUAL, MOST].map(size => ({
      name: `panel-icon-${size}`, ...sized(size), keepPointer: true,
      act: page => over(page, size),
      check: async page => {
        const { grip, icon, drawn, hit } = await readGrip(page)
        const far = Math.hypot(grip.x - icon.x, grip.y - icon.y) + grip.size / 2
        // At the smallest size it stands over the edge, up to the end of the pill's row.
        const out = size === LEAST ? 9 : 0
        assert('the grip shows, at the edge of the round', drawn && hit && far <= size / 2 + out && far > size / 2 + out - 3, JSON.stringify({ grip, icon, far }))
        assert('it is clear of the ghost and in the window', far - grip.size > size * 0.3 && grip.y + grip.size / 2 <= Math.max(size, ROW), JSON.stringify({ grip, icon, far }))
        assert('at the lower right', Math.abs((grip.x - icon.x) - (grip.y - icon.y)) < 0.6 && grip.x > icon.x)
      },
    })),
    {
      name: 'check-icon-drag', shot: false, once: true, ...quiet,
      fitsWindow: async page => {
        // The shell centers the window on the icon the page tells of, and keeps its left edge otherwise.
        page.windowAt = { left: 720 - USUAL / 2, icon: USUAL }
        // The browser takes a viewport for the display, too.
        await page.addInitScript(() => { for (const [side, size] of [['width', 1440], ['availWidth', 1440], ['availHeight', 875]]) Object.defineProperty(screen, side, { configurable: true, get: () => size }) })
        await page.exposeFunction('__fitWindow', async size => {
          if (size.icon !== page.windowAt.icon) page.windowAt = { left: 720 - size.icon / 2, icon: size.icon }
          await page.setViewportSize({ width: Math.ceil(size.width), height: Math.ceil(size.height) })
        })
      },
      act: async page => {
        const told = () => page.evaluate(() => window.__desktopAgentFixture)
        const middle = async () => { const { icon } = await readGrip(page); return { x: page.windowAt.left + icon.x, y: icon.y - icon.size / 2, size: icon.size } }
        const holds = async (name, size) => {
          const now = await middle()
          assert(`${name}: the icon is ${size} pt, in the middle and at the top it had`, Math.abs(now.size - size) < 0.6 && Math.abs(now.x - 720) < 0.6 && now.y >= 0 && now.y < 4.6, JSON.stringify(now))
        }
        const drag = async (way, size) => {
          await page.mouse.move(8, 60)
          await page.mouse.move((await middle()).size / 2, 60)
          await page.waitForTimeout(700)
          const { grip } = await readGrip(page)
          const presses = (await told()).sizes.length
          await page.mouse.move(grip.x, grip.y)
          await page.mouse.down()
          for (let step = 1; step <= 10; step += 1) {
            await page.mouse.move(grip.x + (way * step) / 10, grip.y + (way * step) / 10)
            await page.waitForTimeout(30)
          }
          await page.waitForTimeout(300)
          await holds(`dragged by ${way}, held`, size)
          const during = (await told()).sizes.slice(presses)
          assert('the window takes the room of the largest icon and the widest pill once', new Set(during.map(s => JSON.stringify(s))).size === 1 && during[0].width === 584 && during[0].icon === MOST, JSON.stringify(during))
          await page.mouse.up()
          // The pointer can be off the smaller icon, and then the pill draws back first.
          await page.waitForTimeout(2_500)
          await holds(`dragged by ${way}, let go`, size)
          assert('the app keeps the size', (await told()).kept.at(-1) === size, JSON.stringify((await told()).kept))
          await assertPanel(page, assert, `dragged by ${way}`, size)
        }
        await holds('at first', USUAL)
        await drag(40, USUAL + 66)
        await drag(-60, USUAL + 66 - 100)
      },
    },
  ]
}
