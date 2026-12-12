import { useEffect } from 'react'

const carriesFileTypes = (event: DragEvent) => event.dataTransfer?.types?.includes('Files') ?? false

const isFileInput = (target: EventTarget | null) => target instanceof HTMLInputElement && target.type === 'file'

/**
 * Stops the browser from opening a file dropped anywhere on the page, as
 * Chromium does when nothing cancels the drop. The dashboard shell mounts it
 * once per document, so every page and every drop zone on it is covered.
 *
 * A drag over a visible file input is left alone: the browser's own drop puts
 * the file in that input, and cancelling the drag would stop it.
 *
 * Listening on document catches drops anywhere in the page. When the element
 * the drag last entered is removed and the drop comes with no drag update in
 * between, Blink and WebKit dispatch the drop to that detached element without
 * a new hit test, and its event path no longer reaches document. A listener on
 * the element itself still hears it.
 *
 * The dragenter is cancelled too. When a drag update moves onto a new element,
 * Blink dispatches only the dragenter and holds the dragover for the next
 * update, so a drop right after that crossing is a DOM drop only when the
 * dragenter was cancelled. Otherwise the browser opens the file.
 */
export function usePreventFileDropNavigation(): void {
  useEffect(() => {
    const preventNav = (event: DragEvent) => {
      if (!carriesFileTypes(event) || isFileInput(event.target)) return
      event.preventDefault()
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
    }
    const preventDetachedNav = (event: DragEvent) => {
      if (event.target instanceof Node && !event.target.isConnected) preventNav(event)
    }
    let lastEnter: EventTarget | null = null
    const watchLastEnter = (target: EventTarget | null) => {
      lastEnter?.removeEventListener('drop', preventDetachedNav as EventListener)
      lastEnter = target
      lastEnter?.addEventListener('drop', preventDetachedNav as EventListener)
    }
    // Capture phase: drop targets stop the dragenter's propagation.
    const onDragEnter = (event: DragEvent) => watchLastEnter(event.target)
    document.addEventListener('dragenter', onDragEnter, true)
    document.addEventListener('dragenter', preventNav)
    document.addEventListener('dragover', preventNav)
    document.addEventListener('drop', preventNav)
    return () => {
      watchLastEnter(null)
      document.removeEventListener('dragenter', onDragEnter, true)
      document.removeEventListener('dragenter', preventNav)
      document.removeEventListener('dragover', preventNav)
      document.removeEventListener('drop', preventNav)
    }
  }, [])
}
