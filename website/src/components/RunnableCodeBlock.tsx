import { memo } from 'react'
import { CodeBlock } from './CodeBlock'
import RunInTerminalBtn, { SHELL_LANGS } from './RunInTerminalBtn'
import RunYourselfCard, { RUN_YOURSELF_LANG, runYourselfSummary } from './RunYourselfCard'
import { useTerminalEnabled } from '../utils/terminalRegistry'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'

/** Chat code block that can hand its code to the terminal: a completed shell
 *  fence carries Run in terminal beside Copy, and a ```run-yourself fence on
 *  the assistant transcript draws as RunYourselfCard. */
const RunnableCodeBlock = memo(function RunnableCodeBlock(
  { code, lang, complete, sourceStartLine, sourceEndLine, runYourselfCard = false, info, unclosed = false }: {
    code: string; lang?: string; complete: boolean
    /** Draw a ```run-yourself fence as RunYourselfCard. Only the assistant
     *  chat transcript sets it (MarkdownRenderer `runYourselfCards`); on any
     *  other surface the fence is someone else's text and stays a code block. */
    runYourselfCard?: boolean
    /** The fence's info string after the tag; RunYourselfCard reads its `summary`. */
    info?: string
    /** The fence never closed (`ContentBlock.unclosed`): its body may be a cut-off
     *  command or the rest of the reply, so it is never drawn as a runnable card. */
    unclosed?: boolean
    /** Forwarded to `CodeBlock` — the block's first content line in the raw
     *  markdown source, the handle for line-anchored code commenting (see
     *  codeComments.ts). Only set on sourcepos surfaces (artifact pages). */
    sourceStartLine?: number
    /** Forwarded to `CodeBlock`: the fence's last source line (`ContentBlock.endLine`). */
    sourceEndLine?: number
  },
) {
  // memo() bails out of the provider-level repaint, and RunInTerminalBtn and
  // RunYourselfCard read their labels on render, so subscribe here for them.
  useLanguageGeneration()
  const terminalEnabled = useTerminalEnabled()
  const showRunBtn = complete && terminalEnabled && !!lang && SHELL_LANGS.has(lang)

  // A command the agent could not run itself, handed to the person as a card
  // (RunYourselfCard). Until the fence closes it streams as a plain block.
  if (runYourselfCard && complete && !unclosed && lang === RUN_YOURSELF_LANG) return <RunYourselfCard code={code} summary={runYourselfSummary(info)} />

  const headerActions = showRunBtn ? <RunInTerminalBtn code={code} lang={lang} /> : undefined
  return <CodeBlock code={code} lang={lang} complete={complete} headerActions={headerActions} sourceStartLine={sourceStartLine} sourceEndLine={sourceEndLine} />
})

export default RunnableCodeBlock
