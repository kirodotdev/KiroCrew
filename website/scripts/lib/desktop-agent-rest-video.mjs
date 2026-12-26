/**
 * The rest orb's videos for the desktop agent panel's screenshot harness
 * (`capture-53569-desktop-agent.mjs`, which records them after its other
 * videos, and alone with `DA_ONLY=rest-orb`): the panel at rest as the orb,
 * a press on the orb that grows the typing face with its field taking the
 * keys, and the empty field losing the keys, which folds the face back to
 * the orb. In light (`rest-orb`) and dark (`rest-orb-dark`), each from its
 * first frame at rest, with every frame from there read by the frame probe
 * (`desktop-agent-frame-probe.mjs`): none wider than what it shows, none
 * with an empty orb, and no ring on the edge but for the field's focus.
 *
 * `kit` is the harness's own: `record` opens a recorded panel in a theme,
 * `save` writes it and checks its frames, and `assert`, `viewIs` and
 * `agentState` are its checks and fixtures.
 */
import { watchFrames } from './desktop-agent-frame-probe.mjs'

/** How long the orb rests before the press, and after the fold. */
const AT_REST_MS = 1200
/** How long the typing face holds, its field with the keys. */
const OPEN_MS = 1500

/** The empty field loses the keys, as to another app: the face folds to the orb. */
async function keysLeave(page, viewIs) {
  await page.getByTestId('desktop-agent-field').blur()
  await viewIs(page, 'orb')
}

/** The orb's frame is the orb alone, 36 by 36. */
async function orbAlone(page, assert, label) {
  const frame = await page.getByTestId('desktop-agent-frame').boundingBox()
  assert(`${label}: the orb alone, 36 by 36`, Math.ceil(frame.width) === 36 && Math.ceil(frame.height) === 36, JSON.stringify(frame))
}

/** Records the rest orb's videos, light then dark. */
export async function restOrbVideos({ record, save, assert, viewIs, agentState }) {
  for (const theme of ['light', 'dark']) {
    const name = theme === 'light' ? 'rest-orb' : 'rest-orb-dark'
    const rec = await record({ state: agentState(), input: 'typing', view0: 'pill' }, theme)
    const { page, hold, settle, press } = rec
    // The panel comes to rest before the video starts.
    await page.getByTestId('desktop-agent-field').focus()
    await keysLeave(page, viewIs)
    await settle(0)
    await orbAlone(page, assert, `${name} at the start`)
    await page.evaluate(() => { window.__daFrames.done = true })
    await watchFrames(page)
    rec.lead = (Date.now() - rec.started) / 1000
    await hold(AT_REST_MS)
    await press('desktop-agent-orb')
    await viewIs(page, 'pill')
    const field = page.getByTestId('desktop-agent-field')
    assert(`${name}: the field takes the keys from the press`, await field.evaluate(el => el === document.activeElement))
    await settle(OPEN_MS)
    assert(`${name}: the field is still empty`, (await field.inputValue()) === '')
    await keysLeave(page, viewIs)
    await settle(AT_REST_MS)
    await orbAlone(page, assert, `${name} at the end`)
    await save(rec, name)
  }
}
