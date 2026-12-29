/** The gateway's reading of one shell command (`kiro_crew/approval_reading`):
 *  message ids and arguments, never prose. */
export interface ReadingMessage {
  k: string
  a?: Record<string, string>
  tone?: string
  /** Read through a function that keeps this off the screen. */
  q?: string
}

export interface ReadingSegment {
  t: string
  /** Colour class: keyword, string, operator... */
  c?: string
  /** A message id: what this part means. */
  k?: string
  a?: Record<string, string>
  /** An absolute path this part names, when which file is certain. */
  p?: string
  /** The command writes that path. */
  w?: boolean
}

export interface ReadingLine {
  n: number
  segs: ReadingSegment[]
  indent?: number
}

export interface ReadingBlock {
  title: ReadingMessage
  lines: ReadingLine[]
  notes?: ReadingMessage[]
  bad?: boolean
  warn?: boolean
  /** For a function set up here: each call of it, and the row it is in. */
  uses?: { text: string; step: number }[]
}

export interface ReadingStep extends ReadingBlock {
  scripts?: { name: string; reason?: string; blocks?: ReadingBlock[] }[]
  /** On a teammate's copy: what its script loses, sent without the script. */
  warnings?: ReadingMessage[]
  /** First and last line numbers that start folded. */
  fold?: [number, number]
}

export interface ReadingLoss {
  noun: string
  /** 0 when how many is unknown. */
  count: number
}

/** A script file that was not what the card had read when Allow was pressed. */
export interface ScriptChange {
  path: string
  how: 'changed' | 'gone'
}

export type ApprovalReading =
  | { v: number; ok: true; raw: string; command?: string; why: string; steps: ReadingStep[]; losses: ReadingLoss[]; unchecked: boolean; changed?: ScriptChange[] }
  | { v: number; ok: false; raw: string; why: string; changed?: ScriptChange[] }
