import { useEffect, useRef } from 'react'
import { paneLog } from '../../lib/paneLog'

/**
 * One `[pane] composer` line each time whether the chat composer takes
 * keystrokes, or the reason, changes, so a report of a composer that stopped
 * taking keys shows whether an input lock that never cleared was the cause. The
 * window's own focus moves are logged beside it
 * (`website/electron/window-focus-log.js`). It uses the pane journal because that
 * prefix is the one the desktop app copies into gateway-launch.log.
 *
 * Booleans, a reason word and two counters only: never the draft, a key or a
 * slot id. `id` tells mounted composers apart, and a gap in `seq` counts the
 * transitions the per-minute cap did not write. Every line's text must stay
 * unique, across reloads too: the desktop forwarder drops a text it has already
 * copied 20 times (`website/electron/frame-load-log.js`).
 */

export type ComposerLockReason =
  | 'disabled' | 'optimizing' | 'typing_locked' | 'streaming_dictation'
  | 'voice_recording' | 'voice_transcribing' | 'none'

export interface ComposerLockState {
  disabled: boolean
  optimizing: boolean
  typingLocked: boolean
  streamingDictation: boolean
  voiceRecording: boolean
  voiceTranscribing: boolean
}

export const COMPOSER_LOG_LINES_PER_MINUTE = 20
const MINUTE_MS = 60_000

/** The first state that holds, in this order. The first four make the editor
 *  read-only (ChatInput's `readOnly` and Lexical's `editable`); voice capture and
 *  transcription hold sending but leave the box typeable. */
export function composerLockReason(s: ComposerLockState): { editable: boolean; reason: ComposerLockReason } {
  if (s.disabled) return { editable: false, reason: 'disabled' }
  if (s.optimizing) return { editable: false, reason: 'optimizing' }
  if (s.typingLocked) return { editable: false, reason: 'typing_locked' }
  if (s.streamingDictation) return { editable: false, reason: 'streaming_dictation' }
  if (s.voiceRecording) return { editable: true, reason: 'voice_recording' }
  if (s.voiceTranscribing) return { editable: true, reason: 'voice_transcribing' }
  return { editable: true, reason: 'none' }
}

// This document's load time tells its composers' ids from a reloaded page's.
const DOCUMENT = Math.round(performance.timeOrigin).toString(36)
let composers = 0

interface LogState {
  id: string
  seq: number
  last: string
  sent: number[]
  pending?: Record<string, unknown>
  timer?: ReturnType<typeof setTimeout>
}

function write(log: LogState, line: Record<string, unknown>): void {
  log.sent.push(Date.now())
  paneLog('composer', line)
}

// The state a line was last written for; a composer starts as editable with no lock.
const lockKey = (editable: boolean, reason: ComposerLockReason): string => `${editable} ${reason}`

export function useComposerEditableLog(state: ComposerLockState): void {
  const { editable, reason } = composerLockReason(state)
  const ref = useRef<LogState | null>(null)
  useEffect(() => {
    if (!ref.current) ref.current = { id: `${DOCUMENT}.${++composers}`, seq: 0, last: lockKey(true, 'none'), sent: [] }
    const log = ref.current
    const key = lockKey(editable, reason)
    // A composer that mounts editable has nothing to report yet.
    if (key === log.last) return
    log.last = key
    log.seq += 1
    const line = { editable, reason, id: log.id, seq: log.seq }
    const now = Date.now()
    log.sent = log.sent.filter(t => now - t < MINUTE_MS)
    if (log.timer === undefined && log.sent.length < COMPOSER_LOG_LINES_PER_MINUTE) {
      write(log, line)
      return
    }
    // Over the cap: keep the newest state and write it once the oldest line
    // leaves the minute, so the record never ends on a state the composer left.
    log.pending = line
    log.timer ??= setTimeout(() => {
      log.timer = undefined
      if (log.pending) write(log, log.pending)
      log.pending = undefined
    }, log.sent[0] + MINUTE_MS - now)
  }, [editable, reason])
}
