import { CircleHelp, Lock } from 'lucide-react'
import { IconButton } from '../../components/ui'
import { Popover, PopoverContent, PopoverTrigger } from '../../components/ui/popover'
import { i18nT } from '../../i18n/t'
import { MCP_STATUS_KINDS, mcpStatusLabel, mcpStatusMeaning, type McpStatusKind } from './mcpServerModel'

const TONE: Record<McpStatusKind, { dot: string; text: string }> = {
  connected: { dot: 'bg-ok', text: 'text-ok-text' },
  // Hollow, not green: green says the server answered, and nothing here can check that.
  signed_in: { dot: 'border-2 border-ok', text: 'text-text' },
  sign_in_needed: { dot: 'bg-warn', text: 'text-warn-text' },
  cant_connect: { dot: 'bg-danger', text: 'text-danger-text' },
  cant_start: { dot: 'bg-danger', text: 'text-danger-text' },
  not_checked: { dot: 'border border-border-strong', text: 'text-muted' },
  blocked: { dot: '', text: 'text-muted' },
  off: { dot: 'bg-border-strong', text: 'text-muted' },
  checking: { dot: 'bg-info animate-pulse motion-reduce:animate-none', text: 'text-muted' },
}

/** A server's one status word with its dot. The word carries the state, so the
 *  colour is never the only thing that tells two states apart. */
export function McpServerStatus({ kind, className = '' }: { kind: McpStatusKind; className?: string }) {
  const tone = TONE[kind]
  return (
    <span data-testid="mcp-status" data-status={kind} title={mcpStatusMeaning(kind)} className={`inline-flex items-center gap-1.5 whitespace-nowrap text-[13px] ${tone.text} ${className}`}>
      {kind === 'blocked'
        ? <Lock size={11} className="shrink-0" aria-hidden="true" />
        : <span aria-hidden="true" className={`h-2 w-2 shrink-0 rounded-full ${tone.dot}`} />}
      {mcpStatusLabel(kind)}
    </span>
  )
}

/** What every status word means, one tap away, so a row never explains itself. */
export function McpStatusLegend() {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <IconButton aria-label={i18nT('pages.mcpServers.legend')} title={i18nT('pages.mcpServers.legend')}><CircleHelp size={16} /></IconButton>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[400px] max-w-[calc(100vw-1.5rem)]">
        <dl data-testid="mcp-status-legend" className="m-0 grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-2 text-[13px]">
          {MCP_STATUS_KINDS.map(kind => (
            <div key={kind} className="contents">
              <dt><McpServerStatus kind={kind} /></dt>
              <dd className="m-0 text-text">{mcpStatusMeaning(kind)}</dd>
            </div>
          ))}
        </dl>
      </PopoverContent>
    </Popover>
  )
}
