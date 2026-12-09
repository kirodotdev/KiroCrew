import { forwardRef, useCallback, useRef, type HTMLAttributes } from 'react'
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
    <div {...props} ref={bind}>
      <KeyboardChatViewportContext.Provider value={managed}>
        <div ref={pane} className="relative flex flex-col h-full min-h-0 shrink-0" data-keyboard-chat-viewport="">
          {children}
        </div>
      </KeyboardChatViewportContext.Provider>
    </div>
  )
})

export default KeyboardChatViewport
