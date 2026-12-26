/**
 * The transcript and pins of the Pinned memory capture, shared by the scene that
 * renders them and the runner that answers the scene's reads. One copy, because
 * the slot read REPLACES the preloaded transcript: two copies that drift blank it.
 *
 * Plain `.mjs` deliberately: the runner is a node script and cannot import `.tsx`.
 */

const LESSON =
  'Every command a person has to run by hand (post scripts, overrides, sign-ins) goes in a run card with a one-line summary of what it does, '
  + 'never in a plain code block. One card per command, so each one can be run and checked on its own, and the summary names what the '
  + 'command changes and where, in facts only, with no persuasion.'
const RULE =
  'Before any push to a release branch, check the line count of every file the pick touches on that branch itself: a release base can already '
  + 'sit at the 2,000-line cap even when main has room. If a pick goes over, stop and ask; the accepted fix is a release-only comment trim, '
  + 'named in the commit and in the pull request body.'
const REVIEW =
  'When a review finds the same kind of problem a third time, stop patching the same place: name the class, list every place it occurs, '
  + 'fix or test all of them in one push, and if that is not possible, narrow the change or defer it with an issue and a test that pins it. '
  + 'A review comment alone is never a reason to widen what the change does.'
const EPISODE =
  'On 3 December the release check failed because a picked change took one file past the line cap on the release branch while main still '
  + 'had room. The pick was trimmed on the release branch only, the commit and the pull request said so, and the check passed on the next run. '
  + 'Since then every pick runs the line-cap check on its own branch before it is pushed.'
const SHOTS =
  'Every interface change ships with screenshots of the real screen at desktop and phone widths, in the light and the dark theme, '
  + 'taken from the head that is under review. A frame from an older head is replaced before anyone is asked to look at it, and each frame '
  + 'is checked by eye for cut text, overlap and contrast before it is shared.'
const SCOPE =
  'A fix stays inside what the change set out to do. A problem found on the way that is outside that goal gets its own issue, with what '
  + 'was seen and where, instead of a quiet extra edit in the same pull request; a defect in code the change itself adds or touches is '
  + 'always fixed in the same change.'
const FACT = 'Reply in Simplified Chinese; code, commands, paths and error text stay as they are.'

/** The pins `GET /api/chat/slots/slot-a/pinned-memory` answers, newest first. */
export function pinnedMemoryCapturePins(scene) {
  const one = [{ kind: 'lesson', id: 'lesson.0a1b2c3d4e5f', pinned_at: 1764860400, text: LESSON }]
  if (scene !== 'many') return one
  // Enough to overflow the panel at both widths, so the oldest pin starts out of view.
  return [
    { kind: 'fact', id: 'user.reply_language', pinned_at: 1764864000, text: FACT },
    { kind: 'lesson', id: 'lesson.1a2b3c4d5e6f', pinned_at: 1764863900, text: SHOTS },
    { kind: 'lesson', id: 'lesson.6f5e4d3c2b1a', pinned_at: 1764863700, text: SCOPE },
    { kind: 'lesson', id: 'lesson.9f8e7d6c5b4a', pinned_at: 1764863400, text: RULE },
    { kind: 'lesson', id: 'lesson.5e6f7a8b9c0d', pinned_at: 1764862800, text: REVIEW },
    { kind: 'episode', id: 'ep-20261203-01', pinned_at: 1764862200, text: EPISODE },
    ...one,
  ]
}

const quote = text => (text.length <= 80 ? text : `${text.slice(0, 79)}\u2026`)

/** The chat rows: a short exchange, then the line each pin wrote. */
export function pinnedMemoryCaptureMessages(scene) {
  const rows = [
    { role: 'user', content: 'Pin the rule about run cards to this chat, please.', cls: '', ts: '2026-12-04T15:00:00Z' },
    { role: 'assistant', content: 'Pinned. I will keep it in front of me for the rest of this chat.', cls: '', ts: '2026-12-04T15:00:20Z' },
  ]
  const pins = [...pinnedMemoryCapturePins(scene)].reverse()
  pins.forEach((pin, i) => {
    rows.push({
      role: 'card',
      content: `Pinned: ${quote(pin.text)}`,
      cls: 'msg msg-card',
      ts: `2026-12-04T15:0${1 + i}:00Z`,
      meta: {
        mid: `pin-row-${i}`,
        kind: 'pinned_memory_notice',
        reason: 'pinned',
        memory: { kind: pin.kind, id: pin.id },
        card: { surface: 'pinned', id: `row${i}`, slot: 'slot-a', status: 'pinned', text: quote(pin.text) },
      },
    })
  })
  return rows
}
