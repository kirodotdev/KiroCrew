import { useEffect } from 'react'
import { consumeChatHandoff, installHardExit } from '../../utils/errorReport'

/**
 * Hand every prompt this window staged for the chat (`sendErrorToChat`) to the
 * main window, through the desktop app (`permission-guide:handoff`). The guide
 * window must never load the dashboard, so its "Ask the agent" lands in the
 * main window's chat, which stages the prompt and never sends it; main shows
 * that window and closes the guide once it answers that it staged them. With no
 * bridge, or nothing staged, nothing goes.
 */
export function handOffToMainWindow(): void {
  const api = window.permissionGuideAPI
  if (typeof api?.handoff !== 'function') return
  const prompts: string[] = []
  let prompt: string | null
  while ((prompt = consumeChatHandoff()) !== null) prompts.push(prompt)
  if (!prompts.length) return
  // A refusal, or the main window's no, leaves the guide as it is, with its
  // notice and Retry on screen; the next click stages a new prompt.
  void api.handoff(prompts).catch(() => {})
}

/**
 * Installs the guide window's hard exit (`installHardExit`). This window
 * installs no soft navigator, so every hand-off in it, the tile notice's soft
 * one and the route boundary's hard one after a crash, reaches `hardNavigate`,
 * and goes to the main window through `handOffToMainWindow` instead of loading
 * the dashboard into the guide. Rendered by App.tsx beside the guide's route
 * boundary, so a crash of the page does not take the sink with it.
 */
export function PermissionGuideHardExit(): null {
  useEffect(() => {
    installHardExit(() => { handOffToMainWindow() })
    return () => installHardExit(null)
  }, [])
  return null
}
