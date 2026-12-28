/** The gateway's reading of one shell command (`kiro_crew/approval_reading`):
 *  message ids and arguments, never prose. */
export interface ReadingMessage {
  k: string
  a?: Record<string, string>
  tone?: string
}

export interface ReadingSegment {
  t: string
  /** Colour class: keyword, string, operator... */
  c?: string
  /** A message id: what this part means. */
  k?: string
  a?: Record<string, string>
}

export interface ReadingLine {
  n: number
  segs: ReadingSegment[]
  indent?: number
}

export interface ReadingBlock {
  title: ReadingMessage
  lines: ReadingLine[]
  bad?: boolean
  warn?: boolean
}

export interface ReadingStep extends ReadingBlock {
  notes?: ReadingMessage[]
  scripts?: { name: string; reason?: string; blocks?: ReadingBlock[] }[]
  /** First and last line numbers that start folded. */
  fold?: [number, number]
}

export interface ReadingLoss {
  noun: string
  /** 0 when how many is unknown. */
  count: number
}

export type ApprovalReading =
  | { v: number; ok: true; raw: string; why: string; steps: ReadingStep[]; losses: ReadingLoss[]; unchecked: boolean }
  | { v: number; ok: false; raw: string; why: string }
