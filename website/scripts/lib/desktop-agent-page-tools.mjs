/**
 * What the desktop agent panel's scenes share for `capture-53569-desktop-agent.mjs`:
 * a press held as long as a person holds one, the page's clock held still, and a run
 * that a hands-free session's request starts.
 */

/** How long a press of the harness is held, in ms: a quick one of a person. */
export const HELD_MS = 120

/** Every `click()` of *page*'s locators and mouse is held `HELD_MS`. The app's buttons
 *  shrink while they are held, so a click with no time in it hits a button that never
 *  had that size. */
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

/** Holds *page*'s clock, which its context installed before the page loaded:
 *  no timer fires and no script's frame runs until `clock.runFor`. */
export async function holdClock(page) {
  // The page's clock runs on while a call comes back, and it pauses only at a
  // time still to come: a little past what it reads now, further if that passed too.
  for (const ahead of [5, 20, 60]) {
    const at = await page.evaluate(() => Date.now()) + ahead
    if (await page.clock.pauseAt(at).then(() => true, () => false)) return
  }
  await page.clock.pauseAt(await page.evaluate(() => Date.now()) + 120)
}

/** A session's request starts a run, and *rows* come: with the harness's helpers, a
 *  function of the page, its `ctl` and the rows. */
export function sessionRuns({ RUNNING, listen, sttOpened, viewIs, onSlot }) {
  return async (page, ctl, rows) => {
    await listen(page)
    await sttOpened(page, ctl)
    ctl.hear('final', { text: 'Kiro, add milk to my groceries note' })
    ctl.hear('endpoint', { complete: true })
    ctl.setState(RUNNING)
    await viewIs(page, 'island')
    // The request's own row comes as its send is over, and a step pushed before that row
    // would be the run's before.
    await page.locator('[data-testid="desktop-agent-ring"]:not([data-ring="sending"])').waitFor({ timeout: 10_000 })
    // A read of the chat that lands after the pushes answers the same rows,
    // and a push made before the page's socket opened reaches no one.
    ctl.history(rows)
    for (let waited = 0; ctl.sockets.length === 0 && waited < 10_000; waited += 100) await page.waitForTimeout(100)
    for (const row of rows) ctl.push('chat_message', onSlot(row))
  }
}
