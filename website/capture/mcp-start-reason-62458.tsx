/**
 * Evidence for #62458: a server that failed to start names why, in the chat's MCP panel.
 *
 * THE CHANGE (`acp/mcp_start_reason.py`): the `failures` text of a stdio server the
 * launcher could not start is now the checked reason, where the engine said only
 * `MCP error -32000: Connection closed`, and `failure_details` gives the row's
 * "Ask the agent" prompt the case, the command and the step. This page mounts the REAL
 * `McpToolsPanel` with one failed row per case, the row texts and prompt details
 * copied from the backend, so a frame shows what the panel renders for each.
 *
 *   ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import McpToolsPanel from '../src/pages/chat/McpToolsPanel'
import { store } from '../src/store'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'

document.documentElement.dataset.mode = theme
document.documentElement.dataset.theme = theme === 'light' ? 'kiro-light' : 'kiro-dark'

initI18n()

window.fetch = () => Promise.reject(new TypeError('no gateway in this capture'))
const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

// mcp_start_reason row texts (Case.row) and the detail block StartReasons.details sends.
const ABS = '/Users/me/.aim/mcp-servers/builder-mcp'
const detail = (id: string, server: string, command: string, step: string) =>
  `Case: ${id}. Server: ${server}. Command as written: ${command}. What to do: ${step}`
const CASES: Array<[string, string, string]> = [
  ['before-engine-text', 'MCP error -32000: Connection closed', ''],
  [
    'not-on-path',
    'Kiro Crew could not find the command builder-mcp. Select Ask the agent to locate it.',
    detail('command-not-on-path', 'not-on-path', 'builder-mcp', "the command builder-mcp was not found on the PATH the server starts with. Add the folder that holds it to the mcp.extra_path_dirs setting in Kiro Crew's config.json, then restart Kiro Crew."),
  ],
  [
    'file-missing',
    'the file /Users/me/.aim/mcp-servers/builder-mcp does not exist. Select Ask the agent to correct the path.',
    detail('file-missing', 'file-missing', ABS, `the file ${ABS} does not exist. Correct the command path in the agent file, then start a new chat.`),
  ],
  [
    'not-executable',
    'the file /Users/me/.aim/mcp-servers/builder-mcp is not allowed to run. Select Ask the agent to fix it.',
    detail('file-not-executable', 'not-executable', ABS, `the file ${ABS} is not executable. Set its executable bit (chmod +x), then start a new chat.`),
  ],
  [
    'launch-file-gone',
    'Kiro Crew could not read its launch file. Start a new chat.',
    detail('launch-file-unreadable', 'launch-file-gone', '(none)', 'Kiro Crew could not read its launch file. Start a new chat.'),
  ],
  [
    'stopped-early',
    'the server stopped before it answered. Select Ask the agent to find out why.',
    detail('stopped-before-answer', 'stopped-early', 'builder-mcp', 'the server stopped before it answered initialize, and its own error output was not kept. Run builder-mcp in a terminal to read its error.'),
  ],
]
const names = CASES.map(([name]) => name)

const root = createRoot(document.getElementById('root')!)
root.render(
  <Provider store={store}>
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <div
          data-capture-root
                    style={{ maxWidth: 640, margin: '0 auto', padding: 20, background: 'var(--bg)', color: 'var(--text)' }}
        >
          <McpToolsPanel
            servers={names.map(name => ({ name }))}
            toolsByServer={Object.fromEntries(names.map(name => [name, { tools: [] }]))}
            loaded={new Set()}
            toolSearchOn
            loading={false}
            sessionReport={{
              configured: names,
              ready: [],
              failed: names,
              awaiting_auth: [],
              failures: Object.fromEntries(CASES.map(([name, row]) => [name, row])),
              failure_details: Object.fromEntries(CASES.filter(c => c[2]).map(([name, , d]) => [name, d])),
            }}
          />
        </div>
      </QueryClientProvider>
    </MemoryRouter>
  </Provider>,
)
