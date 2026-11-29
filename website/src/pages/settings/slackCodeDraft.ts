/**
 * The Slack Code slice of the Slack settings draft: its shape, how it is read
 * from GET /api/slack/config and what of it goes into the PUT. Shared by the
 * Slack page (eager) and the code-channel defaults card (its own chunk).
 */
import type { SlackCodeSwitchKey, SlackConfigData, SlackConfigSave } from '../../api/client'
import { INHERIT_MODEL } from '../../components/crew/crewFields'
import { SLACK_CODE_SWITCHES } from './slackCodeSwitches'

/** The Slack Code slice of the Slack settings draft. '' = not set. */
export interface SlackCodeDraft {
  /** Every registered switch, as the draft has it. */
  switches: Record<SlackCodeSwitchKey, boolean>
  /** `slack.code_channel_dispatch`, the sub-toggle under Code channels. Not a
   *  registered switch: it carries no manifest scope. */
  dispatch: boolean
  folder: string
  agent: string
  /** INHERIT_MODEL ('auto') = keep the agent's own model. */
  model: string
  effort: string
  /** One of APPROVAL_MODES; 'ask' (the default) is stored as unset. */
  approval: string
  /** `code_channel_defaults.conductor_mode`, the earlier code-channel-only switch;
   *  no longer drawn, kept so new code channels still follow it while
   *  `slackConductor` is unset. */
  conductorMode: boolean
  /** `slack.conductor_mode`, "Always use conductor mode" in Behavior; null = unset.
   *  The toggle turned back off over an unset key is unset again; only the note's
   *  "Stop for code channels" sets an explicit `false`. */
  slackConductor: boolean | null
}

/** The approval modes a code channel's session can start in, in picker order.
 *  The labels are the session approval picker's own, so the mode reads the same
 *  here and on the session where it can be changed later. */
export const APPROVAL_MODES = ['ask', 'trust_reads', 'trust'] as const

function approvalFromWire(raw: string | null | undefined): string {
  return raw === 'trust_reads' || raw === 'trust' ? raw : 'ask'
}

export function slackCodeDraftFrom(c: SlackConfigData): SlackCodeDraft {
  const d = c.code_channel_defaults
  // The stored folder may be a sidebar path (a hand-edited config) while the
  // picker matches ids only: seed it with the id the server resolved it to. A
  // reference that did not resolve stays as stored, for its warning.
  const resolvedId = d?.folder && !(c.code_channel_warnings ?? []).includes('folder_missing')
    ? c.code_channel_effective?.folder?.id
    : ''
  return {
    switches: Object.fromEntries(SLACK_CODE_SWITCHES.map(k => [k, !!c[k]])) as Record<SlackCodeSwitchKey, boolean>,
    dispatch: c.code_channel_dispatch === true,
    folder: resolvedId || (d?.folder ?? ''),
    agent: d?.agent ?? '',
    model: d?.model ?? INHERIT_MODEL,
    effort: d?.reasoning_effort ?? '',
    approval: approvalFromWire(d?.approval_mode),
    conductorMode: d?.conductor_mode === true,
    slackConductor: typeof c.conductor_mode === 'boolean' ? c.conductor_mode : null,
  }
}

/** "Always use conductor mode" as the runtime reads it, from one GET and the draft.
 *  `config.local.json` unreadable: off everywhere (fail-closed, as the bind and
 *  the save). It pins the earlier key: that value decides code channels. It pins
 *  `slack.conductor_mode`: the server's (overlay-applied) value, never a draft.
 *  Otherwise the draft's `slack.conductor_mode` once set, else the earlier key.
 *  `locked`: either pin (or doubt) disables the toggle and the save leaves it out. */
export function conductorInForce(c: SlackConfigData, d: SlackCodeDraft) {
  const earlierOverlay = c.code_channel_conductor_mode_overlay_state ?? 'absent'
  const newOverlay = c.conductor_mode_overlay_state ?? 'absent'
  const unreadable = earlierOverlay === 'unreadable' || newOverlay === 'unreadable'
  const earlierPinned = earlierOverlay === 'pinned'
  const newPinned = newOverlay === 'pinned'
  const threads: boolean | null = newPinned
    ? (typeof c.conductor_mode === 'boolean' ? c.conductor_mode : null)
    : d.slackConductor
  const earlier = earlierPinned ? c.code_channel_defaults?.conductor_mode === true : d.conductorMode
  return {
    unreadable,
    earlierPinned,
    newPinned,
    locked: unreadable || earlierPinned || newPinned,
    /** `slack.conductor_mode` in force: Conductor threads. */
    threads: !unreadable && threads === true,
    /** Whether `slack.conductor_mode` is set at all (null: the earlier key decides code channels). */
    threadsSet: threads !== null,
    /** New code channels start in conductor mode. */
    codeChannels: !unreadable && (earlierPinned ? earlier : threads ?? earlier),
    /** Only the earlier key turns code channels on. */
    earlierOnly: !unreadable && threads === null && earlier,
  }
}

/** The PUT fields for the Slack Code slice: only what differs from *saved*, so a
 *  save of an unrelated Slack field never re-validates a default (a stored model
 *  that has since become unavailable must not block a token change). A cleared
 *  picker sends null, which clears the stored value. A switch config.local.json
 *  sets (or may) is left out: `conductor_mode` with *conductorLocked* (and
 *  `slack.conductor_mode` with *slackConductorLocked*), and
 *  `code_channel_dispatch` with *dispatchLocked*. The card shows it disabled,
 *  so a draft edit made before the lock landed is not something the person can
 *  see or undo, and sending it would refuse the whole save. */
export function slackCodePayload(d: SlackCodeDraft, saved: SlackCodeDraft, conductorLocked = false, dispatchLocked = false, slackConductorLocked = conductorLocked): Partial<SlackConfigSave> {
  const out: Partial<SlackConfigSave> = {}
  for (const k of SLACK_CODE_SWITCHES) {
    if (d.switches[k] !== saved.switches[k]) out[k] = d.switches[k]
  }
  // On a save that turns Code channels on, the sub-toggle's shown value is sent
  // even when unchanged: the server would otherwise decide helpers from the
  // files as they are now, which a card read earlier may not show, and an off
  // chosen here is then stored as an explicit off.
  const enabling = d.switches.code_channels && !saved.switches.code_channels
  if (!dispatchLocked && (d.dispatch !== saved.dispatch || enabling)) out.code_channel_dispatch = d.dispatch
  if (!slackConductorLocked && d.slackConductor !== null && d.slackConductor !== saved.slackConductor) out.conductor_mode = d.slackConductor
  const wire = (x: SlackCodeDraft) => ({
    folder: x.folder || null,
    agent: x.agent || null,
    model: x.model && x.model !== INHERIT_MODEL ? x.model : null,
    reasoning_effort: x.effort || null,
    approval_mode: x.approval === 'ask' ? null : x.approval,
    conductor_mode: x.conductorMode ? true : null,
  })
  const next = wire(d)
  const prev = wire(saved)
  const changed = (Object.keys(next) as (keyof typeof next)[])
    .filter(k => next[k] !== prev[k])
    .filter(k => !(conductorLocked && k === 'conductor_mode'))
  if (changed.length) {
    out.code_channel_defaults = Object.fromEntries(changed.map(k => [k, next[k]]))
  }
  return out
}
