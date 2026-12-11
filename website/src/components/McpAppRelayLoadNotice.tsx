/**
 * The notice an MCP App shows in a relayed pane when its stashed document URL
 * was refused or never settled. Its own module, loaded lazily by McpAppFrame,
 * because only a relayed pane ever renders it and McpAppFrame sits in the
 * first-load chunk.
 */
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'

export default function McpAppRelayLoadNotice(
  { onRetry, pending }: { onRetry: () => void; pending: boolean },
) {
  // The notice sits in the transcript next to no draft, so the hand-off loses nothing.
  return (
    <ErrorNotice
      askAgent
      className="mx-3 my-2"
      message={i18nT('components.mcpAppFrame.relay_load_failed')}
      testId="mcp-app-frame-relay-load-failed"
      actions={(
        <Btn onClick={onRetry} disabled={pending}>
          {i18nT('components.mcpAppFrame.relay_load_retry')}
        </Btn>
      )}
    />
  )
}
