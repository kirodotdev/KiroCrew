export interface ComposerSelection {
  start: number
  end: number
}

export interface ComposerControl {
  focus(options?: FocusOptions): void
  getRootElement(): HTMLElement | null
  getSelection(): ComposerSelection | null
  setSelection(start: number, end?: number, options?: { focus?: boolean }): void
  /** Where a drop at a viewport point would land: the text offset and the
   *  viewport box of an insertion caret there, or null when it cannot be told
   *  (outside the editor, or no caret hit test in this browser). Optional: an
   *  editor without it leaves a drop at the caret and draws no drop caret.
   *  `adjust` is the host's clamp, applied before the caret is measured. */
  dropTargetAtPoint?(clientX: number, clientY: number, adjust?: (text: string, offset: number) => number): ComposerDropTarget | null
}

/** Put the caret at `start`..`end` on the next frame, after the controlled
 *  value has committed. Returns a cancel that drops the placement if it has
 *  not landed yet. */
export type PlaceCaret = (
  start: number,
  end?: number,
  options?: { focus?: boolean; onPlaced?: () => void },
) => () => void

/** `PlaceCaret` for a composer whose editor is always mounted (a plain
 *  textarea): nothing waits, the caret is set on the next frame. */
export function nextFrameCaret(composerControl: () => ComposerControl | null): PlaceCaret {
  return (start, end = start, options) => {
    const frame = requestAnimationFrame(() => {
      composerControl()?.setSelection(start, end, options?.focus ? { focus: true } : undefined)
      options?.onPlaced?.()
    })
    return () => cancelAnimationFrame(frame)
  }
}

export interface ComposerDropTarget {
  offset: number
  /** Absent when the caret's position cannot be measured. */
  caret?: { left: number; top: number; height: number }
}
