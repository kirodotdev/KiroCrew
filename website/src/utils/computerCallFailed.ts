import backendPhrases from '../lib/backendPhrases.json'

/** The MCP server the `computer_*` tools are served from. A wire value. */
const COMPUTER_SERVER = 'kirocrew-computer'

/** One Computer Use tool row. *failed* is its `meta.tool_failed`: the call ended as failed. */
export interface ComputerRow { mcpServer: string; trustedToolName: string; output: string; failed?: boolean }

/** Whether a Computer Use tool's answer is an error answer: it starts with
 *  `ERROR_PREFIX` of `computer_use/types.py` then, and only then. A wire value matched
 *  byte for byte, not copy, so it lives with the backend prose the UI matches
 *  (`lib/backendPhrases.json`), which a backend test pins. */
export function isToolErrorOutput(output: unknown): boolean {
  return typeof output === 'string' && output.trimStart().startsWith(backendPhrases.computerUseErrorPrefix)
}

/** True when a computer-use tool row was refused or failed: it did not do what was asked.
 *
 *  Identity comes from the row's trusted transport fields (`mcpServer`, and
 *  `trustedToolName` only where no server is named), never from the display
 *  title, which the model can write.
 *
 *  Free of the store and the router, since the SDK embed draws such rows too. */
export function computerCallFailed(row: ComputerRow): boolean {
  const fromComputer = row.mcpServer ? row.mcpServer === COMPUTER_SERVER : /^computer_[a-z_]+$/.test(row.trustedToolName)
  return fromComputer && (row.failed === true || isToolErrorOutput(row.output))
}
