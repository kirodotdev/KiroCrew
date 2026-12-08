import { DECISIONS_LANE_LLM, POINT_ACTIVE } from './decisionsPreview'

interface LaneNoteProps {
  readonly lane: string | null
  /** The row's server status, for a lane gated on the Decisions switch: only an
   *  `active` row sends, so an `off` or `refused` one gets no egress note. Omitted
   *  for the wake judge, whose panel draws its own note by main's rule. */
  readonly status?: string | null
  readonly note: string
}

/** The disclosure shown wherever the small-model lane can send decision text. */
export function LaneNote({ lane, status, note }: LaneNoteProps) {
  if (lane !== DECISIONS_LANE_LLM) return null
  if (status !== undefined && status !== POINT_ACTIVE) return null
  return <p className="text-[12px] text-muted m-0">{note}</p>
}
