import { fmtListParts } from '../../i18n/format'
import TruncatedText from '../TruncatedText'
import { COMMAND_WRAP } from './commandWrap'
import { showInvisible } from '../../utils/invisibleText'
import { truncateCommandLabel } from '../../utils/trustPatterns'

/** The command (or site) a receipt names: inline code on one line, cut at the
 *  line's end, with the whole of it in its title and in a bubble on hover, on
 *  keyboard focus and on a tap. The line's own empty title keeps the browser's
 *  tooltip from opening beside the bubble. */
export function ReceiptCommand({ command }: { command: string }) {
  const full = showInvisible(command)
  return (
    <code className="font-mono text-text" title={full}>
      <TruncatedText full={full} openOnTouchRelease className="inline-block max-w-full align-bottom">
        {showInvisible(truncateCommandLabel(command, 80))}
      </TruncatedText>
    </code>
  )
}

/** A command family as the Trust menu and its receipt name it: each program in
 *  mono, joined by the language's own "or" ("find or head"), since a family
 *  grant covers a run of any one of them. `baseCommand` is the server's
 *  comma-joined `base_command`. Display only: the grant's pattern is built from
 *  `baseCommand` itself (`trustBasePattern`). */
export function CommandFamily({ baseCommand }: { baseCommand: string }) {
  const names = baseCommand.split(',').map(name => showInvisible(name.trim())).filter(Boolean)
  return (
    <>
      {fmtListParts(names, { type: 'disjunction' }).map((part, i) => part.type === 'element'
        ? <span key={i} className={`font-mono ${COMMAND_WRAP}`}>{part.value}</span>
        : part.value)}
    </>
  )
}
