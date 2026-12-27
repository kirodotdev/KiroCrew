/**
 * Wire types of the gateway's `/api/file-diff/*` routes (backend:
 * `src/kiro_crew/dashboard/file_diff/handlers.py`). The gateway computes every
 * diff; the browser pages hunks and context lines by `diff_id`.
 */

export type FileDiffKind =
  | 'text' | 'json' | 'notebook' | 'csv' | 'sheet' | 'office' | 'pdf'
  | 'image' | 'svg' | 'video' | 'audio' | 'archive' | 'binary'

export type FileDiffView =
  | 'text' | 'pretty' | 'cells' | 'cells_outputs' | 'extracted' | 'listing' | 'hex' | 'media'

/** `head`: the file vs git HEAD. `index`: vs the staged copy. `ref:<rev>`: vs a
 *  commit. `snapshot`: the newest change this chat's transcript records (needs `slot`). */
export type FileDiffBase = 'head' | 'index' | `ref:${string}` | 'snapshot'

export type FileDiffStatus = 'modified' | 'clean' | 'untracked' | 'not_git' | 'error' | 'computing'

export type FileDiffReason =
  | 'timeout' | 'unsafe_repo_driver' | 'too_large' | 'not_git' | 'unreadable'
  | 'base_missing' | 'snapshot_expired' | 'unsupported'

export interface FileDiffSide {
  exists: boolean
  size: number
  /** Lines of the side's text view; absent for `media`. */
  lines?: number
  /** The git file mode (`100644`, `100755`); absent when none applies. */
  mode?: string
}

export interface FileDiffSummary {
  diff_id: string
  status: FileDiffStatus
  reason?: FileDiffReason
  reason_detail?: string
  kind: FileDiffKind
  view: FileDiffView
  views: FileDiffView[]
  /** True when credential redaction ran on these texts. */
  redacted: boolean
  /** How many credential values the gateway's pass replaced in this diff
   *  (absent from an older gateway). The viewer says credentials are hidden
   *  only when this is above zero: `redacted` alone says a pass ran. */
  redacted_count?: number
  /** Whether the two sides hold the same bytes (git's own rule counts), the one thing
   *  a mode-only banner needs; the digests themselves stay on the gateway. */
  same_bytes?: boolean
  old: FileDiffSide
  new: FileDiffSide
  stats: { additions: number; deletions: number; hunks: number }
  /** Both whole texts, present only when they are small enough for the in-panel
   *  pair renderer (`pierre/renderBudget.ts`); otherwise page with `hunks`. */
  small?: { original: string; current: string }
}

/** One hunk SEGMENT: the gateway cuts a git hunk into segments of at most 2,000
 *  lines and 4 MiB of patch text, each with its own `@@ -a,b +c,d @@` header, so
 *  one page entry stays bounded. `FileDiffHunksPage.total` counts segments;
 *  `FileDiffSummary.stats.hunks` counts git's hunks. */
export interface FileDiffHunk {
  index: number
  old_start: number
  old_lines: number
  new_start: number
  new_lines: number
  /** The `@@ ... @@` line. */
  header: string
  /** The unified hunk text, header line included. */
  patch: string
  /** True when this segment's one line is longer than 4 MiB and `patch` holds
   *  only its first 4 MiB; the viewer reads the rest in parts (`line_next_offset`)
   *  and offers the file download. */
  line_cut?: boolean
  /** The full byte length of the cut line (its text, without the `+`/`-`/` `
   *  marker or the newline); present with `line_cut`. */
  line_bytes?: number
  /** The bytes of the cut line `patch` holds: the `offset` its next part is read
   *  from (`fetchFileDiffLinePart`); present with `line_cut`. */
  line_next_offset?: number
  /** In a `cells` diff, the worksheet the segment's first line belongs to (the
   *  `### Sheet: <name>` header before it, on the new side, or the old side when
   *  the segment only removes); null when no header precedes it, as in a CSV. */
  sheet?: string | null
}

export interface FileDiffHunksPage {
  hunks: FileDiffHunk[]
  total: number
}

export interface FileDiffLinesPage {
  /** 1-based line numbers `start .. start + lines.length - 1` of the side. */
  start: number
  lines: string[]
  total_lines: number
  /** Lines of this page longer than 4 MiB, which `lines` holds cut: each one's
   *  1-based number, full byte length (without the newline) and the bytes `lines`
   *  holds of it, where its next part starts. Absent when none. */
  cut_lines?: { line: number; bytes: number; next_offset?: number }[]
  /** A part read (`fetchFileDiffLinePart`): the byte of line `start` it starts at. */
  offset?: number
  /** A part read: the byte its following part starts at, null at the line's end. */
  next_offset?: number | null
}
