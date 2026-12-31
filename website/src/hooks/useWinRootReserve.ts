import { useEffect, useState } from 'react'

/**
 * A live reserve the main process sets inline on this document's <html>
 * (pushWinCaptionReserve in electron/runtime/window/chrome.js), followed across
 * every rewrite (zoom step, reload): `--mc-win-caption-reserve` is relayed into
 * embedded panes, which are separate documents and never inherit it, and
 * `--mc-win-drag-reserve` re-clips the host drag strips. Empty when there is no
 * Windows inset or the main process has not pushed a value yet.
 */
export function useWinRootReserve(enabled: boolean, name: string): string {
  const [value, setValue] = useState(() => (enabled ? document.documentElement.style.getPropertyValue(name).trim() : ''))
  useEffect(() => {
    if (!enabled) {
      setValue('')
      return
    }
    const read = () => document.documentElement.style.getPropertyValue(name).trim()
    setValue(read())
    const observer = new MutationObserver(() => setValue(read()))
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['style'] })
    return () => observer.disconnect()
  }, [enabled, name])
  return value
}
