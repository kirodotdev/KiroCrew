/** The words only the Claude Code row of Agent Harness uses. */
import { i18nT } from '../../i18n/t'

/** Claude Code's own label for a feature line, or undefined where the shared one is right. */
export function claudeFeatureLabel(id: string): string | undefined {
  switch (id) {
    case 'member_thread_tools': return i18nT('pages.developer.agentBackendTab.claude_card_member_thread_tools')
    case 'side_chat_tools': return i18nT('pages.developer.agentBackendTab.claude_card_side_chat_tools')
    case 'manual_compact': return i18nT('pages.developer.agentBackendTab.claude_card_manual_compact')
    case 'member_saved_agent': return i18nT('pages.developer.agentBackendTab.claude_card_member_saved_agent')
    case 'markdown_agents': return i18nT('pages.developer.agentBackendTab.claude_card_markdown_agents')
  }
}

/** Claude Code's own line for an agent setting it does not apply, or undefined. */
export function claudeSettingLine(id: string): string | undefined {
  switch (id) {
    case 'auto_approve': return i18nT('pages.developer.agentBackendTab.claude_auto_approve')
    case 'hooks_pre_tool_use': return i18nT('pages.developer.agentBackendTab.claude_pre_tool_use_hooks')
  }
}

/**
 * A line the server reads from the harnesses whose sub-agents share one process.
 * Every finished run can be continued, on Claude Code too, so its cross is untrue.
 */
export const CLAUDE_UNTRUE_LINE = 'subagent_continuation'
