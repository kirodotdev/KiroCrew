/**
 * Which controls the Bot page header's right-hand group draws, at most two
 * (`max-two-buttons-per-row` in website/AUTOSDE.yaml, icon-only ones too).
 * The group is the linked-channel chip or the one control in its place (the
 * Working transcript switch, or Search), and the panel opener when it shows.
 * In the Bot's own chat Back to messages is the one button of its own: the
 * Working transcript is a row of the linked-channel chip's menu when the chip
 * shows beside it, and otherwise one press away through Back. Beside the
 * panel opener, Back stands alone.
 */
export type TrailControl = 'back' | 'chip' | 'transcript' | 'search' | 'opener'

/** Whether the chip, or the one control in its place, draws: not beside
 *  Back to messages and the panel opener together. */
export function trailLeadShown(ownChat: boolean, opener: boolean): boolean {
  return !(ownChat && opener)
}

export function headerTrail({ ownChat, homeShown, chip, search, opener }: {
  /** The Bot's own chat is shown for a draft. */
  ownChat: boolean
  /** The home stream, its transcript or the own chat is on (the switch applies). */
  homeShown: boolean
  /** The Bot has a linked channel or one it can connect to. */
  chip: boolean
  /** The chat's history search is offered. */
  search: boolean
  /** The panel opener shows (a narrow window, or the docked panel closed). */
  opener: boolean
}): TrailControl[] {
  const lead: TrailControl | null = chip ? 'chip' : ownChat ? null : homeShown ? 'transcript' : search ? 'search' : null
  const out: TrailControl[] = []
  if (ownChat) out.push('back')
  if (trailLeadShown(ownChat, opener) && lead) out.push(lead)
  if (opener) out.push('opener')
  return out
}
