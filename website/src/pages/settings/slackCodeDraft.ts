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
  /** `slack.conductor_mode`, "Always use conductor mode": the switch in the page's
   *  Behavior section. Kept in this slice because it also decides a new code
   *  channel's agent, which the defaults card previews. On while the switch is
   *  unchosen and the earlier code-channel key is on (see `conductorCodeOnly`). */
  conductorMode: boolean
  /** Conductor mode is on for new code channels only, through the earlier
   *  code-channel key, and does not yet cover new Slack threads. */
  conductorCodeOnly: boolean
}

/** Whether new code channels still run in conductor mode on the earlier
 *  code-channel key: the switch was never chosen and that key is on. The switch
 *  is drawn on, and the page says it covers code channels only. */
export function conductorModeFromEarlierKey(c: SlackConfigData): boolean {
  return c.conductor_mode == null && c.code_channel_defaults?.conductor_mode === true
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
  const codeOnly = conductorModeFromEarlierKey(c)
  return {
    switches: Object.fromEntries(SLACK_CODE_SWITCHES.map(k => [k, !!c[k]])) as Record<SlackCodeSwitchKey, boolean>,
    dispatch: c.code_channel_dispatch === true,
    folder: resolvedId || (d?.folder ?? ''),
    agent: d?.agent ?? '',
    model: d?.model ?? INHERIT_MODEL,
    effort: d?.reasoning_effort ?? '',
    approval: approvalFromWire(d?.approval_mode),
    conductorMode: c.conductor_mode === true || codeOnly,
    conductorCodeOnly: codeOnly,
  }
}

/** The PUT fields for the Slack Code slice: only what differs from *saved*, so a
 *  save of an unrelated Slack field never re-validates a default (a stored model
 *  that has since become unavailable must not block a token change). A cleared
 *  picker sends null, which clears the stored value. A switch config.local.json
 *  sets (or may) is left out: `conductor_mode` with *conductorLocked*, and
 *  `code_channel_dispatch` with *dispatchLocked*. The card shows it disabled,
 *  so a draft edit made before the lock landed is not something the person can
 *  see or undo, and sending it would refuse the whole save. */
export function slackCodePayload(d: SlackCodeDraft, saved: SlackCodeDraft, conductorLocked = false, dispatchLocked = false): Partial<SlackConfigSave> {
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
  // An off is sent as false, which the server stores: it then wins over the
  // earlier code-channel key too. On the earlier key alone, an untouched switch
  // sends nothing, so it stays unchosen; widening it to threads sends true.
  if (!conductorLocked && (d.conductorMode !== saved.conductorMode || d.conductorCodeOnly !== saved.conductorCodeOnly)) {
    out.conductor_mode = d.conductorMode
  }
  const wire = (x: SlackCodeDraft) => ({
    folder: x.folder || null,
    agent: x.agent || null,
    model: x.model && x.model !== INHERIT_MODEL ? x.model : null,
    reasoning_effort: x.effort || null,
    approval_mode: x.approval === 'ask' ? null : x.approval,
  })
  const next = wire(d)
  const prev = wire(saved)
  const changed = (Object.keys(next) as (keyof typeof next)[])
    .filter(k => next[k] !== prev[k])
  if (changed.length) {
    out.code_channel_defaults = Object.fromEntries(changed.map(k => [k, next[k]]))
  }
  return out
}
