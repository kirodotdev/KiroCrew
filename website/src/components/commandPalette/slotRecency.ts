export type SlotTimestamp = string | number

export interface SlotRecencyInput {
  last_activity_ts?: SlotTimestamp | null
  last_ts?: SlotTimestamp | null
  last_turn_ts?: SlotTimestamp | null
  running?: boolean
  created?: SlotTimestamp | null
}

export interface SlotRecency {
  timestamp: SlotTimestamp | undefined
  epoch: number
}

function timestampEpoch(timestamp: SlotTimestamp | null | undefined): number | undefined {
  if (typeof timestamp === 'number') {
    return Number.isFinite(timestamp) ? timestamp * 1000 : undefined
  }
  if (!timestamp) return undefined
  const epoch = new Date(timestamp).getTime()
  return Number.isNaN(epoch) ? undefined : epoch
}

/** Select the latest parseable activity or message timestamp.
 * A running chat's message time is its live `last_ts`; an idle chat's is
 * `last_turn_ts`, the same row at rest except for a row nobody wrote (a boot's
 * Trust row, which `last_ts` keeps as the read watermark; see
 * `slotActivityTs` in `pages/chat/sessionOrder.ts`).
 * Creation time is a fallback only when neither message-derived field parses. */
export function slotRecency(slot: SlotRecencyInput): SlotRecency {
  const activityEpoch = timestampEpoch(slot.last_activity_ts)
  const messageTs = slot.running ? slot.last_ts : (slot.last_turn_ts || slot.last_ts) // last-ts: every caller passes selectSlotsWithLiveLastTs rows (palette, recents, command bar, Worlds, send-to-session)
  const messageEpoch = timestampEpoch(messageTs)

  if (activityEpoch !== undefined || messageEpoch !== undefined) {
    if (messageEpoch !== undefined && (activityEpoch === undefined || messageEpoch >= activityEpoch)) {
      return { timestamp: messageTs ?? undefined, epoch: messageEpoch }
    }
    return { timestamp: slot.last_activity_ts ?? undefined, epoch: activityEpoch ?? 0 }
  }

  const createdEpoch = timestampEpoch(slot.created)
  return {
    timestamp: createdEpoch === undefined ? undefined : (slot.created ?? undefined),
    epoch: createdEpoch ?? 0,
  }
}
