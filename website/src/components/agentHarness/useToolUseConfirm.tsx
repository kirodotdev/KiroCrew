import type { ReactNode, RefObject } from 'react'

import { i18nT } from '../../i18n/t'
import { useConfirm } from '../ConfirmDialog'

/** The core's `Routing` value for "nothing establishes that this agent asks". */
export const APPROVAL_UNVERIFIED = 'unverified'
const CLAUDE = 'claude'

/**
 * Whether *harness* may run some tools without asking: Claude Code reads files and
 * uses the MCP tools its own settings allow unasked, and an unverified one may do
 * anything unasked. *toolApproval* is the probe row's `tool_approval`.
 */
export const runsWithoutAsking = (harness: string, toolApproval?: string): boolean =>
  toolApproval === APPROVAL_UNVERIFIED || harness === CLAUDE

export interface ToolUsePick {
  harness: string
  /** The harness's name on screen. */
  name: string
  toolApproval?: string
  /** The Bot the pick is for, by its name on screen; absent for the default. */
  bot?: string
  /** Where the focus goes when the dialog closes, for a pick made in a menu. */
  returnFocusTo?: RefObject<HTMLElement | null>
}

/**
 * The one confirmation before a harness that may run tools unasked is picked, for
 * every place that picks one: `accepts` answers `true` at once for any other
 * harness, and otherwise only when the person presses Accept. Render `toolUseDialog`
 * once.
 */
export function useToolUseConfirm(): {
  accepts: (pick: ToolUsePick) => Promise<boolean>
  toolUseDialog: ReactNode
} {
  const { confirm, confirmDialog } = useConfirm()
  const accepts = async ({ harness, name, toolApproval, bot, returnFocusTo }: ToolUsePick) => {
    if (!runsWithoutAsking(harness, toolApproval)) return true
    return confirm({
      title: i18nT('components.toolUseConfirm.title', { name }),
      body: [
        harness === CLAUDE
          ? i18nT('components.toolUseConfirm.claude_body', { name })
          : i18nT('components.toolUseConfirm.unverified_body', { name }),
        bot
          ? i18nT('components.toolUseConfirm.applies_to_bot', { name, bot })
          : i18nT('components.toolUseConfirm.applies_to_default', { name }),
      ].join('\n\n'),
      confirmLabel: i18nT('components.toolUseConfirm.accept'),
      primary: true,
      layer: 'top', // above the first-run setup screen (`SCRIM_CLASS`, z-[120]), which asks too
      returnFocusTo,
    })
  }
  return { accepts, toolUseDialog: confirmDialog }
}
