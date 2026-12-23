import { useEffect, useRef, useCallback, useState } from 'react'

/** `reconnecting` -- the stream dropped and a reopen is scheduled (only with
 *  `reconnect`); `error` -- it failed and nothing reopens it until the path
 *  changes. */
export type WatchStatus = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'error'

/** What a frame says besides its text. `initial` marks the stream's first
 *  frame: the backend's connect-time read, which reports the file as it is
 *  rather than a change to it. Every later frame follows a write. */
export interface FileWatchFrame { initial: boolean }

/** First reopen delay after a dropped stream; it doubles per failed attempt. */
export const FILE_WATCH_RETRY_BASE_MS = 1_000
/** Ceiling of the reopen delay. */
export const FILE_WATCH_RETRY_MAX_MS = 30_000
/** Reopens tried in a row without the stream opening before it settles at
 *  `'error'`: 1 + 2 + 4 + 8 + 16 + 30 + 30 + 30 s, about two minutes. */
export const FILE_WATCH_RETRY_ATTEMPTS = 8

export interface FileWatchOptions {
  /** Reopen a failed stream on a doubling backoff, up to
   *  {@link FILE_WATCH_RETRY_ATTEMPTS} attempts in a row. Off by default: the
   *  stream is closed on its first error and stays closed. */
  reconnect?: boolean
}

/** Subscribe to SSE file-change events at GET /api/file-watch?path=... */
export function useFileWatch(
  filePath: string | null,
  onContent: (content: string, frame: FileWatchFrame) => void,
  { reconnect = false }: FileWatchOptions = {},
) {
  const cbRef = useRef(onContent)
  cbRef.current = onContent
  const teardownRef = useRef<(() => void) | null>(null)
  const [status, setStatus] = useState<WatchStatus>('idle')

  const stop = useCallback(() => {
    teardownRef.current?.()
    teardownRef.current = null
    setStatus('idle')
  }, [])

  useEffect(() => {
    if (!filePath) { setStatus('idle'); return }

    let es: EventSource | null = null
    let timer: ReturnType<typeof setTimeout> | undefined
    let stopped = false
    let failures = 0

    const connect = () => {
      setStatus('connecting')
      const src = new EventSource('/api/file-watch?path=' + encodeURIComponent(filePath))
      es = src
      src.onopen = () => {
        failures = 0
        setStatus('open')
      }
      let initial = true
      src.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data)
          if (data.content != null) {
            const frame = { initial }
            initial = false
            cbRef.current(data.content, frame)
          }
        } catch { /* ignore parse errors */ }
      }
      src.onerror = () => {
        // A directory or missing path makes the backend return 404 (see
        // api_file_watch's os.path.isfile guard); a refused/closed stream also
        // fires onerror, and so do a 503 from a busy path probe, a gateway
        // restart and a network drop: EventSource cannot say which. Its own
        // auto-reconnect is never used: on a drop it retries at a short fixed
        // interval forever, so a permanently bad path (e.g. a directory opened
        // via a clickable path chip) would hammer the endpoint. Close it
        // explicitly. Without `reconnect` the hook settles into a stable
        // 'error' state. With it, the stream is reopened on a doubling backoff
        // and settles only after FILE_WATCH_RETRY_ATTEMPTS failures in a row,
        // so a visible file tab follows the disk again after a gateway restart
        // (#57729) while a bad path costs a bounded number of requests.
        src.close()
        if (es === src) es = null
        if (stopped) return
        if (!reconnect || failures >= FILE_WATCH_RETRY_ATTEMPTS) { setStatus('error'); return }
        const delay = Math.min(FILE_WATCH_RETRY_BASE_MS * 2 ** failures, FILE_WATCH_RETRY_MAX_MS)
        failures += 1
        setStatus('reconnecting')
        timer = setTimeout(() => { if (!stopped) connect() }, delay)
      }
    }

    const teardown = () => {
      stopped = true
      clearTimeout(timer)
      es?.close()
      es = null
    }
    teardownRef.current = teardown
    connect()

    return () => {
      teardown()
      if (teardownRef.current === teardown) teardownRef.current = null
      setStatus('idle')
    }
  }, [filePath, reconnect])

  return { stop, status }
}
