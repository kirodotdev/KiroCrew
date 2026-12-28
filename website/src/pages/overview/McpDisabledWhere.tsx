import { useEffect, useRef, useState } from 'react'
import { Trans } from 'react-i18next'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import type { McpServer } from '../../types'
import { copyWithOutcome } from '../../utils/clipboard'
import { recordError, type ErrorReport } from '../../utils/errorReport'
import { disabledByInvalidValue } from './mcpServerModel'

/** Copies *path*, or answers with the report of why it could not: no clipboard
 *  API at all (a plain-HTTP gateway), a refused permission, or a failed write. */
export async function copyConfigPath(path: string): Promise<ErrorReport | null> {
  const outcome = await copyWithOutcome(path)
  if (outcome.ok) return null
  const denied = outcome.asyncError instanceof Error && outcome.asyncError.name === 'NotAllowedError'
  return recordError({
    source: 'system',
    message: i18nT('pages.overview.mcpTab.copy_path_failed'),
    code: !outcome.hadAsyncApi ? 'clipboard_unavailable' : denied ? 'clipboard_denied' : 'clipboard_write_failed',
    detail: outcome.asyncError === undefined ? undefined : String(outcome.asyncError),
  })
}

/**
 * The file a disabled row points the user at, as a chip that copies its path.
 * This page has no control that writes the shared config, so the honest
 * affordance for "edit this file" is the path itself. Rendered through `Trans` as
 * the catalog's `<file/>` slot; it shows `path` itself, never children, so
 * `Trans` never parses the path. A refusal is handed to `onFailed`, because the
 * notice for it belongs UNDER the sentence, not mid-sentence where the chip sits.
 */
function CopyPathChip({ path, onFailed }: { path: string; onFailed: (report: ErrorReport | null) => void }) {
  const [copied, setCopied] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])
  const copy = () => {
    void copyConfigPath(path).then(report => {
      onFailed(report)
      if (report) return
      setCopied(true)
      clearTimeout(timer.current)
      timer.current = setTimeout(() => setCopied(false), 1500)
    })
  }
  return (
    <Btn
      type="button"
      onClick={copy}
      className="inline break-all font-mono text-[12px] text-text bg-[var(--bg-hover)] rounded px-1 py-0 border-none cursor-pointer hover:underline"
      title={copied ? i18nT('pages.overview.mcpTab.path_copied') : i18nT('pages.overview.mcpTab.copy_path')}
      aria-label={i18nT('pages.overview.mcpTab.copy_path_named', { file: path })}
      data-testid="mcp-disabled-in-config-path"
      data-copied={copied ? 'true' : undefined}
    >
      {path}
    </Btn>
  )
}

/** A sentence that names the file to edit, with the file as a chip that copies its path. */
function FileSentence({ i18nKey, file, askAgent }: { i18nKey: string; file: string; askAgent: boolean }) {
  const [copyFailed, setCopyFailed] = useState<ErrorReport | null>(null)
  return (
    <>
      {/* The path is the chip's child, never a value: <Trans> parses its string as
          markup, so a value would be parsed with it. */}
      <Trans i18nKey={i18nKey} components={{ file: <CopyPathChip path={file} onFailed={setCopyFailed} /> }} />
      {copyFailed && (
        <ErrorNotice
          variant="block"
          className="mt-1"
          message={copyFailed.message}
          report={copyFailed}
          askAgent={askAgent}
          onDismiss={() => setCopyFailed(null)}
          testId="mcp-disabled-in-config-path-copy-failed"
        />
      )}
    </>
  )
}

/** Which file switched this server off and where to turn it back on. A `disabled`
 *  that is not a boolean gets its own sentence: "set it to false" is the wrong
 *  instruction for a value that already reads "false". */
export default function McpDisabledWhere({ server, askAgent = true }: { server: McpServer; askAgent?: boolean }) {
  const file = server.disabledInFile ?? null
  const key = disabledByInvalidValue(server)
    ? (file ? 'pages.overview.mcpTab.disabled_in_config_invalid_where' : 'pages.overview.mcpTab.disabled_in_config_invalid_where_unknown')
    : (file ? 'pages.overview.mcpTab.disabled_in_config_where' : 'pages.overview.mcpTab.disabled_in_config_where_unknown')
  return (
    <div className="text-[13px] text-text" data-testid="mcp-disabled-in-config-where" data-disabled-reason={server.disabledReason ?? undefined}>
      {file ? <FileSentence i18nKey={key} file={file} askAgent={askAgent} /> : i18nT(key)}
    </div>
  )
}

/** Kiro CLI's config, as the gateway writes its path in `disabledInFile`. */
const KIRO_CLI_CONFIG = '~/.kiro/settings/mcp.json'

/** Under a tool that Kiro CLI's config switches off. A chat adds that list to Kiro
 *  Crew's own, so no choice here would turn the tool on. */
export function McpToolOffInFile() {
  return (
    <div className="mt-0.5 text-[12px] text-muted" data-testid="mcp-tool-off-in-file">
      {/* No hand-off: the page around it can hold edits that are not applied yet. */}
      <FileSentence i18nKey="pages.mcpServers.tool_off_in_file" file={KIRO_CLI_CONFIG} askAgent={false} />
    </div>
  )
}
