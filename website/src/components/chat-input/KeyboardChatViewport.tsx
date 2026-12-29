import { forwardRef, useCallback, useContext, useRef, type HTMLAttributes, type ReactNode } from 'react'
import { KeyboardChatViewportContext, useKeyboardChatViewport } from '../../hooks/useKeyboardChatViewport'

/** Keep the messages and composer in one box so they move together. */
const KeyboardChatViewport = forwardRef<HTMLDivElement, HTMLAttributes<HTMLDivElement>>(function KeyboardChatViewport({ children, ...props }, forwardedRef) {
  const slot = useRef<HTMLDivElement | null>(null)
  const pane = useRef<HTMLDivElement>(null)
  const managed = useKeyboardChatViewport(slot, pane)
  const bind = useCallback((el: HTMLDivElement | null) => {
    slot.current = el
    if (typeof forwardedRef === 'function') forwardedRef(el)
    else if (forwardedRef) forwardedRef.current = el
  }, [forwardedRef])
  return (
    <div {...props} ref={bind} data-keyboard-slot={managed ? '' : undefined}>
      <KeyboardChatViewportContext.Provider value={managed}>
        <div ref={pane} className="relative flex flex-col h-full min-h-0 shrink-0" data-keyboard-chat-viewport="">
          {children}
        </div>
      </KeyboardChatViewportContext.Provider>
    </div>
  )
})

/**
 * The messages and the composer over them, in the one box a phone's keyboard moves. Two boxes moved in one frame
 * can reach the screen a frame apart. The box around it stands still, and cuts what slides up under the header.
 */
export function KeyboardSlide({ children }: { children: ReactNode }) {
  return (
    <div className="relative flex flex-col flex-1 min-h-0">
      <div className="relative flex flex-col flex-1 min-h-0" data-keyboard-slide="">{children}</div>
    </div>
  )
}

/**
 * The page's colour from the composer's end on down, as the messages go on behind a phone's keyboard. It is the first
 * thing in the dock. It is always there: with no keyboard it is past the end of the chat, which cuts it off (liquid-glass.css).
 */
export function KeyboardGround() {
  return useContext(KeyboardChatViewportContext) ? <div aria-hidden data-keyboard-ground="" /> : null
}

export default KeyboardChatViewport
