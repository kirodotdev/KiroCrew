import { fmtListParts } from '../../i18n/format'
import { COMMAND_WRAP } from './commandWrap'
import { showInvisible } from '../../utils/invisibleText'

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
