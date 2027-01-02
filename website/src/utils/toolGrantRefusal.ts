import { i18nT } from '../i18n/t'

/** The readable reason for a per-tool "Always allow" refusal code the server sent
 *  (`dashboard/always_allow_tool.py`), shared by the MCP tool list and the
 *  approval card. '' for no refusal. */
const REFUSAL_KEYS: Record<string, string> = {
  asks_every_time: 'pages.overview.mcpTab.always_allow_refused_asks_every_time',
  set_elsewhere: 'pages.overview.mcpTab.always_allow_refused_set_elsewhere',
  crew_owned: 'pages.overview.mcpTab.always_allow_refused_crew_owned',
  allowed_elsewhere: 'pages.overview.mcpTab.ask_refused_allowed_elsewhere',
  new_chat_first: 'pages.overview.mcpTab.ask_later_new_chat',
}

export function refusalText(code: string | undefined, server = '', tools = ''): string {
  if (!code) return ''
  if (code === 'tool_name_not_kept') return i18nT('pages.overview.mcpTab.ask_later_name_not_kept', { tools })
  if (code === 'no_tools_now') return i18nT('pages.overview.mcpTab.ask_later_no_tools', { server })
  if (code === 'no_tool_list') return i18nT('pages.overview.mcpTab.ask_refused_no_tool_list', { server })
  return i18nT(REFUSAL_KEYS[code] ?? 'pages.overview.mcpTab.always_allow_refused_other')
}
